"""One record per plan review and testing review round (#1182)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Reported:
    """One finding as the reviewer's report gives it."""

    id: str
    severity: str
    status: str


@dataclass(frozen=True)
class RecordedRound:
    review: str
    round: int
    count: int
    undecided: int
    path: Path


def read_findings(review: str, text: str) -> list[Reported]:
    return []


def record_round(repo_root: Path, spec_dir: Path, review: str, table: Path) -> RecordedRound:
    return RecordedRound(review, 0, 0, 0, spec_dir)


def missing_entries(reported: list[Reported], record: dict) -> list[str]:
    return []


def undecided_majors(spec_dir: Path) -> list[str]:
    return []
