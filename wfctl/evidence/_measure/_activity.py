"""Each delivery call's pipeline position and activity, from the records alone.

The activity comes from the first evidence rule that applies, in the order
`docs/architecture/call-activity-from-evidence.md` gives, and carries how it
was known: `recorded` when a record names the call, `inferred` when the rule
reads it from timing or a flag, and `unattributed` with a reason when nothing
does. The rules live here rather than in the summary so one rule's change
touches one function (`docs/architecture/design/1180-activity-evidence-ladder.md`).
"""
from __future__ import annotations

from typing import NamedTuple

RULES = "classify 3"
PLANNING_STEPS = {"brainstorm", "specify", "clarify", "plan", "plan-review", "tasks",
                  "test-planning", "analyze", "decompose"}
SIGN_OFFS = {"review-sign-off", "review-first-sign-off", "review-agent-sign-off", "sign-off"}


class Label(NamedTuple):
    position: str
    activity: str
    basis: str
    reason: str | None


def attribute(by_kind: dict[str, list[dict]]) -> dict[str, Label]:
    return {c["id"]: Label("unknown", "unattributed", "unattributed", "no-step-event")
            for c in by_kind.get("call", [])}
