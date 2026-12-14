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
import socket
import subprocess
from pathlib import Path
from typing import Literal, NamedTuple

from wfctl import _spec_store, core
from wfctl._spec_store import NETWORK_TIMEOUT, Git

Outcome = Literal[
    "not_repo", "foreign_repo", "up_to_date", "pushed", "stored", "no_upstream",
    "push_failed", "conflict", "rebase_stopped", "unfinished", "detached", "busy",
    "commit_failed", "private_tracked", "private_unpushed",
]

# The outcomes that exit 1. Each one leaves something the user has to look at:
# a commit that didn't reach the remote, or a repository wfctl wouldn't touch
# because someone else's work is open in it. The others stored the state, or
# found nothing to store, and a removal treats them as fine.
FAILED: frozenset[Outcome] = frozenset({
    "push_failed", "conflict", "rebase_stopped", "unfinished", "detached", "busy",
    "commit_failed", "private_tracked", "private_unpushed",
})

# A folder named `private`, at any depth, holds an unfixed security finding's
# details (`private-findings-stay-local`). The state repository's upstream is
# whatever the user chose for backups and can be public, so these files never
# leave the machine. A pathspec on wfctl's own `git add` rather than a
# `.gitignore` rule, since the user owns that file and a rule there can be
# deleted with no error.
_PRIVATE = ":(glob)**/private/**"
_NOT_PRIVATE = ":(exclude,glob)**/private/**"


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
    unpushed: int = 0
    abort_failed: bool = False
    lock_file: str | None = None
    base: str | None = None

    @property
    def exit_code(self) -> int:
        return 1 if self.outcome in FAILED else 0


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


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def report_line(result: StateStoreResult) -> list[str]:
    """The lines FR-004 gives each outcome. The removal hook and `wfctl store
    state` both print them, so one outcome always reads the same.

    If the run committed nothing but found earlier commits unpushed, the line
    names those commits, since "committed 0 files" would be false. If it
    stopped before it could tell what the upstream holds, the line names the
    branch, since a count would be a guess."""
    r = result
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
        case "commit_failed":
            return [f"⚠ couldn't commit in the state dir: {r.reason}"]
        case "private_tracked":
            return [f"⚠ the state repository tracks {r.file}, which holds an unfixed security "
                    "finding, so nothing was committed or pushed",
                    f"  Run git -C {r.top} rm --cached -r -- '{r.file}', then store again"]
        case "private_unpushed":
            lines = [f"⚠ a commit that isn't on {r.upstream} yet carries {r.file}, which holds "
                     "an unfixed security finding, so nothing was pushed"]
            if r.base:
                lines.append(f"  Run git -C {r.top} reset --soft {r.base}, then store again. This "
                             "combines the unpushed commits into one and leaves your files unchanged")
            else:
                lines.append(f"  Remove {r.file} from every commit in {r.top}, then store again")
            return lines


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


def _reason(proc: subprocess.CompletedProcess[str]) -> str:
    """Git's first line about a failure, without its `fatal:` or `error:`
    label or a closing period, since the line prints it in parentheses.

    A rejected push opens with `To <url>`, which names where the push went
    and not why it failed, so that line is skipped. The `[rejected]` line
    under it pads its columns with spaces, and they're collapsed to one."""
    for line in _said(proc).splitlines():
        line = " ".join(line.split())
        if line and not line.startswith("To "):
            for label in ("fatal: ", "error: "):
                line = line.removeprefix(label)
            return line.rstrip(".")
    return f"git exited {proc.returncode}"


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


