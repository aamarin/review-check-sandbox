"""The review commits a worktree removal keeps (`review-commits-kept-in-bundle`).

Each review run records the commit it read. Once the branch drops that commit,
Git deletes it within about two weeks, so the removal hook saves it first:

    <private folder>/kept-review-heads/heads.bundle   the commits `main` lacks
    <state folder>/kept-review-heads.json             what happened to each head

The bundle can hold a credential someone removed, so it stays in the private
folder, which nothing syncs. The list syncs with the rest of the state, so it
holds no review group, no path on the machine, and no text from Git.

Nothing here stops a removal. A failure becomes a reason on the heads it
affects, and the list is still written.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

from wfctl import _review, core
from wfctl._spec_store import acquire_lock
from ._folders import KEPT_HEADS_FOLDER as FOLDER, readable_runs, run_file_path

BUNDLE_FILE = "heads.bundle"
LOCK_FILE = "heads.lock"
LIST_FILE = "kept-review-heads.json"
REF_PREFIX = "refs/kept-review-heads/"

# Seconds for every git call of one removal together, and for the lock.
_GIT_TIMEOUT = 60.0
_LOCK_TIMEOUT = 10.0
# `trunk_refs` and the lookup of the private folder make git calls of their
# own, each with this limit.
_LOOKUP_TIMEOUT = 10.0

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# The temporary repository's name for the remote's `main`, so `--not` can leave
# out the commits it has.
_MAIN_REF = "refs/wfctl/main"

State = Literal["on-main", "kept", "missing", "not-kept"]
Reason = Literal[
    "no-remote-main", "inside-state-repo", "not-ignored", "old-bundle-unreadable", "incomplete",
    "cannot-write", "timed-out", "git-failed", "bundle-elsewhere", "bundle-in-use",
    "outside-private-folder", "gitignore-in-use",
]

# `{them}` is "it" for one commit. The lines print in this order.
_REASON_TEXT: dict[Reason, str] = {
    "no-remote-main": "can't find main on the remote",
    "inside-state-repo": "the private folder is inside the state repository",
    "outside-private-folder": "a link leads out of the private folder",
    "gitignore-in-use": "the private folder has a .gitignore wfctl didn't write",
    "not-ignored": "a Git repository above the private folder doesn't ignore it",
    "old-bundle-unreadable": "can't read the earlier bundle",
    "incomplete": "some of the commit's files are gone",
    "cannot-write": "can't write to the private folder",
    "timed-out": "Git took too long",
    "git-failed": "Git couldn't build the bundle",
    "bundle-elsewhere": "an earlier removal kept {them} in another bundle",
    "bundle-in-use": "another removal is using the bundle",
}


@dataclass(frozen=True)
class Head:
    """A commit a review read. `reason` is set only when it wasn't kept."""

    sha: str
    state: State
    reason: Reason | None = None


@dataclass(frozen=True)
class KeptHeads:
    """What one removal did with the branch's review heads."""

    heads: tuple[Head, ...]
    bundle: Path
    unreadable_records: int
    list_path: Path
    list_written: bool


