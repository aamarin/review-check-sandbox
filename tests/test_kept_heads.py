"""Tests for the review commits a worktree removal keeps (#1121).

Every test builds real repositories under `tmp_path`, since whether a commit can
be restored is Git's answer. Most call `keep_review_heads`, the step the removal
hook runs. No test deletes a worktree.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, get_args

import pytest
from typer.testing import CliRunner

from wfctl import _review, core
from wfctl.cli import app
from wfctl.evidence import KeptHeads, _kept_heads, keep_review_heads, kept_heads_lines
from wfctl.evidence._kept_heads import Head

BRANCH = "40-feature"
REFSPEC = "refs/kept-review-heads/*:refs/kept-review-heads/*"
GONE = "a" * 40


def _try(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def _git(cwd: Path, *args: str) -> str:
    done = _try(cwd, *args)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _identity(repo: Path) -> Path:
    _git(repo, "config", "user.email", "test@test.com")
    _git(repo, "config", "user.name", "Test")
    return repo


def _has(repo: Path, sha: str) -> bool:
    return _try(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


@dataclass(frozen=True)
class Checkout:
    """A clone on `main` and a worktree on the branch being removed."""

    remote: Path
    main: Path
    worktree: Path
    branch: str = BRANCH

    @property
    def state(self) -> Path:
        return core.resolve_agent_dir(self.worktree, self.branch)

    @property
    def folder(self) -> Path:
        return core.private_dir(self.worktree, self.branch) / "kept-review-heads"

    @property
    def bundle(self) -> Path:
        return self.folder / "heads.bundle"

    def commit(self, name: str) -> str:
        (self.worktree / name).write_text(f"{name}\n")
        _git(self.worktree, "add", name)
        _git(self.worktree, "commit", "-q", "-m", name)
        return _git(self.worktree, "rev-parse", "HEAD")

    def record(self, head: object, group: str = "code", text: str | None = None) -> None:
        """What `wfctl review start` leaves for a run that read `head`."""
        runs = self.state / "reviews" / group / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        run = runs / f"{len(list(runs.iterdir())) + 1:03d}"
        run.mkdir()
        (run / "run.json").write_text(json.dumps({"head": head}) if text is None else text)

    def drop(self) -> None:
        """Rewrite the branch, so nothing contains its own commits."""
        _git(self.worktree, "reset", "-q", "--hard", "origin/main")

    def dropped(self, name: str, group: str = "code") -> str:
        """A commit a review read, which the branch then dropped."""
        sha = self.commit(name)
        self.record(sha, group)
        self.drop()
        return sha

    def prune(self, *gone: str) -> None:
        """Delete every commit no branch contains, as Git does after two weeks."""
        _git(self.main, "reflog", "expire", "--expire=now", "--all")
        _git(self.worktree, "reflog", "expire", "--expire=now", "--all")
        _git(self.main, "gc", "-q", "--prune=now")
        assert not [sha for sha in gone if _has(self.main, sha)]

    def merge(self, sha: str) -> None:
        """Merge `sha` into `main` with a merge commit, and push it."""
        _git(self.main, "merge", "-q", "--no-ff", "--no-edit", sha)
        _git(self.main, "push", "-q", "origin", "main")

    def advance_main(self, name: str, subject: str | None = None, text: str | None = None) -> str:
        (self.main / name).write_text(f"{name}\n" if text is None else text)
        _git(self.main, "add", name)
        _git(self.main, "commit", "-q", "-m", subject or name)
        _git(self.main, "push", "-q", "origin", "main")
        return _git(self.main, "rev-parse", "HEAD")

    def remove(self) -> KeptHeads | None:
        """The hook's step, without the rest of the removal."""
        return keep_review_heads(self.worktree, self.state, self.branch)

    def hook(self) -> tuple[int, str]:
        result = CliRunner().invoke(
            app, ["hook", "worktree-remove", str(self.worktree), self.branch])
        return result.exit_code, result.output

    def list(self) -> dict[str, Any]:
        """The saved list, or `{}` when there's none."""
        path = self.state / "kept-review-heads.json"
        return json.loads(path.read_text()) if path.is_file() else {}

    def states(self) -> dict[str, str]:
        """Each listed head's state, or its reason when it wasn't kept."""
        return {h["sha"]: h.get("reason", h["state"]) for h in self.list().get("heads", [])}


def _checkout(main: Path, remote: Path | None = None, branch: str = BRANCH) -> Checkout:
    main.parent.mkdir(parents=True, exist_ok=True)
    if remote is None:
        remote = main.parent / f"{main.name}.git"
        _git(main.parent, "init", "-q", "--bare", "-b", "main", str(remote))
        _git(main.parent, "init", "-q", "-b", "main", str(main))
        _identity(main)
        # The project's own text, so two projects share no commit.
        (main / "README.md").write_text(f"{main}\n")
        _git(main, "add", "README.md")
        _git(main, "commit", "-q", "-m", "init")
        _git(main, "remote", "add", "origin", str(remote))
        _git(main, "push", "-q", "-u", "origin", "main")
    else:
        _git(main.parent, "clone", "-q", str(remote), str(main))
        _identity(main)
    worktree = main.parent / f"{main.name}-wt"
    _git(main, "worktree", "add", "-q", "-b", branch, str(worktree))
    return Checkout(remote, main, worktree, branch)


def _fresh_clone(remote: Path, path: Path) -> Path:
    """`--no-local`, since a local clone copies every object the remote has,
    including a deleted branch's commits."""
    _git(remote.parent, "clone", "-q", "--no-local", str(remote), str(path))
    return path


def _restores(bundle: Path, remote: Path, path: Path, *heads: str) -> None:
    """Every head checks out at its own SHA in a clone that never had it."""
    assert bundle.is_file(), "no bundle was written"
    clone = _fresh_clone(remote, path)
    assert not [sha for sha in heads if _has(clone, sha)]
    _git(clone, "fetch", "-q", str(bundle), REFSPEC)
    for sha in heads:
        _git(clone, "checkout", "-q", "--detach", sha)
        assert _git(clone, "rev-parse", "HEAD") == sha


