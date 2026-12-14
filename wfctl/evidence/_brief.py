"""The brief of a review group's earlier runs, which every reviewer in a later
run reads (`review-brief-from-records`).

`build_brief` takes plain values and reads no file and runs no git command.
`_review.start` gathers the earlier runs, the finding records, and which
correcting commits are still on the branch, and hands them in. That keeps the
format of #1159's finding records in the one reader `start` calls, which is the
change `696-brief-written-at-start` is built to absorb, and lets the tests build
a brief without a repository.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

# The five dispositions `resolving-engineering-findings` gives, in its order,
# which is the order the `earlier` line counts them in.
DISPOSITIONS = ("applied", "accepted", "rejected", "unverified", "deferred")


@dataclass(frozen=True)
class Finding:
    """One finding an earlier run raised, as #1159's record gives it.

    The fields follow the list design.md asks #1159 for, and they're
    provisional until #1159 agrees them.
    """

    id: str
    run: int
    path: str
    line: int | None
    summary: str
    priority: str
    disposition: str
    reason: str
    corrected_by: tuple[str, ...] = ()
    issue: str | None = None


@dataclass(frozen=True)
class RunFindings:
    """One run's recorded findings. An empty tuple means the run had none,
    which is a different fact from the run's findings being unrecorded."""

    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class EarlierRun:
    """One earlier run of the group, as `start` read it.

    `readable` is False when the run's `run.json` couldn't be read or had the
    wrong shape, and then nothing else about the run is known. `findings` is
    None when the run's findings are unrecorded.
    """

    number: int
    readable: bool
    commits: int = 0
    reviewers: tuple[str, ...] = ()
    completed: bool = False
    findings: RunFindings | None = None


# Called with the group and an earlier run's number. None means the run's
# findings are unrecorded.
FindingReader = Callable[[str, int], RunFindings | None]


@dataclass(frozen=True)
class Brief:
    """What `build_brief` returns: the file's text, the runs it drew on, the
    disposition counts over recorded runs, and the `earlier` line without its
    prefix."""

    text: str
    runs: tuple[EarlierRun, ...]
    counts: Mapping[str, int] = field(default_factory=dict)
    line: str = ""


def build_brief(
    group: str,
    branch: str | None,
    earlier: Sequence[EarlierRun],
    commits: Sequence[str],
    rewritten: frozenset[str] = frozenset(),
) -> Brief:
    return Brief("", tuple(earlier))
