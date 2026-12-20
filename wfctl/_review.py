"""Review records: which commits each review group has covered on a branch.

The records live in the branch's state directory under `reviews/`, beside
`verify.json`, so `wfctl store specs` never commits them and removing a
worktree keeps them (`622-review-records-in-state-dir.md`). Every path there is
built in `evidence/_folders.py`, which lists them.

The round count is the one exception. `start` also writes one empty folder per
round under `rounds/<group>/` in the state directory of the issue the branch
names, so renaming a branch keeps the count (`review-round-issue-key`). The
tally holds no commit, so it says nothing about what a branch has reviewed.

wfctl, not the coordinating agent, decides whether a report counts and whether
a run is complete, since the agent would otherwise be grading its own panel
(`review-covers-unreviewed-commits`). Only the last reviewed commit, the run
records, and the reports are stored. Which commits are unreviewed is derived
from git on every read.

The guard imports this module on a matched command, so it imports nothing that
loads `typer` or `rich`, and every `git` call takes the caller's timeout.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Literal, TypeGuard, TypeVar

from wfctl import core, _review_config
from wfctl.core import append_event, load_manifest, write_atomic
from wfctl._review_config import Group, Reviewer
from wfctl.evidence import _deliveries
from wfctl.evidence._folders import (
    ReviewFolders,
    agent_sign_off_path,
    first_sign_off_path,
    groups_run,
    last_reviewed_path,
    report_name,
    review_folders,
    run_file_path,
    run_numbers,
    runs_dir,
    sign_off_path,
    start_lock_path,
)
from wfctl.evidence._brief import FILE as BRIEF_FILE
from wfctl.evidence._brief import (
    Brief, EarlierRun, FindingReader, build_brief, is_commit_id, recorded_findings,
)

TRUNK_MESSAGE = "can't find the trunk branch; set trunk in wfctl.json"

# Matched with `fullmatch`, never `match` and `$`, since `$` also matches
# before a trailing newline and the id becomes a file name.
REVIEWER_ID = re.compile(r"[a-z][0-9]+")

# Seven hex digits is what `git log --oneline` prints, so it is what a reviewer
# copies. Anything shorter can match more than one commit.
_MIN_SHA = 7
_REVIEWED = re.compile(r"^[^A-Za-z0-9\n]*Reviewed:[*_` \t]*([0-9A-Fa-f]+)", re.M)

# The anchor `fanning-out-code-review` has used since #368. It allows
# decoration before the word, so `**Verdict: Approve**` and `## Verdict` both
# count, and refuses other words, so prose that mentions a verdict doesn't.
_VERDICT_ANCHOR = re.compile(r"^[^A-Za-z]*Verdict")
# No letter before the word, so `Disapprove` isn't read as `Approve`. Nothing
# is required after it, so `Approved` and `_Approve_` still count.
_VERDICT_WORD = re.compile(r"(?<![A-Za-z])(?:Approve|Request changes)", re.I)
# A prompt listing both options, which a reviewer copies ahead of its decision.
_VERDICT_CHOICES = re.compile(r"\(\s*Approve\s*/\s*Request changes\s*\)", re.I)
_FENCE = re.compile(r"`{3,}|~{3,}")
# What may come before the decision word: decoration alone, when the word
# sits on its own line under the anchor, or the anchor with an optional
# label such as `(security)`. Any other word there, such as `not` or
# `Unable to`, can change the decision, and no list of such words is whole.
_DECISION_PREFIX = re.compile(r"[^A-Za-z]*(?:Verdict(?:\s*\([^)]*\))?[^A-Za-z]*)?", re.I)

_RELAYED = "Relayed: "

# A file under `os.devnull` can't exist, so git reads no grafts and says
# nothing. `os.devnull` itself works too, but git then prints its grafts
# deprecation hint on stderr, and `_git` puts stderr in every error it raises.
_NO_GRAFTS = os.path.join(os.devnull, "grafts")

# A fetch refspec with one of these sources fetches every branch, so
# `origin/HEAD` can name the trunk rather than the one branch a clone took.
_EVERY_BRANCH = ("refs/heads/*", "refs/*")


class ReviewError(Exception):
    """A question git or a record couldn't answer. The message names which."""


class GitFailed(ReviewError):
    """A git command that failed. The message holds git's own error, which can
    hold a remote's address with its password, so a caller whose output reaches
    agent logs prints `command`, the arguments wfctl gave git, instead."""

    def __init__(self, command: tuple[str, ...], detail: str) -> None:
        super().__init__(f"git {command[0]} failed: {detail}")
        self.command = command
        # Git says this when `core.offline_git` stopped a download.
        self.needs_download = bool(re.search(r"^fatal: transport '.*' not allowed$", detail, re.M))


class NoTrunk(ReviewError):
    def __init__(self, message: str = TRUNK_MESSAGE) -> None:
        super().__init__(message)


class NoRemoteTrunk(ReviewError):
    """A trunk `origin` doesn't have. Its own class so a caller can suggest a
    fetch or a corrected `trunk`, which would mislead for any other error."""

    def __init__(self, trunk: str) -> None:
        super().__init__(f"origin/{trunk} doesn't exist")


class ShallowClone(ReviewError):
    def __init__(self) -> None:
        super().__init__(
            "this clone is shallow, so wfctl can't see every commit on the branch; "
            "run git fetch --unshallow"
        )


class NoRun(ReviewError):
    def __init__(self, group: str) -> None:
        super().__init__(f"{group} has no run; run wfctl review start {group}")


class RoundsUncountable(ReviewError):
    """The issue's delivery record or tally is lost or broken, or git can't read
    the branch's earlier names. `remedy` is the step that fixes it, printed
    under the reason."""

    def __init__(self, cause: _deliveries.DeliveryError) -> None:
        self.remedy = cause.remedy
        super().__init__(str(cause))


class FirstGroupPending(ReviewError):
    """Another group was started before the first group reviewed the branch.

    The first group runs once, ahead of the others, so the panel reviews its
    fixes instead of a second run of it (`first-review-group-sign-off.md`).
    """

    def __init__(self, first: str, group: str) -> None:
        self.first = first
        self.group = group
        super().__init__(f"{first} runs first, and it hasn't reviewed this branch yet")


@dataclass(frozen=True)
class CapPlace:
    """Where a group at the cap stands in its issue's open delivery, and what the
    user can decide there. `here` is how many of the rounds this branch may
    have run, `unnamed` is how many record no branch, and `matched` is how many of
    those `here` counts because this branch has an older run for each.
    `missing` says why another branch's rounds may be missing from `used`, and is
    empty when none are."""

    issue: str
    delivery: int
    used: int
    limit: int
    here: int
    matched: int
    unnamed: int
    head: str
    missing: str = ""

    @property
    def agent_can_read(self) -> bool:
        """Whether the count holds every round and each one records that this
        branch ran it. The count alone is a budget, and can't show that. Another
        branch's reports stay in its own folder, where `last_run_blocker` doesn't
        look, so the agent can't sign off on them. A round that records no branch may be
        another branch's, and nothing on disk shows which, so it isn't enough."""
        return self.here == self.used and not self.unnamed and not self.missing

    def line(self, group: str) -> str:
        where = f"rounds in delivery {self.delivery} of {self.issue}"
        ran = f"and {self.here} of them ran on this branch"
        if self.matched:
            # The user may sign off on this line, so it can't state a guess as a fact.
            why = (
                "1 doesn't record which branch ran it" if self.unnamed == 1
                else f"{self.unnamed} don't record which branch ran them"
            )
            ran = f"and at most {self.here} of them ran on this branch, since {why}"
        elif self.missing:
            ran += f", but rounds another branch ran may be missing, since {self.missing}"
        if self.used > self.limit:
            return f"{group} has used {self.used} {where}, more than the {self.limit} it allows, {ran}"
        return f"{group} has used {self.used} of {self.limit} {where}, {ran}"

    @property
    def choices(self) -> str:
        """The three decisions, each with its own command, since none of them
        stands in for another (`delivery-rounds-limit-agent-sign-off`)."""
        return "\n".join((
            "  Then ask which they want, and run it only once they say to:",
            "  More review of this work: wfctl review authorize rounds <count> "
            f'--delivery {self.delivery} --reason "<why>"',
            f'  A new delivery: wfctl review authorize delivery {self.delivery + 1} --reason "<why>"',
            f"  Accept the commits unreviewed: wfctl review sign-off --head {self.head[:7]}",
        ))


@dataclass(frozen=True)
class CountPlace:
    """Where a group at the cap stands on a branch with no delivery, as `CapPlace`
    says it for one with a delivery.

    `review start`, status, and the agent's sign-off all print `line` for a shared
    `WFCTL_STATE_DIR`, so none of them can leave out what another says. `used` can
    be more than `limit`, since the trunk can lower the cap after the rounds ran.
    `here` is how many of the rounds this branch has a record of. When that isn't
    every one, the line doesn't say they ran on this branch, since the user may
    sign off on it without knowing that another branch has findings.
    """

    used: int
    limit: int
    here: int
    since: str | None = None

    @property
    def agent_can_read(self) -> bool:
        """Whether this branch ran every round, for the reason `CapPlace` gives."""
        return self.here >= self.used

    def line(self, group: str) -> str:
        # The count starts again at a sign-off, so the line names it. Otherwise a
        # count that dropped from 3 to 0 would read as a reset nobody explained.
        where = " on this branch" if self.agent_can_read else ""
        if self.since:
            where = f" since the sign-off at {self.since[:7]}"
        ran = "" if self.agent_can_read else f", and this branch has a record of {self.here} of them"
        if self.used > self.limit:
            return (
                f"{group} has run {self.used} rounds{where}, "
                f"more than the {self.limit} review.rounds allows{ran}"
            )
        return (
            f"{group} has run {self.used} of {self.limit} rounds{where}, "
            f"the most review.rounds allows{ran}"
        )


class RoundCapReached(ReviewError):
    """A group has used the rounds `review.rounds` allows, and a commit is left
    that no sign-off covers.

    The first line follows the count and the cap, so a lowered cap and a cap of
    0 don't read as "run 4 of 3". A branch with a delivery gets `place`'s line, and
    a branch in a shared folder gets `shared`'s.

    `old` is the rounds among them that an older wfctl recorded without a
    branch. The caller prints where they are, since the branch may have run no
    review and the count alone would look wrong.
    """

    def __init__(
        self, group: str, rounds: int, cap: int, since: str | None = None,
        earlier: Mapping[str, int] | None = None, place: CapPlace | None = None,
        old: OldRounds | None = None, shared: CountPlace | None = None,
    ) -> None:
        self.place = place
        # The rounds among them that ran under each earlier name of the branch.
        self.earlier = earlier or {}
        self.group = group
        self.rounds = rounds
        self.cap = cap
        self.since = since
        self.old = old
        if cap == 0:
            message = f"review.rounds is 0, so {group} doesn't run on this branch"
        elif place is not None:
            message = place.line(group)
        else:
            message = (shared or CountPlace(rounds, cap, rounds, since)).line(group)
        super().__init__(message)


class RelayRefused(ReviewError):
    """A relay wfctl won't save. The message is the line the person reads."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(
    repo_root: Path,
    *args: str,
    timeout: float | None,
    answers: tuple[int, ...] = (0,),
    honor_grafts: bool = False,
    encoding: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git in `repo_root`. An exit code outside `answers` is an error.

    `merge-base --is-ancestor` and `show-ref --verify` exit 1 to say no, which
    is an answer rather than a failure, so their callers pass `(0, 1)`.

    `--no-replace-objects` because a replace ref made with `git replace
    --graft` rewrites a commit's parents, and `rev-list` then skips the commits
    it cut out, so a completed run would mark them reviewed unseen. A
    `.git/info/grafts` line does the same, and `--no-replace-objects` doesn't
    turn it off, so `GIT_GRAFT_FILE` points at a file that can't exist.
    `commit_range` refuses both before it lists anything, since a reviewer's
    git reads them, and these keep wfctl's own reads on the real objects.
    `honor_grafts` leaves the caller's `GIT_GRAFT_FILE` alone, for the one
    call that asks git which grafts file a reviewer's git reads.

    Output is decoded with the locale's encoding unless `encoding` names one.
    """
    env = dict(os.environ) if honor_grafts else {**os.environ, "GIT_GRAFT_FILE": _NO_GRAFTS}
    r = subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo_root, capture_output=True, text=True, encoding=encoding,
        timeout=timeout, env=env,
    )
    if r.returncode not in answers:
        detail = r.stderr.strip() or f"exit {r.returncode}"
        raise GitFailed(args, detail)
    return r


