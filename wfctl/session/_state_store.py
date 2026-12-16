"""Commit and push the state dir's repository, for `wfctl store state` and the
worktree removal hook.

The user can make the state dir a Git repository with an upstream, so each
branch's session state reaches a remote. wfctl creates neither. It commits only
when the repository's top folder is the state dir or `$XDG_STATE_HOME/wfctl`.
If the state dir sits inside a dotfiles repository at `$HOME`, committing there
would push every file in that repository to a remote chosen for something else
(`state-commit-needs-own-repo`).

The way git runs unattended comes from the spec store
(`982-state-store-shares-git-basics`): no prompt, a timeout on every network
call, and `check_remote` called before each one. This module calls
`check_remote` through `_spec_store`, so the one patch in `tests/conftest.py`
covers both stores. The policy differs, so it stays here. The spec store
commits one folder and merges, while this store commits the whole repository
and rebases, as the user's own `sync.sh` does, so both leave the same straight
history.
"""
from __future__ import annotations

import os
import re
import secrets
import socket
import subprocess
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, NamedTuple

from wfctl import _spec_store, core
from wfctl._spec_store import NETWORK_TIMEOUT, Git
from wfctl.evidence import is_sensitive
from ._edits import restore_edits, saved_edits, set_edits_aside
from ._protected import is_protected
from ._git_errors import UNKNOWN, local_failure, remote_failure
from ._release import Lookup, github_visibility
from ._reports import ReportSync

Outcome = Literal[
    "not_repo", "foreign_repo", "up_to_date", "pushed", "stored", "no_upstream",
    "push_failed", "conflict", "rebase_stopped", "unfinished", "detached", "busy",
    "commit_failed", "reports_held", "addresses_changed", "release_changed", "reports_unsure",
]

# The outcomes that exit 1. Each one leaves something the user has to look at:
# a commit that didn't reach the remote, or a repository wfctl wouldn't touch
# because someone else's work is open in it. The others stored the state, or
# found nothing to store, and a removal treats them as fine.
FAILED: frozenset[Outcome] = frozenset({
    "push_failed", "conflict", "rebase_stopped", "unfinished", "detached", "busy",
    "commit_failed", "reports_held", "addresses_changed", "release_changed", "reports_unsure",
})


class StateStoreResult(NamedTuple):
    """The outcome one run reached, and the values its line prints."""

    outcome: Outcome
    path: str = ""
    top: str | None = None
    files: int = 0
    pushed: int = 0
    sha: str | None = None
    upstream: str | None = None
    file: str | None = None
    reason: str | None = None
    step: str = ""  # the git command that failed
    unpushed: int = 0
    abort_failed: bool = False
    lock_file: str | None = None
    address: str = ""
    held: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    warned: bool = False  # sync is on, and some reports stayed on the machine

    @property
    def exit_code(self) -> int:
        return 1 if self.outcome in FAILED or self.warned else 0


def check_repo(top: str) -> None:
    """Called with the repository's top folder before the store stages
    anything there. It does nothing here.

    `check_remote` guards a fetch or push, which comes after the commit. If a
    test runs the removal hook without pinning `WFCTL_STATE_DIR`, the store
    would run `git add -A` and `git commit` in the developer's real state
    repository before asking about any remote. `tests/conftest.py` replaces
    this function in every test with one that fails the test for a folder
    outside its `tmp_path`. The refusal lives in the test suite because
    production code can't tell a test from a user.
    """


# The user's name and token in an address, up to the last `@` before a space or
# the quote that closes the address. The second form is ssh's `user@host:path`.
# No line is built from an address or from git's text, which is what keeps a
# password out. This only catches an address that reaches one another way.
_CREDENTIALS = re.compile(
    r"""(?<=://)(?:[^\s'"]|['"](?![\s:,.;)]|$))*@|[^\s'"/@(]+@(?=[\w.-]+:)"""
)


_COMMAND = re.compile(r"`[^`]*`")


def _clean(text: str) -> str:
    """`text` with the username and token taken out of every address. Git puts
    the address in its own errors, and what the store prints ends up in agent
    logs.

    A branch name can read like an address. Taking part of one out of a command
    would name another branch, so the line says the command was left out."""
    def command(found: re.Match[str]) -> str:
        if not _CREDENTIALS.search(found[0]):
            return found[0]
        return ("that git command (wfctl leaves it out, since a name in it could be read as a "
                "login)")
    return _CREDENTIALS.sub("", _COMMAND.sub(command, text))


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def report_line(result: StateStoreResult) -> list[str]:
    """The lines FR-004 gives each outcome. The removal hook and `wfctl store
    state` both print them, so one outcome always reads the same.

    If the run committed nothing but found earlier commits unpushed, the line
    names those commits, since "committed 0 files" would be false. If it
    stopped before it could tell what the upstream holds, the line names the
    branch, since a count would be a guess."""
    # The whole line is cleaned rather than some of the fields, since a remote
    # given as an address is also the first part of the upstream's name.
    lines = [*_outcome_lines(result), *result.notes]
    if any(UNKNOWN in line for line in lines):
        lines.append(_see_for_yourself(result, lines))
    return [_printable(_clean(line)) for line in lines]


# The command that shows the error of each call wfctl can't explain. None sends
# anything, since a plain `git push` would send the reports the store holds back.
# `git commit` is here only for a failed commit, since the reports can still be
# staged before then. The store fetches from one address and can push to others,
# so a fetch and a push each get their own.
_SHOWS = {
    "add": "git add -A --dry-run", "commit": "git commit", "rebase": "git rebase",
    "ls-remote": "git fetch --dry-run", "fetch": "git fetch --dry-run",
    "push": "git push --dry-run",
}
_UNEXPLAINED = re.compile(rf"`git ([\w-]+)` failed, and {re.escape(UNKNOWN)}")


def _see_for_yourself(r: StateStoreResult, lines: list[str]) -> str:
    """How to find a cause wfctl couldn't. The line that names a failed call
    decides, then the result's own step. A call with no command of its own gets
    none, since one that succeeds would read as nothing being wrong."""
    named = next((m.group(1) for line in lines if (m := _UNEXPLAINED.search(line))), "")
    command = _SHOWS.get(named or r.step or "push")
    where = r.top or r.path
    if command is None:
        return ("  wfctl doesn't show git's error, since it can hold a password, and no single "
                f"command shows this one. `git status` and `git fsck` in {where} find the "
                "usual causes")
    return (f"  wfctl doesn't show git's error, since it can hold a password. To look for the "
            f"cause, run `{command}` in {where} from your own terminal")


