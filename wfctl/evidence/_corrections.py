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


class CountNotRun(Exception):
    """git couldn't show the branch's whole history, so there is no count.

    Never read as zero: a shallow clone or a missing trunk can hide an earlier
    correction while every git command still succeeds, and a zero there lets
    a third correction through with no reassessment.
    """

    def __init__(self, reason: str, remedy: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remedy = remedy


class BadJudgment(Exception):
    """The `--counted` answer names a commit the count can't take."""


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
    restarts the count at one. `judged` are commits from before the branch's
    trailers that a `Counted` trailer, or this run's `--counted` answer,
    named. `pending` lists the commits still waiting on that judgment, and
    the count isn't final while it has any. `stale` is a commit whose
    `Counted` judgment names a commit the branch no longer has, such as after
    a rebase, so the judgment is asked for again.
    """

    names: tuple[str, ...]
    reassessed_at: Commit | None = None
    tagged: list[Commit] = field(default_factory=list)
    judged: list[Commit] = field(default_factory=list)
    judged_in: Commit | None = None
    pending: list[Commit] = field(default_factory=list)
    stale: Commit | None = None

    @property
    def total(self) -> int:
        return len({c.sha for c in (*self.tagged, *self.judged)})

    @property
    def due(self) -> bool:
        """Whether the next correction has to wait for a reassessment."""
        return self.total >= 2

    def counted_trailers(self) -> list[str]:
        """The `Counted` lines the fix commit records, one per name, when this
        run made the judgment rather than reading it."""
        if self.reassessed_at is not None or self.judged_in is not None:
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
            sha, subject, tuple(parents.split()),
            _values(corrects), _values(reassessed), _values(counted),
        ))
    return commits


def _trunk_refs(repo_root: Path) -> list[str]:
    from wfctl import _review

    try:
        return _review.trunk_refs(repo_root)
    except _review.ReviewError as e:
        raise CountNotRun(f"wfctl can't find the trunk: {e}") from e


def _refuse_unrelated(repo_root: Path, refs: Sequence[str]) -> None:
    """With no commit in common, `HEAD --not <trunk>` is the branch's whole
    history, and the trunk's own fixes count as the branch's."""
    for ref in refs:
        if _git(repo_root, "merge-base", "HEAD", ref).returncode == 0:
            return
    raise CountNotRun(
        f"the branch shares no commit with the trunk ({', '.join(refs)})",
        "git remote set-head origin --auto",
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


def _counted(commits: Sequence[Commit], names: Sequence[str]) -> tuple[Commit | None, list[str]]:
    """The newest commit whose `Counted` lines judge one of `names`, and the
    commits those lines name, or `none`."""
    for commit in commits:
        named = [
            parts[1] for parts in (v.split() for v in commit.counted)
            if len(parts) == 2 and parts[0] in names
        ]
        if named:
            return commit, named
    return None, []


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
    if result.reassessed_at is not None:
        # The reassessing commit and everything the branch added that isn't
        # behind it, so a fix merged in from a side branch after the
        # reassessment still counts.
        since = _read(repo_root, "HEAD", "--not", *refs, *result.reassessed_at.parents)
        result.tagged = [c for c in since if set(c.corrects) & set(names)]
        # The reassessing commit is the first correction after it, with or
        # without its own `Corrects` trailer.
        if result.reassessed_at.sha not in {c.sha for c in result.tagged}:
            result.tagged.append(result.reassessed_at)
        if answer is not None:
            raise BadJudgment(
                f"{result.reassessed_at.short} reassessed the rule, so there is nothing to judge"
            )
        return result

    result.tagged = [c for c in branch if set(c.corrects) & set(names)]
    by_sha = {c.sha: c for c in branch}
    result.judged_in, named = _counted(branch, names)
    if result.judged_in is not None:
        judged = [_resolve(repo_root, ref, by_sha) for ref in named if ref != _NONE]
        if all(c is not None for c in judged):
            if answer is not None:
                raise BadJudgment(f"{result.judged_in.short} already judged these commits")
            result.judged = [c for c in judged if c is not None]
            return result
        # A rebase or an amend gives each commit a new id. Dropping the ids
        # the branch no longer has would lower the count, so the judgment is
        # asked for again.
        result.stale, result.judged_in = result.judged_in, None

    # Every commit with no trailer at all, merged in or not, since a fix made
    # on a side branch before adoption can join the branch after its first
    # trailer. A merge commit carries no fix of its own.
    candidates = [c for c in branch if not c.corrects and len(c.parents) < 2]
    if answer is None:
        result.pending = candidates
        return result
    if list(answer) == [_NONE]:
        return result
    allowed = {c.sha: c for c in candidates}
    for ref in answer:
        commit = _resolve(repo_root, ref, allowed)
        if commit is None:
            raise BadJudgment(f"{ref} isn't one of the commits waiting on a judgment")
        result.judged.append(commit)
    return result
