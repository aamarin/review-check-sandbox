"""Activity attribution: which evidence labels each delivery call.

`wfctl measure` used to label every call after the first review as review or
correction. On #1167 that put 77% of the branch's calls under review, most of
them coordinator work no review record names (#1180). These tests pin the
ordered evidence rules that replaced it, one rule or boundary per test.
"""
from __future__ import annotations

import pytest

from wfctl.evidence._measure._activity import RULES, attribute

DAY = "2026-12-01"


def at(clock: str, ms: bool = True) -> str:
    return f"{DAY}T{clock}{'.000' if ms else ''}Z"


def call(cid: str, clock: str, *, session: str = "a", subagent: str | None = None,
         **flags: object) -> dict:
    return {"kind": "call", "id": cid, "ts": at(clock), "session": session, "subagent": subagent,
            "role": "subagent" if subagent else "coordinator", "review": False, "verify": False,
            "commit": False, "writes": False, "measurement": False, **flags}


def event(name: str, clock: str, **fields: object) -> dict:
    return {"kind": "event", "id": f"{clock}/{name}", "ts": at(clock, ms=False), "event": name,
            **fields}


def run(group: str, number: int, started: str | None, completed: str | None) -> dict:
    return {"kind": "review-run", "id": f"{group}/{number}", "group": group, "run": number,
            "ts": started and at(started, ms=False), "started": started and at(started, ms=False),
            "completed": completed and at(completed, ms=False)}


def report(group: str, number: int, slot: str, **severities: int) -> dict:
    return {"kind": "review-report", "id": f"{group}/{number}/{slot}", "group": group,
            "run": number, "slot": slot, "severities": severities}


def commit(sha: str, clock: str, corrects: bool | None = True) -> dict:
    found = {"kind": "commit", "id": sha, "ts": at(clock, ms=False), "sha": sha}
    if corrects is not None:
        found["corrects"] = corrects
    return found


def label(*records: dict) -> dict:
    by_kind: dict[str, list[dict]] = {}
    for record in records:
        by_kind.setdefault(record["kind"], []).append(record)
    return {cid: (found.activity, found.basis, found.reason)
            for cid, found in attribute(by_kind).items()}


def positions(*records: dict) -> dict:
    by_kind: dict[str, list[dict]] = {}
    for record in records:
        by_kind.setdefault(record["kind"], []).append(record)
    return {cid: found.position for cid, found in attribute(by_kind).items()}


IMPLEMENT = event("start", "09:00:00", step="implement")
# A completed security run that reported one finding, 10:00 - 10:10.
REVIEWED = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1", major=1))


def test_the_rules_version_is_classify_3() -> None:
    """A summary under the old rules can't be compared row by row with one under these."""
    assert RULES == "classify 3"


def test_a_report_slot_outranks_a_verification_command_and_a_description_alone_is_inferred() -> None:
    """C1. A reviewer that runs `pytest` is still reviewing, so the report link
    wins, and a description is weaker evidence than a link."""
    found = label(IMPLEMENT, *REVIEWED,
                  call("r1", "10:01:00", subagent="x", review=True, verify=True,
                       group="security", run=1, slot="s1"),
                  call("r2", "10:02:00", subagent="y", review=True))
    assert found["r1"] == ("review", "recorded", None)
    assert found["r2"] == ("review", "inferred", None)


def test_a_plan_review_writer_is_recorded_review_and_its_coordinator_stays_planning() -> None:
    """C2. A plan review runs before any code review, and only its reviewer is reviewing."""
    pass_record = {"kind": "review-pass", "id": "plan/1", "ts": at("08:30:00"),
                   "session": "a", "writer": "w"}
    found = label(event("start", "08:00:00", step="plan"), pass_record,
                  call("c1", "08:10:00"), call("w1", "08:20:00", subagent="w"))
    assert found["w1"] == ("review", "recorded", None)
    assert found["c1"] == ("planning", "inferred", None)


