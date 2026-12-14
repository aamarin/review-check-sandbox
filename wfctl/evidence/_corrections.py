"""Count a branch's earlier corrections of one rule, for M2's trigger.

The `resolving-engineering-findings` skill asks for this count before every
fix, and stops a third correction of one rule until the approach is
reassessed (`fix-commit-names-corrected-rule`). The count reads three
trailers a fix commit carries: `Corrects`, `Reassessed`, and `Counted`.

This used to be a recipe of git commands the agent ran and combined by hand.
It broke eight times on #1167, each time on a case the recipe didn't cover,
and twice the agent running it miscounted. Three of those cases came from the
recipe's choice of `git log --grep`, which matches any line of a message, so
an example trailer quoted in a body reset the count. Reading git's parsed
trailers here, and testing the count against real repositories, closes that
class instead of adding a clause for each case.

The count blocks nothing. It reports the number, and the skill says what the
agent does with it.
"""
from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

# Unit and record separators, which no subject or trailer value carries.
_FIELD = "\x1f"
_VALUE = "\x1e"
_FORMAT = _FIELD.join([
    "%H",
    "%P",
    "%s",
    "%(trailers:key=Corrects,valueonly,unfold,separator=%x1e)",
    "%(trailers:key=Reassessed,valueonly,unfold,separator=%x1e)",
    "%(trailers:key=Counted,valueonly,unfold,separator=%x1e)",
])
_NONE = "none"
_SET_HEAD = "git remote set-head origin --auto"
_SET_HEAD_HINT = f"; run {_SET_HEAD}"


def _untrusted_line(text: str) -> str:
    # The skill runs the command on wfctl's own `run:` line, so text wfctl
    # didn't write, such as a trunk name from `wfctl.json`, git's stderr, or a
    # commit subject, is printed on one line and can't start a line of its own.
    # Stricter than `cli._one_line`: every whitespace character but the space
    # is also unprintable, so this one check turns line breaks such as U+2028
    # and control characters such as ESC into spaces.
    printable = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(printable.split())


class CountNotRun(Exception):
    """git couldn't show the branch's whole history, so there is no count.

    Never read as zero: a shallow clone or a missing trunk can hide an earlier
    correction while every git command still succeeds, and a zero there lets
    a third correction through with no reassessment.
    """

    def __init__(self, reason: str, remedy: str | None = None) -> None:
        reason = _untrusted_line(reason)
        super().__init__(reason)
        self.reason = reason
        self.remedy = remedy


class BadJudgment(Exception):
    """The `--counted` answer names a commit the count can't take."""

    def __init__(self, message: str) -> None:
        super().__init__(_untrusted_line(message))


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    parents: tuple[str, ...]
    corrects: tuple[str, ...]
    reassessed: tuple[str, ...]
    counted: tuple[str, ...]

    @property
    def short(self) -> str:
        return self.sha[:8]


@dataclass
class Count:
    """The earlier corrections of `names`, and what is still undecided.

    `tagged` are the commits whose `Corrects` trailer names the rule since
    the latest reassessment, which itself counts, since a reassessment
    restarts the count at one. `judged` are commits with no trailer that a
    `Counted` trailer, or this run's `--counted` answer, named, and
    `judged_by` maps each one to the commit whose trailer named it, or to
    nothing when this run's answer did. `pending` lists the commits still
    waiting on that judgment, and the count isn't final while it has any.
    `stale` is a commit whose `Counted` judgment names a commit the branch no
    longer has, such as after a rebase, so the judgment is asked for again.
    `answered` holds this run's judgment, which the fix commit records.
    """

    names: tuple[str, ...]
    reassessed_at: Commit | None = None
    tagged: list[Commit] = field(default_factory=list)
    judged: list[Commit] = field(default_factory=list)
    judged_by: dict[str, Commit | None] = field(default_factory=dict)
    pending: list[Commit] = field(default_factory=list)
    stale: Commit | None = None
    answered: list[Commit] | None = None

    @property
    def total(self) -> int:
        return len({c.sha for c in (*self.tagged, *self.judged)})

    @property
    def due(self) -> bool:
        """Whether the next correction has to wait for a reassessment."""
        return self.total >= 2

    def counted_trailers(self) -> list[str]:
        """The `Counted` lines the fix commit records, one per name, when this
        run made a judgment rather than reading one. They restate every
        commit judged so far, so a later count reads the newest judgment as
        the whole record."""
        if self.answered is None:
            return []
        shas = [c.short for c in self.judged] or [_NONE]
        return [f"Counted: {name} {sha}" for name in self.names for sha in shas]


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # Replace refs and grafts can rewrite what history reads as, so the count
    # reads the history the commits record, as the trunk checks do.
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo_root, capture_output=True, text=True,
    )


def _values(raw: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in raw.split(_VALUE) if v.strip())


def _read(repo_root: Path, *revs: str) -> list[Commit]:
    done = _git(repo_root, "log", "--topo-order", "-z", f"--format={_FORMAT}", *revs, "--")
    if done.returncode:
        raise CountNotRun(f"git log failed: {done.stderr.strip()}")
    commits = []
    for record in done.stdout.split("\0"):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, subject, corrects, reassessed, counted = record.split(_FIELD)
        commits.append(Commit(
            sha, _untrusted_line(subject), tuple(parents.split()),
            _values(corrects), _values(reassessed), _values(counted),
        ))
    return commits


