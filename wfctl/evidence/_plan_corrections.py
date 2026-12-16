"""How often a plan review finding's rule was already corrected (#1190).

`/plan-review` reassesses its approach before a third fix of one rule, so it
needs the number of earlier fixes. A report can't give it, since a finding that
reopens loses its `fixed` status and its earlier fix with it. The saved rounds
keep every fix, so the count comes from them, and it's unknown whenever some of
that history is missing (`plan-corrections-from-round-records`).

`count_plan` applies the rules to values that are already parsed, and
`read_history` reads the files. Generated histories test the first one without
writing a file for each.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PLAN_FINDING = re.compile(r"PR-\d+", re.ASCII)


@dataclass(frozen=True)
class Entry:
    """One finding in one saved round. `same_as` is a finding's ID."""

    status: str
    disposition: str | None = None
    same_as: str | None = None


@dataclass(frozen=True)
class SavedRound:
    at: datetime
    entries: dict[str, Entry]


@dataclass(frozen=True)
class Section:
    """One review's section of the scan file. `at` is None when its heading
    has no time wfctl can read."""

    at: datetime | None
    reviewed: str | None
    heading: str = ""


@dataclass(frozen=True)
class Baseline:
    """A reassessment's `Round` line. `round` is None when it can't be read."""

    finding: str
    round: int | None
    after: frozenset[str] = frozenset()
    text: str = ""


@dataclass(frozen=True)
class History:
    """What the files in the spec folder say. A round is None when its file
    can't be read, and `sections` is None when there's no scan file to read."""

    rounds: dict[int, SavedRound | None]
    repeats: tuple[tuple[str, str], ...] = ()
    sections: tuple[Section, ...] | None = ()
    baselines: tuple[Baseline, ...] = ()
    lost: tuple[int | None, ...] = ()
    scan_problem: str = "scans/plan-review.md is missing"
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class Gap:
    """One reason the count is unknown. A `lost` one holds for every finding
    and after a reassessment, since a link between any two may be gone."""

    text: str
    lost: bool = False


@dataclass(frozen=True)
class PlanCorrection:
    """One fix of one finding. `disposition` is None when the fix shows only
    as a later `fixed` status."""

    round: int
    finding: str
    disposition: str | None


@dataclass(frozen=True)
class PlanCount:
    finding: str
    corrections: tuple[PlanCorrection, ...]
    baseline: Baseline | None
    total: int
    total_known: bool
    missing: tuple[Gap, ...]
    # What the next reassessment's `Round` line names. None when the latest
    # round can't be read, so no line could be right.
    next_round: int | None
    next_after: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.corrections)

    @property
    def due(self) -> bool:
        return not self.missing and self.count >= 2

    @property
    def round_line(self) -> str | None:
        if self.next_round is None:
            return None
        after = f", after {', '.join(self.next_after)}" if self.next_after else ""
        return f"- Round: {self.next_round:03d}{after}"


class PlanNotRecorded(Exception):
    """The current report has no saved round, so its findings aren't in the history."""


def count_plan(history: History, finding: str) -> PlanCount:
    """How many times the rule behind `finding` was corrected."""
    return PlanCount(finding, (), None, -1, False, (), None, ())


def read_history(spec_dir: Path) -> History:
    """What the files in `spec_dir` say about its plan reviews."""
    return History({})