def test_a_run_that_found_something_opens_a_correction_window_and_one_that_found_nothing_does_not() -> None:
    """C3. Work after a clean review isn't correction just because it follows a review."""
    found = label(IMPLEMENT, *REVIEWED, call("c1", "10:20:00"),
                  event("review-start", "11:00:00", group="code"),
                  run("code", 1, "11:00:00", "11:10:00"), report("code", 1, "c1", major=0),
                  call("c2", "11:20:00"))
    assert found["c1"] == ("correction", "inferred", None)
    assert found["c2"] == ("unattributed", "unattributed", "no-evidence-after-review")


def test_a_commit_carrying_corrects_makes_its_call_correction_after_the_last_run() -> None:
    """C4. The trailer is the fix commit's own record, so no window is needed."""
    clean = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))
    found = label(IMPLEMENT, *clean, event("start", "10:30:00", step="pre-open"),
                  call("c1", "11:00:00", commit=True), commit("abc", "11:00:01"),
                  call("c2", "11:05:00"))
    assert found["c1"] == ("correction", "inferred", None)


def test_before_any_review_the_position_gives_planning_or_implementation() -> None:
    """C5. With no review evidence the step is the best evidence there is, and
    a call before any step event has none."""
    found = label(call("c0", "07:00:00"), event("start", "08:00:00", step="plan"),
                  call("c1", "08:10:00"), event("resume", "09:00:00", step="implement"),
                  call("c2", "09:10:00"))
    assert found["c0"] == ("unattributed", "unattributed", "no-step-event")
    assert found["c1"] == ("planning", "inferred", None)
    assert found["c2"] == ("implementation", "inferred", None)


def test_a_subagent_takes_its_coordinators_label_at_its_first_call() -> None:
    """C6. An explore subagent does what its coordinator was doing when it
    started, even when its later calls fall after the window closes."""
    found = label(IMPLEMENT, *REVIEWED, call("c1", "10:20:00"),
                  call("e1", "10:21:00", subagent="explore"),
                  event("review-start", "10:30:00", group="code"),
                  call("e2", "10:31:00", subagent="explore"),
                  run("code", 1, "10:30:00", "10:40:00"), report("code", 1, "c1"),
                  call("c2", "10:50:00"), call("e3", "10:51:00", subagent="late"))
    assert found["e1"] == ("correction", "inferred", None)
    assert found["e2"] == ("correction", "inferred", None)
    assert found["e3"] == ("unattributed", "unattributed", "no-evidence-after-review")


@pytest.mark.parametrize(("spans", "concurrent"), [
    ((("10:01:00", "10:05:00"), ("10:03:00", "10:08:00")), True),
    ((("10:01:00", "10:03:00"), ("10:04:00", "10:08:00")), False),
    ((("10:01:00", "10:03:00"), ("10:03:00", "10:08:00")), False),
], ids=["overlapping", "following", "touching"])
def test_two_sessions_in_a_run_window_are_concurrent_only_when_their_spans_overlap(
        spans: tuple, concurrent: bool) -> None:
    """C7. A restart replaces a session rather than running beside it, so
    sessions that follow one another, or touch at one second, keep the label."""
    (a1, a2), (b1, b2) = spans
    found = label(IMPLEMENT, run("security", 1, "10:00:00", "10:10:00"),
                  call("a1", a1, session="a"), call("a2", a2, session="a"),
                  call("b1", b1, session="b"), call("b2", b2, session="b"))
    expected = (("unattributed", "unattributed", "concurrent-sessions") if concurrent
                else ("review", "inferred", None))
    assert {found[c] for c in ("a1", "a2", "b1", "b2")} == {expected}