class _Run:
    """One store, collecting the values its line needs as the steps go."""

    def __init__(self, git: Git, path: str, top: str) -> None:
        self.git = git
        self.path = path
        self.top = top
        self.files = 0
        self.unpushed = 0
        self.sha: str | None = None
        self.upstream: str | None = None
        self.sending = False

    def __call__(self, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        return self.git(*args, timeout=timeout)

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
            lock = found.group(1) if found else self.git_path("index.lock")
            return self.result("busy", lock_file=lock)
        if self.sending:
            return self.result("push_failed", reason=_reason(proc))
        return self.result("commit_failed", reason=_reason(proc))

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


def store_state(repo_root: Path | None, branch: str | None) -> StateStoreResult:
    """Commit everything that changed in the state dir's repository, fetch,
    rebase when both sides moved, and push (research R3).

    The run stops at the first outcome it reaches, and no outcome leaves a
    rebase in progress. `repo_root` and `branch` name the checkout the command
    runs in, and either is None outside one.
    """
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

    run = _Run(_git_in(top), path, os.path.realpath(top))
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
    check_repo(top)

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
        run.upstream = f"{remote}/{merge.removeprefix('refs/heads/')}"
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

    if not remote:
        return run.result("no_upstream" if run.sending else "up_to_date")
    if not run.sending:
        return run.result("up_to_date")
    return _send(run, full, remote, merge, tracking)


def _commit(run: _Run, repo_root: Path | None, branch: str) -> StateStoreResult | None:
    """Stage every change in the repository and commit it, or return the
    outcome that stopped the commit.

    A private file an earlier commit tracks would reach the upstream with that
    commit whatever this run stages, so the whole run stops on one.
    """
    tracked = run("ls-files", "-z", "--", _PRIVATE)
    if tracked.returncode:
        return run.failure(tracked)
    named = [name for name in tracked.stdout.split("\0") if name]
    if named:
        return run.result("private_tracked", file=named[0])
    added = run("add", "-A", "--", ".", _NOT_PRIVATE)
    if added.returncode:
        return run.failure(added)
    staged = run("diff", "--cached", "--name-only", "-z")
    if staged.returncode:
        return run.failure(staged)
    run.files = len([name for name in staged.stdout.split("\0") if name])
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


def _orig_head(run: _Run) -> str:
    return run("rev-parse", "-q", "--verify", "ORIG_HEAD^{commit}").stdout.strip()


def _reach(run: _Run, remote: str, *args: str) -> StateStoreResult | None:
    """Run a fetch or a push, or return the outcome that stopped it."""
    proc = _call_remote(run, remote, *args)
    if isinstance(proc, StateStoreResult):
        return proc
    return run.failure(proc) if proc.returncode else None


def _call_remote(
    run: _Run, remote: str, *args: str,
) -> StateStoreResult | subprocess.CompletedProcess[str]:
    """Run a git call that reaches the remote and return it, or the outcome
    that stopped it before git answered.

    The URL goes through `check_remote` first. A push looks up every push
    URL, since a remote can push somewhere other than where it fetches from,
    and `git push` sends to each `pushurl` the remote lists. A timeout leaves
    the commit local, the same as an unreachable remote."""
    push = ("--push", "--all") if args[0] == "push" else ()
    url = run("remote", "get-url", *push, remote)
    urls = [line.strip() for line in url.stdout.splitlines() if line.strip()]
    if url.returncode or not urls:
        return run.failure(url)
    for each in urls:
        _spec_store.check_remote(each)
    try:
        proc = run(*args, timeout=NETWORK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return run.result("push_failed", reason=f"timed out after {NETWORK_TIMEOUT}s")
    return proc


def _fetch_upstream(run: _Run, remote: str, merge: str, tracking: str) -> StateStoreResult | str:
    """Ask the remote for the upstream branch's commit, fetch it by name
    unless the tracking ref already points at it, and return it, or "" when
    the remote has no such branch.

    A tracking ref can't answer this. A fetch leaves one in place after its
    branch is deleted on the remote, never updates one a negative refspec
    such as `^refs/heads/main` excludes, and doesn't exist when no fetch
    refspec maps the upstream. Pruning would clear the first, but it prunes
    every ref the remote's refspecs map, tags included under a tag refspec or
    `fetch.pruneTags`. `ls-remote` matches the end of a ref name, so
    `refs/heads/x` also lists a branch `a/refs/heads/x`, and only the line
    naming `merge` exactly counts. The commit comes from that line rather
    than `FETCH_HEAD`, which a fetch from another remote in the state dir
    rewrites. The named fetch brings the commit's objects in and moves the
    tracking ref, which the offline check in `store_state` reads."""
    listed = _call_remote(run, remote, "ls-remote", remote, merge)
    if isinstance(listed, StateStoreResult):
        return listed
    if listed.returncode:
        return run.failure(listed)
    sha = next((line.split("\t", 1)[0] for line in listed.stdout.splitlines()
                if line.endswith(f"\t{merge}")), "")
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
        stopped = _reach(run, remote, "fetch", "-q", remote, merge)
        if stopped is not None:
            return stopped
    fetched = run("rev-parse", "-q", "--verify", f"{sha}^{{commit}}")
    if fetched.returncode:
        return run.failure(fetched)
    return fetched.stdout.strip()


def _held(run: _Run, branch: str) -> StateStoreResult | str:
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


def _send(run: _Run, branch: str, remote: str, merge: str, tracking: str) -> StateStoreResult:
    """Fetch, rebase if the upstream moved, and push.

    The counts and the push use a commit read from the branch rather than
    `HEAD`. A rebase another process starts after the check below
    detaches `HEAD` and moves it as it replays, while git moves the branch
    only when that rebase ends."""
    upstream = _fetch_upstream(run, remote, merge, tracking)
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
        carried = run.count(f"{upstream}..{held}")
    else:
        # The push creates the upstream branch, holding every commit on this one.
        carried = run.count(held)
    if not isinstance(carried, int):
        return run.failure(carried)
    if not run.files:
        run.unpushed = carried
    # If you untrack a private file, the commits that added it still hold it,
    # and the push sends every commit the upstream doesn't have. That's why
    # this check reads the commits being sent, not the index `_commit` reads.
    # A deletion doesn't count, since it removes a file that an older wfctl
    # may already have pushed.
    sending = f"{upstream}..{held}" if upstream else held
    carrying = run("log", "--format=", "--name-only", "--diff-filter=d", "-z", sending, "--", _PRIVATE)
    if carrying.returncode:
        return run.failure(carrying)
    found = [name.strip() for name in carrying.stdout.split("\0") if name.strip()]
    if found:
        return run.result("private_unpushed", file=found[0], base=run.short(upstream) if upstream else None)
    # A remote-tracking branch left behind, such as by a push to the URL,
    # counted commits the remote then showed the upstream already has.
    if upstream and not carried and not run.files:
        return run.result("up_to_date")

    # Pushing the checked commit rather than the branch closes the window
    # between the check and the push. `push.followTags` would also send an
    # annotated tag on that commit, outside `refs/heads/`.
    stopped = _reach(run, remote, "push", "-q", "--no-follow-tags", remote, f"{held}:{merge}")
    if stopped is not None:
        return stopped
    if run.files:
        return run.result("stored")
    return run.result("pushed", pushed=carried)


def _rebased(run: _Run, upstream: str, branch: str, held: str) -> StateStoreResult | str:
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
    stopped = _rebase(run, upstream, branch.removeprefix("refs/heads/"))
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


def _unfinished(run: _Run) -> StateStoreResult | None:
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


def _in_progress(run: _Run, markers: tuple[str, ...]) -> bool:
    """Whether any of git's rebase or merge markers exists in the repository."""
    return any(os.path.exists(run.git_path(m)) for m in markers)


def _rebase(run: _Run, onto: str, name: str) -> StateStoreResult | None:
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