def _printable(line: str) -> str:
    """`line` with each byte of a file name that isn't UTF-8 replaced. Printing
    one raises an error, and in the removal hook that stopped the removal."""
    return line.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _outcome_lines(r: StateStoreResult) -> list[str]:
    one = (r.files or r.unpushed or 1) == 1
    if r.files:
        what = f"committed {_count(r.files, 'file')} ({r.sha})"
    elif r.unpushed:
        what = f"{_count(r.unpushed, 'unpushed commit')} ({r.sha})"
    else:
        what = f"the state dir's branch ({r.sha})"
    remote = (r.upstream or "origin").split("/", 1)[0]
    abort = f"Run git rebase --abort in {r.top}"
    match r.outcome:
        case "not_repo":
            return ["ℹ state dir isn't a Git repository, so there's nothing to store",
                    f"  {r.path}"]
        case "foreign_repo":
            return [f"⚠ state dir is inside {r.top}, a repository wfctl doesn't own, "
                    "so nothing was committed"]
        case "up_to_date":
            if r.upstream:
                return [f"✓ state is stored; {r.upstream} has everything"]
            return ["✓ state is stored; nothing is waiting to be pushed"]
        case "pushed":
            return [f"✓ pushed {_count(r.pushed, 'commit')} to {r.upstream} ({r.sha})"]
        case "stored":
            them = "it" if r.files == 1 else "them"
            return [f"✓ committed {_count(r.files, 'file')} in the state dir and pushed "
                    f"{them} to {r.upstream} ({r.sha})"]
        case "no_upstream":
            backed = "it isn't" if one else "they aren't"
            return [f"⚠ {what}, but the state dir's branch has no upstream, so "
                    f"{backed} backed up"]
        case "push_failed":
            still = "It's" if one else "They're"
            return [f"⚠ {what} but the push failed ({r.reason}). "
                    f"{still} still in the state dir"]
        case "conflict":
            undone = abort if r.abort_failed else "The rebase was undone"
            return [f"⚠ {what}, but {remote} changed {r.file} too. "
                    f"{undone} and nothing was pushed"]
        case "rebase_stopped":
            undone = abort if r.abort_failed else "It was undone"
            return [f"⚠ {what}, but the rebase stopped ({r.reason}). "
                    f"{undone} and nothing was pushed"]
        case "unfinished":
            if r.files or r.unpushed:
                return [f"⚠ {what}, but another process started a rebase or merge in the state "
                        "dir, so wfctl left it alone and nothing was pushed"]
            return ["⚠ the state dir has an unfinished rebase, merge, or conflict, so wfctl "
                    "didn't touch it"]
        case "detached":
            return ["⚠ the state dir isn't on a branch, so wfctl didn't touch it"]
        case "busy":
            if r.files or r.unpushed:
                lines = [f"⚠ {what}, but another Git process is using the state dir, so "
                         "nothing was pushed. Run `wfctl store state` again in a moment"]
            else:
                lines = ["⚠ another Git process is using the state dir, so nothing was "
                         "stored. Run `wfctl store state` again in a moment"]
            if r.lock_file:
                lines.append(f"  If no Git process is running, delete {r.lock_file}")
            return lines
        case "reports_held":
            if not r.held:
                if not r.address:
                    return ["⚠ nothing was pushed, because wfctl couldn't list the files in the "
                            f"unpushed commits: {r.reason}"]
                return ["⚠ nothing was pushed, because the history holds review reports and wfctl "
                        f"couldn't tell what {r.address} already has: {r.reason}"]
            lacks = f" that {r.address} doesn't have" if r.address else ""
            return [f"⚠ nothing was pushed, because unpushed commits hold review reports{lacks}",
                    *(f"  {line}" for line in r.held),
                    "  wfctl doesn't rewrite commits, and pushing them without wfctl would send the "
                    "reports"]
        case "release_changed":
            return [f"⚠ nothing was pushed: {r.reason}"]
        case "reports_unsure":
            return [f"⚠ couldn't tell whether the review reports were sent: {r.reason}"]
        case "addresses_changed":
            return ["⚠ nothing was pushed: the state repository's push addresses changed while "
                    "the store was running"]
        case "commit_failed":
            return [f"⚠ couldn't commit in the state dir: {r.reason}"]


def _start_folder(repo_root: Path | None, branch: str | None) -> tuple[Path, list[Path]]:
    """The folder git is asked about, and the top folders wfctl may commit in
    (research R1).

    If `WFCTL_STATE_DIR` is pinned, only that folder is wfctl's. A pin points
    wfctl somewhere on purpose, and falling back to `$XDG_STATE_HOME/wfctl`
    could commit in the repository the pin was set to avoid."""
    from wfctl.core import STATE_DIR_OVERRIDE, resolve_agent_dir

    pinned = os.environ.get(STATE_DIR_OVERRIDE)
    if pinned:
        return Path(pinned), [Path(pinned)]
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    xdg = Path(base) / "wfctl"
    if repo_root is not None and branch:
        own = resolve_agent_dir(repo_root, branch, create=False)
        if own.is_dir():
            return own, [own, xdg]
    return xdg, [xdg]


def _allowed(top: str, allowed: list[str] | list[Path]) -> bool:
    """Whether `top` is one of the allowed folders. Both sides are compared as
    resolved paths and for equality, so `wfctl-old` never passes for `wfctl`."""
    real = os.path.realpath(top)
    return any(real == os.path.realpath(a) for a in allowed)


def _commit_branch(repo_root: Path | None) -> str:
    """The checkout's branch, for the commit message (research R6).

    This doesn't use `resolve_branch`, because that returns a short sha on a
    detached `HEAD`, and the sha would end up in the message. It reads the
    full ref rather than `--short`, which prints `heads/main` when a tag
    `main` exists."""
    if repo_root is None:
        return "no branch"
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "symbolic-ref", "-q", "HEAD"],
        capture_output=True, text=True,
        env={**core.without_git_location(_spec_store.quiet_env()), "LC_ALL": "C"},
    )
    name = proc.stdout.strip().removeprefix("refs/heads/")
    return name if proc.returncode == 0 and name else "no branch"


def _host() -> str:
    try:
        return socket.gethostname() or "unknown host"
    except OSError:
        return "unknown host"


_REBASE_FOLDERS = ("rebase-merge", "rebase-apply")
_UNFINISHED = (*_REBASE_FOLDERS, "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer")

# Git prints both lines when another process holds the index lock. Either one
# is enough, since a later git may drop one of them (research R4).
_LOCK_MARKS = ("index.lock': File exists", "Another git process seems to be running")
_LOCK_PATH = re.compile(r"Unable to create '([^']+)': File exists")