@pytest.mark.parametrize("closer", [
    run("security", 2, "10:30:00", "10:40:00"),
    event("review-sign-off", "10:30:00"),
    event("resume", "10:30:00", step="implement"),
], ids=["same-group run", "sign-off", "resume"])
def test_a_run_that_never_completed_ends_its_window_at_the_next_closer(closer: dict) -> None:
    """C7. A run with no completion still ends somewhere, or every later call
    would read as never completed."""
    found = label(IMPLEMENT, run("security", 1, "10:00:00", None), call("c1", "10:05:00"),
                  closer, call("c2", "10:35:00"))
    assert found["c1"] == ("unattributed", "unattributed", "run-never-completed")
    assert found["c2"][2] != "run-never-completed"


def test_another_groups_run_does_not_end_a_never_completed_window() -> None:
    """C7. Groups run in sequence, so another group starting says nothing about this run."""
    found = label(IMPLEMENT, run("security", 1, "10:00:00", None),
                  run("code", 1, "10:20:00", "10:25:00"), call("c1", "10:30:00"))
    assert found["c1"] == ("unattributed", "unattributed", "run-never-completed")


def test_a_restart_inside_a_correction_window_keeps_correction() -> None:
    """C8. On #1167 every `start implement` after a review was a restart in the
    middle of a fix loop, so the new session's `start` must not reset the label."""
    found = label(IMPLEMENT, *REVIEWED, call("a1", "10:20:00", session="a"),
                  event("start", "10:30:00", step="implement"),
                  call("b1", "10:31:00", session="b"))
    assert found["b1"] == ("correction", "inferred", None)


@pytest.mark.parametrize("flag", ["wfctl verify", "wfctl pre-open", "wfctl arch check"])
def test_a_verification_command_is_verification(flag: str) -> None:
    """C10. The reader's `verify` flag already covers all three commands."""
    found = label(IMPLEMENT, call("c1", "09:10:00", verify=True))
    assert found["c1"] == ("verification", "inferred", None)


def test_a_run_with_no_start_time_opens_no_window_but_its_reviewer_stays_review() -> None:
    """C21. A run folder with no readable start can't place a window."""
    found = label(IMPLEMENT, run("security", 1, None, "10:10:00"), report("security", 1, "s1"),
                  call("r1", "10:05:00", subagent="x", group="security", run=1, slot="s1"),
                  call("c1", "10:05:00"))
    assert found["r1"] == ("review", "recorded", None)
    assert found["c1"] == ("implementation", "inferred", None)


def test_a_call_in_a_correction_window_and_a_new_run_window_takes_the_run_window() -> None:
    """C21. The run window is the more specific evidence, so it ranks first."""
    found = label(IMPLEMENT, *REVIEWED, run("code", 1, "10:20:00", "10:30:00"),
                  call("c1", "10:25:00"))
    assert found["c1"] == ("review", "inferred", None)


def test_a_commit_two_sessions_match_in_one_second_goes_to_neither() -> None:
    """C21. A shared second can't say which session made the fix."""
    found = label(IMPLEMENT, call("a1", "11:00:00", session="a", commit=True),
                  call("b1", "11:00:00", session="b", commit=True), commit("abc", "11:00:00"))
    assert found["a1"] == ("implementation", "inferred", None)
    assert found["b1"] == ("implementation", "inferred", None)


def test_a_subagent_whose_coordinator_has_no_earlier_call_has_no_step_event() -> None:
    """C21. With nothing to inherit, the subagent says why."""
    found = label(IMPLEMENT, call("e1", "09:10:00", subagent="orphan", session="z"))
    assert found["e1"] == ("unattributed", "unattributed", "no-step-event")


@pytest.mark.parametrize("closer", [
    event("review-start", "10:30:00", group="code"),
    event("review-sign-off", "10:30:00"),
    event("review-first-sign-off", "10:30:00"),
    event("review-agent-sign-off", "10:30:00"),
    event("start", "10:30:00", step="pre-open"),
    event("resume", "10:30:00", step="pre-open"),
    event("start", "10:30:00", step="complete"),
    event("resume", "10:30:00", step="complete"),
], ids=lambda e: f"{e['event']}-{e.get('step', '')}")
def test_a_correction_window_ends_at_each_closer(closer: dict) -> None:
    """C22. FR-004a's closers, every one, so a closer the rule forgot shows here."""
    found = label(IMPLEMENT, *REVIEWED, call("c1", "10:20:00"), closer, call("c2", "10:35:00"))
    assert found["c1"] == ("correction", "inferred", None)
    assert found["c2"][0] != "correction"


