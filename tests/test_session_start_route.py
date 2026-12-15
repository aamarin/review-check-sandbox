"""`wfctl status --session` says how the session starts (#434, #1172).

Step 8 of `/start-session` held a four-row table the agent walked every session,
and the table had no row for a handoff the last stop left unchanged. An agent
quoted its first action and redid work the session before had committed. wfctl
now works the route out from facts it already reads, so each row is a case here
(`session-report-names-start-route`).
"""
from __future__ import annotations

import pytest

from tests.test_session_report import _BASE, _handoff, _readers, _render
from wfctl.session import _session_report

STOP = "2026-12-14T09:12:40Z"
ISSUE = {**_BASE, "next_command": "/speckit.plan"}
TRUNK = {**ISSUE, "issue": "unknown", "branch": "main"}
PLACEHOLDER = _handoff().replace("- [ ] Run the suite", "- [ ] (fill in)")
# `worktree-handoff`'s shape: no scaffold title and no `Next Session TODO`.
WORKTREE_HANDOFF = "# Handoff\n\n## Where to start\nRebase, then run the suite.\n"
BODY = ("title:\tSession start\n--\nbody text", "ok")


def _issue_read(text: str | None, code: str) -> dict:
    return {("verbs", "view"): (text, code)}


def _report(base: dict = ISSUE, **over) -> dict:
    return _session_report.build_session_report(
        base, _readers(**{"handoff": _handoff, "answers": _issue_read(*BODY), **over}),
    )


def _start_line(payload: dict) -> str:
    lines = [line for line in _render(payload).splitlines() if line.startswith("Start:")]
    assert len(lines) == 1, lines
    return lines[0]


# --- an issue branch ---


@pytest.mark.parametrize("handoff", [_handoff(), WORKTREE_HANDOFF])
def test_a_fresh_handoff_starts_the_session(handoff: str) -> None:
    """C1. A `worktree-handoff` document has no TODO section by design, so
    reading that as "no first action" would skip the fullest handoffs there
    are."""
    payload = _report(handoff=lambda: handoff)

    assert payload["start"]["route"] == "handoff"
    assert _start_line(payload) == (
        "Start: from the handoff · quote its first action, or take /speckit.plan if it names none"
    )


@pytest.mark.parametrize(("handoff", "reason"), [
    (None, "no handoff on this branch"),
    ("", "the handoff is empty"),
    (" \n\n", "the handoff is empty"),
    (PLACEHOLDER, "the handoff names no first action"),
])
def test_an_issue_branch_with_no_first_action_starts_from_the_pipeline(
    handoff: str | None, reason: str,
) -> None:
    """C2. A handoff file that exists isn't a first action, so a scaffold nobody
    filled in routes the same as no file."""
    payload = _report(handoff=lambda: handoff)

    assert payload["start"]["route"] == "pipeline"
    assert payload["start"]["reason"] == reason
    assert _start_line(payload) == f"Start: from the pipeline · /speckit.plan · {reason}"


@pytest.mark.parametrize("code", ["timeout", "failed", "no-tracker", "bad-config", "unsupported"])
def test_an_unread_issue_with_no_first_action_asks(code: str) -> None:
    """C8. With no handoff, the issue is the only thing that says what the
    branch is for, so a read with no answer leaves nothing to start from."""
    payload = _report(handoff=lambda: None, answers=_issue_read(None, code))

    assert payload["start"]["route"] == "ask"
    assert _start_line(payload) == f"Start: ask · the issue read has no answer ({code})"


@pytest.mark.parametrize(("text", "route"), [
    ("title:\tSession start\n--", "ask"),
    ("title:\tSession start\n--\n  \n\n", "ask"),
    ("title:\tSession start\n--\nbody text", "pipeline"),
    # A custom backend that prints no `--` line. Its shape isn't known, so wfctl
    # can't say the body is empty.
    ("title: Session start", "pipeline"),
])
def test_an_empty_issue_body_asks_only_when_wfctl_can_tell(text: str, route: str) -> None:
    """C8, C27."""
    payload = _report(handoff=lambda: None, answers=_issue_read(text, "ok"))

    assert payload["start"]["route"] == route
    if route == "ask":
        assert _start_line(payload) == "Start: ask · the issue body is empty"


def test_a_failed_issue_read_does_not_stop_a_session_with_a_handoff() -> None:
    """The handoff says what to do, so the tracker being down costs nothing."""
    payload = _report(answers=_issue_read(None, "timeout"))

    assert payload["start"]["route"] == "handoff"


# --- a trunk branch ---


@pytest.mark.parametrize("last_stop", ["wrapped", "none"])
def test_a_trunk_branch_whose_work_was_not_cut_off_asks(last_stop: str) -> None:
    """C6. `main` names no work of its own, so a finished session there leaves
    the next one a suggestion and not an instruction."""
    named = _report(TRUNK, last_stop=lambda: last_stop)
    unnamed = _report(TRUNK, last_stop=lambda: last_stop, handoff=lambda: PLACEHOLDER)
    missing = _report(TRUNK, last_stop=lambda: last_stop, handoff=lambda: None)

    assert named["start"]["route"] == "ask-default"
    assert _start_line(named) == (
        f"Start: ask, with a default · trunk branch, last stop {last_stop} · "
        "offer the handoff's first action"
    )
    assert unnamed["start"]["route"] == missing["start"]["route"] == "ask"
    assert _start_line(unnamed) == "Start: ask · trunk branch, no first action in the handoff"
    assert _start_line(missing) == "Start: ask · trunk branch, no handoff"


def test_a_trunk_branch_cut_off_partway_routes_as_an_issue_branch_does() -> None:
    """C7. A restart on `main` continues the work it interrupted."""
    fresh = _report(TRUNK, last_stop=lambda: "continued")
    stale = _report(TRUNK, last_stop=lambda: "continued", stale_since=lambda: STOP)

    assert fresh["start"]["route"] == "handoff"
    assert stale["start"]["route"] == "check"


def test_a_stale_handoff_on_a_finished_trunk_branch_still_asks() -> None:
    """C7. The person is asked either way, so checking the handoff first would
    only delay the question."""
    payload = _report(TRUNK, last_stop=lambda: "wrapped", stale_since=lambda: STOP)

    assert payload["start"]["route"] == "ask-default"


# --- the rule order ---


@pytest.mark.parametrize(("base", "route"), [(ISSUE, "pipeline"), (TRUNK, "ask")])
def test_a_stale_handoff_with_no_first_action_has_nothing_to_check(base: dict, route: str) -> None:
    """C39. The check route asks whether the first action was done, so a handoff
    that names none skips it. The notice still tells the user it's stale."""
    payload = _report(base, handoff=lambda: PLACEHOLDER, stale_since=lambda: STOP)

    assert payload["start"]["route"] == route
    assert "stale-handoff" in [n["kind"] for n in payload["notices"]]


@pytest.mark.parametrize("over", [
    {}, {"handoff": lambda: None}, {"stale_since": lambda: STOP},
    {"handoff": lambda: None, "answers": _issue_read(None, "failed")},
])
def test_a_complete_story_never_prints_none_as_its_next_command(over: dict) -> None:
    """C40. The pipeline names no command once the story is complete, and a
    line reading "take None" is one an agent tries to run."""
    payload = _report({**ISSUE, "next_command": None}, **over)

    assert payload["start"]["next_command"] is None
    assert payload["start"]["route"]
    out = _render(payload)
    block = out[out.index("Start:"):out.index("Handoff")]
    assert "None" not in block
    if payload["start"]["route"] != "ask":
        assert "the story is complete" in block