def _said(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip()


class _Explained(subprocess.CompletedProcess[str]):
    """A failed call whose `stderr` is wfctl's own words for the cause."""


def _reason(proc: subprocess.CompletedProcess[str]) -> str:
    """Why a call failed, from wfctl's own list. A hook or a setting can put an
    address in the error of a call that reaches no remote, so git's text isn't
    printed for those either."""
    if isinstance(proc, _Explained):
        return proc.stderr
    why = local_failure(_said(proc))
    return f"`git {_step(proc.args)}` failed, and {why}" if why == UNKNOWN else why


def _step(args: list[str]) -> str:
    """The git command in a call's arguments. Every one is written in wfctl's
    own code, so it can be printed."""
    rest = iter(args[1:])
    for arg in rest:
        if arg in ("-C", "-c"):
            next(rest)
        elif not arg.startswith("-"):
            return arg
    return "command"


def _git_in(folder: str) -> Git:
    """The spec store's git runner, with git's messages in English. The store
    matches "not a git repository" and the lock message by their words, so a
    translated git would read every plain folder as a failed commit. The
    locale is set on this instance only, so the spec store's calls don't
    change. `strip_location` drops an inherited `GIT_DIR`, which would
    otherwise pass the top-folder check and send the commit elsewhere."""
    git = Git(folder, strip_location=True)
    git.env = {**git.env, "LC_ALL": "C"}
    return git


# Stands for the address in the arguments `Run.reach` takes.
_ADDRESS = "<address>"
# What `timeout(1)` exits with, and no code git uses.
_TIMED_OUT = 124


class _Addresses(NamedTuple):
    """Where the remote is fetched from and pushed to, read once per run. Every
    network call goes to one of these, whatever the config says by then."""

    remote: str
    fetch: str
    push: tuple[str, ...]

    def called(self, address: str) -> str:
        """What a line prints for `address`. The address itself can hold a
        password anywhere in it."""
        if len(self.push) > 1 and address in self.push:
            at = self.push.index(address) + 1
            return f"push address {at} of {len(self.push)} for {self.remote}"
        return self.remote if address == self.fetch else f"{self.remote}'s push address"


# A configured remote can have a name that reads like an address, such as
# `token@host`.
_PLAIN_NAME = re.compile(r"[\w-][\w.-]*", re.ASCII)


class Run:
    """One store, collecting the values its line needs as the steps go."""

    def __init__(self, git: Git, path: str, top: str) -> None:
        self.git = git
        # The user's own `GIT_ALLOW_PROTOCOL`, for the calls that can use the
        # network. `git` has it set to refuse every transport.
        self.protocols: str | None = None
        self.path = path
        self.top = top
        self.files = 0
        self.unpushed = 0
        self.sha: str | None = None
        self.upstream: str | None = None
        self.sending = False
        # Whether a path in this repository starts with a project's name. One
        # rooted at a branch's own state dir starts at `reviews/`.
        self.names_projects = False
        # The files the commit left out because they can hold a review's findings.
        self.left_out: list[str] = []

    def __call__(self, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        return self.git(*args, timeout=timeout)

    def paths(
        self, *args: str, given: list[str] | None = None,
    ) -> list[str] | subprocess.CompletedProcess[str]:
        """The NUL-separated fields git prints, or the call when it failed.

        Read as bytes and decoded the way Python names files, since a file name
        that isn't UTF-8 would raise in the middle of a store. `given` is
        written to git's input in the same form."""
        raw = subprocess.run(
            ["git", "-C", self.git.root, *args], capture_output=True, env=self.git.env,
            input=b"".join(os.fsencode(p) + b"\0" for p in given or ()),
        )
        if raw.returncode:
            return subprocess.CompletedProcess(
                raw.args, raw.returncode, os.fsdecode(raw.stdout), os.fsdecode(raw.stderr),
            )
        return [field for field in os.fsdecode(raw.stdout).split("\0") if field]

    def plumbing(
        self, *args: str, env: dict[str, str] | None = None, given: str = "",
    ) -> subprocess.CompletedProcess[str]:
        """Run `args` with variables or input of its own. The text is bytes to
        git, decoded as `paths` does."""
        done = subprocess.run(
            ["git", "-C", self.git.root, *args], capture_output=True,
            env={**self.git.env, **(env or {})}, input=os.fsencode(given),
        )
        return subprocess.CompletedProcess(
            done.args, done.returncode, os.fsdecode(done.stdout), os.fsdecode(done.stderr),
        )

    @staticmethod
    def reason(proc: subprocess.CompletedProcess[str]) -> str:
        return _reason(proc)

    def reach(self, address: str, *args: str) -> subprocess.CompletedProcess[str]:
        """Run `args` against `address`, which `args` names as `_ADDRESS`.

        `git push <remote>` reads the addresses from the config when it runs, and
        git applies the user's rewrite rules to an address on its command line.
        So git gets a random name that no rule can match, and one setting that
        maps it to this address, which it applies once. The setting is in the
        environment, after any the user put there, so the address isn't in the
        argument list. A call that times out reads as one that failed.

        A fetch or push can follow a submodule to that submodule's own remote,
        which the store hasn't checked, so both are told not to."""
        _spec_store.check_remote(address)
        if args[0] in ("fetch", "push"):
            args = (args[0], "--no-recurse-submodules", *args[1:])
        name = f"wfctl-{secrets.token_hex(8)}:"
        env = {k: v for k, v in self.git.env.items() if k != "GIT_ALLOW_PROTOCOL"}
        if self.protocols is not None:
            env["GIT_ALLOW_PROTOCOL"] = self.protocols
        at = int(env.get("GIT_CONFIG_COUNT") or 0)
        for i, key in enumerate(("insteadOf", "pushInsteadOf"), start=at):
            env[f"GIT_CONFIG_KEY_{i}"] = f"url.{address}.{key}"
            env[f"GIT_CONFIG_VALUE_{i}"] = name
        env["GIT_CONFIG_COUNT"] = str(at + 2)
        command = ["git", "-C", self.git.root, *(name if a == _ADDRESS else a for a in args)]
        try:
            done = subprocess.run(
                command, capture_output=True, text=True, errors="replace", env=env,
                timeout=NETWORK_TIMEOUT,
            )
            if done.returncode:
                return _Explained(command, done.returncode, "", remote_failure(_said(done)))
            return done
        except subprocess.TimeoutExpired:
            return _Explained(
                command, _TIMED_OUT, "", f"timed out after {NETWORK_TIMEOUT}s",
            )

    def result(self, outcome: Outcome, **values: object) -> StateStoreResult:
        fields: dict[str, object] = {
            "path": self.path, "top": self.top, "files": self.files, "sha": self.sha,
            "upstream": self.upstream, "unpushed": self.unpushed,
        }
        fields.update(values)
        return StateStoreResult(outcome, **fields)  # type: ignore[arg-type]

    def failure(self, proc: subprocess.CompletedProcess[str]) -> StateStoreResult:
        """A failed git call, read in research R3's order. Git's lock message
        comes first. After that, a failure once a commit is waiting to be sent
        is a failed push, since the commit is safe and only sending it failed."""
        said = _said(proc)
        if any(mark in said for mark in _LOCK_MARKS):
            found = _LOCK_PATH.search(said)
            # A hook can print this line too, with anything in it.
            named = found.group(1) if found else ""
            lock = named if os.path.lexists(named) else self.git_path("index.lock")
            return self.result("busy", lock_file=lock)
        if self.sending:
            return self.result("push_failed", reason=_reason(proc))
        return self.result("commit_failed", reason=_reason(proc), step=_step(proc.args))

    def unreached(self, called: str, proc: subprocess.CompletedProcess[str]) -> StateStoreResult:
        """A failed call to the address a line names as `called`."""
        return self.result(
            "push_failed", reason=f"{called}: {_reason(proc)}", step=_step(proc.args))

    def named(self, remote: str) -> bool:
        """Whether `remote` is a name that can be printed. The branch's upstream
        can give an address in its place."""
        return bool(_PLAIN_NAME.fullmatch(remote) and self.config(f"remote.{remote}.url"))

    def git_path(self, name: str) -> str:
        """Where `name` sits in the git directory. Git prints the path relative
        to the folder it ran in, so it's joined onto the top folder. That keeps
        a repository whose `.git` is a file working."""
        proc = self("rev-parse", "--git-path", name)
        return os.path.join(self.top, proc.stdout.strip())

    def short(self, ref: str) -> str | None:
        proc = self("rev-parse", "-q", "--short", "--verify", ref)
        return (proc.stdout.strip() or None) if proc.returncode == 0 else None

    def config(self, key: str) -> str:
        proc = self("config", "--get", key)
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def exists(self, ref: str) -> bool:
        return self("rev-parse", "-q", "--verify", ref).returncode == 0

    def count(self, *revs: str) -> int | subprocess.CompletedProcess[str]:
        proc = self("rev-list", "--count", *revs)
        return int(proc.stdout.strip()) if proc.returncode == 0 else proc


def store_state(
    repo_root: Path | None, branch: str | None,
    lookup: Lookup = github_visibility,
) -> StateStoreResult:
    """Commit everything that changed in the state dir's repository, fetch,
    rebase when both sides moved, and push (research R3).

    The run stops at the first outcome it reaches, and no outcome leaves a
    rebase in progress. `repo_root` and `branch` name the checkout the command
    runs in, and either is None outside one.

    Only `Run.reach` can use the network. Every other call is offline, with no
    exception for one that runs the user's hooks. `git add`, `commit`, and
    `rebase` each look inside a submodule, and git downloads what a submodule
    lacks from a remote the store knows nothing about. The cost is that a hook
    can't fetch or push with git, unless it's the push hook.
    """
    with core.offline_git() as outside:
        return _store_state(repo_root, branch, lookup, outside)


# The settings that make git treat a repository as a partial clone.
_PARTIAL = r"^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$"
_REFUSED_PARTIAL = (
    "the state repository is a partial clone, and git would download a file it lacks from an "
    "address wfctl hasn't checked. Run `git fetch --refetch --no-filter` in it, then remove each "
    "setting that `git config --get-regexp 'promisor|partialclone'` lists"
)


def _store_state(
    repo_root: Path | None, branch: str | None, lookup: Lookup, outside: Mapping[str, str],
) -> StateStoreResult:
    """`store_state`, given the environment from `outside` its offline block."""
    start, allowed = _start_folder(repo_root, branch)
    path = str(start)
    if not start.is_dir():
        return StateStoreResult("not_repo", path=path)

    found = _git_in(path)("rev-parse", "--show-toplevel")
    if found.returncode:
        if "not a git repository" in _said(found):
            return StateStoreResult("not_repo", path=path)
        return StateStoreResult("commit_failed", path=path, reason=_reason(found))
    top = found.stdout.strip()
    if not _allowed(top, allowed):
        return StateStoreResult("foreign_repo", path=path, top=top)

    run = Run(_git_in(top), path, os.path.realpath(top))
    partial = run("config", "--get-regexp", _PARTIAL)
    if partial.returncode != 1:
        return StateStoreResult(
            "commit_failed", path=path, top=top,
            reason=_reason(partial) if partial.returncode else _REFUSED_PARTIAL,
        )
    run.protocols = outside.get("GIT_ALLOW_PROTOCOL")
    run.names_projects = not os.environ.get(core.STATE_DIR_OVERRIDE) and _allowed(top, allowed[-1:])
    sync = ReportSync(run, repo_root, lookup)
    result = _store(run, repo_root, sync)
    notes = sync.lines + [
        f"ℹ an edit to {edit.path} from an interrupted run is saved at {edit.saved}"
        for edit in saved_edits(run)
    ]
    if run.left_out:
        notes += _left_out_lines(run.left_out)
    if result.outcome != "reports_held":
        notes += _old_reports(run, sync)
    return result._replace(notes=tuple(notes), warned=sync.warned)


def _left_out_lines(paths: list[str]) -> list[str]:
    """The files the commit left out, counted by folder. The usual line says the
    remote has everything, and these can be the only copy."""
    them = "it from a review finding" if len(paths) == 1 else "them from review findings"
    folders = Counter(os.path.dirname(path) for path in paths)
    return [
        f"ℹ {_count(len(paths), 'file')} stayed on this machine, because wfctl can't tell {them}:",
        *(f"  {folder}: {_count(n, 'file')}" for folder, n in sorted(folders.items())),
    ]


def _store(run: Run, repo_root: Path | None, sync: ReportSync) -> StateStoreResult:
    """Commit, rebase, and push in a repository wfctl may commit in."""
    stopped = _unfinished(run)
    if stopped is not None:
        return stopped
    # The branch is read once, here. A rebase another process starts after
    # the commit detaches `HEAD`, and a second read would find no branch.
    # `--short` would print `heads/main` when a tag `main` exists, and the
    # config keys below take the bare branch name.
    head = run("symbolic-ref", "-q", "HEAD")
    if head.returncode:
        return run.result("detached")
    full = head.stdout.strip()
    check_repo(run.top)
    restore_edits(run)

    stopped = _commit(run, repo_root, full)
    if stopped is not None:
        return stopped

    name = full.removeprefix("refs/heads/")
    remote = run.config(f"branch.{name}.remote")
    merge = run.config(f"branch.{name}.merge")
    # The push runs inside wfctl, where the worktree guard can't see it, so an
    # upstream set to a ref outside `refs/heads/`, such as the review notes
    # ref, would let an agent push there by way of the store. The prefix alone
    # isn't enough: git splits the push refspec at its last colon, so
    # `refs/heads/x:refs/notes/…` still names the notes ref, and
    # `check-ref-format` refuses any colon.
    branch_ref = merge.startswith("refs/heads/") and run("check-ref-format", merge).returncode == 0
    if remote == "." or not (remote and branch_ref):
        remote = merge = ""
    tracking = ""
    if remote:
        run.upstream = (
            f"{remote}/{merge.removeprefix('refs/heads/')}" if run.named(remote)
            else "the upstream branch"
        )
        # Git maps the upstream through the remote's fetch refspecs, which
        # can put it somewhere other than refs/remotes/<remote>/<branch>.
        tracking = run("for-each-ref", "--format=%(upstream)", full).stdout.strip()

    known = bool(tracking) and run.exists(tracking)
    if remote and not known:
        # With no tracking ref, nothing local shows what the upstream branch
        # holds, and another ref on the remote holding a commit doesn't put
        # it there. So the store asks the remote, and `_send` sets the count
        # once it knows.
        run.sending = run.sha is not None
    else:
        ahead: int | subprocess.CompletedProcess[str] = 0
        if run.sha is not None:
            ahead = run.count(f"{tracking}..{full}") if known else run.count(full, "--not", "--remotes")
        if not isinstance(ahead, int):
            return run.failure(ahead)
        if not run.files:
            run.unpushed = ahead
        run.sending = bool(run.files or ahead)

    sync.find(full if run.sha is not None else "")
    if not remote:
        if sync.pending:
            sync.stay("the state dir's branch has no upstream")
        return run.result("no_upstream" if run.sending else "up_to_date")
    if not run.sending and not sync.pending:
        return run.result("up_to_date")
    if run.sha is None:
        # A repository with no commit has nothing for the reports to go on.
        sync.stay("the state repository has no commit yet")
        return run.result("up_to_date")
    run.sending = True
    return _send(run, full, remote, merge, tracking, sync, _report_message(repo_root))


def _staged(run: Run) -> list[tuple[str, str]] | subprocess.CompletedProcess[str]:
    """The status and path of every staged file. A rename is listed as a
    deletion and an addition, so a report moved to a new name is seen as one."""
    fields = run.paths("diff", "--cached", "--name-status", "--no-renames", "-z")
    if isinstance(fields, subprocess.CompletedProcess):
        return fields
    return list(zip(fields[::2], fields[1::2]))


def _commit(run: Run, repo_root: Path | None, branch: str) -> StateStoreResult | None:
    """Stage every change in the repository and commit it, or return the
    outcome that stopped the commit."""
    added = run("add", "-A")
    if added.returncode:
        return run.failure(added)
    staged = _staged(run)
    if isinstance(staged, subprocess.CompletedProcess):
        return run.failure(staged)
    # Unstaged rather than left out of the `add`, since the user or an earlier
    # wfctl can have staged one already. A deletion stays in the commit.
    held = [p for status, p in staged if status != "D" and is_protected(p)]
    run.left_out = [p for p in held if is_sensitive(p)]
    if held:
        unstaged = run.paths(
            "--literal-pathspecs", "reset", "-q", "--pathspec-from-file=-", "--pathspec-file-nul",
            given=held,
        )
        if isinstance(unstaged, subprocess.CompletedProcess):
            return run.failure(unstaged)
    run.files = len(staged) - len(held)
    if not run.files:
        run.sha = run.short(branch)
        return None
    # The commit's id is read from the branch, and another process can reset
    # the branch in between, so the store would take the older commit for its
    # own. A reset writes `ORIG_HEAD`, and `git commit` doesn't, so a change
    # between the read before the commit and the one after the branch read
    # shows the reset. Reading the branch first matters for the same reason
    # as in `_rebased`.
    before = _orig_head(run)
    message = f"store state from {_host()} ({_commit_branch(repo_root)})"
    committed = run("commit", "-q", "-m", message)
    if committed.returncode:
        return run.failure(committed)
    run.sha = run.short(branch)
    if _orig_head(run) != before:
        return run.result("busy")
    return None


def _report_message(repo_root: Path | None) -> str:
    return f"store review reports from {_host()} ({_commit_branch(repo_root)})"


def _orig_head(run: Run) -> str:
    return run("rev-parse", "-q", "--verify", "ORIG_HEAD^{commit}").stdout.strip()


def _addresses(run: Run, remote: str) -> _Addresses | StateStoreResult:
    """The remote's addresses as git would use them now, rewrite rules applied."""
    # `plumbing` keeps a carriage return, which `run` would turn into a line feed.
    # A rewrite rule can add one, and only this output shows it.
    fetch = run.plumbing("remote", "get-url", remote)
    push = run.plumbing("remote", "get-url", "--push", "--all", remote)
    for proc in (fetch, push):
        if proc.returncode or not proc.stdout.strip():
            return run.failure(proc)
    # Git prints one address on each line, so an address that holds a line break
    # reads as two, and git would look up the first half as a host. The config
    # is read too, since only it shows where such an address ends.
    listed = [*fetch.stdout.removesuffix("\n").split("\n"), *push.stdout.removesuffix("\n").split("\n")]
    for key in ("url", "pushurl"):
        values = run.paths("config", "--null", "--get-all", f"remote.{remote}.{key}")
        listed += [] if isinstance(values, subprocess.CompletedProcess) else values
    if any(_CONTROL.search(address) for address in listed):
        return run.result(
            "push_failed",
            reason="the remote's address holds a line break or another control character, so set "
                   "it again with `git remote set-url`, or fix the rewrite rule that adds it",
        )
    return _Addresses(
        remote if run.named(remote) else "the remote",
        fetch.stdout.strip(),
        tuple(dict.fromkeys(line.strip() for line in push.stdout.split("\n") if line.strip())),
    )


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _branch_at(run: Run, address: str, merge: str) -> str | subprocess.CompletedProcess[str]:
    """The commit of the branch `merge` at `address`, "" when it has no such
    branch, or the call when it failed.

    `ls-remote` matches the end of a ref name, so `refs/heads/x` also lists a
    branch `a/refs/heads/x`, and only the line naming `merge` exactly counts."""
    listed = run.reach(address, "ls-remote", _ADDRESS, merge)
    if listed.returncode:
        return listed
    return next((line.split("\t", 1)[0] for line in listed.stdout.splitlines()
                 if line.endswith(f"\t{merge}")), "")


def _fetch_upstream(
    run: Run, addresses: _Addresses, merge: str, tracking: str,
) -> StateStoreResult | str:
    """Ask the fetch address for the upstream branch's commit, fetch it unless
    the tracking ref already points at it, and return it, or "" when the remote
    has no such branch.

    A tracking ref can't answer this. A fetch leaves one in place after its
    branch is deleted on the remote, never updates one a negative refspec
    such as `^refs/heads/main` excludes, and doesn't exist when no fetch
    refspec maps the upstream. Pruning would clear the first, but it prunes
    every ref the remote's refspecs map, tags included under a tag refspec or
    `fetch.pruneTags`. The commit comes from `ls-remote` rather than
    `FETCH_HEAD`, which a fetch from another remote in the state dir
    rewrites."""
    address, called = addresses.fetch, addresses.remote
    sha = _branch_at(run, address, merge)
    if not isinstance(sha, str):
        return run.unreached(called, sha)
    if not sha:
        return ""
    # A tracking ref already at the listed commit needs no fetch. Any other,
    # such as one a push to the URL left behind, stays behind until a fetch
    # moves it, and every offline run would warn about a commit the remote
    # has. A failed fetch is a failed push (FR-007) even when the commit is
    # already here, since the tracking ref is still behind.
    current = ""
    if tracking:
        current = run("rev-parse", "-q", "--verify", f"{tracking}^{{commit}}").stdout.strip()
    if current != sha:
        # Git refuses to fetch into the checked-out branch, and moving it here
        # would drop the local commits from it.
        if tracking.startswith("refs/heads/"):
            return run.result(
                "push_failed",
                reason=f"the remote's branch is fetched into {tracking}, which is a local branch",
            )
        fetched = run.reach(address, "fetch", "-q", _ADDRESS, merge)
        if fetched.returncode:
            return run.unreached(called, fetched)
    found = run("rev-parse", "-q", "--verify", f"{sha}^{{commit}}")
    if found.returncode:
        return run.failure(found)
    if current != sha:
        moved = _track(run, tracking, sha)
        if moved is not None and moved.returncode:
            return run.failure(moved)
    return found.stdout.strip()


def _track(run: Run, tracking: str, commit: str) -> subprocess.CompletedProcess[str] | None:
    """Move the tracking branch, as git does when a call names the remote. A ref
    the user's refspec puts anywhere but `refs/remotes/` is left alone, since it
    can be a branch or the review notes."""
    if not tracking.startswith("refs/remotes/"):
        return None
    return run("update-ref", tracking, commit)


# The statuses `git log --name-status` gives a file without `--find-renames`. A
# merge has one letter for each parent.
_STATUS = re.compile(r"[AMDTU]+")


def _outgoing_files(run: Run, upstream: str, commit: str) -> list[tuple[str, str]] | str:
    """Each file the commits after `upstream` add or change, with the commit that
    did, or why they can't be listed. With no `upstream`, it reads the whole
    history.

    Each commit's entry starts with `/` and its id, which no status does. A
    merge lists a file only when it differs from every parent, so a merge of the
    upstream doesn't list what the upstream already has. Without the first and
    third options, a replace ref or a setting that prints signatures hid a
    report (#1175)."""
    fields = run.paths(
        "--no-replace-objects", "-c", "log.showRoot=true", "-c", "log.showSignature=false",
        "log", "--diff-merges=combined", "--no-renames", "--format=/%H", "--name-status", "-z",
        *([f"{upstream}..{commit}"] if upstream else [commit]), "--",
    )
    if isinstance(fields, subprocess.CompletedProcess):
        return _reason(fields)
    found: list[tuple[str, str]] = []
    changed_by = ""
    rest = iter(fields)
    for field in rest:
        # Git puts a newline before an ordinary commit's first status.
        field = field.removeprefix("\n")
        if field.startswith("/"):
            changed_by = field[1:]
            continue
        path = next(rest, None)
        if not changed_by or path is None or not _STATUS.fullmatch(field):
            return f"git printed a status wfctl doesn't know ({field})"
        if set(field) != {"D"}:
            found.append((path, changed_by))
    return found


def _protected_files(
    run: Run, upstream: str, commit: str,
) -> list[tuple[str, str]] | str:
    files = _outgoing_files(run, upstream, commit)
    if isinstance(files, str):
        return files
    return [f for f in files if is_protected(f[0])]


class _Outgoing:
    """Whether a push would send a push address a report it doesn't have."""

    def __init__(self, run: Run, addresses: _Addresses, merge: str, upstream: str) -> None:
        self._run = run
        self._addresses = addresses
        self._merge = merge
        # What each address's branch holds. The fetch address has just answered.
        self._holds: dict[str, str | subprocess.CompletedProcess[str]] = {addresses.fetch: upstream}

    def stop(self, commit: str) -> StateStoreResult | None:
        """The `reports_held` outcome if pushing `commit` would send one, or if
        the store can't tell."""
        run, fetch = self._run, self._addresses.fetch
        # The fetch address first, so the line names another only for a report
        # the fetch address already has.
        for address in sorted(self._addresses.push, key=lambda a: a != fetch):
            if address != fetch:
                every = _protected_files(run, "", commit)
                if isinstance(every, str):
                    return run.result("reports_held", reason=every)
                if not every:
                    continue
            called = self._addresses.called(address)
            holds = self._read(address)
            if not isinstance(holds, str):
                return run.result("reports_held", address=called, reason=_reason(holds))
            files = _protected_files(run, holds, commit)
            if isinstance(files, str):
                return run.result("reports_held", reason=files)
            if files:
                return run.result(
                    "reports_held", held=_named(run, files),
                    address=called if address != fetch else "",
                )
        return None

    def _read(self, address: str) -> str | subprocess.CompletedProcess[str]:
        """What the address's branch holds, or the call that couldn't say. A
        commit this machine doesn't have can't be compared with."""
        if address not in self._holds:
            sha = _branch_at(self._run, address, self._merge)
            if isinstance(sha, str) and sha and not self._run.exists(f"{sha}^{{commit}}"):
                sha = _Explained(
                    [], 1, "", f"its branch is at {sha[:7]}, a commit this machine doesn't have",
                )
            self._holds[address] = sha
        return self._holds[address]


def _named(run: Run, files: list[tuple[str, str]]) -> tuple[str, ...]:
    """One line for each project with a report in `files`, or for each commit
    when the paths don't name a project."""
    by: dict[str, set[str]] = {}
    for path, commit in files:
        key = path.split("/", 1)[0] if run.names_projects else run.short(commit) or commit
        by.setdefault(key, set()).add(path)
    return tuple(
        f"{key}: {_count(len(paths), 'report')}, such as {min(paths)}"
        for key, paths in sorted(by.items())
    )


def _old_reports(run: Run, sync: ReportSync) -> list[str]:
    """The line that says this project's old reports are still in the state
    repository while the project doesn't allow sync. Without it, a user could
    take the default to mean they're gone."""
    project = sync.project
    if project is None or not run.names_projects:
        return []
    tracked = run.paths("--literal-pathspecs", "ls-files", "-z", "--", f"{project}/")
    if isinstance(tracked, subprocess.CompletedProcess):
        return []
    old = [path for path in tracked if is_sensitive(path)]
    if not old or sync.setting.allowed:
        return []
    are = "is" if len(old) == 1 else "are"
    them = "it" if len(old) == 1 else "them"
    return [f"ℹ {_count(len(old), 'review report')} from {project} {are} still in the state "
            f"repository. The setting doesn't take {them} back"]


def _held(run: Run, branch: str) -> StateStoreResult | str:
    """The commit the branch points to, or `busy` if the branch no longer
    holds this run's commit.

    Another process can reset the branch while the store waits on the
    remote. A rebase would then fast-forward past the reset, and a push of
    the branch would send an older commit, while the line names this run's
    either way."""
    tip = run("rev-parse", "-q", "--verify", f"{branch}^{{commit}}")
    if tip.returncode:
        return run.failure(tip)
    commit = tip.stdout.strip()
    if run.sha:
        kept = run("merge-base", "--is-ancestor", run.sha, commit)
        if kept.returncode == 1:
            return run.result("busy")
        if kept.returncode:
            return run.failure(kept)
    return commit


def _send(
    run: Run, branch: str, remote: str, merge: str, tracking: str,
    sync: ReportSync, message: str,
) -> StateStoreResult:
    """Fetch, rebase if the upstream moved, and push, with the reports on top
    when they may go.

    The counts and the push use a commit read from the branch rather than
    `HEAD`. A rebase another process starts after the check below
    detaches `HEAD` and moves it as it replays, while git moves the branch
    only when that rebase ends."""
    addresses = _addresses(run, remote)
    if isinstance(addresses, StateStoreResult):
        return addresses
    upstream = _fetch_upstream(run, addresses, merge, tracking)
    if isinstance(upstream, StateStoreResult):
        return upstream
    # The check for another process's work ran before the commit, and another
    # process using this state dir can start a rebase, merge, or stash apply
    # while the store waits on the remote. That work isn't this store's to
    # finish or abort.
    stopped = _unfinished(run)
    if stopped is not None:
        return stopped
    held = _held(run, branch)
    if isinstance(held, StateStoreResult):
        return held

    # Before the rebase, since the store never rewrites a commit it stops on,
    # and after it, since the fetch can bring in a report another machine sent.
    outgoing = _Outgoing(run, addresses, merge, upstream)
    stopped = outgoing.stop(held)
    if stopped is not None:
        return stopped

    carried: int | subprocess.CompletedProcess[str]
    if upstream:
        behind = run.count(f"{held}..{upstream}")
        if not isinstance(behind, int):
            return run.failure(behind)
        if behind:
            rebased = _rebased(run, upstream, branch, held)
            if isinstance(rebased, StateStoreResult):
                return rebased
            held = rebased
            run.sha = run.short(held)
            stopped = outgoing.stop(held)
            if stopped is not None:
                return stopped
        carried = run.count(f"{upstream}..{held}")
    else:
        # The push creates the upstream branch, holding every commit on this one.
        carried = run.count(held)
    if not isinstance(carried, int):
        return run.failure(carried)
    if not run.files:
        run.unpushed = carried
    # A remote-tracking branch left behind, such as by a push to the URL,
    # counted commits the remote then showed the upstream already has.
    nothing_else = bool(upstream) and not carried and not run.files
    usual = (
        run.result("up_to_date") if nothing_else
        else run.result("stored") if run.files else run.result("pushed", pushed=carried)
    )
    if sync.pending:
        # The fetch can bring in a report another machine sent.
        sync.find(held)
    if sync.pending:
        sent = _send_reports(run, remote, addresses, merge, held, sync, message)
        if isinstance(sent, StateStoreResult):
            return sent
        if sent:
            _join(run, branch, sent)
            _track(run, tracking, sent)
            return usual
    if nothing_else:
        return usual

    # Pushing the checked commit rather than the branch closes the window
    # between the check and the push. `push.followTags` would also send an
    # annotated tag on that commit, outside `refs/heads/`.
    stopped = _push(run, remote, addresses, f"{held}:{merge}")
    if stopped is not None:
        return stopped
    _track(run, tracking, held)
    return usual


def _send_reports(
    run: Run, remote: str, addresses: _Addresses, merge: str, held: str,
    sync: ReportSync, message: str,
) -> str | StateStoreResult:
    """Push `held` with the reports on top, and return the commit that went out,
    or the outcome that stops the store. It's "" when the reports stay and the
    caller can push the rest alone."""
    reason = sync.refusal(addresses.push, addresses.called(addresses.push[0]))
    if reason is not None:
        sync.stay(reason)
        return ""
    commit = sync.commit(held, message)
    if not isinstance(commit, str):
        sync.stay(f"git couldn't commit them ({_reason(commit)})")
        return ""
    # A repository can go public, or the setting can change, while the store
    # works. Nothing goes out then, and the next store sends the rest.
    reason = sync.refusal(addresses.push, addresses.called(addresses.push[0]))
    if reason is not None:
        return run.result("release_changed", reason=reason)
    changed = _changed(run, remote, addresses)
    if changed is not None:
        return changed

    [address] = addresses.push
    called = addresses.called(address)
    pushed = run.reach(address, "push", "-q", "--no-follow-tags", _ADDRESS, f"{commit}:{merge}")
    if pushed.returncode:
        # A push can arrive and still fail here, such as by timing out, so the
        # address says where the reports are.
        now = _branch_at(run, address, merge)
        if not isinstance(now, str):
            return run.result("reports_unsure", reason=_reason(now))
        if now != commit:
            if now and not run.exists(f"{now}^{{commit}}"):
                return run.result(
                    "reports_unsure",
                    reason=f"its branch is at {now[:7]}, a commit this machine doesn't have",
                )
            sync.stay(f"the push failed ({_reason(pushed)})")
            return run.unreached(called, pushed) if pushed.returncode == _TIMED_OUT else ""
    sync.sent(commit)
    return commit


def _join(run: Run, branch: str, commit: str) -> None:
    """Move the branch to the report commit the remote now has. If git refuses,
    or another process has work open, the next store's rebase does it."""
    if run("symbolic-ref", "-q", "HEAD").stdout.strip() == branch and _unfinished(run) is None:
        run("merge", "-q", "--ff-only", "--no-autostash", commit)


def _changed(run: Run, remote: str, addresses: _Addresses) -> StateStoreResult | None:
    """The outcome that stops the store when the remote pushes somewhere else
    than it did at the start. What the store worked out about the recorded
    addresses says nothing about a new one."""
    now = _addresses(run, remote)
    if isinstance(now, StateStoreResult):
        return now
    return run.result("addresses_changed") if now.push != addresses.push else None


def _push(
    run: Run, remote: str, addresses: _Addresses, refspec: str,
) -> StateStoreResult | None:
    """Push to each recorded address, or return the outcome that stopped it.

    The list is read again once, before the first push. One address that
    refuses doesn't keep the state from the others, as with `git push`."""
    changed = _changed(run, remote, addresses)
    if changed is not None:
        return changed
    failed: list[tuple[str, subprocess.CompletedProcess[str]]] = []
    for address in addresses.push:
        pushed = run.reach(address, "push", "-q", "--no-follow-tags", _ADDRESS, refspec)
        if pushed.returncode:
            failed.append((address, pushed))
    if not failed:
        return None
    return run.result(
        "push_failed", reason="; ".join(
            f"{addresses.called(address)}: {_reason(proc)}" for address, proc in failed),
    )


def _rebased(run: Run, upstream: str, branch: str, held: str) -> StateStoreResult | str:
    """Rebase the branch onto the upstream and return its new tip, or the
    outcome that stopped the run.

    The rebase reads the branch again, so a reset after `_held` would be
    rebased and pushed without this run's commit. Git sets `ORIG_HEAD` to
    the tip the rebase started from, and `git reset` sets it to the tip it
    moved off. Reading the branch before `ORIG_HEAD` means a reset at any
    point up to the second read shows as a changed `ORIG_HEAD`, with one
    exception. A reset to the upstream's tip writes this run's commit to
    `ORIG_HEAD`, and the rebase then has nothing to do and leaves it there.
    So a branch left at the upstream's tip counts as a reset unless the
    upstream already held this run's commit. A move that doesn't write
    `ORIG_HEAD`, such as `git update-ref`, still goes unseen (#1014)."""
    # A process that switched the checkout during the fetch is told the
    # state dir is busy rather than having its checkout switched back by the
    # rebase.
    if run("symbolic-ref", "-q", "HEAD").stdout.strip() != branch:
        return run.result("busy")
    stopped = set_edits_aside(run) or _rebase(run, upstream, branch.removeprefix("refs/heads/"))
    # Undoing a rebase resets every tracked file, so an edit put back while one
    # is unfinished would be lost when the user undoes it.
    if not _in_progress(run, _REBASE_FOLDERS):
        restore_edits(run)
    if stopped is not None:
        return stopped
    tip = run("rev-parse", "-q", "--verify", f"{branch}^{{commit}}")
    if tip.returncode:
        return run.failure(tip)
    started = _orig_head(run)
    if started != held:
        return run.result("busy")
    rebased = tip.stdout.strip()
    if rebased == upstream:
        # A rebase that drops a commit the upstream already holds as another
        # commit with the same change also ends here, and reads as busy. The
        # next run finds nothing to send.
        kept = run("merge-base", "--is-ancestor", held, upstream)
        if kept.returncode == 1:
            return run.result("busy")
        if kept.returncode:
            return run.failure(kept)
    return rebased


def _unfinished(run: Run) -> StateStoreResult | None:
    """The `unfinished` outcome if another process has work in progress in
    the state dir, or None.

    A conflicting `git stash apply` or `git pull --rebase --autostash` leaves
    conflicted files and none of git's marker files, so both are checked.
    Before the commit, `add -A` would commit the conflict markers. After the
    fetch, git would refuse the rebase and the store would report the other
    process's file as one the remote changed."""
    if _in_progress(run, _UNFINISHED):
        return run.result("unfinished")
    unmerged = run("diff", "--name-only", "-z", "--diff-filter=U")
    if unmerged.returncode:
        return run.failure(unmerged)
    if unmerged.stdout.strip("\0"):
        return run.result("unfinished")
    return None


def _in_progress(run: Run, markers: tuple[str, ...]) -> bool:
    """Whether any of git's rebase or merge markers exists in the repository."""
    return any(os.path.exists(run.git_path(m)) for m in markers)


def _rebase(run: Run, onto: str, name: str) -> StateStoreResult | None:
    """Rebase onto the upstream, or undo a rebase that stopped (FR-005).

    The local commit stays either way. If git refused the rebase before
    starting, such as over a file another session wrote during the fetch, it
    leaves no rebase folder, so there's nothing to abort."""
    # Another process can still start a rebase between `_send`'s check and
    # this call. Git then refuses this one with "already a rebase-merge
    # directory", and that folder is the other process's to finish.
    #
    # `rebase.updateRefs` would move any other local branch pointing at a
    # replayed commit. The `-c` form works on a git that predates the
    # setting, where `--no-update-refs` is an unknown option.
    #
    # `rebase.autoStash` would stash a file another session wrote during the
    # fetch and reapply it after, and a reapply that conflicts still exits 0,
    # so the rebase has to refuse instead.
    #
    # A plain rebase skips a local commit whose change matches an upstream
    # one, even when a later upstream commit undid it, and the file is lost.
    # Reapplied, a change the upstream still holds comes out empty and git
    # drops it anyway. A file the upstream has changed since conflicts, the
    # same as any other change both machines made to one file.
    #
    # Git accepts a branch name that starts with `-`, and `--end-of-options`
    # stops `-x<command>` from being read as `--exec`. Naming the branch
    # makes git switch to it before replaying. A checkout another process
    # switches in the moment after `_rebased`'s check is switched back,
    # rather than having its own branch rewritten.
    rebased = run("-c", "rebase.updateRefs=false", "rebase", "-q", "--no-autostash",
                  "--reapply-cherry-picks", "--end-of-options", onto, name)
    if rebased.returncode == 0:
        return None
    if "already a rebase-" in _said(rebased):
        return run.result("unfinished")
    # A lock can stop a rebase that has already started, partway through a
    # second commit, so the abort comes before the busy line. Only a rebase
    # that's gone can be retried.
    locked = any(mark in _said(rebased) for mark in _LOCK_MARKS)
    conflicted = [] if locked else [
        path for path in run("diff", "--name-only", "-z", "--diff-filter=U").stdout.split("\0") if path
    ]
    abort_failed = False
    if _in_progress(run, _REBASE_FOLDERS):
        abort_failed = run("rebase", "--abort").returncode != 0
    if locked and not abort_failed:
        return run.failure(rebased)
    if conflicted:
        return run.result("conflict", file=conflicted[0], abort_failed=abort_failed)
    return run.result("rebase_stopped", reason=_reason(rebased), abort_failed=abort_failed)