class _Stopped(Exception):
    """No bundle can be written. `reason` goes on every head that needed one."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason = reason


def keep_review_heads(repo_root: Path, agent_dir: Path, branch: str) -> KeptHeads | None:
    """Save the branch's discarded review commits, and list what happened to each.

    None when the branch has no review run and no bundle, so a project that
    never ran a review gets no file.
    """
    recorded, unreadable = _recorded_heads(agent_dir)
    try:
        folder = core.private_dir(repo_root, branch, timeout=_LOOKUP_TIMEOUT) / FOLDER
    except subprocess.TimeoutExpired:
        if not recorded and not unreadable:
            return None
        # With no folder there's no bundle to read, and the heads are still listed.
        nowhere = core.private_root() / FOLDER
        return _Removal(repo_root, agent_dir, branch, nowhere, recorded, unreadable).stop("timed-out")
    if not recorded and not unreadable and not (folder / BUNDLE_FILE).exists():
        return None
    return _Removal(repo_root, agent_dir, branch, folder, recorded, unreadable).run()


def kept_heads_lines(result: KeptHeads) -> list[str]:
    """The lines the removal hook prints for `result`."""
    def having(state: State, reason: Reason | None = None) -> list[str]:
        return [h.sha for h in result.heads if h.state == state and h.reason == reason]

    lines = []
    kept, missing = having("kept"), having("missing")
    if kept:
        lines += [
            f"✓ kept {_count(len(kept), 'discarded review commit')} in {result.bundle}",
            "  This file stays on this machine. It can hold discarded code or credentials, "
            "so don't share it.",
        ]
    if missing:
        were = "was" if len(missing) == 1 else "were"
        named = ", ".join(sha[:7] for sha in missing[:10])
        more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
        lines.append(f"⚠ {_count(len(missing), 'review commit')} {were} already missing: {named}{more}")
    for reason, text in _REASON_TEXT.items():
        lost = having("not-kept", reason)
        if not lost:
            continue
        them = "it" if len(lost) == 1 else "them"
        lines.append(f"⚠ couldn't keep {_count(len(lost), 'review commit')} ({text.format(them=them)})")
        # An earlier removal has these, so Git deleting them here loses nothing.
        deleted = "" if reason == "bundle-elsewhere" else (
            f" Git deletes {them} from this clone after about two weeks.")
        lines.append(f"  The removal goes ahead.{deleted}")
    if result.unreadable_records:
        n = result.unreadable_records
        theirs = "its commit isn't" if n == 1 else "their commits aren't"
        lines.append(f"⚠ couldn't read {_count(n, 'review record')}, so {theirs} listed")
    if not result.list_written:
        lines.append(f"⚠ couldn't write {result.list_path}, so nothing records what was kept")
    return lines


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _recorded_heads(agent_dir: Path) -> tuple[set[str], int]:
    """Every commit a run recorded, and how many records couldn't be read.

    Every group's folder is read, configured or not, and every run, finished or
    not, since a reviewer may have read the commit in each of them. A head has
    to look like a SHA before git sees it, because a record is a file anyone
    can edit and `--all` would reach git as an option.
    """
    heads: set[str] = set()
    runs, unreadable = readable_runs(agent_dir)
    for group, number in runs:
        record = _read_object(run_file_path(agent_dir, group, number))
        head = record.get("head") if record is not None else None
        if isinstance(head, str) and _SHA.fullmatch(head):
            heads.add(head)
        else:
            unreadable += 1
    return heads, unreadable


def _read_object(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # JSON nested too deep raises `RecursionError`.
        return None
    return data if isinstance(data, dict) else None


def _kept_earlier(list_path: Path) -> set[str]:
    """The heads an earlier removal kept, in whichever bundle, by the list on disk.

    The list syncs and bundles don't, so it can name a bundle on another
    machine, or another branch's when `WFCTL_STATE_DIR` gives every branch one
    list. A list wfctl can't read counts as no list.
    """
    heads = (_read_object(list_path) or {}).get("heads")
    return {
        str(h.get("sha")) for h in (heads if isinstance(heads, list) else [])
        if isinstance(h, dict) and (
            h.get("state") == "kept" or h.get("reason") == "bundle-elsewhere" or h.get("kept_earlier"))
    }


class _Header(NamedTuple):
    """The commits a bundle needs and the heads it holds, both from its header.

    Git checks a restore against the same lines, so the list can't disagree
    with the bundle. Reading them doesn't show that the rest is intact.
    """

    needs: tuple[str, ...] = ()
    heads: frozenset[str] = frozenset()


def _header(data: bytes) -> _Header:
    if not data.startswith(b"# v"):
        return _Header()
    # Not `splitlines`, which also ends a line at characters a needed commit's
    # subject can hold, and would read the rest of the subject as another commit.
    lines = data.partition(b"\n\n")[0].decode("utf-8", "replace").split("\n")[1:]
    needs = [line[1:].split(" ")[0] for line in lines if line.startswith("-")]
    heads = [line.split(" ")[0] for line in lines if line[:1] not in ("-", "@")]
    return _Header(
        tuple(sha for sha in needs if _SHA.fullmatch(sha)),
        frozenset(sha for sha in heads if _SHA.fullmatch(sha)),
    )


class _Scratch:
    """A temporary bare repository that reads the clone's commits.

    `git bundle create` takes only commits a ref names. Every worktree shares
    the clone, so the refs go here instead
    (`design/1121-bundle-built-in-scratch-repo`).
    """

    def __init__(self, clone: Path, folder: Path, deadline: float) -> None:
        self._clone = clone
        self._folder = folder
        self._deadline = deadline
        self._repo = folder / "repo.git"
        self.main: str | None = None

    def left(self) -> float:
        """What's left of the time limit, for a git call made elsewhere."""
        return max(0.0, self._deadline - time.monotonic())

    def open(self) -> None:
        """Create the repository in the clone's own object format, since git
        can't read a SHA-256 clone from a default one."""
        made_for = self._ask(self._clone, "rev-parse", "--show-object-format")
        objects = self._ask(self._clone, "rev-parse", "--git-path", "objects")
        self._ask(
            self._folder, "init", "-q", "--bare", "--template=", f"--object-format={made_for}",
            str(self._repo),
        )
        info = self._repo / "objects" / "info"
        try:
            info.mkdir(exist_ok=True)
            (info / "alternates").write_text(f"{(self._clone / objects).resolve()}\n")
        except OSError:
            raise _Stopped("git-failed") from None

    def use_main(self, ref: str) -> bool:
        """Take the clone's `ref` as `main`, if it names a commit."""
        found = self._git(self._clone, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
        if found.returncode:
            return False
        self.main = found.stdout.strip()
        self._ask(self._repo, "update-ref", _MAIN_REF, self.main)
        return True

    def has(self, sha: str) -> bool:
        return self._git(self._repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0

    def on_main(self, sha: str) -> bool:
        return self.main is not None and self._git(
            self._repo, "merge-base", "--is-ancestor", sha, self.main).returncode == 0

    def whole(self, sha: str) -> bool:
        """Whether every file of `sha` is there. A commit can outlive its
        files, and one such head makes the whole bundle fail."""
        return self._git(
            self._repo, "rev-list", "--objects", "--quiet", sha, "--not", _MAIN_REF,
        ).returncode == 0

    def unpack(self, data: bytes) -> frozenset[str] | None:
        """The heads of a bundle git can read to its end, with their commits
        added here, or None.

        `unbundle` rather than `verify` or `fetch`, which both accepted a
        bundle cut in half while the clone still had the commits.
        """
        path = self._folder / "read.bundle"
        try:
            path.write_bytes(data)
        except OSError:
            raise _Stopped("git-failed") from None
        found = self._git(self._repo, "bundle", "unbundle", str(path))
        if found.returncode:
            return None
        return frozenset(line.split(" ")[0] for line in found.stdout.splitlines())

    def build(self, heads: Iterable[str]) -> Path:
        """A new bundle of `heads`, read back before anyone relies on it."""
        wanted = sorted(heads)
        for sha in wanted:
            self._ask(self._repo, "update-ref", f"{REF_PREFIX}{sha}", sha)
        path = self._folder / "new.bundle"
        self._ask(
            self._repo, "bundle", "create", "-q", str(path),
            *(f"{REF_PREFIX}{sha}" for sha in wanted), "--not", _MAIN_REF,
        )
        try:
            data = path.read_bytes()
        except OSError:
            raise _Stopped("git-failed") from None
        if self.unpack(data) != frozenset(wanted):
            raise _Stopped("git-failed")
        return path

    def _ask(self, cwd: Path, *args: str) -> str:
        done = self._git(cwd, *args)
        if done.returncode:
            raise _Stopped("git-failed")
        return done.stdout.strip()

    def _git(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        """Run git within what's left of the time limit.

        It gets its own process group, because `git bundle` starts other
        processes. Killing git alone would leave them running, and still writing
        to the temporary folder, after the removal has gone on.
        """
        if not self.left():
            raise _Stopped("timed-out")
        # Git refuses a bare repository it finds on its own when the user sets
        # `safe.bareRepository=explicit`, so the temporary one is named.
        named = [f"--git-dir={cwd}"] if cwd == self._repo else []
        command = ["git", "-c", "core.hooksPath=/dev/null", *named, *args]
        try:
            proc = subprocess.Popen(
                command, cwd=cwd, env=_git_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, errors="replace", start_new_session=True,
            )
        except OSError:
            raise _Stopped("git-failed") from None
        with proc:
            try:
                out, _ = proc.communicate(timeout=self.left())
            except BaseException as exc:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise _Stopped("timed-out") from None
                raise
        return subprocess.CompletedProcess(command, proc.returncode, out, "")


def _git_env() -> dict[str, str]:
    """The environment for git, with nothing in it that names another
    repository, changes what a commit holds, or reaches a network."""
    env = {
        k: v for k, v in core.without_git_location(os.environ).items()
        if not k.endswith("_PATHSPECS") and k not in ("GIT_GRAFT_FILE", "GIT_SHALLOW_FILE")
    }
    return env | {
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
    }


class _Removal:
    """One removal's work, and what it has found out so far.

    The findings are kept as the steps go, because a step can fail at any point
    and the list still has to say what was known by then.
    """

    def __init__(
        self, repo_root: Path, agent_dir: Path, branch: str, folder: Path,
        recorded: set[str], unreadable: int,
    ) -> None:
        self._repo_root = repo_root
        self._agent_dir = agent_dir
        self._branch = branch
        self._folder = folder
        self._bundle = folder / BUNDLE_FILE
        self._list_path = agent_dir / LIST_FILE
        self._unreadable = unreadable
        self._earlier = _kept_earlier(self._list_path)

        self._seen = b""  # the bundle in place, as last read
        self._held: frozenset[str] = frozenset()  # its heads, when git can read it
        self._damaged = False  # there's a bundle, and git can't read it
        self._heads = set(recorded)
        self._on_main: set[str] = set()
        self._gone: set[str] = set()
        self._incomplete: set[str] = set()
        self._failure: Reason | None = None

    def stop(self, reason: Reason) -> KeptHeads:
        """Keep nothing, and list every recorded head with `reason`."""
        self._failure = reason
        return self._record()

    def run(self) -> KeptHeads:
        # Named before git runs, so the list has the earlier heads even when git
        # can't start.
        self._seen = self._in_place()
        self._heads |= _header(self._seen).heads
        deadline = time.monotonic() + _GIT_TIMEOUT
        try:
            made = tempfile.TemporaryDirectory(prefix="wfctl-kept-", ignore_cleanup_errors=True)
        except OSError:
            return self.stop("git-failed")
        # The lock is released last, once the list describes the bundle in place.
        with made as temporary, contextlib.ExitStack() as locked:
            scratch = _Scratch(self._repo_root, Path(temporary), deadline)
            try:
                scratch.open()
                self._find_main(scratch)
                self._keep(scratch, locked)
            except _Stopped as stopped:
                self._failure = stopped.reason
            while True:
                self._read_again(scratch)
                result = self._record()
                # A removal without the lock can write its list after the one
                # that replaced the bundle wrote its own. Whoever writes last
                # checks the bundle after writing, so the list on disk matches it.
                if self._in_place() == self._seen:
                    return result

    def _find_main(self, scratch: _Scratch) -> None:
        """Find `main` as the remote has it.

        A local `main` can hold commits that were never pushed, and a restore
        would then need one no other clone has. Without the remote's, nothing
        new is kept, but the earlier bundle is still read.
        """
        try:
            refs = _review.trunk_refs(self._repo_root, _LOOKUP_TIMEOUT, branch=self._branch)
        except subprocess.TimeoutExpired:
            self._failure = "timed-out"
            return
        except (_review.ReviewError, OSError):
            refs = []
        remote = [ref for ref in refs if ref.startswith("refs/remotes/origin/")]
        if not remote or not scratch.use_main(remote[0]):
            self._failure = "no-remote-main"

    def _keep(self, scratch: _Scratch, locked: contextlib.ExitStack) -> None:
        self._read_bundle(scratch)
        new = self._sort(scratch)
        if not new:
            return
        self._open_folder(scratch)
        self._lock(locked)
        if self._in_place() != self._seen:
            # Another removal replaced the bundle before this one had the lock.
            self._read_bundle(scratch)
            new = self._sort(scratch)
            if not new:
                return
        wanted = (self._held - self._on_main) | new
        self._replace(scratch, scratch.build(wanted))
        self._held = frozenset(wanted)

    def _in_place(self) -> bytes:
        """The bundle in place, or `b""` when there's none."""
        try:
            return self._bundle.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return b""
        except OSError:
            # Not a bundle's text, so git refuses it and nothing replaces it.
            return b"unreadable"

    def _read_bundle(self, scratch: _Scratch) -> None:
        """Read the bundle in place, so its commits can go in the next one."""
        self._seen = self._in_place()
        self._heads |= _header(self._seen).heads
        self._held, self._damaged = frozenset(), False
        if self._seen or self._bundle.exists():
            found = scratch.unpack(self._seen)
            self._held, self._damaged = found or frozenset(), found is None
            self._heads |= self._held

    def _sort(self, scratch: _Scratch) -> set[str]:
        """Work out where each head is, and return the ones to add."""
        self._gone = {sha for sha in self._heads if not scratch.has(sha)}
        there = self._heads - self._gone
        self._on_main = {sha for sha in there if scratch.on_main(sha)}
        if self._damaged or scratch.main is None:
            return set()
        new = there - self._on_main - self._held
        self._incomplete = {sha for sha in new if not scratch.whole(sha)}
        return new - self._incomplete

    def _open_folder(self, scratch: _Scratch) -> None:
        """Create the bundle's folder, or stop if a repository could commit it."""
        try:
            core.open_private_folder(self._folder, self._agent_dir, scratch.left())
        except core.PrivateFolderRefused as refused:
            raise _Stopped(refused.code) from None
        except OSError:
            raise _Stopped("cannot-write") from None

    def _lock(self, locked: contextlib.ExitStack) -> None:
        """Hold the bundle's lock until `locked` closes. The system releases it
        when a process ends, so a killed removal blocks no later one."""
        try:
            fd = os.open(self._folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            raise _Stopped("cannot-write") from None
        locked.callback(os.close, fd)
        try:
            held = acquire_lock(fd, _LOCK_TIMEOUT)
        except OSError:
            # Some network disks support no lock at all.
            raise _Stopped("cannot-write") from None
        if not held:
            raise _Stopped("bundle-in-use")

    def _replace(self, scratch: _Scratch, new: Path) -> None:
        """Move `new` into place in one step, so a failure leaves the old one."""
        copy: str | None = None
        try:
            fd, copy = tempfile.mkstemp(dir=self._folder, prefix=f"{BUNDLE_FILE}.")
            with os.fdopen(fd, "wb") as target, new.open("rb") as source:
                shutil.copyfileobj(source, target)
            # Checked again here, since the folder can have been replaced by a
            # link into the state repository while git was working.
            self._open_folder(scratch)
            os.replace(copy, self._bundle)
            copy = None
            self._seen = self._in_place()
        except OSError:
            raise _Stopped("cannot-write") from None
        finally:
            if copy is not None:
                with contextlib.suppress(OSError):
                    os.unlink(copy)

    def _read_again(self, scratch: _Scratch) -> None:
        """Read the bundle again if it changed since this removal last did.

        A removal with nothing to keep takes no lock, so another one can finish
        in the meantime, and this list would then call its commits missing.
        """
        if self._in_place() == self._seen:
            return
        with contextlib.suppress(_Stopped):
            self._read_bundle(scratch)

    def _outcome(self, sha: str) -> Head:
        if sha in self._on_main:
            return Head(sha, "on-main")
        if sha in self._held:
            return Head(sha, "kept")
        if self._damaged:
            # The bundle may hold it, so it can't be called missing.
            return Head(sha, "not-kept", "old-bundle-unreadable")
        if sha in self._gone:
            if sha in self._earlier:
                return Head(sha, "not-kept", "bundle-elsewhere")
            return Head(sha, "missing")
        if sha in self._incomplete:
            return Head(sha, "not-kept", "incomplete")
        return Head(sha, "not-kept", self._failure or "git-failed")

    def _record(self) -> KeptHeads:
        """Write the list, and return what it says."""
        heads = tuple(self._outcome(sha) for sha in sorted(self._heads))
        data = {
            "version": 1,
            "bundle": f"{FOLDER}/{BUNDLE_FILE}" if self._held else None,
            "needs": list(_header(self._seen).needs) if self._held else [],
            "heads": [
                {"sha": h.sha, "state": h.state}
                | ({"reason": h.reason} if h.reason else {})
                # This list replaces the one that said `kept`, and the next
                # removal would call the commit missing without it.
                | ({"kept_earlier": True} if h.reason and h.sha in self._earlier else {})
                for h in heads
            ],
            "unreadable_records": self._unreadable,
        }
        try:
            core.write_atomic(self._list_path, json.dumps(data, indent=2) + "\n")
            written = True
        except OSError:
            written = False
        return KeptHeads(heads, self._bundle, self._unreadable, self._list_path, written)