def test_a_run_with_no_reports_opens_a_correction_window_only_with_a_corrects_commit() -> None:
    """C22. No report is no finding evidence, so only the fix commit can open it."""
    bare = run("security", 1, "10:00:00", "10:10:00")
    without = label(IMPLEMENT, bare, call("c1", "10:20:00"))
    with_fix = label(IMPLEMENT, bare, call("c1", "10:20:00"), call("c2", "10:30:00", commit=True),
                     commit("abc", "10:30:01"))
    assert without["c1"] == ("unattributed", "unattributed", "no-evidence-after-review")
    assert with_fix["c1"] == ("correction", "inferred", None)


SUBAGENT_PAIRS = [
    ("report link over description", dict(review=True, group="security", run=1, slot="s1"),
     ("review", "recorded", None)),
    ("pass writer over description", dict(review=True, subagent="w"), ("review", "recorded", None)),
    ("description over verification", dict(review=True, verify=True), ("review", "inferred", None)),
    ("verification over coordinator", dict(verify=True), ("verification", "inferred", None)),
]


@pytest.mark.parametrize(("flags", "expected"), [p[1:] for p in SUBAGENT_PAIRS],
                         ids=[p[0] for p in SUBAGENT_PAIRS])
def test_the_earlier_rule_wins_for_a_subagent(flags: dict, expected: tuple) -> None:
    """C29. Each pair of neighbouring subagent rules that can apply to one call."""
    flags = {"subagent": "x", **flags}
    pass_record = {"kind": "review-pass", "id": "plan/1", "ts": at("10:30:00"),
                   "session": "a", "writer": "w"}
    found = label(IMPLEMENT, *REVIEWED, pass_record, call("c1", "10:20:00"),
                  call("s1", "10:21:00", **flags))
    assert found["s1"] == expected


COORDINATOR_PAIRS = [
    ("verification over fix commit", "10:20:00", dict(verify=True, commit=True),
     ("verification", "inferred", None)),
    ("fix commit over run window", "10:05:00", dict(commit=True), ("correction", "inferred", None)),
    ("run window over correction window", "10:35:00", {}, ("review", "inferred", None)),
    ("correction window over position", "10:20:00", {}, ("correction", "inferred", None)),
]


@pytest.mark.parametrize(("clock", "flags", "expected"), [p[1:] for p in COORDINATOR_PAIRS],
                         ids=[p[0] for p in COORDINATOR_PAIRS])
def test_the_earlier_rule_wins_for_a_coordinator(clock: str, flags: dict, expected: tuple) -> None:
    """C29. Each pair of neighbouring coordinator rules that can apply to one call."""
    found = label(IMPLEMENT, *REVIEWED, run("code", 1, "10:30:00", "10:40:00"),
                  report("code", 1, "c1", major=1),
                  call("c1", clock, **flags), commit("abc", clock[:-2] + "01"))
    assert found["c1"] == expected


def test_a_single_session_in_a_run_window_is_review() -> None:
    """C30. US1 scenario 4: one coordinator waiting on its own run is reviewing."""
    found = label(IMPLEMENT, *REVIEWED, call("c1", "10:05:00"))
    assert found["c1"] == ("review", "inferred", None)


@pytest.mark.parametrize(("step", "expected"), [
    ("review", ("unattributed", "unattributed", "no-activity-evidence")),
    ("pre-open", ("unattributed", "unattributed", "no-activity-evidence")),
    ("complete", ("unattributed", "unattributed", "no-activity-evidence")),
    ("ui-design", ("implementation", "inferred", None)),
])
def test_before_any_review_a_late_position_has_no_activity_evidence(step: str, expected: tuple) -> None:
    """C27. Nothing names what a coordinator does at review or pre-open with no
    run, and a declared step is part of building the change."""
    found = label(event("resume", "09:00:00", step=step), call("c1", "09:10:00"))
    assert found["c1"] == expected


