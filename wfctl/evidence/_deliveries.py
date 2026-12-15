"""An issue's deliveries, and how many review rounds each one has left.

A delivery is one merge of an issue. Each one gets its own rounds, and only the
user opens the next one or adds rounds to the open one
(`delivery-rounds-follow-branch`). The issue's tally keeps counting up across
deliveries, and `deliveries.json` beside it records each group's count when a
delivery opened (`1207-delivery-records-start-counts`).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Added:
    """Rounds the user added to a delivery. `authorization` counts up across
    the issue, shared with openings."""

    authorization: int
    rounds: int
    at: str


@dataclass(frozen=True)
class Delivery:
    number: int
    opened_at: str
    started: Mapping[str, int] = field(default_factory=dict)
    authorization: int | None = None
    branch: str | None = None
    earlier: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    added: tuple[Added, ...] = ()


@dataclass(frozen=True)
class SignOff:
    """The user's latest sign-off for every group."""

    sha: str
    rounds: Mapping[str, int] | None = None
    authorization: int = 0
    earlier: Mapping[str, Mapping[str, int]] = field(default_factory=dict)


@dataclass(frozen=True)
class Standing:
    """Where one group stands against the round cap."""

    count: int
    start: int
    used: int
    limit: int


def open_delivery(repo_root: Path, branch: str) -> Delivery:
    return Delivery(0, "")


def standing(
    group: str, count: int, cap: int, *, delivery: Delivery | None, signed: SignOff | None,
) -> Standing:
    return Standing(count, 0, 0, 0)
