"""Delivery measurement: what a branch's delivery cost and how it was reviewed.

Each source (agent logs, review records, the event log, git) is read into
records, the records file only grows, and the summary is computed from that
file alone (`docs/architecture/design/1143-summary-derives-from-records.md`).

Every agent in the install's list has an entry in `READERS`
(`agent-facts-stay-per-context`).
"""
from __future__ import annotations

from typing import NamedTuple


class AgentReader(NamedTuple):
    """How one agent's usage is read. `module` is None when nobody has measured
    the agent, and its usage values are then `unavailable`."""

    module: str | None
    note: str


_NOT_MEASURED = AgentReader(None, "nobody has measured this agent")

READERS: dict[str, AgentReader] = {
    "claude": AgentReader("._claude", "reads Claude Code's session logs"),
    "codex": _NOT_MEASURED,
    "bob": _NOT_MEASURED,
    "copilot": _NOT_MEASURED,
}


def collect(*args: object, **kwargs: object) -> None:
    """Collect the measured branch's records and write the three files."""
    raise NotImplementedError


def collect_if_enrolled(*args: object, **kwargs: object) -> None:
    """Collect only when the branch's issue has the `measure` label now."""
    raise NotImplementedError


__all__ = ["AgentReader", "READERS", "collect", "collect_if_enrolled"]