def test_position_is_branch_wide_and_maps_every_step_to_six_values() -> None:
    """C11, C26. A `start` from session B sets where session A is too, and a
    step that isn't built in reads as implementation."""
    found = positions(call("a0", "07:00:00", session="a"),
                      event("start", "08:00:00", step="plan"), call("a1", "08:10:00", session="a"),
                      event("start", "09:00:00", step="implement"), call("a2", "09:10:00", session="a"),
                      event("resume", "09:30:00", step="ui-design"), call("a3", "09:40:00", session="a"),
                      event("resume", "10:00:00", step="pre-open"), call("a4", "10:10:00", session="a"))
    assert found == {"a0": "unknown", "a1": "planning", "a2": "implementation",
                     "a3": "implementation", "a4": "pre-open"}


def test_a_call_in_the_same_second_as_a_step_event_takes_that_step() -> None:
    """C20. A call's milliseconds sort before an event's whole second as text,
    so the comparison has to be by instant."""
    found = label(event("start", "08:00:00", step="plan"),
                  event("start", "09:00:00", step="implement"),
                  {**call("c1", "09:00:00"), "ts": f"{DAY}T09:00:00.500Z"})
    assert found["c1"] == ("implementation", "inferred", None)


def test_attribute_changes_no_record() -> None:
    """C13. Classification reads the records file, and a summary that rewrote
    it would change what the next summary reads."""
    import copy
    records = [IMPLEMENT, *REVIEWED, call("c1", "10:20:00"), commit("abc", "10:20:01")]
    before = copy.deepcopy(records)
    label(*records)
    assert records == before


def test_two_sessions_overlapping_in_a_correction_window_are_concurrent() -> None:
    """C7. A correction window uses the same overlap test as a run window, so
    two sessions fixing at once can't both be read as this review's fix."""
    found = label(IMPLEMENT, *REVIEWED,
                  call("a1", "10:20:00", session="a"), call("a2", "10:30:00", session="a"),
                  call("b1", "10:25:00", session="b"), call("b2", "10:35:00", session="b"))
    assert {found[c] for c in ("a1", "a2", "b1", "b2")} == {
        ("unattributed", "unattributed", "concurrent-sessions")}


def test_a_subagent_starting_in_its_coordinators_millisecond_takes_that_label() -> None:
    """C6. Background reviewers log beside their coordinator, so the two can
    share a millisecond. The coordinator's ID sorting after the subagent's
    raised KeyError, which ended every later measure of the branch."""
    found = label(IMPLEMENT, call("b-coord", "09:10:00"), call("a-sub", "09:10:00", subagent="x"))
    assert found["a-sub"] == found["b-coord"]


def test_an_ordinary_commit_beside_a_corrects_commit_keeps_the_fix() -> None:
    """C4. A call can commit a fix and an unrelated change before its next
    call, and the rule matches exactly one `Corrects` commit, not one commit."""
    clean = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))
    found = label(IMPLEMENT, *clean, event("start", "10:30:00", step="pre-open"),
                  call("c1", "11:00:00", commit=True), commit("abc", "11:00:01"),
                  commit("def", "11:00:02", corrects=False), call("c2", "11:05:00"))
    assert found["c1"] == ("correction", "inferred", None)


def test_a_sessions_last_committing_call_ends_at_the_next_call_of_any_session() -> None:
    """C4, C8. A restarted session's first call is the next call on the
    branch, so the old session's last committing call claimed the new
    session's fix, and the fix went to neither."""
    clean = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))
    found = label(IMPLEMENT, *clean, event("start", "10:30:00", step="pre-open"),
                  call("a1", "10:40:00", session="a", commit=True),
                  call("b1", "11:00:00", session="b", commit=True), commit("fix", "11:00:01"))
    assert found["b1"] == ("correction", "inferred", None)
    assert found["a1"] != ("correction", "inferred", None)


