"""Delivery measurement: what a branch's delivery cost and how it was reviewed.

Each source (agent logs, review records, the event log, git) is read into
records, the records file only grows, and the summary is computed from that
file alone (`docs/architecture/design/1143-summary-derives-from-records.md`).

Every agent in the install's list has an entry in `READERS`
(`agent-facts-stay-per-context`).
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, NamedTuple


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


if TYPE_CHECKING:
    from ._collect import Collected, collect, collect_if_enrolled, measurement_folder
    from ._records import UnknownFormat
    from ._render import compact

_LAZY = {"Collected": "._collect", "collect": "._collect", "measurement_folder": "._collect",
         "collect_if_enrolled": "._collect", "UnknownFormat": "._records",
         "compact": "._render"}


def __getattr__(name: str) -> object:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


__all__ = ["AgentReader", "Collected", "READERS", "UnknownFormat", "collect", "collect_if_enrolled",
           "compact", "measurement_folder"]