def git(
    repo_root: Path, *args: str, timeout: float | None, answers: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    """Run git the way the range rules do, for the other review modules.

    `_review_notes` reads and writes notes with it, so a note is read on the
    same objects, with replace refs and grafts turned off, as the commits it
    covers. An exit code outside `answers` raises `ReviewError`.
    """
    return _git(repo_root, *args, timeout=timeout, answers=answers)


# --- the commits a run covers ----------------------------------------------------


@dataclass(frozen=True)
class Range:
    """The commits a group hasn't reviewed, newest first, and the commit they
    follow."""

    base: str
    commits: tuple[str, ...]


def head_commit(repo_root: Path, timeout: float | None = None) -> str:
    return _git(repo_root, "rev-parse", "HEAD", timeout=timeout).stdout.strip()


def branch_tip_matching_origin(repo_root: Path, branch: str, timeout: float = 60) -> str:
    """The tip of the local `branch`, once it matches `origin/<branch>`.

    `review sign-off --branch` signs off on a branch it hasn't checked out,
    and CI reads the sign-off from a note on the commit the PR's head names.
    A local tip that differs from origin's would put the note on a commit CI
    never checks, so the check stays red with nothing on screen saying why.
    """
    local = f"refs/heads/{branch}"
    if not _has_ref(repo_root, local, timeout):
        raise ReviewError(f"there's no local branch named {branch}")
    remote = f"refs/remotes/origin/{branch}"
    _git(repo_root, "fetch", "-q", "origin", f"+{local}:{remote}", timeout=timeout)
    tip = _git(repo_root, "rev-parse", local, timeout=timeout).stdout.strip()
    there = _git(repo_root, "rev-parse", remote, timeout=timeout).stdout.strip()
    if tip != there:
        raise ReviewError(
            f"{branch} is at {tip[:7]} and origin/{branch} is at {there[:7]}. "
            "Push or pull until they match, so the sign-off lands on the commit CI checks."
        )
    return tip


_NAMED_HEAD = re.compile(r"[0-9a-f]{7,40}")


def named_head_refusal(named: str | None, head: str, command: str) -> str | None:
    """None when `--head` names `head`, otherwise the refusal to print.

    Claude Code's prompt shows only the command's text, and the commits a
    sign-off covers print after the user approves it. A sha in the text is the
    one place the prompt can show which commit the user is approving, and a
    commit the agent adds after that no longer matches. Only a literal sha
    counts, since `HEAD` or a branch name would follow the new commit.
    """
    again = f"{command} --head {head[:7]}"
    if named is None:
        return (
            f"✗ name the commit Claude Code's prompt approves: run `{again}`.\n"
            "  The commits it covers print only after the prompt, so the sha in the "
            "command is what the user sees."
        )
    named = named.strip().lower()
    if not _NAMED_HEAD.fullmatch(named):
        return f"✗ --head takes a commit sha of 7 to 40 hex characters, not {named!r}."
    if not head.startswith(named):
        return (
            f"✗ --head {named} isn't the commit being approved, which is {head[:7]}. "
            "Nothing written.\n"
            f"  Ask the user about {head[:7]}, then run `{again}`."
        )
    return None


def _has_ref(repo_root: Path, ref: str, timeout: float | None) -> bool:
    found = _git(
        repo_root, "show-ref", "--verify", "--quiet", ref, timeout=timeout, answers=(0, 1),
    )
    return found.returncode == 0


@dataclass(frozen=True)
class ReviewTrunk:
    """The trunk reviews measure against.

    `source` is the ref whose `wfctl.json` named it, such as `origin/main`, and
    None when the trunk came from the working tree's resolution instead.
    `warnings` are the lines `review start` prints before any outcome.
    """

    name: str
    source: str | None
    warnings: tuple[str, ...]


def _read_config_at(
    repo_root: Path, ref: str, timeout: float | None,
) -> tuple[dict[str, object] | None, str | None]:
    """`wfctl.json` as it is on `ref`, and why it couldn't be read.

    `(None, None)` means the ref has no such file. `ls-tree` answers that
    first, since telling "no such path" from another `git show` failure would
    otherwise mean matching stderr text, and that wording changes between git
    versions. A real git failure raises rather than reading as "no file".
    """
    listed = _git(
        repo_root, "ls-tree", "--name-only", ref, "--", _review_config.CONFIG_PATH,
        timeout=timeout,
    ).stdout.strip()
    if not listed:
        return None, None
    # UTF-8 rather than the locale's encoding, since Latin-1 decodes any byte
    # and a machine set to it would read a bad file without a warning. The
    # decode happens inside `subprocess.run`, so the error surfaces here rather
    # than in `json.loads`.
    try:
        text = _git(
            repo_root, "show", f"{ref}:{_review_config.CONFIG_PATH}",
            timeout=timeout, encoding="utf-8",
        ).stdout
    except UnicodeDecodeError:
        return None, "it isn't UTF-8"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"{e.msg} at line {e.lineno}"
    if not isinstance(data, dict):
        return None, "it isn't a JSON object"
    return data, None


def _origin_fetches_every_branch(repo_root: Path, timeout: float | None) -> tuple[bool, list[str]]:
    """Whether `origin` fetches every branch, and the sources it does fetch."""
    specs = _git(
        repo_root, "config", "--get-all", "remote.origin.fetch",
        timeout=timeout, answers=(0, 1),
    ).stdout.split()
    sources = [spec.removeprefix("+").split(":", 1)[0] for spec in specs]
    return any(source in _EVERY_BRANCH for source in sources), sources


def review_trunk(
    repo_root: Path, timeout: float | None = None, *, branch: str | None = None,
) -> ReviewTrunk:
    """The trunk reviews measure against, read from `wfctl.json` on the
    repository's default branch rather than the branch under review.

    The agent can edit the branch's own `trunk`, and `commit_range` leaves out
    every commit the trunk has, so a trunk the branch chose could hide its
    commits from the PR check and raise its own cap. The default branch is the
    one `origin/HEAD` names, which the agent can't push to
    (`review-round-cap`). A branch that names a different trunk gets a warning,
    and the review goes on against the default branch's.

    Without `origin/HEAD`, or when `origin` doesn't fetch every branch, there is
    no default branch to trust, so today's resolution applies and the working
    tree's `trunk` still decides. A working-tree trunk the clone lacks, or one
    that isn't a branch name, raises `NoTrunk`, which is what the guard's
    `_judge` does with it too.
    """
    name, problems = core.declared_trunk(repo_root)
    default = _git(
        repo_root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD",
        timeout=timeout, answers=(0, 1),
    ).stdout.strip()
    if not default or not _origin_fetches_every_branch(repo_root, timeout)[0]:
        trunk = core.trunk_branch(repo_root, timeout=timeout)
        if trunk is None:
            raise NoTrunk()
        return ReviewTrunk(trunk, None, ())

    short = default.removeprefix("origin/")
    if not _has_ref(repo_root, f"refs/remotes/{default}", timeout):
        raise ReviewError(
            f"origin/HEAD names {default}, which this clone doesn't have; "
            "run git remote set-head origin --auto"
        )
    where = f"wfctl.json on {default}"
    warnings: list[str] = []
    used = default
    data, reason = _read_config_at(repo_root, f"refs/remotes/{default}", timeout)
    if reason is not None:
        warnings.append(f"can't read wfctl.json on {default} ({reason}); wfctl reviews against {short}")
    elif data is not None and core.TRUNK_KEY in data:
        declared = data[core.TRUNK_KEY]
        if not isinstance(declared, str) or not declared.strip() or declared == "HEAD":
            warnings.append(f"trunk on {default} isn't a branch name; wfctl reviews against {short}")
        else:
            used = core.resolve_declared(repo_root, declared, timeout=timeout) or ""
            if not used:
                raise NoTrunk(
                    f"can't find the trunk branch {declared}; check trunk in {where}, "
                    "or run git fetch"
                )

    if problems:
        raise NoTrunk()
    if name is not None:
        if branch is not None and name == branch:
            raise ReviewError(
                f"the trunk branch is {name}, the branch under review; "
                f"check trunk in {_review_config.CONFIG_PATH}"
            )
        mine = core.resolve_declared(repo_root, name, timeout=timeout)
        if mine is None:
            raise NoTrunk()
        if mine.removeprefix("origin/") != used.removeprefix("origin/"):
            warnings.append(
                f"this branch sets trunk to {name}, but wfctl reads "
                f"{used.removeprefix('origin/')} from {default} until the change merges"
            )
    return ReviewTrunk(used, default, tuple(warnings))


def trunk_refs(
    repo_root: Path,
    timeout: float | None = None,
    *,
    branch: str | None = None,
    trunk: str | None = None,
) -> list[str]:
    """The trunk branch on `origin` and its local branch, each when it exists,
    by full ref name.

    The trunk comes from `review_trunk`: the default branch's `wfctl.json`, or
    today's resolution where the clone has no default branch to trust. A
    declared trunk decides only on that fallback path.

    The remote ref comes first because a person's local `main` usually trails
    it, and excluding only the local branch would list everything merged since
    as the branch's own work. The local one is added because a commit can reach
    the local `main` before it is pushed. `core.trunk_branch` names either
    one, since a remote added with `git remote add` has no `origin/HEAD` and
    the trunk then resolves to the local name, so both are looked up.

    Full names because git resolves a short `main` to a tag of that name before
    the branch, and a tag on one of the branch's own commits made that work read
    as already on the trunk. A trunk found under neither name raises `NoTrunk`
    for the same reason: a clone that fetched only the feature branch has no
    `main` branch, and `core.trunk_branch` then finds the tag.

    The trunk has to be a different branch from the one under review, since
    every commit on the trunk is left out of the range. `branch` is the branch
    under review, and the caller passes it because the merge gate judges other
    branches from the `main` checkout, where the checked-out branch is the
    trunk (`642-commit-range-takes-judged-branch.md`).

    A name check can't catch a clone made with `--single-branch --branch
    <feature>` after a rename or on a detached HEAD. In such a clone,
    `origin/HEAD` can only name the branch the clone took, so a trunk found
    through it is refused unless `origin` fetches every branch. A declared
    trunk is used either way (`642-origin-head-trusted-on-full-fetch.md`).

    `trunk` is the PR's base branch, which CI takes from GitHub's event. It
    replaces the lookup, since that reads the `trunk` key from the PR's own
    `wfctl.json`, and a PR naming its own branch there would pass with nothing
    reviewed. Only `origin/<trunk>` is used: CI has no local branch, and a
    local one elsewhere would be the stale copy the remote ref is first to
    avoid. The single-branch refusal is skipped, since it guards `origin/HEAD`
    and a named trunk never reads it (research R14).
    """
    if trunk is not None:
        if trunk == branch:
            raise ReviewError(f"the trunk branch is {trunk}, the branch under review")
        ref = f"refs/remotes/origin/{trunk}"
        if not _has_ref(repo_root, ref, timeout):
            raise NoRemoteTrunk(trunk)
        return [ref]
    found = review_trunk(repo_root, timeout, branch=branch)
    local = found.name.removeprefix("origin/")
    if branch is not None and local == branch:
        where = f"wfctl.json on {found.source}" if found.source else "wfctl.json"
        raise ReviewError(
            f"the trunk branch is {local}, the branch under review; check trunk in {where}"
        )
    if (
        found.source is None
        and found.name.startswith("origin/")
        and core.declared_trunk(repo_root)[0] is None
    ):
        _refuse_a_single_branch_clone(repo_root, local, timeout)
    refs = [
        ref for ref in (f"refs/remotes/origin/{local}", f"refs/heads/{local}")
        if _has_ref(repo_root, ref, timeout)
    ]
    if not refs:
        raise NoTrunk()
    return refs


def _trunk_config(
    repo_root: Path, timeout: float | None, branch: str | None, trunk: str | None = None,
) -> tuple[str, str, dict[str, object] | None, str | None]:
    """The short name of the trunk ref `trunk_refs` returns first, the full
    ref, and `wfctl.json` as it is there, with why it couldn't be read.

    That is the ref `commit_range` measures from, so the cap, the commands, and
    the commit range all come from the same trunk.
    """
    ref = trunk_refs(repo_root, timeout, branch=branch, trunk=trunk)[0]
    short = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
    data, reason = _read_config_at(repo_root, ref, timeout)
    return short, ref, data, reason


def trunk_config(
    repo_root: Path, timeout: float | None = None, *, branch: str | None = None,
) -> tuple[str, str, dict[str, object] | None, str | None]:
    """`_trunk_config` for a caller outside this module. `wfctl fault` reads
    its key from the same trunk the review reads, so both resolve it one way.
    The full ref goes with the short name, so a record names the commit the
    key was read from without rebuilding the ref.
    """
    return _trunk_config(repo_root, timeout, branch)


@dataclass(frozen=True)
class TrunkRounds:
    """The cap read from the trunk, the short name of the ref it was read from,
    and a warning when the trunk's value couldn't be used."""

    cap: int
    ref: str
    warning: str | None


def trunk_rounds(
    repo_root: Path,
    timeout: float | None = None,
    *,
    branch: str | None = None,
    trunk: str | None = None,
) -> TrunkRounds:
    """The round cap from `wfctl.json` on the trunk `trunk_refs` returns first.

    That is the ref `commit_range` measures from, so the cap and the commit
    range come from the same trunk. A trunk with no file, no `review` key, or no
    `rounds` key gets the default without a warning, since the repository never
    set one. A value that can't be used gets the default and a warning, since a
    refusal would stop every review in the repository until the trunk was fixed.
    """
    short, _, data, reason = _trunk_config(repo_root, timeout, branch, trunk)
    fallback = _review_config.DEFAULT_ROUNDS
    if reason is not None:
        return TrunkRounds(
            fallback, short,
            f"can't read wfctl.json on {short} ({reason}); wfctl uses the default of {fallback}",
        )
    if data is None or "review" not in data:
        return TrunkRounds(fallback, short, None)
    review = data["review"]
    if not isinstance(review, dict):
        return TrunkRounds(
            fallback, short,
            f"review on {short} isn't an object; wfctl uses the default of {fallback}",
        )
    cap, problem = _review_config.parse_rounds(review)
    if problem is not None:
        return TrunkRounds(
            fallback, short,
            f"review.rounds on {short} isn't a whole number of 0 or more; "
            f"wfctl uses the default of {fallback}",
        )
    return TrunkRounds(fallback if cap is None else cap, short, None)


@dataclass(frozen=True)
class TrunkSetting:
    """A key only the trunk can turn on, with what to say when the checkout
    can't be trusted to name the trunk. Each key has its own words, so a line
    about syncing reports never tells the user to file a finding."""

    key: str
    detached: str
    elsewhere: str


FILE_FINDINGS = TrunkSetting(
    core.SECURITY_FINDINGS_KEY,
    "HEAD is detached; check out a branch to file a security finding",
    "file security findings from another branch",
)
SYNC_FINDINGS = TrunkSetting(
    core.SYNC_FINDINGS_KEY,
    "HEAD is detached; check out a branch to sync review reports",
    "sync review reports from another branch",
)


@dataclass(frozen=True)
class TrunkAnswer:
    """What the trunk says about a setting. `reason` says why it isn't on."""

    state: Literal["on", "off", "invalid", "unreadable"]
    reason: str | None = None

    @property
    def allowed(self) -> bool:
        return self.state == "on"


NO_DEFAULT_BRANCH = (
    "no default branch on origin to read the setting from; "
    "run git remote set-head origin --auto"
)
NARROW_FETCH = (
    "origin doesn't fetch every branch, so its default branch can't be trusted; "
    "run git config remote.origin.fetch '+refs/heads/*:refs/remotes/origin/*' and git fetch"
)


def trunk_security_findings(repo_root: Path, timeout: float | None = None) -> TrunkAnswer:
    """Whether the trunk allows filing a security finding on the tracker
    (`security-findings-filing-opt-in`)."""
    return trunk_allows(repo_root, FILE_FINDINGS, timeout)


def trunk_allows(
    repo_root: Path, setting: TrunkSetting, timeout: float | None = None,
) -> TrunkAnswer:
    """`setting` from `wfctl.json` on the trunk, never the branch.

    The agent can edit the branch's copy, so a setting read there is one the
    agent could turn on for itself (`security-findings-filing-opt-in`, E1).
    Only `true` is on. A missing key or file and `false` are off, any other
    value is invalid, and a file or a trunk wfctl can't read is unreadable.

    It's unreadable when `review_trunk` has no `source`, unlike `trunk_rounds`,
    which falls back to a default. No source means the clone has no default
    branch on `origin`, or `origin` doesn't fetch every branch, so the trunk
    came from the working tree's resolution, and a branch can name its own
    trunk there. A refusal is the safe answer for a gate, where a default
    would be a guess. The two causes get their own message, since
    `set-head --auto` fixes only the first.

    It's never on when the trunk is the branch checked out, or on a detached
    HEAD, where there is no branch name to compare. Otherwise, `git remote
    set-head origin <branch>` after pushing the branch reads the branch's own
    setting (E4). The trunk's own checkout has the same shape, so it's refused
    too. It's also never on when origin's default branch is the branch checked
    out, whatever trunk that branch's `wfctl.json` declares: the agent wrote
    that file, so a `trunk` key there can name a local branch that turns the
    setting on, and the trunk check alone would pass. The branch comes from
    git, not `WFCTL_BRANCH`, because the agent sets that variable as easily as
    it runs `set-head`.

    In those checkouts it's off unless the trunk's copy says `true`. A caller
    that prints a line only when the setting can't be used then says nothing to
    a user who never turned it on.

    Nothing here uses the network. The store asks from a removal hook, and its
    output ends up in agent logs, so it can't start a download that asks for a
    login.
    """
    with core.offline_git():
        return _trunk_allows(repo_root, setting, timeout)


def _trunk_allows(
    repo_root: Path, setting: TrunkSetting, timeout: float | None,
) -> TrunkAnswer:
    try:
        branch = _git(
            repo_root, "branch", "--show-current", timeout=timeout,
        ).stdout.strip()
        if not branch:
            return _untrusted(repo_root, setting, setting.detached, timeout)
        found = review_trunk(repo_root, timeout, branch=branch)
        if found.source is None:
            fetches_all = _origin_fetches_every_branch(repo_root, timeout)[0]
            return TrunkAnswer("unreadable", NO_DEFAULT_BRANCH if fetches_all else NARROW_FETCH)
        if found.name.removeprefix("origin/") == branch:
            return _untrusted(
                repo_root, setting,
                f"the trunk, {branch}, is the branch checked out; {setting.elsewhere}", timeout,
            )
        if found.source.removeprefix("origin/") == branch:
            return _untrusted(
                repo_root, setting,
                f"origin's default branch, {branch}, is the branch checked out; {setting.elsewhere}",
                timeout,
            )
        short, _, data, reason = _trunk_config(repo_root, timeout, branch)
    except GitFailed as e:
        if e.needs_download:
            return TrunkAnswer(
                "unreadable",
                f"this clone hasn't downloaded the trunk's {_review_config.CONFIG_PATH}, and wfctl "
                f"doesn't download it here, so run {_in_the_project(e.command)}",
            )
        return _no_answer("failed", e.command)
    except subprocess.TimeoutExpired as e:
        command = tuple(a for a in e.cmd[1:] if a != "--no-replace-objects")
        return _no_answer(f"took longer than {e.timeout:g}s", command)
    except (ReviewError, subprocess.SubprocessError, OSError) as e:
        return TrunkAnswer("unreadable", str(e) or type(e).__name__)
    key = setting.key
    if reason is not None:
        return TrunkAnswer(
            "unreadable", f"can't read {_review_config.CONFIG_PATH} on {short} ({reason})",
        )
    value = False if data is None else data.get(key, False)
    if not isinstance(value, bool):
        return TrunkAnswer("invalid", f"{key} on {short} must be true or false")
    return TrunkAnswer("on") if value else TrunkAnswer("off", f"{key} isn't true on {short}")


def _in_the_project(command: tuple[str, ...]) -> str:
    """`command` as the user can paste it. A branch name can hold `$(...)`, so
    each argument is quoted for the shell."""
    return f"`git {shlex.join(command)}` in the project from your own terminal"


def _no_answer(what: str, command: tuple[str, ...]) -> TrunkAnswer:
    """The answer when a git call gave none. It names the call that failed, since
    another one can succeed and show the user nothing."""
    step = next((a for a in command if not a.startswith("-")), "command")
    return TrunkAnswer(
        "unreadable",
        f"git couldn't read the trunk's {_review_config.CONFIG_PATH} (`git {step}` {what}). "
        f"To look for the cause, run {_in_the_project(command)}",
    )


def _untrusted(
    repo_root: Path, setting: TrunkSetting, reason: str, timeout: float | None,
) -> TrunkAnswer:
    """The answer for a checkout that can't be trusted to name the trunk."""
    try:
        data = _trunk_config(repo_root, timeout, None)[2]
    except (ReviewError, subprocess.SubprocessError, OSError):
        data = None
    asked = data is not None and data.get(setting.key) is True
    return TrunkAnswer("unreadable" if asked else "off", reason)


@dataclass(frozen=True)
class TrunkCommands:
    """The reviewer commands read from the trunk, and the short name of the
    ref they were read from."""

    commands: dict[str, str]
    ref: str


def trunk_commands(
    repo_root: Path, timeout: float | None = None, *, branch: str | None = None,
) -> TrunkCommands:
    """`review.commands` from `wfctl.json` on the trunk `trunk_rounds` reads.

    The review skill runs these commands, so the branch under review, which
    the agent writes, can't choose them (`review-commands-from-trunk`). A trunk
    with no file, no `review` key, or no `commands` key has no commands.

    A file that can't be used raises rather than falling back the way
    `trunk_rounds` does. `review start` never gets here with one, since the
    group check reads the same file first and refuses it. A caller that skips
    that check would otherwise get `{}`, which reads as a trunk that set no
    commands and leaves every reviewer on another model out without saying
    why.
    """
    short, _, data, reason = _trunk_config(repo_root, timeout, branch)
    where = f"{_review_config.CONFIG_PATH} on {short}"
    if reason is not None:
        raise ReviewError(f"can't read {where} ({reason})")
    if data is None or "review" not in data:
        return TrunkCommands({}, short)
    review = data["review"]
    if not isinstance(review, dict):
        raise ReviewError(f"review in {where} isn't an object")
    commands, problems = _review_config.parse_commands(review)
    if commands is None:
        raise ReviewError(f"{where}: {problems[0]}")
    return TrunkCommands(commands, short)


def command_differences(
    branch: Mapping[str, str], trunk: Mapping[str, str], ref: str,
) -> list[str]:
    """One warning per model whose command differs between the branch's
    `review.commands` and the trunk's, sorted by model.

    The branch's keys are printed in the output the coordinating agent reads,
    and `parse_commands` checks only the values. A key that isn't a plain name
    is quoted with `repr`, so a key holding a newline can't print a line that
    reads as a roster entry.
    """
    lines = []
    for model in sorted(set(branch) | set(trunk)):
        mine, theirs = branch.get(model), trunk.get(model)
        if mine == theirs:
            continue
        name = model if _review_config.PLAIN_NAME.fullmatch(model) else repr(model)
        if mine is None:
            lines.append(
                f"this branch sets no command for {name}, but wfctl runs "
                f"`{theirs}` from {ref} until the change merges"
            )
        elif theirs is None:
            lines.append(
                f"this branch sets review.commands.{name} to `{mine}`, but {ref} "
                f"sets no command for {name}, so its reviewers are left out until "
                "the change merges"
            )
        else:
            lines.append(
                f"this branch sets review.commands.{name} to `{mine}`, but wfctl "
                f"runs `{theirs}` from {ref} until the change merges"
            )
    return lines


def _refuse_a_single_branch_clone(repo_root: Path, trunk: str, timeout: float | None) -> None:
    """Raise when `origin` fetches only some branches, so `origin/HEAD` can
    name the branch under review rather than the trunk."""
    every, sources = _origin_fetches_every_branch(repo_root, timeout)
    if every:
        return
    fetched = ", ".join(s.removeprefix("refs/heads/") for s in sources)
    what = f"only {fetched}" if fetched else "no branch"
    raise ReviewError(
        f"this clone fetches {what} from origin, so wfctl can't tell whether "
        f"{trunk} is the trunk; run git remote set-branches --add origin <trunk> and "
        "git fetch, then set trunk in wfctl.json"
    )


def branch_commits(
    repo_root: Path, head: str, refs: Sequence[str], timeout: float | None = None,
) -> list[str]:
    """The commits `head` reaches and none of the trunk `refs` do, newest
    first in topological order. These are the branch's own commits, the only
    ones whose review notes the CI check reads (research R3)."""
    return _git(
        repo_root, "rev-list", "--topo-order", head, "--not", *refs, "--", timeout=timeout,
    ).stdout.split()


def is_commit(repo_root: Path, sha: str, timeout: float | None) -> bool:
    """Whether this repository has the commit. One it has never seen is no
    ancestor of anything, and asking `merge-base` about it is an error rather
    than a no."""
    r = _git(
        repo_root, "cat-file", "-e", f"{sha}^{{commit}}", timeout=timeout, answers=(0, 1, 128),
    )
    return r.returncode == 0


def present_tips(
    repo_root: Path, tips: Sequence[str], timeout: float | None = None,
) -> list[str]:
    """The signed-off commits this repository still has, to pass to
    `is_under`.

    A tip this repository doesn't have covers nothing, since a sign-off can
    outlive a rebase and `git gc`, and asking `merge-base` about it is an
    error rather than a no. Every caller checks many commits against the same
    tips, so the filter runs once here rather than once per commit.
    """
    return [t for t in tips if is_commit(repo_root, t, timeout)]


def is_under(
    repo_root: Path, sha: str, present: Sequence[str], timeout: float | None = None,
) -> bool:
    """Whether `sha` is one of the `present_tips` or an ancestor of one, the
    way a sign-off covers a commit."""
    return any(sha == t or _is_ancestor(repo_root, sha, t, timeout) for t in present)


def _is_ancestor(repo_root: Path, older: str, newer: str, timeout: float | None) -> bool:
    r = _git(
        repo_root, "merge-base", "--is-ancestor", older, newer,
        timeout=timeout, answers=(0, 1),
    )
    return r.returncode == 0


def newer_than_rules(
    repo_root: Path, head: str, rules_commit: str, default_branch: str,
) -> tuple[str | None, str]:
    """Return the first `default_branch` commit in `head` that the rules
    commit doesn't contain, or None, and the rules commit's full sha.

    Every merge base is checked, since a head carrying a branch the default
    branch later merged has two, and plain `merge-base` prints only one.
    """
    missing = ReviewError(f"the review rules commit {rules_commit} isn't in this checkout")
    if not rules_commit:
        raise missing
    found = _git(
        repo_root, "rev-parse", "--verify", "--quiet", "--end-of-options",
        f"{rules_commit}^{{commit}}", timeout=None, answers=(0, 1, 128),
    )
    if found.returncode != 0:
        raise missing
    rules = found.stdout.strip()
    ref = f"refs/remotes/origin/{default_branch}"
    if not default_branch or not _has_ref(repo_root, ref, None):
        raise NoRemoteTrunk(default_branch)
    bases = _git(repo_root, "merge-base", "--all", head, ref, timeout=None, answers=(0, 1))
    if not bases.stdout.strip():
        raise ReviewError(f"this PR shares no commit with origin/{default_branch}")
    newer = next(
        (b for b in bases.stdout.split() if not _is_ancestor(repo_root, b, rules, None)),
        None,
    )
    return newer, rules


def commit_range(
    repo_root: Path,
    head: str,
    last_reviewed: str | None,
    timeout: float | None = None,
    *,
    branch: str | None = None,
    trunk: str | None = None,
) -> Range:
    """The commits a group hasn't reviewed at `head` (research.md R3).

    The range starts at the last reviewed commit when it is an ancestor of the
    head, and at the merge base with the trunk otherwise. A rebase leaves the
    last reviewed commit off the branch, and starting there would list commits
    from a history the branch no longer has. Falling back costs one larger
    review and lets nothing through.

    A head that is the last reviewed commit, or one of its ancestors, has
    nothing to review. That happens when reviewed commits aren't pushed yet and
    a merge is judged at the pushed head, and every ancestor of a reviewed
    commit was covered by an earlier complete run.

    `--not` drops every commit that came in from the trunk, and a merge is
    dropped only when git would have made it on its own, so merging `main`
    doesn't force a round. A conflict resolution exists only in the merge
    commit, and dropping every merge would leave it unreviewed. Each merge in
    the range costs up to three more git calls, each under the same timeout.

    The arguments end with `--`, since git otherwise reads a bare `main` as a
    path when one exists and refuses the range as ambiguous.

    A shallow clone is refused. `rev-list` can't list commits past the cut, so
    a completed run would mark them reviewed unseen. A merge whose parents'
    nearest shared commit was cut is also redone against an older base, which
    can match a merge that kept a file `main` deleted.

    `branch` is the branch under review, and `trunk_refs` refuses a trunk of
    the same name. A caller that leaves it out gets no such check. `trunk`
    names the trunk outright, as `trunk_refs` describes.
    """
    _refuse_unreliable_history(repo_root, timeout)
    refs = trunk_refs(repo_root, timeout, branch=branch, trunk=trunk)
    base = None
    if last_reviewed is not None and is_commit(repo_root, last_reviewed, timeout):
        if _is_ancestor(repo_root, head, last_reviewed, timeout):
            return Range(last_reviewed, ())
        if _is_ancestor(repo_root, last_reviewed, head, timeout):
            base = last_reviewed
    if base is None:
        base = _git(repo_root, "merge-base", head, refs[0], timeout=timeout).stdout.strip()
    listed = _git(
        repo_root, "rev-list", "--parents", f"{base}..{head}", "--not", *refs, "--",
        timeout=timeout,
    ).stdout.splitlines()
    commits = []
    for line in listed:
        sha, *parents = line.split()
        if len(parents) < 2 or _has_own_edits(repo_root, sha, parents, timeout):
            commits.append(sha)
    return Range(base, tuple(commits))


def _refuse_unreliable_history(repo_root: Path, timeout: float | None) -> None:
    """Raise when git can't list every commit on the branch, or can show a
    reviewer other content than a commit holds.

    Every reader that decides what a group reviewed runs this first, so a
    reader that lists commits its own way can't drop the refusals.
    """
    shallow = _git(repo_root, "rev-parse", "--is-shallow-repository", timeout=timeout)
    if shallow.stdout.strip() == "true":
        raise ShallowClone()
    _refuse_rewritten_history(repo_root, timeout)


def _refuse_rewritten_history(repo_root: Path, timeout: float | None) -> None:
    """Raise when a replace ref or a grafts file can change what a reviewer
    reads.

    wfctl lists commits with both turned off, and each reviewer reads a listed
    commit with plain `git show`, which honors both. A replaced commit, tree,
    or file shows other content. A graft onto a parent with the commit's own
    tree shows an empty diff, and one that cuts commits out shows them all as
    one diff. Any of these leaves the real change unread, so any replace ref or
    grafts file is refused rather than judged one at a time
    (`642-range-refuses-replace-refs-and-grafts.md`).

    `git replace -l` lists the namespace the reviewer's git reads, which
    `GIT_REPLACE_REF_BASE` can move. Every name counts, since git honors more
    than a bare object id: it reads the part after the last `/`, in either
    case, and ignores what follows the id. The remedy deletes each ref by its
    full name, which `git replace -d` can't reach for every name, and quotes
    it, since a ref name can hold characters a shell reads. It runs one
    `update-ref -d` per ref, because that command reads a second name as the
    value the first must hold, and passes `--no-deref`, because a symbolic
    replace ref would otherwise take its target branch with it. An empty base
    makes every ref in the repository a replace ref, so its remedy clears the
    variable rather than deleting branches.

    `--git-path info/grafts` names the file `GIT_GRAFT_FILE` points at,
    resolved from the top of the worktree the way git resolves it, or
    `info/grafts` in the common directory. An empty `GIT_GRAFT_FILE` reads no
    grafts file, and `--git-path` refuses it.
    """
    replaced = _git(repo_root, "replace", "-l", timeout=timeout).stdout.split()
    if replaced:
        base = os.environ.get("GIT_REPLACE_REF_BASE", "refs/replace/")
        remedy = "unset GIT_REPLACE_REF_BASE" if not base else " && ".join(
            f"git update-ref --no-deref -d {shlex.quote(base + name)}" for name in replaced
        )
        raise ReviewError(
            f"this repository has replace refs, so a reviewer's git show reads content other "
            f"than the commit's; remove each with {remedy}"
        )
    named = os.environ.get("GIT_GRAFT_FILE")
    if named == "":
        return
    # Only git's own line ending comes off, since a path can end in a space.
    grafts = Path(_git(
        repo_root, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts",
        timeout=timeout, honor_grafts=True,
    ).stdout.removesuffix("\n"))
    # Bytes, since git reads the file as bytes and any content at all refuses.
    try:
        content = grafts.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as e:
        raise ReviewError(f"can't read {grafts}: {e}") from e
    if content:
        remedy = "unset GIT_GRAFT_FILE" if named else f"delete {grafts}"
        raise ReviewError(
            f"{grafts} grafts commits onto other parents, so a reviewer's git show reads "
            f"changes other than the commit's own; {remedy}"
        )


def _has_own_edits(
    repo_root: Path, merge: str, parents: list[str], timeout: float | None,
) -> bool:
    """Whether a merge differs from the one git makes from its parents unaided.

    `merge-tree` redoes the merge and exits 1 on a conflict, so any conflict
    counts, whichever side the person kept. A clean redo whose tree differs
    from the merge's own is a merge someone edited, `-s ours` included, which
    drops the trunk's changes without a conflict. `diff-tree --cc` answered
    this before and got both wrong: a conflict resolved by keeping one side
    printed nothing, and a clean merge of nearby lines printed a hunk.

    A merge with more than two parents has no single redo to compare against,
    so it stays in the range.

    A merge whose parents share no commit, such as a merged orphan branch,
    stays in the range too. `merge-tree` refuses to redo such a merge, and
    `--allow-unrelated-histories` would redo it against an empty base instead,
    which can't show that the merge kept a file one side deleted.
    """
    if len(parents) != 2:
        return True
    shared = _git(repo_root, "merge-base", *parents, timeout=timeout, answers=(0, 1))
    if shared.returncode == 1:
        return True
    redone = _git(
        repo_root, "merge-tree", "--write-tree", *parents, timeout=timeout, answers=(0, 1),
    )
    if redone.returncode == 1:
        return True
    own = _git(repo_root, "rev-parse", f"{merge}^{{tree}}", timeout=timeout).stdout.strip()
    return redone.stdout.split("\n", 1)[0].strip() != own


# --- records ---------------------------------------------------------------------


def _read_json(path: Path) -> dict[str, object]:
    """A record wfctl wrote, or a `ReviewError` naming the file.

    A half-written or hand-edited record is an error rather than a missing one.
    Read as missing, a broken `last-reviewed.json` would restart the range at
    the merge base and look like a reset nobody asked for.
    """
    try:
        data = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ReviewError(f"can't read {path}: {e}") from e
    if not isinstance(data, dict):
        raise ReviewError(f"can't read {path}: not a JSON object")
    return data


def last_reviewed(agent_dir: Path, group: str) -> str | None:
    """The group's last reviewed commit, or None when no run has completed."""
    path = last_reviewed_path(agent_dir, group)
    if not path.exists():
        return None
    sha = _read_json(path).get("sha")
    if not isinstance(sha, str) or not sha:
        raise ReviewError(f"can't read {path}: no sha")
    return sha


@dataclass(frozen=True)
class Run:
    """One run's record, with the folders it was read with, so a reader of its
    reports looks where `run.json` was found and can't name a second place."""

    folders: ReviewFolders
    group: str
    number: int
    record: dict[str, object]

    def find(self, name: str) -> Path | None:
        """The run's report or built file called `name`, or None."""
        return self.folders.find(self.group, self.number, name)

    def new_file(self, name: str) -> Path:
        """Where the run's report or built file called `name` is written."""
        return self.folders.new_file(self.group, self.number, name)

    @property
    def head(self) -> str:
        return str(self.record["head"])

    @property
    def reviewers(self) -> list[dict[str, str]]:
        found = self.record.get("reviewers")
        return [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []


def runs_started(agent_dir: Path, group: str) -> int:
    """How many runs `group` has started on this branch, finished or not.

    The round cap limits starts. A run that got no reports still cost a round,
    and counting only complete runs would let an agent start runs without ever
    reaching the cap. Derived from the run folders on every call and stored
    nowhere (`review-round-count`).
    """
    return len(run_numbers(agent_dir, group))


def _tally_dir(rounds_dir: Path, group: str) -> Path:
    return rounds_dir / "rounds" / group


def rounds_tallied(rounds_dir: Path, group: str) -> int:
    """How many rounds `group` has started on the issue, across every branch
    that named it.

    One folder per round, written by `start`, or by a sign-off or a new delivery
    for runs the tally lacks (`bring_tally_to_counts`). This is the only review
    state shared between branches: a rename leaves the branch's own run records
    behind, and the tally is what still shows the rounds already used
    (`review-round-issue-key`). It holds no commit, so it says nothing about
    what a branch has reviewed.
    """
    tally = _tally_dir(rounds_dir, group)
    if not tally.is_dir():
        return 0
    return sum(1 for p in tally.iterdir() if p.name.isdigit())


@dataclass(frozen=True)
class OldRounds:
    """Rounds recorded by an older wfctl, which name no branch, and the folder
    that holds them."""

    count: int
    path: Path


def _old_rounds(group: str) -> OldRounds | None:
    """The rounds an older wfctl recorded for `group` in a shared
    `WFCTL_STATE_DIR`, or None when there are none.

    They can be in the tally or in the run records, depending on the version
    that wrote them, so the larger count applies.
    """
    old = core.unattributed_state_dir()
    if old is None:
        return None
    found = max(
        OldRounds(rounds_tallied(old, group), _tally_dir(old, group)),
        OldRounds(runs_started(old, group), runs_dir(old, group)),
        key=lambda rounds: rounds.count,
    )
    return found if found.count else None


def _rounds_used(agent_dir: Path, rounds_dir: Path, group: str) -> int:
    """Every round `group` has started, on this branch or on the issue.

    The largest of three counts. A rename leaves the branch's runs behind, and
    only the tally still shows them. Old rounds in a shared folder name no
    branch, so every issue starts from them, or an upgrade would give back
    rounds already used (`state-folder-per-branch`).
    """
    old = _old_rounds(group)
    return max(
        runs_started(agent_dir, group), rounds_tallied(rounds_dir, group),
        old.count if old else 0,
    )


def _old_rounds_in_window(recorded: Mapping[str, int] | None, group: str) -> OldRounds | None:
    """The old rounds of `group` past the count the latest sign-off saved, or
    None when there are none."""
    old = _old_rounds(group)
    left = old.count - (recorded or {}).get(group, 0) if old else 0
    return replace(old, count=left) if old and left > 0 else None


def old_rounds_reach_cap(
    agent_dir: Path, group: str, branch_id: str | None, cap: int,
) -> bool:
    """Whether `group`'s old rounds since the user's last sign-off reach the cap
    without any of this branch's own.

    The agent's sign-off refuses then. The old rounds reviewed some other
    branch, so signing off would cover commits no reviewer read. The count is
    the old folder's and not the tally's, since the tally is raised to include
    old rounds and can't show which ones they were.
    """
    old = _old_rounds_in_window(signed_off_rounds(agent_dir, branch_id), group)
    return old is not None and old.count >= cap


def bring_tally_up(rounds_dir: Path, group: str, used: int) -> int:
    """Add the folders the tally lacks for `used` rounds, and return its count.

    A branch whose runs were recorded before the tally existed has a larger
    count than the tally holds, and adding one round to the smaller number would
    let a rename lower it.
    """
    tally = _tally_dir(rounds_dir, group)
    tally.mkdir(parents=True, exist_ok=True)
    number = rounds_tallied(rounds_dir, group)
    for owed in range(number + 1, used + 1):
        (tally / f"{owed:03d}").mkdir(exist_ok=True)
    return max(number, used)


def _tally_round(
    rounds_dir: Path, group: str, used: int, branch: str | None = None,
    delivery: _deliveries.Delivery | None = None,
) -> Path:
    """Record one more round, where `used` is the rounds already counted, and
    return its folder.

    The round names its branch before it takes a number, so no start can count
    a round and leave it unnamed. Without the name, a start that stopped before
    saving its run lost the round to a rename onto another issue (#1272).
    """
    tally = _tally_dir(rounds_dir, group)
    number = bring_tally_up(rounds_dir, group, used)
    staging = None
    if branch is not None:
        # No digits-only name, so nothing counts it until it's renamed.
        staging = tally / f".new-{os.getpid()}-{uuid.uuid4().hex}"
        staging.mkdir()
    try:
        if staging is not None and branch is not None:
            _deliveries.name_round(staging, delivery, branch)
        # A collision means another branch took that number, so this one takes
        # the next and still adds its own round.
        while True:
            number += 1
            path = tally / f"{number:03d}"
            if path.exists():
                continue
            try:
                if staging is None:
                    path.mkdir()
                else:
                    staging.rename(path)
                return path
            except OSError:
                if not path.exists():
                    raise
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def latest_run(folders: ReviewFolders, group: str) -> Run | None:
    """The highest-numbered run of `group`, or None when it has never started.

    `check` and `relay` act on this run only. An earlier run that never
    completed stays on disk for reading, and its reports never count toward a
    later one.

    A folder with no `run.json` is a start that was interrupted, or one still
    writing, and is passed over. Read as the latest run, it would fail every
    `start`, `check` and `relay` on the group until someone deleted it.
    """
    numbers = run_numbers(folders.state, group)
    return run_at(folders, group, numbers[-1]) if numbers else None


def run_at(folders: ReviewFolders, group: str, number: int) -> Run | None:
    """Run `number` of `group`, or None when it has no folder."""
    if number not in run_numbers(folders.state, group):
        return None
    path = folders.run_file(group, number)
    record = _read_json(path)
    if not isinstance(record.get("head"), str):
        raise ReviewError(f"can't read {path}: no head")
    return Run(folders, group, number, record)


def earlier_runs(folders: ReviewFolders, group: str) -> list[EarlierRun]:
    """Every run of `group` on this branch, lowest first, for the brief.

    Lenient where `latest_run` is strict. The brief refuses nothing
    (`review-brief-from-records`), so a record that won't parse, or parses to
    the wrong shape, reads as unreadable rather than stopping the start.
    `start` still reads the latest run through `latest_run`, since it numbers
    the next run from it, and that refusal stays.
    """
    found: list[EarlierRun] = []
    for number in run_numbers(folders.state, group):
        try:
            record = _read_json(folders.run_file(group, number))
        # Any failure, not a list of types. `_read_json` names the ones it
        # expects, and the parser raises others past its own limits.
        except Exception:
            found.append(EarlierRun(number, False))
            continue
        commits, reviewers = record.get("commits"), record.get("reviewers")
        if (
            not isinstance(commits, list) or not all(isinstance(c, str) for c in commits)
            or not isinstance(reviewers, list) or not all(isinstance(r, dict) for r in reviewers)
        ):
            found.append(EarlierRun(number, False))
            continue
        expected = tuple(
            r["id"] for r in reviewers
            if isinstance(r.get("id"), str) and r.get("state", "expected") == "expected"
        )
        found.append(EarlierRun(
            number, True, len(commits), expected, bool(record.get("completed_at")),
        ))
    return found


def _with_findings(
    runs: list[EarlierRun], group: str, reader: FindingReader | None,
) -> list[EarlierRun]:
    """`runs` with each readable run's findings from `reader`.

    A reader that raises costs that run's findings and never the start, since
    the brief is context and refuses nothing (FR-011). Nothing is known about
    an unreadable run, its findings included.
    """
    if reader is None:
        return runs
    out: list[EarlierRun] = []
    for run in runs:
        found = None
        if run.readable:
            try:
                found = reader(group, run.number)
            except Exception:
                found = None
        out.append(replace(run, findings=found))
    return out


def _rewritten(
    repo_root: Path, runs: Sequence[EarlierRun], commits: Sequence[str], head: str,
    timeout: float | None,
) -> frozenset[str]:
    """The correcting commits that are no longer on the branch.

    A rebase or an amend drops the commit that corrected a finding, and the
    finding still stands as recorded, so the brief lists it and marks the
    commit rewritten rather than leaving it off (FR-014, R-006). A commit this
    repository never saw is rewritten too, and so is a value that isn't a
    commit id at all.
    """
    # A value that isn't a commit id never reaches git, and the brief reads it
    # as rewritten without asking (`is_commit_id`). A full or abbreviated id of
    # a commit in this run is in this run, and needs no answer either.
    named = {
        ref for f in recorded_findings(runs) for ref in f.corrected_by
        if is_commit_id(ref) and not any(c.startswith(ref) for c in commits)
    }
    return frozenset(
        ref for ref in named
        if not (is_commit(repo_root, ref, timeout) and _is_ancestor(repo_root, ref, head, timeout))
    )


def reviewed_commits(agent_dir: Path, group: str) -> frozenset[str]:
    """Every commit a completed run of `group` listed, across all its runs.

    All of them rather than the latest run's, because a note that wasn't
    written leaves CI counting from an earlier commit than the state
    directory does, and the commits in between were reviewed by an earlier
    run.
    """
    found: set[str] = set()
    for number in run_numbers(agent_dir, group):
        record = _read_json(run_file_path(agent_dir, group, number))
        commits = record.get("commits")
        if record.get("completed_at") and isinstance(commits, list):
            found.update(c for c in commits if isinstance(c, str))
    return frozenset(found)


# --- start -----------------------------------------------------------------------


@dataclass(frozen=True)
class Started:
    """What `review start` did. `run` is None when the group was up to date."""

    group: str
    base: str
    head: str
    commits: tuple[str, ...]
    run: Run | None
    reviewers: tuple[dict[str, str], ...]
    # Each model that can't run, with the reason, in the order the group lists it.
    unavailable: dict[str, str]
    # Rounds the group had started in its window before this call, so a header
    # reads `rounds + 1`. The window starts at the latest sign-off.
    rounds: int
    # The rounds the window allows, which is the cap plus what the user added.
    limit: int
    # The open delivery's number, or None for a branch with no deliveries.
    delivery: int | None
    # The sign-offs that cover the range when the group was at its cap and no
    # run was written, otherwise empty. One when a single sign-off covers every
    # commit, and every tip it took when only a merge of their lines does.
    sign_off: tuple[str, ...]
    # The sign-off the window starts at, or None when the window is the whole
    # branch: no sign-off, or one an older wfctl wrote with no round counts.
    since: str | None = None
    # The brief written into the run's folder, or None for a group's first run
    # and for a call that wrote no run.
    brief: Brief | None = None

    @property
    def expected(self) -> list[str]:
        return [r["id"] for r in self.reviewers if r["state"] == "expected"]


def _availability(
    reviewers: Sequence[Reviewer],
    which: Callable[[str], str | None],
    commands_ref: str | None = None,
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Each reviewer as `run.json` records it, and why each missing model can't run.

    wfctl looks a model's command up on `PATH` itself, so the coordinator can't
    simply declare a reviewer unavailable. The lookup runs on the agent's
    `PATH`, which the agent can change, so this is visible rather than
    enforced: the roster and the `⚠` line both name a model left out
    (research.md R7).

    A model other than Claude with no command can't be started either. That
    happens when the trunk sets no command for a model the branch's group
    lists, and `commands_ref` names the trunk in the reason.
    """
    where = (
        f"{_review_config.CONFIG_PATH} on {commands_ref}" if commands_ref
        else "review.commands"
    )
    unavailable: dict[str, str] = {}
    entries: list[dict[str, str]] = []
    for r in reviewers:
        entry = {"id": r.id, "model": r.model, "state": "expected"}
        if r.requested_model:
            entry["requested_model"] = r.requested_model
        if r.command is None and r.model != _review_config.CLAUDE:
            unavailable.setdefault(r.model, f"no command in {where}")
            entry["state"] = "unavailable"
            entry["reason"] = unavailable[r.model]
        elif r.command is not None:
            entry["command"] = r.command
            if r.model not in unavailable:
                # `_review_config._commands` refuses a command `shlex` can't
                # split, on the trunk's copy and the branch's alike.
                program = (shlex.split(r.command) or [""])[0]
                if not program or which(program) is None:
                    unavailable[r.model] = f"`{program}` not found on PATH"
            if r.model in unavailable:
                entry["state"] = "unavailable"
                entry["reason"] = unavailable[r.model]
        entries.append(entry)
    return entries, unavailable


@contextmanager
def _start_lock(agent_dir: Path, group: str) -> Iterator[None]:
    """Hold `start.lock` in the group's folder while a start counts its runs
    and writes the next one.

    Without it, two starts with one round left both read the same count and
    both pass the cap, and the folder loop then gives them separate runs. With
    it, the second start counts the first one's run and is refused.

    `fcntl.flock` for the reason `_spec_store._lock` gives: the OS drops the
    lock when the process exits, so a killed start leaves nothing to delete.
    The wait has no timeout, since the holder only reads folders and writes one
    file.
    """
    # Imported here because `fcntl` is POSIX only, so the other review commands
    # still load where it is missing.
    import fcntl

    path = start_lock_path(agent_dir, group)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        # Closing the descriptor is what releases the lock.
        os.close(fd)


def round_lock(
    agent_dir: Path, rounds_dir: Path, issue: _deliveries.Issue | None,
) -> AbstractContextManager[None]:
    """Hold the lock on the folder that counts the issue's rounds, so two branches
    on one issue take turns.

    A shared `WFCTL_STATE_DIR` keeps no delivery record, so `issue` is None there,
    while its branches still share one count. A lock taken only with an issue let
    two of them both start the last round. A branch that names no issue counts in
    its own folder, where `_start_lock` is enough.
    """
    if issue is not None:
        return _deliveries.issue_lock(issue)
    return nullcontext() if rounds_dir == agent_dir else _deliveries.folder_lock(rounds_dir)


def _naming(branch: str | None) -> dict[str, str]:
    """The `branch` field of an event, left out when the caller gave none.

    A branch's log can be moved, such as out of a folder several branches once
    shared, and the field is then all that says whose the event is.
    """
    return {"branch": branch} if branch else {}


def start(
    repo_root: Path,
    folders: ReviewFolders,
    group: Group,
    *,
    timeout: float | None = None,
    which: Callable[[str], str | None] | None = None,
    branch: str | None = None,
    cap: int,
    rounds_dir: Path | None = None,
    commands_ref: str | None = None,
    groups: Sequence[Group] = (),
    notes: dict[str, object] | None = None,
    overrides: Sequence[str] = (),
    findings: FindingReader | None = None,
) -> Started:
    """Write the next run record for `group`, or nothing when it's up to date.

    `groups` is every group the branch reviews. When one of them is first and
    `unreviewed` still lists it, any other group raises `FirstGroupPending`.
    That comes before the round cap, so a group at its cap is told to wait
    for the first group rather than to ask for a sign-off covering every
    group. It asks `unreviewed` rather than repeating the rule, so it lifts
    exactly when the guard stops listing the first group (research R-004).

    A run is never started with no commits, since there's nothing to review and
    a record would read as a review waiting on reports. A run where no reviewer
    can run is still written, and `check` never completes it.

    A group that has started `cap` rounds since the latest sign-off gets
    another only through the next sign-off, which gives it `cap` rounds again.
    When the sign-offs on record cover every commit left, nothing is written
    and `Started.sign_off` names them. Otherwise this raises `RoundCapReached`.
    The range comes first, so a group with nothing left to review is up to
    date rather than refused.

    `cap` has no default, so a caller can't skip it without saying so.

    The rounds a group has used are counted in `rounds_dir`, which is shared by
    every branch on one issue, and in the branch's own run records. The larger
    count applies, so a rename can't lower it, and a branch whose runs were
    recorded before the tally existed keeps its count. A caller that passes no
    `rounds_dir` counts in the state dir alone.

    When `branch` names an issue, the window also starts over at each delivery,
    and the rounds the user added to the open one raise the limit
    (`round_ledger`). The first round on an issue writes its delivery record.

    `commands_ref` names the ref the group's commands were read from, for the
    reason a reviewer with no command can't run.

    `overrides` is the warning lines for the local overrides `group` already
    carries. The record keeps them, so a later override can't change what an
    earlier run says it ran.
    """
    agent_dir = folders.state
    head = head_commit(repo_root, timeout)
    tally_dir = rounds_dir or agent_dir
    found = commit_range(
        repo_root, head, last_reviewed(agent_dir, group.name), timeout, branch=branch,
    )
    first = next((g for g in groups if g.first), None)
    if found.commits and first is not None and first.name != group.name:
        last, by_user, alone_first = coverage_from_state(agent_dir, [first], agent=False)
        if unreviewed(
            repo_root, [first], head, last,
            (*by_user, *agent_tip(repo_root, agent_dir, groups, timeout, branch=branch)), alone_first,
            timeout=timeout,
            branch=branch,
        ):
            raise FirstGroupPending(first.name, group.name)
    # Resolved when called rather than bound as the default, so `shutil.which`
    # is whatever the module holds at the time.
    reviewers, unavailable = _availability(
        group.reviewers, which or shutil.which, commands_ref,
    )
    # Before the lock, whose file is in the state dir, and before the tally, so a
    # refusal writes nothing and costs no round.
    if found.commits:
        _open_private(lambda: folders.open_runs(group.name))
    issue = _deliveries.issue_of(repo_root, branch, timeout=timeout) if rounds_dir else None
    with _start_lock(agent_dir, group.name), round_lock(agent_dir, tally_dir, issue):
        ledger = round_ledger(repo_root, branch, agent_dir, tally_dir, issue, timeout)
        stands = ledger.standing(group.name, cap)
        rounds, limit, delivery = stands.used, stands.limit, ledger.delivery
        number_open = delivery.number if delivery else None
        signed = ledger.signed.sha if ledger.signed else None
        since = ledger.since(group.name)
        if not found.commits:
            return Started(
                group.name, found.base, head, (), None, tuple(reviewers), unavailable,
                rounds, limit, number_open, (), since,
            )
        if rounds >= limit:
            # The agent's sign-off covers commits here as it does for the
            # guard, so a capped group at its tip isn't sent to the user. It
            # gives no round back, so a commit after it still meets the cap.
            tips = (
                *((signed,) if signed else ()),
                *agent_tip(repo_root, agent_dir, groups, timeout, branch=branch),
            )
            present = present_tips(repo_root, tips, timeout)
            if not present or not all(is_under(repo_root, c, present, timeout) for c in found.commits):
                place = ledger.place(repo_root, issue, group.name, stands, head)
                recorded = ledger.signed.rounds if ledger.signed else None
                raise RoundCapReached(
                    group.name, rounds, limit, since, stands.earlier, place,
                    _old_rounds_in_window(recorded, group.name),
                    ledger.shared_place(group.name, stands),
                )
            alone = next(
                (
                    t for t in present
                    if all(is_under(repo_root, c, (t,), timeout) for c in found.commits)
                ),
                None,
            )
            covering = (alone,) if alone else tuple(present)
            return Started(
                group.name, found.base, head, (), None, tuple(reviewers), unavailable,
                rounds, limit, number_open, covering, since,
            )

        # Before the run folder, so a start that fails partway still costs the
        # round it would have used. The tally numbers every round on the issue,
        # so it takes the total and not the count in the window. The delivery
        # record goes before both, so no round names a delivery it doesn't hold.
        if issue is not None:
            delivery = _deliveries.open_first(issue)
        tallied = _tally_round(tally_dir, group.name, stands.count, branch, delivery)
        # A latest record that can't be read stops the start here.
        latest_run(folders, group.name)
        # Numbered past the old runs too. A stored measurement keeps a run by
        # its group and number, so a second `code/1` would replace the first.
        old = core.unattributed_state_dir()
        taken = run_numbers(old, group.name) if old else []
        number = max([folders.next_number(group.name), *(n + 1 for n in taken)])
        # `exist_ok=False` so two starts racing for one number can't share a
        # folder. The private one fails too, so a run never begins with reports
        # in it.
        while True:
            try:
                folders.run_dir(group.name, number).mkdir(parents=True)
                folders.report_dir(group.name, number).mkdir()
                break
            except FileExistsError:
                number += 1
        # Read before this run's `run.json` exists, so this run isn't among them.
        earlier = _with_findings(earlier_runs(folders, group.name), group.name, findings)
        brief = build_brief(
            group.name, branch, earlier, found.commits,
            _rewritten(repo_root, earlier, found.commits, head, timeout),
        ) if earlier else None
        record: dict[str, object] = {
            "group": group.name,
            # The rubric the reviewers follow. It can come from the working
            # tree, which nothing can read back once the run is over.
            "skill": group.skill,
            "run": number,
            "base": found.base,
            "head": head,
            "commits": list(found.commits),
            "reviewers": reviewers,
            "started_at": utc_now(),
            "completed_at": None,
            # The round's number on the issue, so the agent's sign-off can tell
            # which of the issue's rounds this branch ran (`runs_here`).
            "round": int(tallied.name),
            # Why the run was started and the method it ran with, for
            # `wfctl measure`. A value nobody gave is left out, never 0.
            **{name: v for name, v in (notes or {}).items() if v is not None},
        }
        if overrides:
            record["overrides"] = list(overrides)
        if brief is not None:
            # The brief goes first. A folder with no `run.json` is no run to
            # any reader, so a start that stops between the two writes leaves
            # nothing behind, where the other order would leave a `brief`
            # field naming a file that was never written (R-002).
            # UTF-8 with no newline translation, since those are the bytes
            # `brief.record()` hashes, and every brief carries a `·`.
            write_atomic(folders.new_file(group.name, number, BRIEF_FILE), brief.text, newline="", encoding="utf-8")
            record["brief"] = brief.record()
        if issue is not None and delivery is not None:
            # A file of its own, since `run.json` is read by older versions. It
            # goes first for the reason the brief does.
            _deliveries.name_run(folders.delivery_file(group.name, number), issue, delivery)
        write_atomic(folders.run_file(group.name, number), json.dumps(record, indent=2) + "\n")
    started = Started(
        group.name, found.base, head, found.commits,
        Run(folders, group.name, number, record), tuple(reviewers), unavailable,
        rounds, limit, number_open, (), since, brief,
    )
    append_event(
        agent_dir, "review-start", group=group.name, run=number, head=head,
        reviewers=len(started.expected), **_naming(branch),
    )
    return started


REASONS = ("first", "correction", "changed-input", "asked", "other")


def method(repo_root: Path, trunk_ref: str | None) -> dict[str, str | None]:
    """What the review is run with: wfctl, the installed skills, and the
    trunk's `wfctl.json`. Any of them can change between two runs."""
    installed = load_manifest(repo_root).get("base")
    config = (_git(repo_root, "rev-parse", "--verify", "--quiet", f"{trunk_ref}:wfctl.json",
                   timeout=None, answers=(0, 1, 128))
              if trunk_ref else None)
    return {
        "wfctl": version("wfctl"),
        "bundle": installed.get("content_hash") if isinstance(installed, dict) else None,
        "trunk_config": config.stdout.strip() or None if config else None,
    }


# --- reports ---------------------------------------------------------------------


def judge(text: str, head: str) -> str | None:
    """None when a report counts, or the reason it doesn't (research.md R2).

    A report counts when a `Reviewed: <sha>` line names the run's head, with at
    least seven digits, and its last non-blank line holds `Approve` or
    `Request changes` with the verdict anchor on that line or the non-blank
    line before it. The verdict has to be at the end, so a report cut off after
    an early mention of one carries none. The whole report is read, since a
    reviewer may put the `Reviewed:` line after its findings.
    """
    named = [m.group(1).lower() for m in _REVIEWED.finditer(text)]
    if not named:
        return "no Reviewed: line"
    if not any(len(sha) >= _MIN_SHA and head.lower().startswith(sha) for sha in named):
        return f"names {named[-1][:_MIN_SHA]}, not {head[:_MIN_SHA]}"
    if verdict_at_end(text) is None:
        return "no verdict at the end"
    return None


def verdict_at_end(text: str) -> str | None:
    """The report's verdict, `approve` or `request changes`, or None when it
    doesn't end on one.

    The verdict word sits on the last non-blank line, with the verdict anchor
    on that line or the one before it. `judge` counts a report by this, and
    the blocker check reads the same verdict, so no verdict form can count
    toward a run and still be missed as a change request.
    """
    # A reviewer that wraps its report in a code fence ends on the fence, and
    # the verdict is the line inside it.
    lines = [
        line for line in text.splitlines() if line.strip() and not _FENCE.fullmatch(line.strip())
    ]
    last = lines[-1] if lines else ""
    before = lines[-2] if len(lines) > 1 else ""
    if not (_VERDICT_ANCHOR.match(last) or _VERDICT_ANCHOR.match(before)):
        return None
    # The decision is the one verdict word left once a prompt listing both is
    # set aside. Two different words name no decision, and the first of them
    # read alone made `Verdict (Approve / Request changes): Request changes`
    # an approval.
    decision = _VERDICT_CHOICES.sub("", last)
    found = list(_VERDICT_WORD.finditer(decision))
    # `Do not approve` read as an approval let a security change request
    # pass the agent's sign-off. Words after the decision, as in `Approve (no
    # blockers)`, explain it and stay allowed.
    if not found or not _DECISION_PREFIX.fullmatch(decision[: found[0].start()]):
        return None
    words = {m.group(0).lower() for m in found}
    return words.pop() if len(words) == 1 else None


def _relay_reason(text: str) -> str | None:
    first = text.split("\n", 1)[0]
    return first.removeprefix(_RELAYED).strip() if first.startswith(_RELAYED) else None


@dataclass(frozen=True)
class Entry:
    """One line of the roster. `note` is the reason a report didn't count, or
    the relay reason on a report that did. `expected` is False for a reviewer
    whose model couldn't run, which the run doesn't wait for."""

    id: str
    model: str
    counted: bool
    note: str | None
    expected: bool = True


@dataclass(frozen=True)
class Checked:
    group: str
    run: Run
    entries: tuple[Entry, ...]
    expected: int
    complete: bool

    @property
    def missing(self) -> int:
        return sum(1 for e in self.entries if e.expected and not e.counted)


def judged_roster(run: Run) -> list[Entry]:
    entries: list[Entry] = []
    for r in run.reviewers:
        rid, model = str(r.get("id", "?")), str(r.get("model", "?"))
        if r.get("state") == "unavailable":
            entries.append(
                Entry(rid, model, False, f"unavailable: {r.get('reason', '')}", expected=False)
            )
            continue
        path = run.find(report_name(rid)) if REVIEWER_ID.fullmatch(rid) else None
        if path is None:
            entries.append(Entry(rid, model, False, "no report"))
            continue
        try:
            text = path.read_text(errors="replace")
        except OSError as e:
            entries.append(Entry(rid, model, False, f"can't read report: {e.strerror}"))
            continue
        reason = judge(text, run.head)
        if reason is not None:
            entries.append(Entry(rid, model, False, reason))
            continue
        relayed = _relay_reason(text)
        entries.append(Entry(rid, model, True, f"relayed: {relayed}" if relayed else None))
    return entries


def check(folders: ReviewFolders, group: str) -> Checked:
    """Judge the latest run's reports and complete the run when every expected
    reviewer has a counted report.

    The expected reviewers come from the run record, never from the config. A
    config read again here would let a repository drop a reviewer whose report
    was bad and complete the run without it.

    Completion moves `last-reviewed.json` to the run's head, then sets
    `completed_at` and changes nothing else in the run record. A run already
    complete is judged again and left as it is, so `check` is safe to run
    twice. The order matters for a write that fails halfway: a run marked
    complete is never completed again, so `last-reviewed.json` goes first, and
    a failure before the second write leaves a run the next `check` completes.

    A run stays complete when a report changes afterwards. The last reviewed
    commit has already moved, so calling the run incomplete again would
    contradict the record the next run starts from. The roster still shows the
    changed report, and `missing` counts it.
    """
    agent_dir = folders.state
    run = latest_run(folders, group)
    if run is None:
        raise NoRun(group)
    entries = judged_roster(run)
    expected = sum(1 for e in entries if e.expected)
    if run.record.get("completed_at") is not None:
        return Checked(group, run, tuple(entries), expected, True)
    complete = expected > 0 and all(e.counted for e in entries if e.expected)
    if complete:
        at = utc_now()
        record = {**run.record, "completed_at": at}
        write_atomic(
            last_reviewed_path(agent_dir, group),
            json.dumps({"sha": run.head, "run": run.number, "at": at}, indent=2) + "\n",
        )
        write_atomic(folders.run_file(group, run.number), json.dumps(record, indent=2) + "\n")
        append_event(agent_dir, "review-complete", group=group, run=run.number, head=run.head)
        run = replace(run, record=record)
    return Checked(group, run, tuple(entries), expected, complete)


# --- sign-off and what is still unreviewed ---------------------------------------


class EventNotSaved(Exception):
    """What the command did stands, and only its event couldn't be saved. The
    message is the reason."""


def _saved_sign_off(agent_dir: Path) -> dict | None:
    """The record in `sign-off.json`, or None when there isn't one. Raises
    `ReviewError` when it names no commit."""
    path = sign_off_path(agent_dir)
    if not path.exists():
        return None
    record = _read_json(path)
    sha = record.get("sha")
    if not isinstance(sha, str) or not sha:
        raise ReviewError(f"can't read {path}: no sha")
    return record


def read_sign_off(agent_dir: Path, branch_id: str | None) -> _deliveries.SignOff | None:
    """The person's latest sign-off, or None, from one read.

    `start` needs both from the same sign-off. Read separately, a person
    signing off between the two reads pairs the old counts with the new
    commit, and `start` skips the round the new sign-off granted.

    `branch_id` is the branch's ID. The counts are None when the sign-off was
    given to another branch, so a new branch with a deleted one's name gets
    none of its rounds. The commit still comes back, since a person did approve
    it (`approvals-need-branch-history`).

    The counts are None too when it records none. A sign-off from wfctl 0.26.0 or
    older has no `rounds` object, and its window is the whole branch. An entry
    that isn't a whole count of 0 or more is dropped, so a hand-edited file
    falls back to the whole branch rather than to a larger window.

    An older sign-off has no `authorization` either. No authorization existed
    when it was made, so it reads as 0, and so does one that isn't a whole count.
    Nor did an older wfctl bring the tally up to its counts, so `in_tally` is False.
    A missing or malformed `earlier` reads as none, so every run under an earlier
    name still counts.

    A sign-off given to another branch opens no rounds here, so the rounds this
    branch ran under an earlier name still count, and `in_tally` is False. It does
    end the rounds the user added before it, since ignoring that would bring them
    back.
    """
    record = _saved_sign_off(agent_dir)
    if record is None:
        return None
    rounds, authorization = record.get("rounds"), record.get("authorization")
    earlier = record.get("earlier")
    elsewhere = bool(core.uncounted(record.get("branch_id"), branch_id))
    if elsewhere:
        rounds = earlier = None
    well_formed = isinstance(earlier, dict) and all(
        isinstance(runs, dict) and all(_is_count(n) for n in runs.values())
        for runs in earlier.values()
    )
    return _deliveries.SignOff(
        record["sha"],
        {g: n for g, n in rounds.items() if _is_count(n)} if isinstance(rounds, dict) else None,
        authorization if _is_count(authorization) else 0,
        earlier if well_formed and isinstance(earlier, dict) else {},
        in_tally=_is_count(authorization) and not elsewhere,
    )


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def latest_sign_off(
    agent_dir: Path, branch_id: str | None,
) -> tuple[str | None, Mapping[str, int] | None]:
    """The latest sign-off's commit and its round counts, each None when there
    is none (`read_sign_off`)."""
    found = read_sign_off(agent_dir, branch_id)
    return (found.sha, found.rounds) if found else (None, None)


@dataclass(frozen=True)
class RoundLedger:
    """What decides how many rounds each group has left, read once for a
    command. `deliveries` is empty for a branch with none.

    `review start`, status, and the agent's sign-off all ask `standing`, so
    they can't disagree about a group.
    """

    agent_dir: Path
    rounds_dir: Path
    branch: str | None
    deliveries: tuple[_deliveries.Delivery, ...]
    signed: _deliveries.SignOff | None
    names: tuple[_deliveries.EarlierName, ...]

    @property
    def delivery(self) -> _deliveries.Delivery | None:
        """The open one."""
        return self.deliveries[-1] if self.deliveries else None

    def standing(self, group: str, cap: int) -> _deliveries.Standing:
        return _deliveries.standing(
            group, _rounds_used(self.agent_dir, self.rounds_dir, group), cap,
            delivery=self.delivery, signed=self.signed,
            earlier=_deliveries.runs_still_counted(
                group, self.branch, self.names, deliveries=self.deliveries, signed=self.signed,
            ),
        )

    def place(
        self, repo_root: Path, issue: _deliveries.Issue | None, group: str,
        stands: _deliveries.Standing, head: str,
    ) -> CapPlace | None:
        """What to tell the user about `group` at the cap, or None for a branch
        with no delivery and for a cap of 0, where no more rounds can be given."""
        if issue is None or self.delivery is None or self.branch is None or not stands.limit:
            return None
        here, matched, unnamed = _deliveries.rounds_on_branch(
            repo_root, issue, group, self.branch, self.names, stands,
        )
        return CapPlace(
            issue.name, self.delivery.number, stands.used, stands.limit, here, matched, unnamed, head,
            missing=self._why_rounds_may_be_missing(repo_root, group),
        )

    def runs_here(self, group: str, stands: _deliveries.Standing) -> int:
        """How many of the rounds `stands` counts this branch ran, from the round
        number in each of its runs. A run that names no round isn't counted."""
        numbers = []
        for run in run_numbers(self.agent_dir, group):
            try:
                numbers.append(_read_json(run_file_path(self.agent_dir, group, run)).get("round"))
            except ReviewError:
                continue
        return sum(1 for n in numbers if _is_count(n) and stands.start < n <= stands.count)

    def shared_place(self, group: str, stands: _deliveries.Standing) -> CountPlace | None:
        """What to tell the user about `group` at the cap in a shared
        `WFCTL_STATE_DIR`, or None when the folder isn't shared."""
        if core.unattributed_state_dir() is None:
            return None
        return CountPlace(
            stands.used, stands.limit, self.runs_here(group, stands), self.since(group),
        )

    def ran_elsewhere(self, group: str, stands: _deliveries.Standing) -> str:
        """Why the agent can't sign off on `group` in a shared `WFCTL_STATE_DIR`,
        or "" when this branch ran every round `stands` counts.

        A delivery answers this with `CapPlace.agent_can_read`. A shared folder
        keeps no delivery record, so `place` is None there, and the branch's own
        runs have to show it. Another branch's reports stay in its own folder, and
        a round from an older wfctl names no branch, so either may hold a blocker
        the agent can't see.
        """
        place = self.shared_place(group, stands)
        return "" if place is None or place.agent_can_read else place.line(group)

    def _why_rounds_may_be_missing(self, repo_root: Path, group: str) -> str:
        """Why the count may leave out rounds another branch ran, or "".

        Every gap comes from a version before the tally or the delivery record. A
        person's sign-off or a new delivery, made by this version, comes after all
        of those, so either one ends the doubt.
        """
        signed = self.signed
        if signed is not None and signed.in_tally:
            return ""
        if signed is not None and self.since(group) and (signed.rounds or {}).get(group):
            return "the last sign-off couldn't confirm the count"
        if self.branch is None or self.delivery is None or self.delivery.number > 1:
            return ""
        older = _deliveries.branch_with_older_runs(
            repo_root, group, self.branch, [n.name for n in self.names],
        )
        return f"{older} was reviewed with an older wfctl" if older else ""

    def agent_lines(self, issue: _deliveries.Issue | None) -> tuple[str, ...]:
        """The note lines the agent's sign-off writes before its own: every
        authorization that still applies, then the one naming its issue. A branch
        with no delivery writes none."""
        from wfctl import _review_notes

        if issue is None or self.delivery is None:
            return ()
        return (
            *_review_notes.authorization_lines(issue.key, self.delivery, self.signed),
            _review_notes.agent_line(issue.key),
        )

    def unaccepted_names(self) -> list[str]:
        """Each earlier name with a run the person's latest sign-off didn't
        record, for this issue or another.

        The agent can't sign off past one, since its check of the last run reads
        only the current name's folder. Opening a delivery doesn't count here,
        since it accepts nothing.
        """
        accepted = self.signed.earlier if self.signed else {}
        return [
            n.name for n in self.names
            if any(runs > accepted.get(n.name, {}).get(group, 0) for group, runs in n.runs.items())
        ]

    def since(self, group: str) -> str | None:
        """The sign-off `group`'s window starts at, or None when it starts at
        the delivery or covers the whole branch."""
        if self.signed is None or self.signed.rounds is None:
            return None
        opened_at = self.delivery.started.get(group, 0) if self.delivery else 0
        if opened_at and opened_at >= self.signed.rounds.get(group, 0):
            return None
        return self.signed.sha


def round_ledger(
    repo_root: Path, branch: str | None, agent_dir: Path, rounds_dir: Path,
    issue: _deliveries.Issue | None, timeout: float | None = None,
) -> RoundLedger:
    """Read the sign-off, the deliveries, and the branch's earlier names. Raises
    `RoundsUncountable` when the issue's record or tally is lost or broken, or
    when git can't read the names."""
    try:
        deliveries = _deliveries.read_deliveries(issue) if issue else ()
        names = _deliveries.earlier_name_runs(repo_root, branch, timeout=timeout)
    except _deliveries.DeliveryError as e:
        raise RoundsUncountable(e) from e
    own_id = core.branch_id(repo_root, branch or core.resolve_branch(repo_root, timeout), timeout)
    signed = read_sign_off(agent_dir, own_id)
    return RoundLedger(agent_dir, rounds_dir, branch, deliveries, signed, names)


def signed_off(agent_dir: Path) -> str | None:
    """The commit a person last signed off through, or None."""
    record = _saved_sign_off(agent_dir)
    return None if record is None else record["sha"]


def uncounted_window(agent_dir: Path, branch_id: str | None) -> str | None:
    """Why the latest sign-off opens no more rounds on this branch, or None
    when it does or there isn't one.

    A file that can't be read is no sign-off here. The review step reports that
    error, and this only explains a sign-off wfctl could read.
    """
    try:
        record = _saved_sign_off(agent_dir)
    except ReviewError:
        return None
    return None if record is None else core.uncounted(record.get("branch_id"), branch_id)


def runs_under_name(folder: Path, name: str, rounds_dir: Path) -> dict[str, int]:
    """Each group's rounds that ran under the branch name `name`, from that
    name's `folder` and the rounds in `rounds_dir` that name it.

    Old rounds in a shared `WFCTL_STATE_DIR` are left out, since no name ran them
    and `_rounds_used` already starts the issue's count from them. Counting them
    here too would charge a renamed branch for them again with each earlier name.

    A name with no issue keeps its tally in this folder, and a start or a sign-off
    brings that tally up to a count that includes the old rounds. So the old rounds
    are subtracted from it. The rest of the tally still counts, since a start that
    failed before it wrote its run record left its round only there.
    """
    groups = {
        p.name for d, kind in ((folder, "reviews"), (folder, "rounds"), (rounds_dir, "rounds"))
        if (d / kind).is_dir()
        for p in (d / kind).iterdir() if p.is_dir()
    }
    counts = {
        g: max(
            runs_started(folder, g),
            _runs_and_named_rounds(folder, g, _deliveries.rounds_owned(_tally_dir(rounds_dir, g), name)),
            rounds_tallied(folder, g) - (old.count if (old := _old_rounds(g)) else 0),
        )
        for g in sorted(groups)
    }
    return {g: n for g, n in counts.items() if n > 0}


def _runs_and_named_rounds(folder: Path, group: str, owned: Mapping[int, bool]) -> int:
    """The saved runs in `folder`, plus the rounds in `owned` that none of them
    is, so a round with a run counts once.

    A run says which round it was, except one an older wfctl saved. That one can
    only be a round whose run wouldn't have said, so it stands for one of those.
    """
    saved, roundless, claimed = 0, 0, set()
    for run in run_numbers(folder, group):
        path = run_file_path(folder, group, run)
        if not path.exists():
            continue
        saved += 1
        try:
            number = _read_json(path).get("round")
        except ReviewError:
            continue
        if _is_count(number):
            claimed.add(number)
        else:
            roundless += 1
    left = [says for number, says in owned.items() if number not in claimed]
    return saved + sum(left) + max(0, len(left) - sum(left) - roundless)


def round_counts(agent_dir: Path, rounds_dir: Path | None = None) -> dict[str, int]:
    """Each group's round count, counted the way `start` counts it, for every
    group with runs on the branch, a tally on the issue, or old rounds. A
    sign-off saves these counts, so a group left out of them would stay at the
    cap after the user signed off.

    A caller that passes no `rounds_dir` counts in `agent_dir` alone, as
    `start` does.
    """
    tally_dir = rounds_dir or agent_dir
    old = [d] if (d := core.unattributed_state_dir()) else []
    groups: set[str] = set()
    for d in (agent_dir, *old):
        groups.update(groups_run(d))
    for tallies in (d / "rounds" for d in (tally_dir, *old)):
        if tallies.is_dir():
            groups.update(p.name for p in tallies.iterdir() if p.is_dir())
    counts = {g: _rounds_used(agent_dir, tally_dir, g) for g in sorted(groups)}
    return {g: n for g, n in counts.items() if n > 0}


def bring_tally_to_counts(agent_dir: Path, rounds_dir: Path) -> dict[str, int]:
    """`round_counts`, with the tally brought up to each count first, for a window
    that starts at those counts. The caller holds the issue's lock.

    A branch with runs from before the tally existed counts more rounds than the
    tally holds. A window that started there would skip the next rounds on the issue,
    since they take the tally's lower numbers, and nobody would see that another
    branch ran them.
    """
    counts = round_counts(agent_dir, rounds_dir)
    for group, count in counts.items():
        bring_tally_up(rounds_dir, group, count)
    return counts


def sign_off(
    agent_dir: Path, sha: str, branch_id: str | None, rounds: Mapping[str, int] | None = None,
    *, branch: str | None = None, authorization: int | None = None,
    earlier: Mapping[str, Mapping[str, int]] | None = None,
) -> None:
    """Record a person's sign-off through `sha`, replacing any earlier one.

    One file for every group, since a sign-off is one decision about the
    branch, and making a person sign once per group adds nothing (research.md
    R9).

    `rounds` is each group's round count when the person signed, and each
    group's window starts there (`725-sign-off-records-round-counts`). The
    command takes the counts before it asks the person to confirm, so a run
    started while they read the prompt counts against the new window. With no
    `rounds`, they are counted now in `agent_dir` alone.

    `branch_id` is None when the branch has no ID and git couldn't save one.
    The sign-off then covers its commits and opens no rounds.

    An `OSError` means nothing was saved. `EventNotSaved` means the sign-off
    stands and only its event is missing.

    `authorization` is the issue's latest one, read with the counts, and the
    rounds it added end here. It also tells a later read that the tally holds
    `rounds` (`bring_tally_to_counts`), since an older wfctl wrote no authorization and
    didn't bring the tally up. `earlier` is the runs under the branch's earlier
    names, read then too, and they stop counting here. None leaves either field
    out.
    """
    counts = dict(round_counts(agent_dir) if rounds is None else rounds)
    path = sign_off_path(agent_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    own = {"branch_id": branch_id} if branch_id else {}
    record: dict[str, object] = {"sha": sha, "at": utc_now(), "rounds": counts, **own}
    if authorization is not None:
        record["authorization"] = authorization
    if earlier is not None:
        record["earlier"] = {name: dict(runs) for name, runs in earlier.items()}
    write_atomic(path, json.dumps(record, indent=2) + "\n")
    # The event log carries the counts too, so an edit to the file disagrees
    # with what the person signed, as a deleted run record leaves its
    # `review-start` event behind.
    try:
        append_event(
            agent_dir, "review-sign-off", sha=sha, rounds=counts, **own, **_naming(branch),
        )
    except OSError as e:
        raise EventNotSaved(str(e)) from e


def signed_off_rounds(agent_dir: Path, branch_id: str | None) -> Mapping[str, int] | None:
    """Each group's round count the latest sign-off recorded, or None when
    there's no sign-off, it records no counts, or it was given to another
    branch (`latest_sign_off`)."""
    return latest_sign_off(agent_dir, branch_id)[1]


def _in_window(used: int, recorded: Mapping[str, int] | None, group: str) -> int:
    """The rounds `group` started since the sign-off that recorded `recorded`.

    A recorded count above `used` counts the whole branch, since read as written
    it would give the group a window the cap never closes. wfctl never lowers a
    count, and a sign-off brings the tally up to the counts it saves
    (`bring_tally_to_counts`), so this takes a hand edit or a deleted tally.
    """
    start = (recorded or {}).get(group, 0)
    return used if start > used else used - start


def rounds_in_window(
    agent_dir: Path, group: str, branch_id: str | None, rounds_dir: Path | None = None,
) -> int:
    """The rounds `group` has started since the latest sign-off, across
    deliveries.

    `last_run_blocker` reads the runs in this window. The round cap doesn't use
    it, since a delivery gives new rounds and accepts no finding
    (`RoundLedger.standing`).
    """
    used = _rounds_used(agent_dir, rounds_dir or agent_dir, group)
    return _in_window(used, signed_off_rounds(agent_dir, branch_id), group)


def first_sign_off(agent_dir: Path, sha: str, group: str, *, branch: str | None = None) -> None:
    """Record a person's sign-off of the first group alone through `sha`,
    replacing any earlier one.

    A file of its own rather than a field of `sign-off.json`, since that file
    covers every group and opens each group's round window. This one covers
    the first group and decides nothing about the others
    (`945-first-group-rule-in-unreviewed.md`).
    """
    path = first_sign_off_path(agent_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"sha": sha, "group": group, "at": utc_now()}
    write_atomic(path, json.dumps(record, indent=2) + "\n")
    append_event(agent_dir, "review-first-sign-off", group=group, head=sha, **_naming(branch))


def first_signed_off(agent_dir: Path, groups: Sequence[Group]) -> str | None:
    """The commit a person last signed the first group off through, or None.

    Read only when the file names a group marked first, since the state
    directory is the agent's to write and a file naming another group would
    otherwise skip that group's review. With no group marked first the file
    isn't opened, since every coverage read comes through here and a leftover
    file from a trunk that dropped `when` would otherwise fail them all.
    """
    if not any(g.first for g in groups):
        return None
    path = first_sign_off_path(agent_dir)
    if not path.exists():
        return None
    record = _read_json(path)
    sha, group = record.get("sha"), record.get("group")
    if not isinstance(sha, str) or not sha:
        raise ReviewError(f"can't read {path}: no sha")
    return sha if any(g.first and g.name == group for g in groups) else None


# The prefix admits markdown decoration, a table pipe, a list number, and a
# bracket, since reviewers drift from the rubric's example format, and a
# blocker in a form these miss would pass the only gate that reads reports.
_PREFIX = r"^[\s*_`#>|\-\[(.\d)]*"
# Both are case-blind for the same reason: a reviewer that writes `Blocker:` or
# `severity:` and still approves has nothing else in its report that stops the
# run. `BLOCKER\b` still leaves out `Blockers: none`.
# The optional field is there because findings are also numbered from
# `Severity: Blocker`.
_BLOCKER = re.compile(
    _PREFIX + r"(?:Severity[\s*_`]*[:|][\s*_`]*)?BLOCKER\b", re.IGNORECASE)
_SEVERITY = re.compile(_PREFIX + r"Severity[\s*_`]*[:|]", re.IGNORECASE)


@dataclass(frozen=True)
class Blocker:
    """A report line that stops the agent's sign-off: the run, the reviewer,
    and the line as written. `counted` is False when the stop is a report
    that doesn't count rather than a line in one, so the refusal doesn't call
    a missing report a blocker."""

    run: int
    reviewer: str
    line: str
    counted: bool = True


def stops_sign_off(line: str, security: bool) -> bool:
    """Whether this report line alone stops the agent's sign-off."""
    return bool(_BLOCKER.match(line) or (security and _SEVERITY.match(line)))


def is_security_group(group: Group) -> bool:
    # By name as well as by skill, so renaming the rubric of the group named
    # `security` doesn't drop the rule (plan review PR-004).
    return group.name == "security" or group.skill == "reviewing-security"


def last_run_blocker(
    folders: ReviewFolders, group: Group, branch_id: str | None, rounds_dir: Path | None = None,
) -> Blocker | None:
    """The first blocker in the latest completed run of `group` since the
    person's latest sign-off, or None.

    A blocker is a line opening on `BLOCKER`, the code rubric's top severity,
    in any group. In a security group, any `Severity:` line counts, and so
    does a `Request changes` verdict, since the record leaves no security
    finding to the agent (`agent-signs-off-at-round-cap`).
    Only the latest completed run is read, because a finding fixed in a later
    round is gone from that round's reports, and runs before the person's
    sign-off are left out, because the person decided about those.

    A run stays complete when a report changes afterwards, so each report is
    judged again. One that's gone or no longer counts stops the sign-off the
    way a blocker does, since what it found can't be read from it. A reviewer
    whose model couldn't run wrote none and needs none.

    The sign-off records the issue's round count, which other branches raise,
    so it isn't a run number on this branch. The window holds the rounds
    started since the sign-off, counted the way `start` counts them in
    `rounds_dir`, and those are this branch's newest runs. A round another
    branch started in the meantime makes the window reach one run further
    back, which can only find a blocker the person already saw.
    """
    numbers = run_numbers(folders.state, group.name)
    window = rounds_in_window(folders.state, group.name, branch_id, rounds_dir)
    security = is_security_group(group)
    for number in reversed(numbers[max(0, len(numbers) - window):] if window else []):
        record = _read_json(folders.run_file(group.name, number))
        if not record.get("completed_at"):
            continue
        run = Run(folders, group.name, number, record)
        for reviewer in run.reviewers:
            if reviewer.get("state") == "unavailable":
                continue
            rid = str(reviewer.get("id", ""))
            report = run.find(report_name(rid)) if REVIEWER_ID.fullmatch(rid) else None
            if report is None:
                return Blocker(number, rid, f"no report that counts: no {rid}.md", counted=False)
            text = report.read_text(errors="replace")
            reason = judge(text, run.head)
            if reason is not None:
                return Blocker(number, rid, f"no report that counts: {reason}", counted=False)
            for line in text.splitlines():
                if stops_sign_off(line, security):
                    return Blocker(number, rid, line)
            # Every counted report ends on a verdict, read the way `judge`
            # reads it, so a security reviewer asking for changes is a finding
            # even when no line above matched.
            if security and verdict_at_end(text) == "request changes":
                return Blocker(number, rid, "Verdict: Request changes")
        return None
    return None


@dataclass(frozen=True)
class AgentSignOff:
    """The agent's sign-off under auto-approve. `after` is the person's
    sign-off commit it followed, or None when there was none."""

    sha: str
    after: str | None


def agent_sign_off(agent_dir: Path, sha: str, after: str | None, *, branch: str | None = None) -> None:
    """Record auto-approve's sign-off through `sha`, replacing any earlier one.

    A file of its own rather than a field of `sign-off.json`, since that file
    opens each group's round window and the agent's sign-off must not
    (`905-agent-sign-off-own-file.md`). `after` names the person's sign-off
    it followed, so a second agent sign-off can be refused until a person
    signs off again.
    """
    path = agent_sign_off_path(agent_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"sha": sha, "at": utc_now(), "after": after}
    write_atomic(path, json.dumps(record, indent=2) + "\n")
    append_event(agent_dir, "review-agent-sign-off", sha=sha, after=after, **_naming(branch))


def agent_signed_off(agent_dir: Path) -> AgentSignOff | None:
    """The agent's sign-off, or None when there is none or the file is broken.

    Broken reads as none, unlike the person's file, since a hand-edited file
    must not cover commits and an error here would fail every coverage read,
    the guard's included, until someone deleted it. None only ever leaves
    commits unreviewed.
    """
    path = agent_sign_off_path(agent_dir)
    if not path.exists():
        return None
    try:
        record = _read_json(path)
    except ReviewError:
        return None
    sha, after = record.get("sha"), record.get("after")
    if not isinstance(sha, str) or not sha or not (after is None or isinstance(after, str)):
        return None
    return AgentSignOff(sha, after)


def agent_sign_off_unreadable(agent_dir: Path) -> bool:
    """Whether the agent's sign-off file exists and `agent_signed_off` can't
    read it.

    Coverage reads such a file as no sign-off, which only leaves commits
    unreviewed. The once-per-sign-off check reads it as a sign-off it can't
    rule out, since reading it as none would let a hand edit clear the
    refusal and the agent sign off again without a person.
    """
    return agent_sign_off_path(agent_dir).exists() and agent_signed_off(agent_dir) is None


def agent_tip(
    repo_root: Path, agent_dir: Path, groups: Sequence[Group], timeout: float | None = None,
    *, branch: str | None = None,
) -> tuple[str, ...]:
    """The agent's sign-off, while the review notes still count it."""
    from wfctl import _review_notes

    by_agent = agent_signed_off(agent_dir)
    if by_agent is None or not present_tips(repo_root, (by_agent.sha,), timeout):
        return ()
    counted = _review_notes.counted_agent_sign_offs(
        repo_root, by_agent.sha, groups, timeout, branch=branch,
    )
    return (by_agent.sha,) if by_agent.sha in counted else ()


def coverage_from_state(
    agent_dir: Path, groups: Sequence[Group], *, agent: bool = True,
) -> tuple[dict[str, str | None], tuple[str, ...], tuple[str, ...]]:
    """What the state directory says was reviewed: each group's last reviewed
    commit, the signed-off commits, and the first group's own sign-off as zero
    or one commit.

    The signed-off commits are the person's sign-off and, unless `agent` is
    False, the agent's. `review sign-off` passes False, so a person signing
    off on the agent's commit sees what it covers and writes their own note
    there.

    The notes reader in `_review_notes` returns the same three values, so the
    guard and CI count with one function (`627-unreviewed-takes-coverage.md`).
    """
    signed = signed_off(agent_dir)
    by_agent = agent_signed_off(agent_dir) if agent else None
    first = first_signed_off(agent_dir, groups)
    tips = tuple(dict.fromkeys(
        s for s in (signed, by_agent.sha if by_agent else None) if s is not None
    ))
    return (
        {g.name: last_reviewed(agent_dir, g.name) for g in groups},
        tips,
        () if first is None else (first,),
    )


def unreviewed(
    repo_root: Path,
    groups: Sequence[Group],
    head: str,
    last_reviewed: Mapping[str, str | None],
    signed_off: Sequence[str],
    first_signed: Sequence[str] = (),
    timeout: float | None = None,
    *,
    branch: str | None = None,
    trunk: str | None = None,
) -> dict[str, tuple[str, ...]]:
    """Each group's commits at `head` that no complete run and no sign-off
    covers, oldest first. A group with none is left out.

    A sign-off covers a commit when it is a signed-off commit or one of its
    ancestors, so a commit added after every sign-off is unreviewed again.
    Every group has to have reviewed the head, so a fix the code group commits
    after the security group's run is unreviewed for `security`.

    The first group is the exception (`first-review-group-sign-off.md`). It
    reviews once per branch, so it owes nothing once its last reviewed commit,
    a signed-off commit, or a commit in `first_signed` is one of the branch's
    own commits that `head` reaches. `first_signed` is a person's sign-off of
    the first group alone, and no other group reads it. The rule lives here
    rather than in each caller, so the guard, `wfctl status`, sign-off, and CI
    can't disagree about it (`945-first-group-rule-in-unreviewed.md`).
    """
    signed = present_tips(repo_root, signed_off, timeout)
    covered: dict[str, bool] = {}

    def is_covered(sha: str) -> bool:
        if sha not in covered:
            covered[sha] = is_under(repo_root, sha, signed, timeout)
        return covered[sha]

    found: dict[str, tuple[str, ...]] = {}
    for group in groups:
        if group.first and reviewed_on_branch(
            repo_root, head, group.name, last_reviewed, signed_off, first_signed, timeout,
            branch=branch, trunk=trunk,
        ):
            continue
        commits = commit_range(
            repo_root, head, last_reviewed.get(group.name), timeout,
            branch=branch, trunk=trunk,
        ).commits
        left = tuple(c for c in reversed(commits) if not is_covered(c))
        if left:
            found[group.name] = left
    return found


def reviewed_on_branch(
    repo_root: Path,
    head: str,
    group: str,
    last_reviewed: Mapping[str, str | None],
    signed_off: Sequence[str],
    first_signed: Sequence[str],
    timeout: float | None,
    *,
    branch: str | None,
    trunk: str | None,
) -> bool:
    """Whether the first group's last reviewed commit, a signed-off commit, or
    a first-group sign-off is one of the branch's own commits up to `head`.

    The branch's own commits, not any ancestor, because the state reader can
    return a commit that has since reached the trunk, and that commit is no
    review of this branch's work (research R-001). A rebase that drops the
    commit leaves it out of the range too, so the group owes the branch again.
    It takes the coverage rather than a list of commits, so `unreviewed` and
    both sign-offs can't each pick a different list.

    Membership is read from `branch_commits` rather than `commit_range`, whose
    list leaves out a clean merge of the trunk, and a first group can review at
    one. It makes the same shallow-clone and rewritten-history refusals first.
    """
    wanted = {c for c in (last_reviewed.get(group), *signed_off, *first_signed) if c}
    if not wanted:
        return False
    _refuse_unreliable_history(repo_root, timeout)
    refs = trunk_refs(repo_root, timeout, branch=branch, trunk=trunk)
    own = branch_commits(repo_root, head, refs, timeout)
    return not wanted.isdisjoint(own)


CONFIG_REMEDY = "  Fix review in the wfctl.json the error names, then run wfctl check config."


def first_sign_off_hint(group: str) -> str:
    """The sign-off that skips the first group alone, for every place that
    would otherwise name the ordinary one, which also waives security and code.

    `review start`, `wfctl status`, and the guard each name it, and an agent
    acts on whichever it read last, so the three share one spelling. The guard
    prints this hint beside the ordinary sign-off, and its own sentence, built
    on `first_sign_off_command`, when the first group is the only one owed.
    """
    return (
        f"If {group} can't run, ask the user to sign off on {group} alone: "
        f"{first_sign_off_command(group)}"
    )


def commits_to_accept(pending: Mapping[str, tuple[str, ...]]) -> str:
    """The commits a sign-off would accept unreviewed, one line per set, such as
    `    security, code: cb73afd 08f0e6b`.

    Every pending group is listed, with rounds left or not, since an ordinary
    sign-off covers them all. It names the commits because a count doesn't tell
    the user what they'd accept (#1181). It's kept apart from the question
    above it, so other choices at the cap can use the same list.
    """
    by_commits: dict[tuple[str, ...], list[str]] = {}
    for group, commits in pending.items():
        by_commits.setdefault(commits, []).append(group)
    return "\n".join(
        f"    {', '.join(groups)}: {' '.join(sha[:_MIN_SHA] for sha in commits)}"
        for commits, groups in by_commits.items()
    )


def first_sign_off_command(group: str) -> str:
    return f"wfctl review sign-off --group {group} --head <sha>"


def has_own_commits(repo_root: Path, branch: str, timeout: float | None = None) -> bool:
    """Whether the branch has a commit the trunk doesn't, best-effort.

    A no-spec branch has no task list, so this is what tells a branch that
    hasn't started from one that has. A git error reads as True, since the
    review step reports the same error with its own reason and a guess here
    would hide it.

    A branch whose commits have all reached the trunk, such as one whose PR
    merged and whose trunk ref was fetched since, reads False too, so its
    worktree reads "no commits on this branch yet" again. We accepted that
    rather than tell the two apart, since a merged worktree is usually removed
    and nothing on disk separates "never started" from "already merged".

    Counted with `commit_range`, the range review reads, rather than every
    commit the trunk lacks, so a clean merge of the trunk into an untouched
    branch doesn't read as the work starting. Counting it would let a branch
    with no change read complete.
    """
    try:
        head = head_commit(repo_root, timeout)
        return bool(commit_range(repo_root, head, None, timeout, branch=branch).commits)
    except ReviewError:
        return True


@dataclass(frozen=True)
class HeadCoverage:
    """Which groups haven't reviewed HEAD, or why that can't be computed.

    `pending` is what the guard refuses on and what the review step reads, so
    the two can't disagree (`review-step-reads-guard-state`). `since`, `capped`
    and `cap` are filled only for status, which shows them; the guard never
    reads them and doesn't pay for them. `cap` is the trunk's round cap, read
    only when a group is pending, so the blocked line can name it. `first` is
    the trunk's first group, if any, so a remedy can name its own sign-off
    rather than the ordinary one. `agent_may_sign` says whether the agent's
    sign-off would get past the checks that read only the state dir: the
    grant, one agent sign-off per user sign-off, no group capped by old rounds
    alone, every round of each capped group run on this branch, a completed
    latest run in each group that owes commits, and no blocker in the last
    completed round.
    Once every group that owes commits is capped, it also holds the notes
    recount the command runs. Status points an unattended run at that
    sign-off only when those checks pass. It still reads `capped` beside it,
    since the sign-off also waits for every group that owes commits to use
    its rounds. `agent_sign_off_open` holds the first three checks, and every
    round of each capped group run on this branch with no blocker in the last
    one. A round of another group can't change any of these, so status sends the
    run to a group with rounds left only while they pass.
    `agent_sign_off_unreadable` says the agent's sign-off file can't be read,
    which keeps both False until the user deletes it, so status can say why.
    `limit` is the cap plus the rounds the user added, the same for every group.
    `places` holds each capped group's place in the delivery, so status gives the
    line and the choices `review start` gives. It's empty for a branch with no
    delivery. `accepts` is every commit a person's sign-off would accept, read
    only once a group is capped, and `accepts_error` is why it couldn't be read.
    `shared` holds each capped group's place in a shared folder, where `places` is
    empty, and is empty when the folder isn't shared.
    """

    pending: dict[str, tuple[str, ...]]
    since: dict[str, str | None]
    capped: tuple[str, ...]
    trunk_ref: str | None
    error: str | None
    remedy: str | None
    cap: int | None = None
    first: str | None = None
    agent_may_sign: bool = False
    agent_sign_off_open: bool = False
    agent_sign_off_unreadable: bool = False
    limit: int | None = None
    places: Mapping[str, CapPlace] = field(default_factory=dict)
    accepts: Mapping[str, tuple[str, ...]] | None = None
    accepts_error: str | None = None
    shared: Mapping[str, CountPlace] = field(default_factory=dict)


def pending_at_head(
    repo_root: Path,
    branch: str,
    timeout: float | None = None,
    *,
    head: str | None = None,
    for_status: bool = False,
) -> HeadCoverage:
    """Each required group's unreviewed commits at HEAD, with every
    `ReviewError` returned as a value rather than raised.

    The guard passes the head it has already checked; status passes none, so a
    branch with no commits reads an error instead of crashing `wfctl status`.
    A raised error would make every caller track the guard's exception types,
    and a new one added later would crash status (research R1).

    The remedy is set here, where the kind of error is known, rather than
    picked from the message text by a caller
    (`498-the-fix-line-travels-with-the-reason`). Only a config problem gets
    one: a trunk error's message already names its fix.
    """
    trunk_ref: str | None = None
    try:
        if head is None:
            head = head_commit(repo_root, timeout)
        trunk_ref = trunk_refs(repo_root, timeout, branch=branch)[0]
        groups, problems = _review_config.required_at(repo_root, head, trunk_ref, timeout)
        if problems:
            return HeadCoverage(
                pending={}, since={}, capped=(), trunk_ref=trunk_ref,
                error=f"can't read the review config: {problems[0]}", remedy=CONFIG_REMEDY,
            )
        agent_dir = core.resolve_agent_dir(repo_root, branch, create=False, timeout=timeout)
        reviewed, signed, first_signed = coverage_from_state(agent_dir, groups, agent=False)
        signed = (*signed, *agent_tip(repo_root, agent_dir, groups, timeout, branch=branch))
        pending = unreviewed(
            repo_root, groups, head, reviewed, signed, first_signed, timeout, branch=branch,
        )
        first = next((g.name for g in groups if g.first), None)
        if not for_status:
            return HeadCoverage(
                pending=pending, since={}, capped=(), trunk_ref=trunk_ref,
                error=None, remedy=None, first=first,
            )
        own_id = core.branch_id(repo_root, branch, timeout)
        folders = review_folders(repo_root, branch, agent_dir, timeout)
        stands = _at_cap(repo_root, branch, agent_dir, pending, head, timeout)
        cap, capped, past_a_rename = stands.cap, stands.groups, stands.past_a_rename
        rounds_dir = core.resolve_round_dir(repo_root, branch, create=False, timeout=timeout)
        # Only the person's sign-off accepts runs under an earlier name, so no
        # round leads to the agent's sign-off on such a branch either.
        # The same goes for a capped group with rounds this branch may not have run.
        elsewhere = not (
            all(place.agent_can_read for place in stands.places.values())
            and all(place.agent_can_read for place in stands.shared.values())
        )
        may_sign = (
            bool(capped) and cap is not None and not past_a_rename and not elsewhere
            and agent_may_sign(folders, groups, pending, own_id, cap, rounds_dir)
        )
        # A capped group never runs again, so another group's round can't
        # clear its blocker, replace its old rounds, or bring its reports to this
        # branch. That round would be spent before the run stops for the user anyway.
        sign_off_open = (
            bool(capped) and cap is not None and not past_a_rename
            and agent_sign_off_open(agent_dir, own_id) and not elsewhere
            and not any(old_rounds_reach_cap(agent_dir, g, own_id, cap) for g in capped)
            and not _capped_blocker(folders, groups, capped, own_id, rounds_dir)
        )
        if may_sign and cap is not None and set(pending) <= set(capped):
            # The command recounts from the review notes too, and status
            # mustn't point at a sign-off that recount refuses. Notes it
            # can't read answer no, as the state checks do.
            from wfctl import _review_notes

            try:
                may_sign = _review_notes.agent_sign_off_counts(
                    repo_root, head, groups, cap, timeout, branch=branch, adding=stands.lines,
                ).counted
            except ReviewError:
                may_sign = False
        unreadable = bool(capped) and agent_sign_off_unreadable(agent_dir)
        accepts, accepts_error = None, None
        if capped:
            from wfctl import _review_notes

            try:
                accepts = _review_notes.sign_off_scope(
                    repo_root, agent_dir, groups, head, timeout, branch=branch,
                )
            except ReviewError as e:
                accepts_error = str(e)
    except ReviewError as e:
        return HeadCoverage(
            pending={}, since={}, capped=(), trunk_ref=trunk_ref, error=str(e),
            remedy=f"  {e.remedy}" if isinstance(e, RoundsUncountable) else None,
        )
    since = {
        group: _since(repo_root, head, reviewed.get(group), signed, timeout)
        for group in pending
    }
    return HeadCoverage(
        pending=pending, since=since, capped=capped, trunk_ref=trunk_ref,
        error=None, remedy=None, cap=cap, first=first,
        limit=stands.limit, places=stands.places,
        agent_may_sign=may_sign, agent_sign_off_open=sign_off_open,
        agent_sign_off_unreadable=unreadable, accepts=accepts, accepts_error=accepts_error,
        shared=stands.shared,
    )


def _capped_blocker(
    folders: ReviewFolders, groups: Sequence[Group], capped: Collection[str],
    branch_id: str | None, rounds_dir: Path,
) -> bool:
    """Whether a capped group's last run stops the agent's sign-off. A run
    that can't be read answers yes, as the other sign-off checks do, so
    status asks the user instead of reporting an error."""
    try:
        return any(
            last_run_blocker(folders, g, branch_id, rounds_dir)
            for g in groups if g.name in capped
        )
    except ReviewError:
        return True


def agent_may_sign(
    folders: ReviewFolders, groups: Sequence[Group], owing: Collection[str],
    branch_id: str | None, cap: int, rounds_dir: Path | None = None,
) -> bool:
    """Whether the agent's sign-off would get past the refusals that read only
    the state dir: a grant is behind the mode, the agent hasn't signed off
    since the user's last sign-off, no group in `owing` reached `cap` on old
    rounds alone, the latest run of each has completed, and no group's last
    completed run reports a blocker.

    Status and the cap refusal in `review start` both read it, so neither
    sends an unattended run toward a sign-off that refuses, and the skills
    don't file issues for one. The command's other refusals need git or the
    review notes, and it still runs every one of them itself. A state file
    that can't be read answers False, which asks the user.

    An open run counts only in a group that owes commits, as in the command.
    A first group the user signed off alone owes nothing and never runs again,
    so a run it left open when its tool hit a limit stays its latest for good.
    Callers pass `pending_at_head`'s groups, which count the agent's own
    sign-off and the command's don't. The two differ only after an agent
    sign-off since the user's last one, which this refuses first.
    """
    if not agent_sign_off_open(folders.state, branch_id):
        return False
    try:
        for name in owing:
            if old_rounds_reach_cap(folders.state, name, branch_id, cap):
                return False
            latest = latest_run(folders, name)
            if latest is not None and not latest.record.get("completed_at"):
                return False
        if any(
            last_run_blocker(folders, g, branch_id, rounds_dir) is not None for g in groups
        ):
            return False
    except ReviewError:
        return False
    return True


def agent_sign_off_open(agent_dir: Path, branch_id: str | None) -> bool:
    """Whether a grant is behind the mode and the agent hasn't signed off
    since the user's last sign-off.

    These are the agent sign-off's refusals that no review round can change.
    While either one fails, another group's round can't lead to the sign-off,
    so status and the cap refusal ask the user rather than send the run to a
    group with rounds left. The record checks the grant before it looks for
    rounds left (`agent-signs-off-at-round-cap`). A state file that can't be
    read answers False, which asks the user.
    """
    from wfctl.evidence import newest_is_grant

    try:
        if agent_sign_off_unreadable(agent_dir):
            return False
        earlier = agent_signed_off(agent_dir)
        if earlier is not None and earlier.after == signed_off(agent_dir):
            return False
    except ReviewError:
        return False
    return newest_is_grant(agent_dir, branch_id)


@dataclass(frozen=True)
class _AtCap:
    """Where the pending groups stand against the trunk's cap, for status.

    `groups` have started as many rounds as they may, and `places` holds each
    one's place in the delivery. `limit` is the cap with the rounds the user added.
    `past_a_rename` says the branch has runs under an earlier name that the person
    hasn't accepted. `shared` holds each one's place in a shared folder, where
    `places` is empty. `lines` is what the agent's sign-off would write on the
    tip before its own line.
    """

    cap: int | None = None
    limit: int | None = None
    groups: tuple[str, ...] = ()
    places: Mapping[str, CapPlace] = field(default_factory=dict)
    past_a_rename: bool = False
    shared: Mapping[str, CountPlace] = field(default_factory=dict)
    lines: tuple[str, ...] = ()


def _at_cap(
    repo_root: Path,
    branch: str,
    agent_dir: Path,
    pending: Mapping[str, tuple[str, ...]],
    head: str,
    timeout: float | None,
) -> _AtCap:
    """The pending groups' rounds, counted the way `start` counts them.

    The round folder is resolved with `create=False`, since status reads review
    state and never writes it. A sign-off covering a group's commits has
    already removed the group from `pending`, so it can't read capped here.

    A group running the last round the cap allows reads capped too, since
    `runs_started` counts the run in progress. We didn't exempt an open last
    round, because `start` has no path that resumes one: a session restarted
    mid-panel runs `review start`, which refuses at the cap, so an automatic
    row would only send it into that refusal one command later. The capped
    reason says what that refusal would, while the panel in progress can still
    finish and clear the group.
    """
    if not pending:
        return _AtCap()
    cap = trunk_rounds(repo_root, timeout, branch=branch).cap
    rounds_dir = core.resolve_round_dir(repo_root, branch, create=False, timeout=timeout)
    issue = _deliveries.issue_of(repo_root, branch, timeout=timeout)
    ledger = round_ledger(repo_root, branch, agent_dir, rounds_dir, issue, timeout)
    standings = {group: ledger.standing(group, cap) for group in pending}
    capped = tuple(g for g, stands in standings.items() if stands.used >= stands.limit)
    places = {
        g: place for g in capped
        if (place := ledger.place(repo_root, issue, g, standings[g], head)) is not None
    }
    limit = max(stands.limit for stands in standings.values())
    shared = {
        g: counted for g in capped
        if (counted := ledger.shared_place(g, standings[g])) is not None
    }
    return _AtCap(
        cap, limit, capped, places, bool(ledger.unaccepted_names()),
        shared, ledger.agent_lines(issue),
    )


def _since(
    repo_root: Path,
    head: str,
    reviewed: str | None,
    signed: Sequence[str],
    timeout: float | None,
) -> str | None:
    """The newest reviewed commit still on the branch, so a person knows where
    the unreviewed commits start.

    It's whichever of the last reviewed commit and the signed-off commits
    descends from all the others, kept only while it's an ancestor of HEAD.
    There can be three, since the agent's sign-off sits beside the person's.
    None when none is on the branch or no one of them descends from the rest,
    which reads `not reviewed yet`. Every git read here is best-effort: a
    failure gives None, since an unusual history mustn't block the review row
    over a label.
    """
    try:
        kept = [
            sha for sha in dict.fromkeys([*([reviewed] if reviewed else []), *signed])
            if is_commit(repo_root, sha, timeout)
            and (sha == head or _is_ancestor(repo_root, sha, head, timeout))
        ]
        # Every candidate is tried, not a walk that stops at the first
        # diverging pair, since a merge can descend from two commits that
        # don't descend from each other.
        for candidate in kept:
            if all(
                sha == candidate or _is_ancestor(repo_root, sha, candidate, timeout)
                for sha in kept
            ):
                return candidate
        return None
    except ReviewError:
        return None


def subjects(repo_root: Path, shas: Sequence[str], timeout: float | None = None) -> dict[str, str]:
    """Each commit's subject line, in one git call."""
    unique = list(dict.fromkeys(shas))
    if not unique:
        return {}
    shown = _git(
        repo_root, "show", "-s", "--no-walk=unsorted", "--format=%H%x00%s", *unique, "--",
        timeout=timeout,
    ).stdout
    return dict(line.split("\0", 1) for line in shown.splitlines() if "\0" in line)


def pending_lines(pending: dict[str, tuple[str, ...]], subjects: dict[str, str]) -> list[str]:
    """One line per unreviewed commit under its group, such as
    `security  9f8e7d6 test: cover an empty note`."""
    width = max((len(g) for g in pending), default=0)
    return [
        f"{group:<{width}}  {sha[:_MIN_SHA]} {subjects.get(sha, '')}".rstrip()
        for group, commits in pending.items()
        for sha in commits
    ]


def roster_lines(entries: Sequence[Entry]) -> list[str]:
    """One line per reviewer, such as `s2 claude ✓ relayed: write denied`.

    The model column is padded to the widest model in the run, so a ✓ or ✗
    lines up under the others.
    """
    id_width = max((len(e.id) for e in entries), default=0)
    width = max((len(e.model) for e in entries), default=0)
    lines = []
    for e in entries:
        mark = "✓" if e.counted else "✗"
        note = f" {e.note}" if e.note else ""
        lines.append(f"{e.id:<{id_width}} {e.model:<{width}} {mark}{note}")
    return lines


# --- relay -----------------------------------------------------------------------


_T = TypeVar("_T")


def _open_private(open_folder: Callable[[], _T]) -> _T:
    """Open a private folder, with a refusal or a failed write as the
    `ReviewError` every review command already prints."""
    try:
        return open_folder()
    except core.PrivateFolderRefused as e:
        raise ReviewError(f"{e}\n  {e.hint}") from e
    except OSError as e:
        raise ReviewError(f"can't write to the private folder for review reports: {e}") from e


def hold(folders: ReviewFolders, title: str, details: str) -> Path:
    """Save a security finding the project doesn't let wfctl file, and return
    its path."""
    title = " ".join(title.split())
    if not title:
        raise ReviewError("a held finding needs a --title")
    if not details.strip():
        raise ReviewError("a held finding needs its details on standard input")
    path = _open_private(folders.new_held_file)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Fails if the file exists, and nobody else can read it at any moment.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\nHeld: {at}\n\n{details.rstrip()}\n")
    return path


def relay(
    folders: ReviewFolders,
    groups: Sequence[Group],
    reviewer: str,
    reason: str,
    text: str,
    *,
    trunk: str | None = None,
    required: Collection[str] = (),
) -> str:
    """Save a blocked reviewer's report as that reviewer's, marked as relayed.

    The report is saved under the reviewer's id in its group's latest run, with
    a header naming the reason, so the roster can show a relay rather than pass
    it off as a report the reviewer wrote
    (`622-blocked-reviewer-relays-report.md`). The group is found by the id's
    letter. Returns the reason as saved, collapsed to one line so it can't add
    a line to the header.

    No two groups in one `wfctl.json` share a letter, but the trunk's groups
    and the branch's can, after a group is renamed on the branch. A relay then
    can't tell which run the report belongs to, so it refuses (FR-010a). When
    one of the two is a group the trunk requires, the refusal names the other
    as the one to rename, since `trunk` still needs its own. `required` is the
    names the trunk and the head's committed file list.
    """
    reason = " ".join(reason.split())
    if not reason:
        raise RelayRefused("a relay needs --reason saying why the reviewer couldn't write")
    matched = [g for g in groups if g.name[0] == reviewer[:1]]
    if len(matched) > 1 and REVIEWER_ID.fullmatch(reviewer):
        names = [g.name for g in matched]
        both = f"{', '.join(names[:-1])} and {names[-1]}"
        kept = [n for n in names if n in required]
        renamed = [n for n in names if n not in required]
        if trunk is not None and len(kept) == 1 and len(renamed) == 1:
            raise RelayRefused(
                f"reviewer {reviewer} matches two groups, {both}.\n"
                f"  {trunk} still requires {kept[0]}, so rename {renamed[0]} in wfctl.json "
                "to start with a different letter."
            )
        raise RelayRefused(
            f"reviewer {reviewer} matches two groups, {both}; rename one in wfctl.json"
        )
    group = matched[0] if matched else None
    if group is None or not REVIEWER_ID.fullmatch(reviewer):
        raise RelayRefused(f"{reviewer} isn't a reviewer in any review group")
    run = latest_run(folders, group.name)
    if run is None:
        raise NoRun(group.name)
    listed = {str(r.get("id")) for r in run.reviewers if r.get("state") == "expected"}
    if reviewer not in listed:
        raise RelayRefused(f"{reviewer} isn't a reviewer in {group.name} run {run.number:03d}")
    if run.find(report_name(reviewer)) is not None:
        raise RelayRefused(f"{reviewer} already has a report in run {run.number:03d}")
    _open_private(lambda: folders.open_reports(group.name, run.number))
    write_atomic(run.new_file(report_name(reviewer)), f"{_RELAYED}{reason}\nRelayed-at: {utc_now()}\n\n{text}")
    append_event(
        folders.state, "review-relay", group=group.name, run=run.number, id=reviewer, reason=reason,
    )
    return reason