def test_a_last_committing_call_ends_at_the_next_step_event() -> None:
    """C4. With no later call, a step event still says the session moved on,
    so a fix after it isn't this call's."""
    clean = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))
    found = label(IMPLEMENT, *clean, event("start", "10:30:00", step="pre-open"),
                  call("c1", "10:40:00", commit=True), commit("plain", "10:40:01", corrects=False),
                  event("resume", "10:50:00", step="pre-open"), commit("fix", "11:00:00"))
    assert found["c1"] != ("correction", "inferred", None)


def test_a_step_event_ends_a_committing_calls_window_mid_session_too() -> None:
    """C4. A step event says the session moved on wherever it falls, so a
    fix after it isn't the earlier call's, whether or not the session calls
    again later."""
    clean = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))
    found = label(IMPLEMENT, *clean, event("start", "10:30:00", step="pre-open"),
                  call("c1", "10:40:00", commit=True), event("resume", "10:50:00", step="pre-open"),
                  commit("fix", "11:00:00"), call("c2", "11:10:00"))
    assert found["c1"] != ("correction", "inferred", None)


def plan_pass(pid: str, clock: str, *, recorded: bool = True,
              severities: dict | None = None, kind: str = "plan") -> dict:
    return {"kind": "review-pass", "id": pid, "ts": at(clock), "type": kind, "session": "a",
            "writer": f"w-{pid}", "recorded": recorded, "severities": severities}


PLANNING = event("start", "08:00:00", step="plan")


def test_coordinator_edits_after_a_plan_review_that_found_something_are_correction() -> None:
    """#1180's appended criterion. Fixes to plan.md after a plan review read as
    planning, because only a completed code review run opened a correction
    window, and no code review has run that early."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", severities={"blocker": 1, "major": 2}),
                  call("c1", "08:10:00"), call("c2", "08:40:00", writes=True),
                  call("c3", "08:45:00", writes=True),
                  event("start", "09:00:00", step="tasks"), call("c4", "09:10:00"))
    assert found["c1"] == ("planning", "inferred", None)
    assert found["c2"] == ("correction", "inferred", None)
    assert found["c3"] == ("correction", "inferred", None)
    assert found["c4"] == ("planning", "inferred", None)


def test_a_clean_plan_review_or_an_interrupted_one_opens_no_correction_window() -> None:
    """Work after a plan review is correction only when the review found something."""
    clean = label(PLANNING, plan_pass("p1", "08:30:00", severities={"major": 0}),
                  call("c1", "08:40:00", writes=True))
    stopped = label(PLANNING, plan_pass("p1", "08:30:00", recorded=False,
                                        severities={"major": 1}),
                    call("c1", "08:40:00", writes=True))
    assert clean["c1"] == ("planning", "inferred", None)
    assert stopped["c1"] == ("planning", "inferred", None)


def test_the_next_plan_review_ends_the_last_ones_correction_window() -> None:
    """A clean second pass means the first pass's fixes are done."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", severities={"major": 1}),
                  call("c1", "08:40:00", writes=True),
                  plan_pass("p2", "08:50:00", severities={"major": 0}),
                  call("c2", "08:55:00", writes=True))
    assert found["c1"] == ("correction", "inferred", None)
    assert found["c2"] == ("planning", "inferred", None)


