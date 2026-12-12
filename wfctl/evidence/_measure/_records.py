"""The records file, and the values computed from it."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

FORMAT = "measure-records 2"
SCHEMA = 1


class UnknownFormat(Exception):
    """A records file or summary written by a version this wfctl can't read."""


@dataclass
class Records:
    by_id: dict[tuple[str, str], dict] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    damaged: list[str] = field(default_factory=list)

    def warnings(self) -> list[str]:
        return []


def read_records(path: Path) -> Records:
    return Records()


def merge(stored: Records, new: Iterable[dict]) -> Records:
    return stored


def write_records(path: Path, records: Records) -> None:
    return None


def read_summary(path: Path) -> dict:
    return {}


def value(amount: float | None, unit: str, source: str, *, availability: str = "measured",
          attribution: str = "recorded", reason: str | None = None) -> dict:
    return {}


def unavailable(unit: str, source: str, reason: str) -> dict:
    return {}


def total(parts: list[dict], unit: str, source: str) -> dict:
    return {}