def _bundled(bundle: Path) -> set[str]:
    """The heads Git lists in the bundle."""
    if not bundle.is_file():
        return set()
    return {line.split()[0] for line in _git(bundle.parent, "bundle", "list-heads", str(bundle)).splitlines()}


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("WFCTL_STATE_DIR", "WFCTL_SPEC_DIR", "WM_WORKTREE_PATH", "WM_HANDLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "home" / "xdg"))


@pytest.fixture(autouse=True)
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The system's temporary folder, so a test can see what's left in it."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def co(tmp_path: Path) -> Checkout:
    return _checkout(tmp_path / "api")


@pytest.fixture
def wrap_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Put a `git` first on `PATH` that runs `script` before the real one. In
    it, `$real` is Git and `$file` is the argument that ends in `.bundle`."""
    real = shutil.which("git")

    def wrap(script: str) -> None:
        wrapper = tmp_path / "bin" / "git"
        wrapper.parent.mkdir(exist_ok=True)
        wrapper.write_text(
            f'#!/bin/sh\nreal={real}\nfor a; do case "$a" in *.bundle) file=$a;; esac; done\n'
            f'case " $* " in\n{script}\nesac\nexec "$real" "$@"\n'
        )
        wrapper.chmod(0o755)
        monkeypatch.setenv("PATH", f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}")

    return wrap


# Overwrites 8 bytes near the end of the new bundle, inside its packed data.
DAMAGE = """*" bundle create "*) "$real" "$@" || exit
  printf XXXXXXXX | dd of="$file" bs=1 seek=$(($(wc -c <"$file") - 40)) conv=notrunc 2>/dev/null
  exit 0;;"""


# User Story 1: read a commit a review saw after its worktree is gone ------------


def test_a_dropped_commit_restores_in_a_fresh_clone(co: Checkout, tmp_path: Path) -> None:
    """Git deletes a dropped commit after about two weeks, and in #1042 45 of 68
    review heads were already gone. The state folder isn't a repository here,
    which is how most people have it (C1)."""
    head = co.dropped("a")

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept"}
    _restores(co.bundle, co.remote, tmp_path / "fresh", head)


def test_the_documented_restore_works_with_the_path_the_hook_prints(tmp_path: Path) -> None:
    """The docs told the reader to add `/heads.bundle` to a path that already
    ended in it, so pasting the printed path made the fetch fail. A path with a
    space in it failed too, since the command had no quotes (FR-023)."""
    co = _checkout(tmp_path / "my api")
    head = co.dropped("a")
    _, out = co.hook()
    printed = re.search(r"✓ kept 1 discarded review commit in (.+)", out)
    assert printed, out
    docs = (Path(__file__).parents[1] / "docs" / "reference.md").read_text(encoding="utf-8")
    section = docs.split("## Review commits kept at removal")[1].split("\n## ")[0]
    block = next(b for b in re.findall(r"```bash\n(.*?)```", section, re.DOTALL) if "git fetch" in b)
    fetch, switch = block.strip().splitlines()
    clone = _fresh_clone(co.remote, tmp_path / "fresh")

    # The fetch has one placeholder, for what the `✓ kept` line prints. It goes
    # in as printed, since a reader pastes it and adds no quotes.
    fetch = re.sub(r"<[^>]+>", lambda _: printed[1], fetch)
    for command in (fetch, switch.replace("<sha>", head)):
        done = subprocess.run(shlex.split(command), cwd=clone, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr

    assert _git(clone, "rev-parse", "HEAD") == head


def test_a_head_on_a_pushed_unmerged_branch_is_kept(co: Checkout, tmp_path: Path) -> None:
    """Someone can delete a pushed branch that never merged, and its reviewed
    commits go with it (C2)."""
    head = co.commit("a")
    co.record(head)
    _git(co.worktree, "push", "-q", "origin", BRANCH)

    co.remove()

    assert co.states() == {head: "kept"}
    _git(co.main, "push", "-q", "origin", "--delete", BRANCH)
    _restores(co.bundle, co.remote, tmp_path / "fresh", head)


def test_a_branch_whose_heads_all_merged_gets_a_list_and_no_bundle(co: Checkout) -> None:
    """The ordinary branch. Every clone has its commits, and a bundle would copy
    them for nothing (C3)."""
    head = co.commit("a")
    co.record(head)
    co.merge(head)

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "on-main"}
    assert not co.folder.exists()
    assert "review commit" not in out


def test_a_branch_with_no_review_leaves_nothing(co: Checkout) -> None:
    """A removal in a project that never ran a review writes no files for one (C4)."""
    co.commit("a")
    co.drop()

    code, out = co.hook()

    assert code == 0, out
    assert "review commit" not in out
    assert co.list() == {}
    assert not core.private_root().exists()


def test_the_bundle_leaves_out_what_the_remotes_main_has_and_nothing_else(
    co: Checkout, tmp_path: Path,
) -> None:
    """A commit on the local `main` that was never pushed isn't in a fresh
    clone. Leaving it out would make the bundle one nobody else can read (C5)."""
    (co.main / "local").write_text("local\n")
    _git(co.main, "add", "local")
    _git(co.main, "commit", "-q", "-m", "never pushed")
    unpushed = _git(co.main, "rev-parse", "HEAD")
    _git(co.worktree, "reset", "-q", "--hard", unpushed)
    head = co.dropped("a")

    co.remove()

    assert co.states() == {head: "kept"}
    clone = _fresh_clone(co.remote, tmp_path / "fresh")
    before = set(_git(clone, "rev-list", "--all").splitlines())
    _git(clone, "fetch", "-q", str(co.bundle), REFSPEC)
    assert set(_git(clone, "rev-list", "--all").splitlines()) - before == {unpushed, head}
    # A bundle carrying the whole history would pass the check above.
    needs = [line for line in co.bundle.read_bytes().split(b"\n\n")[0].splitlines() if line[:1] == b"-"]
    assert needs == [f"-{_git(co.remote, 'rev-parse', 'main')} init".encode()]


def test_an_unfinished_run_and_a_group_no_longer_configured_count(co: Checkout) -> None:
    """A reviewer read the commit in both, whether or not the run finished (C6)."""
    unfinished = co.dropped("a")
    retired = co.dropped("b", group="money-rules")

    co.remove()

    assert co.states() == {unfinished: "kept", retired: "kept"}
    assert _bundled(co.bundle) == {unfinished, retired}


def test_a_second_removal_keeps_the_first_ones_commits(
    co: Checkout, tmp_path: Path, scratch: Path,
) -> None:
    """By the second time a branch name is removed, the old bundle can hold the
    only copy. The first run's record is gone too, so only the bundle names its
    head (C7)."""
    first = co.dropped("a")
    co.remove()
    shutil.rmtree(co.state / "reviews", ignore_errors=True)
    co.prune(first)
    second = co.dropped("b")

    co.remove()

    assert co.states() == {first: "kept", second: "kept"}
    _restores(co.bundle, co.remote, tmp_path / "fresh", first, second)
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("fault", [
    pytest.param(DAMAGE, id="damaged data"),
    # Drops the last head's ref, and Git writes a valid bundle without it.
    pytest.param("""*" bundle create "*) n=$#; i=0; main=
  for a; do i=$((i+1)); shift; case "$a" in refs/kept-review-heads/*)
    if [ -z "$main" ]; then main=1; continue; fi;; esac; set -- "$@" "$a"; done;;""", id="head absent"),
])
def test_a_bad_new_bundle_never_replaces_the_old_one(
    fault: str, co: Checkout, wrap_git: Callable[[str], None], scratch: Path,
) -> None:
    """`git bundle create` can exit 0 on a full disk or a race with `git gc`.
    Replacing the old bundle first would lose both sets of commits (C8, C34)."""
    first = co.dropped("a")
    co.remove()
    before = co.bundle.read_bytes() if co.bundle.exists() else b""
    second = co.dropped("b")
    wrap_git(fault)

    co.remove()

    assert co.states() == {first: "kept", second: "git-failed"}
    assert co.bundle.read_bytes() == before
    assert list(scratch.iterdir()) == []


def test_a_damaged_old_bundle_is_left_alone(co: Checkout) -> None:
    """Part of it may still be recoverable by hand, and Git's own `verify`
    calls it fine while the clone still has the commits (C9)."""
    first = co.dropped("a")
    co.remove()
    assert co.bundle.is_file(), "no bundle was written"
    half = co.bundle.read_bytes()[: co.bundle.stat().st_size // 2]
    co.bundle.write_bytes(half)
    second = co.dropped("b")

    co.remove()

    assert co.states() == {first: "old-bundle-unreadable", second: "old-bundle-unreadable"}
    assert co.bundle.read_bytes() == half


def test_a_head_that_reached_main_leaves_the_new_bundle(co: Checkout) -> None:
    """Every clone has it by then, so the bundle only needs the rest (C30)."""
    merged = co.dropped("a")
    co.remove()
    co.merge(merged)
    dropped = co.dropped("b")

    co.remove()

    assert co.states() == {merged: "on-main", dropped: "kept"}
    assert _bundled(co.bundle) == {dropped}


def test_a_removal_with_nothing_new_leaves_the_bundle_as_it_is(co: Checkout) -> None:
    """Rewriting a good bundle for no gain is one more chance to lose it (C31)."""
    head = co.dropped("a")
    co.remove()
    before = co.bundle.read_bytes() if co.bundle.exists() else b""
    co.merge(head)

    co.remove()

    assert co.states() == {head: "on-main"}
    assert co.bundle.read_bytes() == before


@pytest.mark.parametrize("step", ["copy", "move"])
def test_a_failure_while_replacing_leaves_the_old_bundle(
    step: str, co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disk that fills up partway must not leave half a bundle in place (C47)."""
    first = co.dropped("a")
    co.remove()
    before = co.bundle.read_bytes() if co.bundle.exists() else b""
    second = co.dropped("b")
    real_replace = os.replace

    def full_disk(source: Any, target: Any) -> None:
        if Path(target) == co.bundle:
            raise OSError(28, "No space left on device")
        real_replace(source, target)

    def full_copy(source: Any, target: Any, *_a: Any, **_k: Any) -> None:
        target.write(b"half")
        raise OSError(28, "No space left on device")

    if step == "move":
        monkeypatch.setattr(os, "replace", full_disk)
    else:
        monkeypatch.setattr(shutil, "copyfileobj", full_copy)

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {first: "kept", second: "cannot-write"}
    assert co.bundle.read_bytes() == before
    assert sorted(p.name for p in co.folder.iterdir()) == ["heads.bundle", "heads.lock"]


@pytest.mark.parametrize("related", [False, True])
def test_two_checkouts_with_one_folder_name_never_lose_a_bundle(
    related: bool, tmp_path: Path,
) -> None:
    """`~/work/api` and `~/oss/api` share one private folder, since wfctl names
    a project after its folder (C63)."""
    work = _checkout(tmp_path / "work" / "api")
    first = work.dropped("a")
    work.remove()
    before = work.bundle.read_bytes() if work.bundle.exists() else b""
    oss = _checkout(tmp_path / "oss" / "api", remote=work.remote if related else None)
    second = oss.dropped("b")

    oss.remove()

    assert oss.bundle == work.bundle
    if related:
        assert oss.states() == {first: "kept", second: "kept"}
        _restores(oss.bundle, work.remote, tmp_path / "fresh", first, second)
    else:
        assert oss.states() == {first: "old-bundle-unreadable", second: "old-bundle-unreadable"}
        assert work.bundle.read_bytes() == before


@pytest.mark.parametrize("earlier", [False, True])
def test_overlapping_removals_keep_both_sets_of_heads(
    earlier: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first removal read the old bundle before the second one replaced it.
    Writing what it read would drop the second one's commits (C64)."""
    one = _checkout(tmp_path / "work" / "api")
    two = _checkout(tmp_path / "oss" / "api", remote=one.remote)
    kept = []
    if earlier:
        kept.append(one.dropped("earlier"))
        one.remove()
    mine, theirs = one.dropped("a"), two.dropped("b")
    real_open = core.open_private_folder
    overlapped = []

    def open_after_the_other(*args: Any, **kwargs: Any) -> None:
        if not overlapped:
            overlapped.append(True)
            two.remove()
        real_open(*args, **kwargs)

    monkeypatch.setattr(core, "open_private_folder", open_after_the_other)

    one.remove()

    heads = [*kept, mine, theirs]
    assert one.states() == {sha: "kept" for sha in heads}
    _restores(one.bundle, one.remote, tmp_path / "fresh", *heads)


def test_a_lock_that_never_comes_free_costs_only_the_new_heads(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Waiting forever would strand the worktree, and going ahead without the
    lock could drop the other removal's commits. The system releases the lock
    when its holder dies, so nothing has to clean it up (C65)."""
    first = co.dropped("a")
    co.remove()
    before = co.bundle.read_bytes() if co.bundle.exists() else b""
    second = co.dropped("b")
    monkeypatch.setattr(_kept_heads, "_LOCK_TIMEOUT", 0.3)
    co.folder.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, sys, time\nf = open(sys.argv[1], 'a')\nfcntl.flock(f, fcntl.LOCK_EX)\n"
         "print('held', flush=True)\ntime.sleep(60)", str(co.folder / "heads.lock")],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        code, out = co.hook()
    finally:
        holder.kill()
        holder.wait()

    assert code == 0, out
    assert co.states() == {first: "kept", second: "bundle-in-use"}
    assert "⚠ couldn't keep 1 review commit (another removal is using the bundle)" in out
    assert co.bundle.read_bytes() == before

    co.remove()
    assert co.states() == {first: "kept", second: "kept"}


def test_a_removal_that_never_got_the_lock_keeps_the_other_ones_list(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The removal holding the lock can finish while the other one writes its
    list. The slower list then said the commit wasn't kept, with the commit in
    the bundle, and it's the list that syncs."""
    head = co.dropped("a")
    real_lock, real_write = _kept_heads.acquire_lock, core.write_atomic

    def the_other_finishes_first(path: Path, text: str) -> None:
        monkeypatch.setattr(_kept_heads, "acquire_lock", real_lock)
        monkeypatch.setattr(core, "write_atomic", real_write)
        co.remove()
        assert co.states() == {head: "kept"}
        real_write(path, text)

    monkeypatch.setattr(_kept_heads, "acquire_lock", lambda *_: False)
    monkeypatch.setattr(core, "write_atomic", the_other_finishes_first)

    code, out = co.hook()

    assert code == 0, out
    assert _bundled(co.bundle) == {head}
    assert co.states() == {head: "kept"}
    assert co.list()["bundle"] == "kept-review-heads/heads.bundle"
    assert "couldn't keep" not in out


def _ended(pid: int, tries: int = 50) -> bool:
    """Whether the process has stopped running, given a moment to do it.

    One that was killed but not reaped is a zombie, in state `Z`. It can't write
    anything, and the test can't reap a process it didn't start.
    """
    for _ in range(tries):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        if state.stdout.strip().startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def test_a_process_nobody_has_reaped_yet_counts_as_ended() -> None:
    """A killed process keeps its ID until its parent reaps it. On a slow machine
    that can outlast the wait, and the stalled-git test then failed with nothing
    running."""
    child = subprocess.Popen(["sleep", "60"])
    try:
        assert not _ended(child.pid, tries=1)
        child.kill()
        assert _ended(child.pid)
    finally:
        child.kill()
        child.wait()


def test_a_git_call_that_stalls_is_stopped_and_blocks_no_later_removal(
    co: Checkout, wrap_git: Callable[[str], None], scratch: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git starts other processes. One left running would go on writing after the
    removal, and waiting for it would outlast the limit (C17)."""
    head = co.dropped("a")
    monkeypatch.setattr(_kept_heads, "_GIT_TIMEOUT", 3.0)
    path = os.environ["PATH"]
    child = tmp_path / "child"
    wrap_git(f'*" bundle create "*) printf half > "$file.lock"; sleep 40 & echo $! > {child}; wait; exit 1;;')

    started = time.monotonic()
    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "timed-out"}
    assert "⚠ couldn't keep 1 review commit (Git took too long)" in out
    assert time.monotonic() - started < 20
    assert list(scratch.iterdir()) == []
    assert _ended(int(child.read_text())), "git's child process is still running"

    monkeypatch.setenv("PATH", path)
    monkeypatch.setattr(_kept_heads, "_GIT_TIMEOUT", 60.0)
    co.remove()
    assert co.states() == {head: "kept"}


def _lose_files(co: Checkout, sha: str) -> None:
    """Delete the commit's files and keep the commit, as a partial prune does."""
    tree = _git(co.main, "rev-parse", f"{sha}^{{tree}}")
    blob = _git(co.main, "rev-parse", f"{sha}:lost")
    objects = Path(_git(co.main, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    for name in (tree, blob):
        (objects / name[:2] / name[2:]).unlink()


def test_a_commit_whose_files_are_gone_doesnt_cost_the_others(co: Checkout) -> None:
    """Git still finds the commit, and one such head made the whole bundle fail
    (C29)."""
    broken = co.dropped("lost")
    whole = co.dropped("b")
    _lose_files(co, broken)

    co.remove()

    assert co.states() == {broken: "incomplete", whole: "kept"}
    assert _bundled(co.bundle) == {whole}


def _refs(co: Checkout) -> tuple[str, ...]:
    return (
        _git(co.main, "for-each-ref"), _git(co.main, "remote", "-v"),
        _git(co.remote, "for-each-ref"), _git(co.main, "worktree", "list", "--porcelain"),
    )


def test_the_clone_and_its_remote_never_change(co: Checkout) -> None:
    """Every worktree shares the clone, so a ref left there shows up in all of
    them, and a push would publish the discarded commits (C21)."""
    co.dropped("a")
    before = _refs(co)

    co.remove()

    assert _refs(co) == before


@pytest.mark.parametrize("pinned", [False, True])
def test_an_inherited_git_dir_never_redirects_the_work(
    pinned: bool, co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Git hook exports `GIT_DIR`. The removal then checked this worktree
    against another clone and refused, or took that clone's branch and project
    name, and lost the commits or put them in its folder (PR-008)."""
    other = _checkout(tmp_path / "other")
    if pinned:
        monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    head = co.dropped("a")
    before = _refs(co), _refs(other)
    with monkeypatch.context() as m:
        m.setenv("GIT_DIR", str(other.main / ".git"))
        code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept"}
    assert _bundled(co.bundle) == {head}
    assert (_refs(co), _refs(other)) == before


def test_a_repository_only_git_dir_finds_is_still_the_one_removed(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Some people keep dotfiles in a repository with no `.git` in the folder,
    and set `GIT_DIR` to find it. Dropping the variable there would leave the
    hook with no repository, and it would refuse every removal. wfctl can't
    bundle from that setup, so what's checked is that it says so."""
    home = _identity(_fresh_clone(co.remote, tmp_path / "work"))
    _git(home, "checkout", "-q", "-b", "50-dots")
    (tmp_path / "dotfiles").mkdir()
    (home / ".git").rename(tmp_path / "dotfiles" / ".git")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "dotfiles" / ".git"))
    dots = Checkout(co.remote, home, home, "50-dots")
    head = dots.dropped("a")

    code, out = dots.hook()

    assert code == 0, out
    assert dots.states() == {head: "git-failed"}
    assert "⚠ couldn't keep 1 review commit" in out


def test_a_sha256_clone_keeps_and_restores_a_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git can't read a SHA-256 clone's commits from a default repository (C33)."""
    with monkeypatch.context() as patched:
        patched.setenv("GIT_DEFAULT_HASH", "sha256")
        co = _checkout(tmp_path / "api")
    head = co.dropped("a")
    assert len(head) == 64

    co.remove()

    assert co.states() == {head: "kept"}
    _restores(co.bundle, co.remote, tmp_path / "fresh", head)


# User Story 2: tell a lost commit from one that was never there -----------------


def test_each_head_is_listed_once_with_its_state(co: Checkout) -> None:
    """A defect analysis has to tell a commit that was lost from one it can
    still restore (C10)."""
    merged = co.commit("merged")
    co.record(merged)
    co.merge(merged)
    kept = co.dropped("a")
    co.record(kept, group="security")
    co.record(GONE)

    code, out = co.hook()

    assert code == 0, out
    assert [h["sha"] for h in co.list().get("heads", [])] == sorted([merged, kept, GONE])
    assert co.states() == {merged: "on-main", kept: "kept", GONE: "missing"}
    assert f"✓ kept 1 discarded review commit in {co.bundle}\n  This file stays on this machine." in out
    assert "⚠ 1 review commit was already missing: aaaaaaa\n" in out


def test_the_list_names_the_commits_git_requires(co: Checkout, tmp_path: Path) -> None:
    """A restore fails without them, and the list is what a person reads to
    find a clone that has them. A branch that merged `main` partway needs more
    than the one it started from (C11)."""
    co.advance_main("second")
    co.commit("a")
    _git(co.worktree, "merge", "-q", "--no-edit", "origin/main")
    head = co.dropped("b")

    co.remove()

    assert co.states() == {head: "kept"}
    empty = tmp_path / "empty"
    _git(tmp_path, "init", "-q", str(empty))
    refused = _try(empty, "bundle", "verify", str(co.bundle)).stderr
    named = {w for w in refused.split() if len(w) == 40}
    assert len(named) == 2
    assert set(co.list()["needs"]) == named


@pytest.mark.parametrize("split", ["\r", "\v", "\f", "\x1c", "\x85", "\N{LINE SEPARATOR}"])
def test_a_subject_on_main_adds_nothing_to_the_list(split: str, co: Checkout) -> None:
    """A bundle's header gives the subject of each commit it needs. Python's
    `splitlines` also ends a line at these characters, so a subject holding one
    could add a commit to the list that no review read."""
    needed = co.advance_main("feature.txt", f"one{split}{GONE} two{split}-{'b' * 40} three")
    co.drop()
    sha = co.dropped("fix.txt")

    co.remove()
    assert co.list()["needs"] == [needed]

    # The second removal reads its earlier heads from the bundle.
    co.remove()
    assert co.states() == {sha: "kept"}


def test_a_git_that_refuses_unnamed_bare_repositories_still_keeps_a_head(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`safe.bareRepository=explicit` is a setting a careful user turns on. With
    it, Git refused the temporary repository, and no commit was kept."""
    sha = co.dropped("fix.txt")
    config = tmp_path / "gitconfig"
    config.write_text("[safe]\n\tbareRepository = explicit\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    co.remove()

    assert co.states() == {sha: "kept"}
    assert _bundled(co.bundle) == {sha}


def test_a_restore_without_a_needed_commit_names_one_on_the_list(
    co: Checkout, tmp_path: Path,
) -> None:
    """The person reading Git's refusal has to recognize the commit (C12)."""
    old_clone = _fresh_clone(co.remote, tmp_path / "old")
    co.advance_main("second")
    co.drop()
    co.dropped("a")

    co.remove()

    refused = _try(old_clone, "fetch", str(co.bundle), REFSPEC)
    assert refused.returncode == 1, refused.stderr
    assert "Repository lacks these prerequisite commits" in refused.stderr
    needs = co.list().get("needs", [])
    assert needs and any(sha in refused.stderr for sha in needs)


def _unwritable(co: Checkout) -> None:
    core.private_root().parent.mkdir(parents=True, exist_ok=True)
    core.private_root().write_text("a file in the folder's place\n")


def _no_remote_main(co: Checkout) -> None:
    _git(co.main, "update-ref", "-d", "refs/remotes/origin/main")


def _repository_below(co: Checkout) -> None:
    """A state repository only another shell's `WFCTL_STATE_DIR` names."""
    project = co.folder.parent.parent
    project.mkdir(parents=True)
    _git(project, "init", "-q")


def _home_tracks_the_bundle(co: Checkout) -> None:
    home = core.private_root().parent.parent
    _git(home, "init", "-q")
    co.folder.mkdir(parents=True)
    co.bundle.write_text("an earlier file\n")
    _git(home, "add", "-f", str(co.bundle))
    shutil.rmtree(core.private_root())


def _link_out(co: Checkout) -> None:
    elsewhere = co.main.parent / "elsewhere"
    elsewhere.mkdir()
    co.folder.parent.mkdir(parents=True)
    co.folder.symlink_to(elsewhere)


def _someone_elses_ignore_file(co: Checkout) -> None:
    core.private_root().mkdir(parents=True)
    (core.private_root() / ".gitignore").write_text("*.log\n")


@pytest.mark.parametrize(("break_it", "reason", "printed"), [
    (_unwritable, "cannot-write", "can't write to the private folder"),
    (_no_remote_main, "no-remote-main", "can't find main on the remote"),
    (_repository_below, "not-ignored", "a Git repository above the private folder doesn't ignore it"),
    (_home_tracks_the_bundle, "not-ignored", "a Git repository above the private folder doesn't ignore it"),
    (_link_out, "outside-private-folder", "a link leads out of the private folder"),
    (_someone_elses_ignore_file, "gitignore-in-use", "the private folder has a .gitignore wfctl didn't write"),
])
def test_a_head_that_cant_be_kept_gives_a_fixed_reason(
    break_it: Callable[[Checkout], None], reason: str, printed: str, co: Checkout, scratch: Path,
) -> None:
    """Git's own error text can carry a path or a detail that shouldn't sync, so
    the list holds a code (C13, C25)."""
    head = co.dropped("a")
    break_it(co)

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: reason}
    assert co.list()["bundle"] is None and co.list()["needs"] == []
    assert f"⚠ couldn't keep 1 review commit ({printed})\n" in out
    assert "Git deletes it from this clone after about two weeks." in out
    assert "✓ kept" not in out
    assert not co.bundle.exists()
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("case", ["failed check", "incomplete", "old bundle"])
def test_a_failure_inside_git_never_reaches_the_list(
    case: str, co: Checkout, wrap_git: Callable[[str], None], scratch: Path,
) -> None:
    """The rest of C13: the failures Git prints text for."""
    head = co.dropped("lost")
    if case == "failed check":
        wrap_git(DAMAGE)
        reason, printed = "git-failed", "Git couldn't build the bundle"
    elif case == "incomplete":
        _lose_files(co, head)
        reason, printed = "incomplete", "some of the commit's files are gone"
    else:
        co.folder.mkdir(parents=True)
        co.bundle.write_text("not a bundle\n")
        reason, printed = "old-bundle-unreadable", "can't read the earlier bundle"

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: reason}
    text = json.dumps(co.list())
    assert "fatal" not in text and "error" not in text and str(co.main) not in text
    assert f"⚠ couldn't keep 1 review commit ({printed})\n" in out
    assert "✓ kept" not in out
    assert list(scratch.iterdir()) == []


def _no_temporary_folder(monkeypatch: pytest.MonkeyPatch, wrap_git: Callable[[str], None]) -> None:
    monkeypatch.setattr(tempfile, "tempdir", "/nonexistent")


def _git_cant_start(monkeypatch: pytest.MonkeyPatch, wrap_git: Callable[[str], None]) -> None:
    wrap_git('*" init "*) exit 1;;')


def _no_time_left(monkeypatch: pytest.MonkeyPatch, wrap_git: Callable[[str], None]) -> None:
    monkeypatch.setattr(_kept_heads, "_GIT_TIMEOUT", 0.0)


def _trunk_raises(error: Exception) -> Callable[..., None]:
    def setup(monkeypatch: pytest.MonkeyPatch, wrap_git: Callable[[str], None]) -> None:
        def refuse(*_a: Any, **_k: Any) -> None:
            raise error
        monkeypatch.setattr("wfctl._review.trunk_refs", refuse)
    return setup


@pytest.mark.parametrize(("break_it", "reason", "earlier"), [
    (_no_temporary_folder, "git-failed", "git-failed"),
    (_git_cant_start, "git-failed", "git-failed"),
    (_no_time_left, "timed-out", "timed-out"),
    (_trunk_raises(subprocess.TimeoutExpired("git", 10)), "timed-out", "kept"),
    (_trunk_raises(_review.NoTrunk()), "no-remote-main", "kept"),
])
def test_a_failure_before_the_bundle_is_built_still_lists_every_head(
    break_it: Callable[..., None], reason: str, earlier: str, co: Checkout,
    wrap_git: Callable[[str], None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The earlier bundle's head is listed even when only the bundle's header
    names it, and it counts as kept only when Git could read that bundle."""
    first = co.dropped("a")
    co.remove()
    before = co.bundle.read_bytes()
    shutil.rmtree(co.state / "reviews")
    second = co.dropped("b")
    break_it(monkeypatch, wrap_git)

    co.remove()

    assert co.states() == {first: earlier, second: reason}
    assert co.bundle.read_bytes() == before


def test_a_folder_in_the_bundles_place_is_left_alone(co: Checkout) -> None:
    """wfctl can't tell what's in it, so nothing may replace it."""
    co.bundle.mkdir(parents=True)
    head = co.dropped("a")

    co.remove()

    assert co.states() == {head: "old-bundle-unreadable"}
    assert co.bundle.is_dir()


def test_the_same_removal_run_twice_at_once_writes_one_bundle(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second run finds its heads already in the bundle the first one wrote."""
    head = co.dropped("a")
    real_open = core.open_private_folder
    written: list[bytes] = []

    def open_after_the_other(*args: Any, **kwargs: Any) -> None:
        if not written:
            written.append(b"")
            co.remove()
            written.append(co.bundle.read_bytes())
        real_open(*args, **kwargs)

    monkeypatch.setattr(core, "open_private_folder", open_after_the_other)

    co.remove()

    assert co.states() == {head: "kept"}
    assert co.bundle.read_bytes() == written[-1]


def test_an_earlier_bundle_still_counts_without_the_remotes_main(co: Checkout) -> None:
    """Only the new head needs `main`. Calling the earlier one lost would be
    wrong, since its bundle is still there."""
    first = co.dropped("a")
    co.remove()
    second = co.dropped("b")
    _no_remote_main(co)

    co.remove()

    assert co.states() == {first: "kept", second: "no-remote-main"}


def test_the_list_never_names_a_group_or_a_path_on_the_machine(
    co: Checkout, tmp_path: Path,
) -> None:
    """The list syncs. Beside the word "security", a SHA points at an unreleased
    fix (C14)."""
    co.dropped("a", group="security")
    co.dropped("b", group="money-rules")

    co.remove()

    found = co.list()
    assert found.get("bundle") == "kept-review-heads/heads.bundle"
    assert set(found) == {"version", "bundle", "needs", "heads", "unreadable_records"}
    assert all(set(h) <= {"sha", "state", "reason"} for h in found["heads"])
    text = json.dumps(found)
    assert "security" not in text and "money-rules" not in text and str(tmp_path) not in text


def _result(*heads: Head, **changes: Any) -> KeptHeads:
    base = KeptHeads(heads, Path("/p/[red]x/heads.bundle"), 0, Path("/s/[b]/kept-review-heads.json"), True)
    return replace(base, **changes)


def _heads(n: int, state: Any, reason: Any = None) -> list[Head]:
    return [Head(f"{i:07x}{'0' * 33}", state, reason) for i in range(n)]


@pytest.mark.parametrize(("result", "expected"), [
    (_result(*_heads(1, "kept")),
     ["✓ kept 1 discarded review commit in /p/[red]x/heads.bundle",
      "  This file stays on this machine. It can hold discarded code or credentials, so don't share it."]),
    (_result(*_heads(8, "kept")),
     ["✓ kept 8 discarded review commits in /p/[red]x/heads.bundle",
      "  This file stays on this machine. It can hold discarded code or credentials, so don't share it."]),
    (_result(*_heads(1, "missing")), ["⚠ 1 review commit was already missing: 0000000"]),
    (_result(*_heads(2, "missing")), ["⚠ 2 review commits were already missing: 0000000, 0000001"]),
    (_result(*_heads(12, "missing")),
     ["⚠ 12 review commits were already missing: 0000000, 0000001, 0000002, 0000003, 0000004, "
      "0000005, 0000006, 0000007, 0000008, 0000009 and 2 more"]),
    (_result(*_heads(3, "not-kept", "no-remote-main")),
     ["⚠ couldn't keep 3 review commits (can't find main on the remote)",
      "  The removal goes ahead. Git deletes them from this clone after about two weeks."]),
    (_result(*_heads(1, "not-kept", "inside-state-repo")),
     ["⚠ couldn't keep 1 review commit (the private folder is inside the state repository)",
      "  The removal goes ahead. Git deletes it from this clone after about two weeks."]),
    (_result(*_heads(2, "not-kept", "bundle-elsewhere")),
     ["⚠ couldn't keep 2 review commits (an earlier removal kept them in another bundle)",
      "  The removal goes ahead."]),
    (_result(*_heads(1, "not-kept", "bundle-elsewhere")),
     ["⚠ couldn't keep 1 review commit (an earlier removal kept it in another bundle)",
      "  The removal goes ahead."]),
    (_result(unreadable_records=1), ["⚠ couldn't read 1 review record, so its commit isn't listed"]),
    (_result(unreadable_records=2), ["⚠ couldn't read 2 review records, so their commits aren't listed"]),
    (_result(list_written=False),
     ["⚠ couldn't write /s/[b]/kept-review-heads.json, so nothing records what was kept"]),
    (_result(*_heads(2, "on-main")), []),
])
def test_each_outcome_has_its_own_line(result: KeptHeads, expected: list[str]) -> None:
    """`contracts/removal-output.md`, from a value with no repository (C15)."""
    assert kept_heads_lines(result) == expected


def test_every_reason_has_text_to_print() -> None:
    """The lines loop over the text, so a reason without any printed nothing. Two
    reasons from #1175 arrived that way (FR-011)."""
    assert set(_kept_heads._REASON_TEXT) == set(get_args(_kept_heads.Reason))


# Python's JSON reader raises `RecursionError` on this, not `ValueError`.
TOO_DEEP = "[" * 200_000


@pytest.mark.parametrize("text", [
    "", "{", "{}", '{"head": 7}', '{"head": "--all"}', "[]", pytest.param(TOO_DEEP, id="nested too deep"),
])
def test_a_damaged_run_record_is_counted_and_the_rest_are_kept(text: str, co: Checkout) -> None:
    """A removal killed while a run was starting leaves half a record, and a
    head that starts with `-` would reach Git as an option. `[]` is valid JSON
    that isn't an object (C16, PR-009)."""
    head = co.dropped("a")
    co.record(None, text=text)

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept"}
    assert co.list()["unreadable_records"] == 1
    assert "⚠ couldn't read 1 review record, so its commit isn't listed" in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open every folder")
@pytest.mark.parametrize(("closed", "kept"), [
    ("code/runs/002", "ab"), ("code", "a"), (".", ""),
])
def test_a_review_folder_wfctl_cant_open_costs_only_its_own_commits(
    closed: str, kept: str, co: Checkout,
) -> None:
    """One folder another account owned stopped the whole step, so a removal kept
    nothing and wrote no list (C16: FR-013)."""
    heads = {"a": co.dropped("a", "security"), "b": co.dropped("b"), "c": co.dropped("c")}
    folder = co.state / "reviews" / closed
    folder.chmod(0)
    try:
        code, out = co.hook()
    finally:
        folder.chmod(0o700)

    assert code == 0, out
    assert co.states() == {heads[name]: "kept" for name in kept}
    assert co.list()["unreadable_records"] == 1
    assert "⚠ couldn't read 1 review record" in out


@pytest.mark.parametrize("name", ["²²²", "٠٠١", "notes", "1"])
def test_a_folder_that_isnt_a_run_costs_no_commit(name: str, co: Checkout) -> None:
    """Python calls `²²²` digits and can't turn it into a number, which stopped
    the whole step, so a removal kept nothing and wrote no list. It reads `٠٠١`
    as 1, which would count run 001 twice (FR-001)."""
    head = co.dropped("a")
    co.record(None, text="{")
    runs = co.state / "reviews" / "code" / "runs"
    (runs / "002").rename(runs / "003")
    (runs / "001").rename(runs / "002")
    (runs / "003").rename(runs / "001")
    (runs / name).mkdir()

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept"}
    assert co.list()["unreadable_records"] == 1


def test_a_start_that_never_wrote_its_record_isnt_counted(co: Checkout) -> None:
    """`review start` makes the run's folder first. One that stopped there named
    no commit, so there's nothing to warn about."""
    head = co.dropped("a")
    (co.state / "reviews" / "code" / "runs" / "002").mkdir()

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept"}
    assert co.list()["unreadable_records"] == 0


def test_a_head_kept_on_another_machine_isnt_listed_as_missing(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list syncs and the bundle doesn't. An analysis would treat a commit
    the first machine can still restore as lost (C40)."""
    here, there = str(tmp_path / "home" / "xdg"), str(tmp_path / "there")
    head = co.dropped("a")
    co.remove()
    other = _checkout(tmp_path / "laptop" / "api", remote=co.remote)

    def sync(source: Path, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, dirs_exist_ok=True)

    first_state = co.state
    monkeypatch.setenv("XDG_STATE_HOME", there)
    sync(first_state, other.state)
    for _ in range(2):
        other.remove()
        assert other.states() == {head: "bundle-elsewhere"}

    second_state = other.state
    monkeypatch.setenv("XDG_STATE_HOME", here)
    sync(second_state, co.state)
    co.prune(head)
    co.remove()
    assert co.states() == {head: "kept"}


def test_a_failed_removal_on_a_second_machine_remembers_the_first_ones_bundle(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failed removal's reason replaces `bundle-elsewhere` in the synced list.
    Without the mark it leaves, the next removal calls the commit missing while
    the first machine's bundle still holds it."""
    head = co.dropped("a")
    co.remove()
    other = _checkout(tmp_path / "laptop" / "api", remote=co.remote)
    first_state = co.state
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "there"))
    other.state.mkdir(parents=True, exist_ok=True)
    shutil.copytree(first_state, other.state, dirs_exist_ok=True)

    with monkeypatch.context() as m:
        m.setattr(_kept_heads, "_GIT_TIMEOUT", 0.0)
        other.remove()
    assert other.states() == {head: "timed-out"}

    other.remove()
    assert other.states() == {head: "bundle-elsewhere"}


@pytest.mark.parametrize("content", [
    b"{", b"[]", b'{"heads": [1]}', pytest.param(TOO_DEEP.encode(), id="nested too deep"), b"\xff\xfe",
])
def test_a_damaged_list_is_replaced_and_costs_nothing(content: bytes, co: Checkout) -> None:
    """A merge conflict in the state repository can leave the list in any shape.
    One head is gone, so wfctl has to read it. The last shape isn't text (C44,
    PR-037)."""
    head = co.dropped("a")
    co.record(GONE)
    (co.state / "kept-review-heads.json").write_bytes(content)

    co.remove()

    written = (co.state / "kept-review-heads.json").read_bytes()
    assert written != content
    assert co.states() == {head: "kept", GONE: "missing"}


def test_branches_that_share_a_pinned_state_folder_keep_their_own_bundles(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `WFCTL_STATE_DIR` set, each branch keeps its own list in the shared
    folder, so the second removal reads none of the first's records (C60, #1212)."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    first = co.dropped("a")
    co.remove()
    wt = tmp_path / "second-wt"
    _git(co.main, "worktree", "add", "-q", "-b", "41-other", str(wt), "main")
    co.prune(first)
    two = Checkout(co.remote, co.main, wt, "41-other")
    second = two.dropped("b")

    two.remove()

    assert two.states() == {second: "kept"}
    assert co.states() == {first: "kept"}
    _restores(co.bundle, co.remote, tmp_path / "fresh-1", first)
    _restores(two.bundle, co.remote, tmp_path / "fresh-2", second)


@pytest.mark.parametrize("failure", ["out of time", "unreadable bundle"])
def test_a_failed_removal_never_touches_another_branchs_list(
    failure: str, co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A removal that fails on one branch of a shared folder leaves the `kept` entry
    of another branch as it was."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    first = co.dropped("a")
    co.remove()
    others = []
    for branch in ("41-other", "42-third"):
        wt = tmp_path / branch
        _git(co.main, "worktree", "add", "-q", "-b", branch, str(wt), "main")
        others.append(Checkout(co.remote, co.main, wt, branch))
    co.prune(first)
    failed, last = others
    # Its own commit, so the failing removal has something to keep.
    failed.dropped("c")
    with monkeypatch.context() as m:
        if failure == "out of time":
            m.setattr(_kept_heads, "_GIT_TIMEOUT", 0.0)
        else:
            failed.folder.mkdir(parents=True)
            failed.bundle.write_text("not a bundle\n")
        failed.remove()

    last.remove()

    assert co.states() == {first: "kept"}
    assert first not in failed.states() and first not in last.states()
    _restores(co.bundle, co.remote, tmp_path / "fresh", first)


def test_a_lock_the_disk_cant_give_still_leaves_a_list(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Some network home folders refuse every lock. That error skipped the
    list, so nothing recorded which commits were about to be lost."""
    head = co.dropped("a")

    def refuse(*_args: Any) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", refuse)

    co.remove()

    assert co.states() == {head: "cannot-write"}
    assert not co.bundle.exists()


def test_a_stalled_folder_lookup_is_stopped_and_listed(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding the private folder asks Git for the project's name. That call had
    no time limit, so a Git that never answered would hold up the removal."""
    head = co.dropped("a")

    def stall(*_args: Any, timeout: float | None = None) -> Path:
        assert timeout is not None, "the lookup has no time limit"
        raise subprocess.TimeoutExpired("git", timeout)

    monkeypatch.setattr(core, "private_dir", stall)

    co.remove()

    assert co.states() == {head: "timed-out"}


def test_a_bundle_that_appears_before_the_list_is_written_counts(
    co: Checkout, tmp_path: Path, wrap_git: Callable[[str], None],
) -> None:
    """A removal with nothing to keep takes no lock. Another one can finish
    while it runs, and its list would then call a kept commit missing (PR-066)."""
    kept = co.dropped("a")
    co.remove()
    assert co.bundle.is_file(), "no bundle was written"
    finished = tmp_path / "finished"
    co.folder.rename(finished)
    (co.state / "kept-review-heads.json").unlink()
    co.prune(kept)
    merged = co.commit("merged")
    co.record(merged)
    co.merge(merged)
    wrap_git(f'*" merge-base "*) if [ -d {finished} ]; then mv {finished} {co.folder}; fi;;')

    co.remove()

    assert co.states() == {kept: "kept", merged: "on-main"}


# User Story 3: keep discarded work private --------------------------------------


def _state_repository(top: Path, remote: Path) -> Path:
    """Make `top` a repository with a bare remote, as a user who syncs it does."""
    top.mkdir(parents=True, exist_ok=True)
    _git(top, "init", "-q", "-b", "main")
    _identity(top)
    _git(remote.parent, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(top, "commit", "-q", "--allow-empty", "-m", "init")
    _git(top, "remote", "add", "origin", str(remote))
    _git(top, "push", "-q", "-u", "origin", "main")
    return top


def _bundles_in(paths: str) -> list[str]:
    return [p for p in paths.splitlines() if "heads.bundle" in p or "heads.lock" in p]


def test_the_store_sends_the_list_and_never_the_bundle(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The removal hook stores the state folder right after it writes the
    bundle, and `wfctl store state` does the same later (C22: I1, I2, L1)."""
    remote = tmp_path / "state.git"
    _state_repository(core.resolve_agent_dir(co.worktree, BRANCH).parent.parent, remote)
    co.dropped("a")

    def sent() -> str:
        return _git(remote, "ls-tree", "-r", "--name-only", "main")

    code, out = co.hook()

    assert code == 0, out
    assert co.bundle.is_file(), "no bundle was written"
    assert f"api/{BRANCH}/kept-review-heads.json" in sent().splitlines()
    assert _bundles_in(sent()) == []

    co.dropped("b")
    co.remove()
    monkeypatch.chdir(co.worktree)
    stored = CliRunner().invoke(app, ["store", "state"])
    assert stored.exit_code == 0, stored.output
    assert _bundles_in(sent()) == []


def test_a_project_that_syncs_reports_still_sends_no_bundle(
    co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting is for review reports, and a bundle holds the discarded code
    (C58: I10). wfctl doesn't send reports yet, so what reaches the remote is
    the list. The store's warning shows that it read the setting."""
    remote = tmp_path / "state.git"
    _state_repository(co.state.parent.parent, remote)
    co.advance_main("wfctl.json", text='{"sync_security_findings": true}\n')
    _git(co.main, "remote", "set-head", "origin", "main")
    co.dropped("a")
    report = core.private_dir(co.worktree, BRANCH) / "reviews" / "code" / "runs" / "001" / "c1.md"
    report.parent.mkdir(parents=True)
    report.write_text("a finding\n")

    def sent() -> str:
        return _git(remote, "log", "--name-only", "--format=", "main")

    code, out = co.hook()

    assert code == 0, out
    assert "sync_security_findings is on" in out
    assert co.bundle.is_file(), "no bundle was written"
    assert f"api/{BRANCH}/kept-review-heads.json" in sent().splitlines()
    assert _bundles_in(sent()) == []

    co.dropped("b")
    co.remove()
    monkeypatch.chdir(co.worktree)
    stored = CliRunner().invoke(app, ["store", "state"])
    assert "sync_security_findings is on" in stored.output
    assert _bundles_in(sent()) == []


@pytest.mark.parametrize("how", ["copied", "staged", "committed"])
def test_a_bundle_put_in_the_state_repository_is_never_sent(
    how: str, co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bundle copied to its usual path there stays out of the store's commit,
    even when someone staged it. If someone already committed it, the store
    pushes nothing, since a push sends every commit (C59: I9)."""
    remote = tmp_path / "state.git"
    top = _state_repository(co.state.parent.parent, remote)
    co.dropped("a")
    co.remove()
    copied = co.state / "kept-review-heads" / "heads.bundle"
    copied.parent.mkdir()
    shutil.copy(co.bundle, copied)
    if how != "copied":
        _git(top, "add", "--force", str(copied))
    if how == "committed":
        _git(top, "commit", "-q", "-m", "by hand", "--", str(copied))
    before = _git(remote, "rev-parse", "main")
    monkeypatch.chdir(co.worktree)

    stored = CliRunner().invoke(app, ["store", "state"])

    assert _bundles_in(_git(remote, "log", "--name-only", "--format=", "main")) == []
    if how == "committed":
        assert stored.exit_code == 1 and "nothing was pushed" in stored.output
        assert _git(remote, "rev-parse", "main") == before
    else:
        assert stored.exit_code == 0, stored.output
        assert _bundles_in(_git(top, "log", "--name-only", "--format=")) == []
        assert f"api/{BRANCH}/kept-review-heads.json" in _git(
            remote, "ls-tree", "-r", "--name-only", "main").splitlines()


def test_a_users_own_git_add_stages_only_the_list(co: Checkout, tmp_path: Path) -> None:
    """Some people sync the state folder with a script of their own (C23: I3, L1)."""
    top = _state_repository(co.state.parent.parent, tmp_path / "state.git")
    co.dropped("a")
    co.remove()

    _git(top, "add", "--all")

    staged = _git(top, "diff", "--cached", "--name-only")
    assert co.bundle.is_file(), "no bundle was written"
    assert f"api/{BRANCH}/kept-review-heads.json" in staged.splitlines()
    assert _bundles_in(staged) == []


def test_a_deleted_ignore_file_is_back_before_the_bundle_is(co: Checkout) -> None:
    """With `$HOME` in Git, that file is all that keeps the bundle out of the
    next `git add` (C24: I7)."""
    home = core.private_root().parent.parent
    home.mkdir(parents=True, exist_ok=True)
    _git(home, "init", "-q")
    first = co.dropped("a")
    co.remove()
    (core.private_root() / ".gitignore").unlink(missing_ok=True)
    second = co.dropped("b")

    co.remove()

    assert co.states() == {first: "kept", second: "kept"}
    assert _bundles_in(_git(home, "status", "--porcelain", "--untracked-files=all")) == []


def test_only_the_user_can_read_the_bundle(co: Checkout) -> None:
    """Another account on the machine could otherwise read a credential someone
    removed (C26: I4)."""
    previous = os.umask(0)
    try:
        co.dropped("a")
        co.remove()
    finally:
        os.umask(previous)

    assert co.bundle.is_file(), "no bundle was written"

    def mode(path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    assert mode(co.folder) == 0o700 and mode(core.private_root()) == 0o700
    assert {p.name: mode(p) for p in co.folder.iterdir()} == {"heads.bundle": 0o600, "heads.lock": 0o600}


def _pin(top: Callable[[Checkout], Path]) -> Callable[[Checkout, Path, pytest.MonkeyPatch], Path]:
    def setup(co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        path = top(co)
        monkeypatch.setenv("WFCTL_STATE_DIR", str(path))
        return path
    return setup


def _space(co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state home"))
    return tmp_path / "state home" / "wfctl"


def _link(source: Callable[[Checkout], Path]) -> Callable[[Checkout, Path, pytest.MonkeyPatch], Path]:
    def setup(co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        top = core.private_root().parent / "wfctl"
        (top / "elsewhere").mkdir(parents=True)
        link = source(co)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(top / "elsewhere")
        return top
    return setup


def _one_disk(co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = core.private_root().parent
    home.mkdir(parents=True)
    for name in ("wfctl", "wfctl-private"):
        (tmp_path / "disk" / name).mkdir(parents=True)
        (home / name).symlink_to(tmp_path / "disk" / name)
    return tmp_path / "disk" / "wfctl"


def _home_repository(co: Checkout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = core.private_root().parent.parent
    home.mkdir(parents=True)
    _git(home, "init", "-q")
    return core.private_root().parent / "wfctl"


def test_a_folder_swapped_for_a_link_while_git_works_is_refused(
    co: Checkout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first check passed before Git built the bundle. Without a second one,
    the move would follow the link into the state repository."""
    state = core.private_root().parent / "wfctl" / "elsewhere"
    head = co.dropped("a")
    real_build = _kept_heads._Scratch.build

    def build_then_swap(*args: Any) -> Path:
        built = real_build(*args)
        co.folder.rename(co.folder.with_name("moved"))
        state.mkdir(parents=True)
        co.folder.symlink_to(state)
        return built

    monkeypatch.setattr(_kept_heads._Scratch, "build", build_then_swap)

    co.remove()

    assert co.states() == {head: "inside-state-repo"}
    assert list(state.iterdir()) == []


@pytest.mark.parametrize(("setup", "written"), [
    pytest.param(lambda co, *_: core.private_root().parent / "wfctl" / "api" / BRANCH, True, id="one branch"),
    pytest.param(lambda co, *_: core.private_root().parent / "wfctl", True, id="every branch"),
    pytest.param(_space, True, id="space in the path"),
    pytest.param(_pin(lambda co: co.main.parent / "pinned"), True, id="pinned elsewhere"),
    pytest.param(_pin(lambda co: core.private_root().parent), False, id="pinned at the state home"),
    pytest.param(_pin(lambda co: core.private_root().parent.parent), False, id="pinned above it"),
    pytest.param(_pin(lambda co: core.private_root()), False, id="pinned at the private folder"),
    pytest.param(_pin(lambda co: core.private_root() / "api"), False, id="pinned at this project's folder"),
    pytest.param(_pin(lambda co: core.private_root() / "other"), True, id="pinned at another project's folder"),
    pytest.param(_pin(lambda co: co.folder), False, id="pinned at the bundle's folder"),
    pytest.param(_link(lambda co: core.private_root()), False, id="private folder links in"),
    pytest.param(_link(lambda co: co.folder), False, id="bundle's folder links in"),
    pytest.param(_one_disk, True, id="both linked to one disk"),
    pytest.param(_home_repository, True, id="home is a repository"),
])
def test_no_setup_lets_the_state_repository_stage_a_bundle(
    setup: Callable[..., Path], written: bool, co: Checkout, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checking only the branch's private folder missed two of these in a trial
    run, and Git staged the bundle in both (C57: I11)."""
    top = setup(co, tmp_path, monkeypatch)
    top.mkdir(parents=True, exist_ok=True)
    _git(top, "init", "-q")
    head = co.dropped("a")

    code, out = co.hook()

    assert code == 0, out
    assert co.states() == {head: "kept" if written else "inside-state-repo"}
    assert co.bundle.exists() is written
    _git(top, "add", "--all")
    assert _bundles_in(_git(top, "diff", "--cached", "--name-only")) == []