def test_a_session_restart_inside_a_plan_fix_keeps_the_correction_label() -> None:
    """A restart logs `start` for the step it was already on, and the fix goes on."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", severities={"major": 1}),
                  call("c1", "08:40:00", session="a"),
                  event("start", "08:41:00", step="plan"),
                  call("c2", "08:42:00", session="b"))
    assert found["c2"] == ("correction", "inferred", None)


def test_work_after_a_testing_review_is_unattributed_since_its_findings_are_not_recorded() -> None:
    """A testing pass states no finding counts, so whether the coordinator is
    fixing one can't be told from planning, and a guess would be a measured
    fact nobody measured."""
    found = label(event("start", "08:00:00", step="tasks"),
                  plan_pass("t1", "08:30:00", kind="testing"),
                  call("c1", "08:40:00", writes=True),
                  event("start", "09:00:00", step="analyze"), call("c2", "09:10:00"))
    assert found["c1"] == ("unattributed", "unattributed", "pass-findings-not-recorded")
    assert found["c2"] == ("planning", "inferred", None)


@pytest.mark.parametrize("kind", ["plan", "testing"])
def test_a_review_pass_with_findings_at_implement_opens_no_window(kind: str) -> None:
    """TR-035. Nothing would end a window opened at `implement` before the first
    review, so the build would read as correction."""
    found = label(IMPLEMENT, plan_pass("t1", "09:30:00", kind=kind),
                  call("c1", "09:40:00", writes=True))
    assert found["c1"] == ("implementation", "inferred", None)


def test_a_testing_review_on_the_no_spec_route_leaves_the_build_as_implementation() -> None:
    """Code review round 4 on #1180. The design passes run the testing review at
    `implement` and send no step event before code, so a window ended only by a
    step change covered the whole build and read it as unattributed."""
    found = label(IMPLEMENT, plan_pass("t1", "09:30:00", kind="testing"),
                  call("c1", "09:40:00", writes=True), call("c2", "10:00:00", commit=True),
                  commit("abc", "10:00:01", corrects=False),
                  event("resume", "10:30:00", step="implement"),
                  call("c3", "11:00:00", writes=True),
                  event("review-start", "12:00:00", group="security"))
    assert found["c1"] == ("implementation", "inferred", None)
    assert found["c2"] == ("implementation", "inferred", None)
    assert found["c3"] == ("implementation", "inferred", None)


CLEAN = (run("security", 1, "10:00:00", "10:10:00"), report("security", 1, "s1"))


def reopened(clock: str, incomplete: int) -> dict:
    return event("resume", clock, step="implement", tasks_total=5, tasks_incomplete=incomplete)


@pytest.mark.parametrize(("incomplete", "expected"), [
    (2, ("implementation", "inferred", None)),
    (0, ("unattributed", "unattributed", "no-evidence-after-review")),
], ids=["open task", "every task done"])
def test_implement_reopened_after_a_review_needs_an_incomplete_task(
    incomplete: int, expected: tuple,
) -> None:
    """Rule 8. #1180's first criterion: a second wave of tasks after a clean
    review read as unattributed. With every task done, the reopening came from
    uncommitted fixes, so the counts decide nothing."""
    found = label(IMPLEMENT, *CLEAN, reopened("10:20:00", incomplete),
                  call("c1", "10:30:00", writes=True),
                  call("e1", "10:31:00", subagent="explore"))
    assert found["c1"] == expected
    assert found["e1"] == expected


def test_an_open_task_in_a_correction_window_is_a_conflict_and_a_fix_commit_still_wins() -> None:
    """A review that found something doesn't make all later work correction:
    new tasks can open while its window does. The findings say fixing and the
    task count says new work, so neither label is supported. A `Corrects`
    commit names the fix itself, so it isn't in doubt."""
    conflict = ("unattributed", "unattributed", "conflicting-evidence")
    found = label(IMPLEMENT, *REVIEWED, call("c0", "10:15:00"), reopened("10:20:00", 2),
                  call("c1", "10:30:00"), call("s1", "10:31:00", subagent="x"),
                  call("c2", "10:40:00", commit=True), commit("abc", "10:40:01", corrects=True))
    assert found["c0"] == ("correction", "inferred", None)
    assert found["c1"] == conflict
    assert found["s1"] == conflict
    assert found["c2"] == ("correction", "inferred", None)