def _trunk_refs(repo_root: Path) -> list[str]:
    from wfctl import _review

    try:
        return _review.trunk_refs(repo_root)
    except _review.ReviewError as e:
        # A stale `origin/HEAD` names its fix at the end of the message. It
        # moves to the remedy, so the agent runs a command wfctl wrote on its
        # own `run:` line and never one taken from the `✗` line, which can
        # carry git's error text.
        message, remedy = str(e), None
        if message.endswith(_SET_HEAD_HINT):
            message, remedy = message.removesuffix(_SET_HEAD_HINT), _SET_HEAD
        raise CountNotRun(f"wfctl can't find the trunk: {message}", remedy) from e


def _refuse_unrelated(repo_root: Path, refs: Sequence[str]) -> None:
    """With no commit in common, `HEAD --not <trunk>` is the branch's whole
    history, and the trunk's own fixes count as the branch's."""
    for ref in refs:
        if _git(repo_root, "merge-base", "HEAD", ref).returncode == 0:
            return
    # No remedy: `git remote set-head origin --auto` changes nothing for a
    # real orphan or a trunk declared in `wfctl.json`, and an agent that runs
    # it counts again in a loop. A person decides which branch is the trunk.
    raise CountNotRun(
        f"the branch shares no commit with the trunk ({', '.join(refs)}), "
        "so wfctl can't tell the branch's work from the trunk's",
    )


def _refuse_shallow(repo_root: Path) -> None:
    shallow = _git(repo_root, "rev-parse", "--is-shallow-repository")
    if shallow.returncode:
        raise CountNotRun(f"git can't say whether this clone is shallow: {shallow.stderr.strip()}")
    if shallow.stdout.strip() == "true":
        raise CountNotRun(
            "this clone is shallow, so git can't show every earlier correction",
            "git fetch --unshallow",
        )


def _counted(commit: Commit, names: Sequence[str]) -> list[str]:
    """The commits `commit`'s `Counted` lines name for one of `names`, or
    `none`. Empty when it judges none of them."""
    return [
        parts[1] for parts in (v.split() for v in commit.counted)
        if len(parts) == 2 and parts[0] in names
    ]


def _resolve(repo_root: Path, ref: str, among: dict[str, Commit]) -> Commit | None:
    found = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return among.get(found.stdout.strip()) if found.returncode == 0 else None


def count_corrections(
    repo_root: Path,
    rule: str,
    aliases: Sequence[str] = (),
    answer: Sequence[str] | None = None,
) -> Count:
    """Count the branch's earlier corrections of `rule`, under any of its names.

    `answer` is the agent's judgment of the pending commits: the ones it read
    and found corrected the rule, or `["none"]`. Without one, a branch that
    adopted the trailers partway reports those commits as pending.
    """
    names = tuple(dict.fromkeys((rule, *aliases)))
    _refuse_shallow(repo_root)
    refs = _trunk_refs(repo_root)
    _refuse_unrelated(repo_root, refs)
    branch = _read(repo_root, "HEAD", "--not", *refs)
    result = Count(names)

    result.reassessed_at = next(
        (c for c in branch if set(c.reassessed) & set(names)), None,
    )
    # The window the count reads: the branch's whole history, or after a
    # reassessment the reassessing commit and everything the branch added that
    # isn't behind it, so a fix merged in from a side branch after the
    # reassessment still counts.
    behind = (*refs, *result.reassessed_at.parents) if result.reassessed_at else refs
    window = _read(repo_root, "HEAD", "--not", *behind) if result.reassessed_at else branch
    result.tagged = [c for c in window if set(c.corrects) & set(names)]
    if result.reassessed_at is not None and result.reassessed_at.sha not in {
        c.sha for c in result.tagged
    }:
        # The reassessing commit is the first correction after it, with or
        # without its own `Corrects` trailer.
        result.tagged.append(result.reassessed_at)

    # Every commit in the window with no trailer at all, merged in or not,
    # since a fix made on a side branch can join the branch after a judgment
    # was made. A merge commit carries no fix of its own, and the reassessing
    # commit already counts. The two reads of history give different objects
    # for one commit, so commits are matched by id.
    reassessed = result.reassessed_at.sha if result.reassessed_at else None
    candidates = [
        c for c in window
        if not c.corrects and len(c.parents) < 2 and c.sha != reassessed
    ]
    waiting = candidates
    # Each judgment restates every earlier one, so the newest is the whole
    # record. A judgment that covered only the commits new since the last one
    # let a later `none` cover a commit an earlier judgment counted, once a
    # rebase made that judgment stale.
    judge = next((c for c in window if _counted(c, names)), None)
    if judge is not None:
        by_sha = {c.sha: c for c in window}
        named = [_resolve(repo_root, ref, by_sha) for ref in _counted(judge, names) if ref != _NONE]
        if any(c is None for c in named):
            # A rebase or an amend gives each commit a new id. Dropping the
            # ids the branch no longer has would lower the count, so every
            # commit is asked about again.
            result.stale = judge
        else:
            for c in named:
                if c is not None and c.sha not in result.judged_by:
                    result.judged.append(c)
                    result.judged_by[c.sha] = judge
            # A judgment covers only the commits behind the fix commit that
            # carries it. One made later, or merged in later, was never in
            # front of it.
            covered = {c.sha for c in _read(repo_root, judge.sha, "--not", *behind)}
            waiting = [c for c in candidates if c.sha not in covered]

    if answer is None:
        result.pending = waiting
        return result
    if not waiting:
        raise BadJudgment("no commit is waiting on a judgment of this rule")
    allowed = {c.sha: c for c in waiting}
    result.answered = []
    if list(answer) != [_NONE]:
        for ref in answer:
            commit = _resolve(repo_root, ref, allowed)
            if commit is None:
                raise BadJudgment(f"{ref} isn't one of the commits waiting on a judgment")
            result.answered.append(commit)
    for commit in result.answered:
        if commit.sha not in result.judged_by:
            result.judged.append(commit)
            result.judged_by[commit.sha] = None
    return result
