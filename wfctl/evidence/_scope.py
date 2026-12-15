"""The branch's agreed scope, and whether the issue still says the same thing.

The issue is edited on the tracker, and the work on a branch was agreed from one
version of it. This module keeps that version in the branch's spec folder, with
a row for each edit someone has settled, so a later session can tell a new
requirement from a typo fix it has already judged
(`docs/architecture/agreed-scope-kept-with-specs.md`).
"""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

AGREED = "agreed-scope.md"
JUDGED = "judged-scope.md"
CHANGES = "scope-changes.md"

SAVE_REFUSALS: tuple[str, ...] = ()


class Scope(NamedTuple):
    """What the check found."""

    state: str
    text_id: str | None = None


class Result(NamedTuple):
    """How a command that writes ended: its exit code, its lines, and the name
    of the refusal when it refused."""

    exit_code: int
    lines: list[str]
    refusal: str | None = None


def scope_state(repo_root: Path, branch: str) -> Scope:
    return Scope("")


def scope_lines(scope: Scope) -> list[str]:
    return []


def scope_exit_code(scope: Scope) -> int:
    return 0


def save_scope(
    repo_root: Path, branch: str, *, by: str | None = None,
    where: str | None = None, reason: str | None = None,
) -> Result:
    return Result(0, [])