def test_a_reopening_with_every_task_done_keeps_correction() -> None:
    """A session restart in a fix loop resumes `implement` with nothing left to do."""
    found = label(IMPLEMENT, *REVIEWED, reopened("10:20:00", 0), call("c1", "10:30:00"))
    assert found["c1"] == ("correction", "inferred", None)


def test_counts_from_before_a_review_or_left_stale_by_a_later_one_decide_nothing() -> None:
    """Rule 8 reads a reopening. Counts from before the review finished aren't
    one, and a later review start or sign-off leaves them stale."""
    nothing = ("unattributed", "unattributed", "no-evidence-after-review")
    before = label(IMPLEMENT, reopened("09:30:00", 2), *CLEAN, call("c1", "10:30:00"))
    assert before["c1"] == nothing
    for closer in ("review-start", "review-sign-off"):
        stale = label(IMPLEMENT, *CLEAN, reopened("10:20:00", 2),
                      event(closer, "10:25:00"), call("c1", "10:30:00"))
        assert stale["c1"] == nothing


@pytest.mark.parametrize("closer", [
    event("review-start", "08:50:00", group="code"),
    event("review-sign-off", "08:50:00"),
    event("review-first-sign-off", "08:50:00"),
    event("review-agent-sign-off", "08:50:00"),
    event("resume", "08:50:00", step="tasks"),
], ids=lambda e: f"{e['event']}-{e.get('step', '')}")
@pytest.mark.parametrize("kind", ["plan", "testing"])
def test_a_pass_window_ends_at_each_closer(kind: str, closer: dict) -> None:
    """TR-033. Only the next pass was shown closing a pass window, so a window
    that ran past a sign-off or a step change would have passed."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", kind=kind, severities=(
        {"major": 1} if kind == "plan" else None)),
        call("c1", "08:40:00"), closer, call("c2", "09:00:00"))
    assert found["c1"][0] in ("correction", "unattributed")
    assert found["c2"][2] != "pass-findings-not-recorded"
    assert found["c2"][0] != "correction"


def test_a_plan_pass_with_no_recorded_counts_is_not_a_clean_one() -> None:
    """TR-034. A scan section with no `Open:` line says nothing about findings,
    and silence read as zero would report a clean review nobody recorded."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", severities=None),
                  call("c1", "08:40:00", writes=True))
    assert found["c1"] == ("unattributed", "unattributed", "pass-findings-not-recorded")


def test_two_sessions_overlapping_in_a_plan_pass_window_are_concurrent() -> None:
    """TR-037. A pass window holds overlapping sessions to the same rule a run window does."""
    found = label(PLANNING, plan_pass("p1", "08:30:00", severities={"major": 1}),
                  call("a1", "08:40:00", session="a"), call("b1", "08:45:00", session="b"),
                  call("a2", "08:50:00", session="a"), call("b2", "08:55:00", session="b"))
    for cid in ("a1", "b1", "a2", "b2"):
        assert found[cid] == ("unattributed", "unattributed", "concurrent-sessions")


def test_a_measurement_only_session_does_not_make_delivery_calls_concurrent() -> None:
    """Running `wfctl measure` from a second session must not turn the delivery
    session's correction into `concurrent-sessions`."""
    found = label(IMPLEMENT, *REVIEWED, call("m1", "10:11:00"), call("m2", "10:15:00"),
                  call("x1", "10:12:00", session="b", measurement=True),
                  call("x2", "10:13:00", session="b"))

    assert found["m1"] == found["m2"] == ("correction", "inferred", None)


def test_a_session_that_measures_and_also_writes_still_counts_as_concurrent() -> None:
    found = label(IMPLEMENT, *REVIEWED, call("m1", "10:11:00"), call("m2", "10:15:00"),
                  call("x1", "10:12:00", session="b", measurement=True),
                  call("x2", "10:13:00", session="b", writes=True))

    assert found["m1"] == ("unattributed", "unattributed", "concurrent-sessions")
