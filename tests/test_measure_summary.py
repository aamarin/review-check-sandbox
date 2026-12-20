"""The summary. It's rebuilt from the records file alone, so a delivery's
figures can be reproduced after its logs and state folder are gone."""
from __future__ import annotations

from pathlib import Path

import pytest

from wfctl.evidence._measure import _records as rec
from wfctl.evidence._measure import _render, _sources, _summary

T = "2026-12-10T01:{:02d}:00Z"


def make(*records: dict) -> rec.Records:
    return rec.merge(rec.Records(), records)


def enrollment(start: str | None = None, end: str | None = None) -> dict:
    return {"kind": "enrollment", "id": f"label/{start}", "ts": start, "source": "label",
            "start": start, "end": end}


def extraction(minute: int = 30, bundle: str = "aaa", trunk: str | None = "cfg1") -> dict:
    return {"kind": "extraction", "id": T.format(minute), "ts": T.format(minute), "source": "wfctl",
            "branch": "7-measured", "head": "f00", "cutoff": T.format(minute), "extractor": "wfctl 1.0",
            "layers": {"base": {"wfctl_version": "1.0", "content_hash": bundle}}, "trunk_config": trunk}


def call(message_id: str, minute: int, *, output: int = 10, role: str = "coordinator",
         turn: int | None = 1, model: str = "claude-opus-5-5", session: str = "s1",
         **more: object) -> dict:
    record = {"kind": "call", "id": message_id, "ts": T.format(minute), "source": "agent",
              "session": session, "role": role, "subagent": None if role == "coordinator" else "a1",
              "turn": turn if role == "coordinator" else None, "model": model, "requested": None,
              "review": False, "verify": False, "commit": False, "writes": False,
              "measurement": False, "input": 1, "cache_write": 2, "cache_read": 3, "output": output}
    return {**record, **more}


def prompt(minute: int, turn: int, wait: float | None = None, session: str = "s1") -> dict:
    return {"kind": "prompt", "id": f"{session}/{T.format(minute)}", "ts": T.format(minute),
            "source": "agent", "session": session, "sender": "person", "origin": "recorded",
            "wait_s": wait, "turn": turn}


def event(minute: int, name: str, **fields: object) -> dict:
    return {"ts": T.format(minute), "event": name, **fields}


def test_the_summary_rebuilds_from_the_records_file_alone(tmp_path: Path) -> None:
    """C3, and C13 for #1180: the activity rules read review runs, reports, and
    fix commits, so a rebuild has to find all of them in the records file, and
    classifying must leave that file as it was."""
    import copy
    fix = {"kind": "commit", "id": "abc", "ts": T.format(5), "source": "git", "sha": "abc",
           "corrects": True}
    records = make(*mixed(fix, call("m6", 5, commit=True)),
                   *_sources.event_records([event(9, "verify", kind="full", exit=0)]))
    before = copy.deepcopy(records.by_id)
    path = tmp_path / "measurement-records.jsonl"
    rec.write_records(path, records)

    first = _summary.summarize(records)
    again = _summary.summarize(rec.read_records(path))

    assert records.by_id == before
    assert first["values"]["tokens.output"]["value"] == 41
    assert again["breakdowns"]["stage"] == first["breakdowns"]["stage"]
    assert again["intervals"] == first["intervals"] == [
        {"start": None, "end": None, "cutoff": T.format(30), "source": "label", "calls": 6}]
    assert again["digest"] == first["digest"]
    assert _summary.summarize(make(*records.by_id.values(), call("m7", 3)))["digest"] != first["digest"]


def test_another_agents_records_are_summarized_the_same_way() -> None:
    """C5. A second agent adds a reader and changes nothing downstream."""
    claude = [enrollment(), extraction(), prompt(0, 1), call("m1", 1)]
    other = [{**r, "source": "other-agent"} for r in claude]

    assert (_summary.summarize(make(*other))["values"]
            == _summary.summarize(make(*claude))["values"])


def test_the_summary_names_the_method_and_marks_a_changed_bundle() -> None:
    """C11. #1065 lost the earlier bundle hash to a reinstall."""
    host = {"kind": "host", "id": "2.1.341", "ts": None, "source": "agent", "version": "2.1.341"}
    one = _summary.summarize(make(enrollment(), extraction(), host, call("m1", 1)))["identity"]
    two = _summary.summarize(make(enrollment(), extraction(10, "aaa"), extraction(20, "bbb"),
                                  call("m1", 1)))["identity"]

    assert one["extractor"] == "wfctl 1.0"
    assert one["agents"] == ["2.1.341"]
    assert (one["skills"]["value"], one["skills"]["availability"]) == ("aaa", "measured")
    assert one["trunk_config"]["value"] == "cfg1"
    assert two["skills"]["availability"] == "partial"


def test_a_checkpoint_at_the_end_of_a_turn_counts_only_its_own_share_as_measuring() -> None:
    """C23. #1180's own branch read 0 output at a checkpoint, because the turn
    that ran `wfctl measure` held all 81 of its calls and every one counted as
    measuring."""
    summary = _summary.summarize(make(
        enrollment(), prompt(0, 1), call("m1", 1, output=10), call("m2", 3, output=20),
        call("m3", 6, output=5, measurement=True)))

    assert summary["values"]["tokens.output"]["value"] == 30
    assert summary["values"]["calls"]["value"] == 2
    assert summary["values"]["agent_time"]["value"] == 3 * 60
    assert summary["values"]["measuring_time"]["value"] == 3 * 60


def test_the_three_time_values_count_what_the_contract_lists() -> None:
    """C38. Agent time runs from a prompt to the agent's last call, waiting from
    its last message to the next prompt, and a run that never completed has no
    elapsed time."""
    run = {"kind": "review-run", "id": "code/1", "ts": T.format(2), "source": "review",
           "group": "code", "run": 1, "started": T.format(2), "completed": T.format(8)}
    unfinished = {**run, "id": "code/2", "run": 2, "completed": None}
    values = _summary.summarize(make(
        enrollment(), prompt(0, 1), call("m1", 1), call("m2", 4),
        prompt(10, 2, wait=360.0), call("m3", 11, turn=2), run, unfinished))["values"]

    assert values["agent_time"]["value"] == 4 * 60 + 60
    assert values["waiting_time"]["value"] == 360
    assert (values["review_time"]["value"], values["review_time"]["availability"]) == (360, "partial")


def test_tokens_break_down_with_compaction_and_measuring_apart() -> None:
    """C39."""
    compaction = {"kind": "compaction", "id": "s1/x", "ts": T.format(9), "source": "agent",
                  "session": "s1", "recorded": True, "model": "claude-haiku-5-5",
                  "input": 0, "cache_write": 0, "cache_read": 0, "output": 700}
    summary = _summary.summarize(make(
        enrollment(), prompt(0, 1),
        *_sources.event_records([event(0, "start", step="implement")]),
        call("m1", 1, output=1), call("m2", 2, output=2, role="subagent", review=True),
        call("m3", 3, output=4, verify=True, model="claude-haiku-5-5"),
        call("m4", 4, output=8, measurement=True, turn=2), compaction))
    by = summary["breakdowns"]

    assert {k: v["output"] for k, v in by["stage"].items()} == {
        "implementation": 1, "review": 2, "verification": 4}
    assert {k: v["output"] for k, v in by["role"].items()} == {"coordinator": 5, "subagent": 2}
    assert {k: v["output"] for k, v in by["model"].items()} == {
        "claude-opus-5-5": 3, "claude-haiku-5-5": 4}
    assert by["measuring"]["output"] == 8
    assert by["compaction"]["output"] == 700
    assert summary["values"]["tokens.output"]["value"] == 7


def test_the_outcome_lists_what_wfctl_recorded() -> None:
    """C12."""
    events = _sources.event_records([
        event(1, "verify", kind="light", exit=1, sha="abc", failed=["pytest -q secret"]),
        event(2, "review-complete", group="code", run=1, head="abc"),
        event(3, "review-sign-off", sha="abc"),
        event(4, "sign-off", reason="fine by me"),
        event(5, "review-agent-sign-off", sha="def")])
    report = {"kind": "review-report", "id": "code/1/c1", "ts": T.format(2), "source": "review",
              "group": "code", "run": 1, "slot": "c1", "relayed": False, "verdict": "changes",
              "severities": {"major": 1}}
    pr = {"kind": "event", "id": "pr/12", "ts": T.format(6), "source": "tracker", "event": "pr-open",
          "number": 12}

    outcome = _summary.summarize(make(enrollment(), *events, report, pr))["outcome"]

    assert [(v["verify_kind"], v["exit"]) for v in outcome["verify"]] == [("light", 1)]
    assert [v["verdict"] for v in outcome["verdicts"]] == ["changes"]
    assert [s["by"] for s in outcome["sign_offs"]] == ["person", "person", "agent"]
    assert outcome["pr"] == {"value": 12, "availability": "measured"}


def test_the_outcome_lists_each_authorization_with_its_reason(tmp_path: Path) -> None:
    """C33 for #1207. The reasons show why one delivery wasn't enough, so this is
    the one typed reason the records keep. Both were approved in the same second,
    and each still appears once when the events are read again."""
    typed = [
        event(3, "review-authorize", authorization=1, delivery=2, added=0, reason="next | story",
              approved="prompt", counts={"code": 4}, earlier={"1-old": {"code": 4}}, branch="7-measured"),
        event(3, "review-authorize", authorization=2, delivery=2, added=3, reason="two\nlines",
              approved="terminal", counts={"code": 8}, branch="7-measured"),
        event(4, "sign-off", reason="the secret plan")]
    path = tmp_path / "measurement-records.jsonl"
    rec.write_records(path, make(enrollment(), *_sources.event_records(typed)))
    records = rec.merge(rec.read_records(path), _sources.event_records(typed))

    summary = _summary.summarize(records)

    assert summary["outcome"].get("authorizations") == [
        {"ts": T.format(3), "delivery": 2, "added": 0, "reason": "next | story", "approved": "prompt"},
        {"ts": T.format(3), "delivery": 2, "added": 3, "reason": "two\nlines", "approved": "terminal"}]
    report = _render.render(summary)
    assert f"| {T.format(3)} | 2 | opened | next \\| story | prompt |" in report
    assert f"| {T.format(3)} | 2 | 3 | two lines | terminal |" in report
    assert "secret plan" not in str(records.by_id) + report


def test_an_authorization_run_again_after_a_failed_save_is_listed_once() -> None:
    """The log is written before the record, so a failed save leaves an event whose
    number the next run uses again. Two issues can each have a number 1."""
    events = _sources.event_records([
        event(3, "review-authorize", issue="7", authorization=1, delivery=1, added=2, reason="failed"),
        event(4, "review-authorize", issue="7", authorization=1, delivery=2, added=0, reason="saved"),
        event(5, "review-authorize", issue="8", authorization=1, delivery=1, added=1, reason="other")])

    outcome = _summary.summarize(make(enrollment(), *events))["outcome"]

    assert [a["reason"] for a in outcome["authorizations"]] == ["saved", "other"]


def test_a_branch_with_no_authorization_reports_none() -> None:
    """C33. Most branches have none, and the report doesn't add an empty table."""
    summary = _summary.summarize(make(enrollment(), extraction()))

    assert summary["outcome"].get("authorizations") == []
    assert "More review" not in _render.render(summary)


def test_no_record_holds_a_command_or_a_reason_someone_typed() -> None:
    """C23, for the event log: the files are published with the specs."""
    records = _sources.event_records([
        event(1, "verify", kind="full", exit=1, failed=["curl -H 'token: abc' /Users/x"]),
        event(2, "sign-off", reason="the secret plan"),
        event(3, "blocked", action="push", reason="refused /home/x"),
        event(4, "session-restart-send", text="/Users/x/notes", exit=0)])

    text = str(records)

    assert not any(leak in text for leak in ("token", "/Users", "/home", "secret plan"))


def test_session_start_end_and_restarts_have_values_and_context_is_unavailable() -> None:
    """C13."""
    events = _sources.event_records([
        event(0, "start", step="implement"), event(5, "session-restart-send", text="/clear", exit=0),
        event(6, "start", step="implement"), event(9, "end", continued=True)])

    values = _summary.summarize(make(enrollment(), extraction(), *events))["values"]

    assert values["session_start"]["value"] == T.format(0)
    assert values["session_end"]["value"] == T.format(9)
    assert values["restarts"]["value"] == 1
    assert (values["context_split"]["value"], values["context_split"]["reason"]) == (None, "not-attributable")
    assert values["pr_opened"]["availability"] == "unavailable"


def test_a_call_inside_a_label_and_a_recovered_interval_counts_once_under_label() -> None:
    """C25, PR-059. A label removed and added again, plus a recovered range
    overlapping both."""
    recovered = {**enrollment(T.format(2), T.format(6)), "id": f"recovery/{T.format(2)}",
                 "source": "recovery"}
    records = make(enrollment(T.format(1), T.format(3)), enrollment(T.format(5)), recovered,
                   extraction(), call("a", 2), call("b", 4), call("c", 5), call("d", 8))

    summary = _summary.summarize(records)

    assert summary["values"]["calls"]["value"] == 4
    credited = {(i["source"], i["start"]): i["calls"] for i in summary["intervals"]}
    assert credited == {("label", T.format(1)): 1, ("label", T.format(5)): 2,
                        ("recovery", T.format(2)): 1}


def review_run(group: str, number: int, minute: int, *reviewers: tuple[str, str]) -> dict:
    return {"kind": "review-run", "id": f"{group}/{number}", "ts": T.format(minute), "source": "review",
            "group": group, "run": number, "started": T.format(minute), "completed": None,
            "reviewers": [{"id": slot, "model": model} for slot, model in reviewers]}


def test_a_reviewer_on_another_model_than_the_one_asked_for_is_listed() -> None:
    """G4, for O8. A slot asked to run on Codex that ran on Claude would
    otherwise be measured as a Codex review."""
    records = make(enrollment(), extraction(), review_run("code", 1, 0, ("c1", "claude"), ("c2", "codex")),
                   call("m1", 1, role="subagent", group="code", run=1, slot="c1"),
                   call("m2", 2, role="subagent", group="code", run=1, slot="c2"))

    mismatches = _summary.summarize(records)["identity"]["models"]["reviewer_mismatches"]

    assert mismatches == [{"group": "code", "run": 1, "slot": "c2", "requested": "codex",
                           "observed": "claude-opus-5-5"}]


def mixed(*more: dict) -> list[dict]:
    """A delivery with every basis: a linked reviewer, a run window, a fix
    window, and a call after a clean run that no rule ties to the work."""
    run = {"kind": "review-run", "id": "security/1", "ts": T.format(2), "source": "review",
           "group": "security", "run": 1, "started": T.format(2), "completed": T.format(4)}
    clean = {**run, "id": "code/1", "group": "code", "started": T.format(6),
             "completed": T.format(7), "ts": T.format(6)}
    found = {"kind": "review-report", "id": "security/1/s1", "ts": T.format(2), "source": "review",
             "group": "security", "run": 1, "slot": "s1", "severities": {"major": 1},
             "relayed": False, "verdict": None}
    nothing = {**found, "id": "code/1/c1", "group": "code", "slot": "c1", "severities": {}}
    events = _sources.event_records([event(0, "start", step="implement"),
                                     event(6, "review-start", group="code", run=1)])
    return [enrollment(), extraction(), prompt(0, 1), *events, run, clean, found, nothing,
            call("m1", 1, output=1), call("m2", 3, output=2),
            call("m3", 3, output=4, role="subagent", group="security", run=1, slot="s1"),
            call("m4", 5, output=8), call("m5", 8, output=16), *more]


def test_each_stage_row_says_how_its_calls_were_attributed() -> None:
    """C9. A stage figure that doesn't say whether a record named it or a rule
    guessed it can't be weighed (#1180 acceptance criterion 3)."""
    summary = _summary.summarize(make(*mixed()))
    stage, values = summary["breakdowns"]["stage"], summary["values"]

    assert summary["rules"] == "classify 3"
    assert {k: v["basis"] for k, v in stage.items() if k != "unattributed"} == {
        "implementation": {"inferred": {"calls": 1, "output": 1}},
        "review": {"recorded": {"calls": 1, "output": 4}, "inferred": {"calls": 1, "output": 2}},
        "correction": {"inferred": {"calls": 1, "output": 8}}}
    assert stage["unattributed"]["reasons"] == {
        "no-evidence-after-review": {"calls": 1, "output": 16}}
    assert "basis" not in stage["unattributed"]
    for row in stage.values():
        parts = (row.get("basis") or row["reasons"]).values()
        assert (sum(p["calls"] for p in parts), sum(p["output"] for p in parts)) == (
            row["calls"], row["output"])
    assert sum(r["calls"] for r in stage.values()) == values["calls"]["value"]
    assert sum(r["output"] for r in stage.values()) == values["tokens.output"]["value"]


def test_the_attribution_block_agrees_with_the_stage_rows_and_copies_usage() -> None:
    """C9. Two places computing the same share must not disagree, and the
    collection's completeness is reported apart from the classification."""
    records = make(*mixed())
    summary = _summary.summarize(records)
    stage, attribution = summary["breakdowns"]["stage"], summary["attribution"]

    for unit in ("calls", "output"):
        shares = attribution[unit]
        assert shares["unattributed"] == stage["unattributed"][unit]
        for basis in ("recorded", "inferred"):
            assert shares[basis] == sum(r.get("basis", {}).get(basis, {}).get(unit, 0)
                                        for r in stage.values())
        assert sum(shares.values()) == summary["values"]["calls" if unit == "calls"
                                                         else "tokens.output"]["value"]
    assert attribution["usage"] == "measured"

    records.skipped["unreadable lines"] = 1
    assert _summary.summarize(records)["attribution"]["usage"] == "partial"


def test_a_verify_outcome_carries_its_seconds_or_null() -> None:
    """C10. The duration was dropped, so a verify run's cost couldn't be read."""
    events = _sources.event_records([event(1, "verify", kind="full", exit=1, seconds=42),
                                     event(2, "verify", kind="light", exit=0)])
    outcome = _summary.summarize(make(enrollment(), extraction(), *events))["outcome"]

    assert [(v["exit"], v["seconds"]) for v in outcome["verify"]] == [(1, 42), (0, None)]


def test_records_from_before_this_change_classify_without_the_new_fields() -> None:
    """C18. A records file collected under classify 2 has no `corrects` and no
    verify `seconds`, and the rules still say why each call is unattributed."""
    run = {"kind": "review-run", "id": "code/1", "ts": T.format(2), "source": "review",
           "group": "code", "run": 1, "started": T.format(2), "completed": T.format(9)}
    commit = {"kind": "commit", "id": "abc", "ts": T.format(5), "source": "git", "sha": "abc"}
    events = _sources.event_records([event(0, "start", step="implement"),
                                     event(10, "verify", kind="full", exit=0)])
    summary = _summary.summarize(make(
        enrollment(), extraction(), prompt(0, 1), *events, run, commit,
        call("a1", 3, session="s1"), call("b1", 4, session="s2", turn=None),
        call("a2", 5, session="s1", commit=True), call("b2", 6, session="s2", turn=None)))

    assert summary["breakdowns"]["stage"]["unattributed"]["reasons"] == {
        "concurrent-sessions": {"calls": 4, "output": 40}}
    assert summary["outcome"]["verify"][0]["seconds"] is None


@pytest.mark.parametrize("printed, numbers", [
    ("#41 Promote the extractor", [41]), ("", []), ("no PR", []),
    # A PR the branch merged or closed is no open PR (#434, 2026-12-19).
    ("merged #41 Promote the extractor", []), ("closed #41 Promote the extractor", [])])
def test_the_open_pr_is_kept_by_number_alone(printed: str, numbers: list[int],
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """G6, for O10 and O20. The tracker prints the PR's title beside its
    number, and a title is text someone typed."""
    monkeypatch.setattr(_sources, "read_text", lambda *args: (printed, 0))

    found = _sources.pr_records(Path("."), "7-measured", T.format(9))

    assert [r["number"] for r in found] == numbers
    assert all(set(r) == {"kind", "id", "ts", "source", "event", "number"} for r in found)


def test_a_prompt_beside_a_failed_restart_send_is_a_person_waiting() -> None:
    """A send that failed typed nothing, so a prompt beside it is the person's."""
    events = _sources.event_records([event(5, "session-restart-send", text="/clear", exit=-1)])
    values = _summary.summarize(make(enrollment(), extraction(), call("m1", 4), prompt(5, 1, 30.0),
                                     *events))["values"]

    assert values["waiting_time"]["value"] == 30


def test_a_call_half_a_second_after_a_step_event_takes_that_steps_stage() -> None:
    """C20. Claude Code writes milliseconds and wfctl writes whole seconds, and
    as text `.500Z` sorts before `Z`, so a call half a second after a step
    began took the stage before it."""
    events = _sources.event_records([event(0, "start", step="plan"),
                                     event(2, "start", step="implement")])
    summary = _summary.summarize(make(
        enrollment(), extraction(), *events, call("m1", 2, ts="2026-12-10T01:02:00.500Z")))

    assert set(summary["breakdowns"]["stage"]) == {"implementation"}

def test_position_rows_add_up_to_the_totals_and_differ_from_the_activity() -> None:
    """C11. A fix made while the pipeline still says `implement` is correction
    work at position implementation, and the report has to show both."""
    summary = _summary.summarize(make(*mixed(), call("m0", 0, ts="2026-12-09T23:00:00Z")))
    position, values = summary["breakdowns"]["position"], summary["values"]

    assert set(position) <= {"planning", "implementation", "review", "pre-open", "complete",
                             "unknown"}
    assert position["unknown"]["calls"] == 1
    assert sum(r["calls"] for r in position.values()) == values["calls"]["value"]
    assert sum(r["output"] for r in position.values()) == values["tokens.output"]["value"]
    assert summary["breakdowns"]["stage"]["correction"]["calls"] == 1
    assert position["implementation"]["calls"] == 5


def test_the_report_shows_the_basis_the_reasons_the_usage_and_the_position() -> None:
    """C12. The figures are only useful if a person reading `measurement.md`
    can see which were recorded and which a rule inferred."""
    from wfctl.evidence._measure import _render
    summary = _summary.summarize(make(*mixed()))

    report = _render.render(summary)
    lines = _render.compact(summary, "specs/x")

    assert "| Stage | Calls | Output tokens | Recorded | Inferred | Seconds |" in report
    assert "| review | 2 | 6 | 4 | 2 |" in report
    assert "- Attributed: 48% of output tokens (13% recorded, 35% inferred)" in report
    assert "- Unattributed: no-evidence-after-review 16" in report
    assert "- Usage collection: measured" in report
    assert "| Position | Calls | Output tokens | Seconds |" in report
    assert "  attributed 48% of output tokens (13% recorded)" in lines


def test_the_report_says_when_there_are_no_calls_and_when_usage_is_partial() -> None:
    """C12. With no calls a percentage would divide by zero, and partial
    usage is about collection, not classification."""
    from wfctl.evidence._measure import _render
    empty = _summary.summarize(make(enrollment(), extraction()))
    records = make(*mixed())
    records.skipped["unreadable lines"] = 1
    partial = _summary.summarize(records)

    assert "- Attributed: no calls" in _render.render(empty)
    assert "  attribution: no calls" in _render.compact(empty, "specs/x")
    assert "- Usage collection: partial (unreadable-lines)" in _render.render(partial)
    assert "- Attributed: 48% of output tokens" in _render.render(partial)


def test_a_subagent_inside_a_coordinator_turn_adds_to_effort_and_not_to_agent_time() -> None:
    """#1180's appended criterion. On 1039's branch agent time read 59 minutes
    from coordinator turns while coordinator and subagent seconds together came
    to about 104, and the report had no figure for the second."""
    values = _summary.summarize(make(
        enrollment(), prompt(0, 1), call("m1", 1),
        call("a1", 2, role="subagent"), call("a2", 5, role="subagent"),
        call("m2", 6), prompt(10, 2, wait=240.0), call("m3", 12, turn=2)))["values"]

    assert values["agent_time"]["value"] == 6 * 60 + 2 * 60
    assert values["agent_effort"]["value"] == 6 * 60 + 2 * 60 + 3 * 60
    assert values["waiting_time"]["value"] == 240


def test_measuring_calls_count_toward_neither_effort_nor_agent_time() -> None:
    """Effort is the delivery's, the same as agent time."""
    values = _summary.summarize(make(
        enrollment(), prompt(0, 1), call("m1", 2),
        call("a1", 3, role="subagent", measurement=True),
        call("a2", 5, role="subagent", measurement=True)))["values"]

    assert values["agent_effort"]["value"] == values["agent_time"]["value"] == 2 * 60


def test_a_continued_subagent_counts_neither_leg_s_idle_gap_as_effort() -> None:
    """Code review round 4 on #1180. A subagent continued in a later turn keeps
    its id, so its first call there took the whole gap since its last one as
    effort, and effort came out longer than the wall clock."""
    values = _summary.summarize(make(
        enrollment(), prompt(0, 1), call("m1", 1),
        call("a1", 2, role="subagent"), call("a2", 5, role="subagent"), call("m2", 6),
        prompt(50, 2, wait=2640.0), call("m3", 51, turn=2),
        call("a3", 52, role="subagent"), call("a4", 54, role="subagent"),
        call("m4", 55, turn=2)))["values"]

    assert values["agent_time"]["value"] == 6 * 60 + 5 * 60
    assert values["agent_effort"]["value"] == 6 * 60 + 5 * 60 + 3 * 60 + 2 * 60


def test_a_step_event_before_the_measured_interval_still_attributes() -> None:
    """The label is often added mid-step, after the `start` that names it."""
    stage = _summary.summarize(make(
        enrollment(start=T.format(10)), extraction(), prompt(11, 1), call("m1", 12),
        *_sources.event_records([event(5, "start", step="implement")])))["breakdowns"]["stage"]

    assert set(stage) == {"implementation"}


def test_no_call_takes_negative_time_from_mixed_precision_or_an_early_record() -> None:
    """`.900Z` sorts before `Z` as text, and a copied record can predate its prompt."""
    whole = call("m1", 1)
    fraction = {**call("m2", 1), "ts": "2026-12-10T01:01:00.900Z"}
    early = {**call("m3", 1, turn=2), "ts": "2026-12-10T01:04:00Z"}
    calls = sorted([whole, fraction, early], key=lambda c: c["ts"])

    _, _, shares, _ = _summary._agent_time(calls, [prompt(0, 1), prompt(5, 2)], [])

    assert shares["m1"] == 60
    assert shares["m2"] == pytest.approx(0.9)
    assert shares["m3"] == 0


def test_a_run_that_completed_before_it_started_has_no_time() -> None:
    found = _summary._review_time([{"started": T.format(9), "completed": T.format(2)}])

    assert found["availability"] == "unavailable"


def _continued(*more: dict) -> dict:
    notice = {**prompt(3, 2), "sender": "task", "origin": "recorded"}
    return _summary.summarize(make(
        enrollment(), extraction(), prompt(0, 1), call("m1", 1),
        call("a1", 2, role="subagent"), notice, call("a2", 5, role="subagent"), *more))["values"]


def test_a_notification_between_a_subagent_s_calls_leaves_its_time_uncertain() -> None:
    """The notice may be another task's, so it can't show this subagent stopped."""
    values = _continued()

    assert values["agent_effort"]["availability"] == "partial"
    assert values["agent_effort"]["reason"] == "subagent-time-uncertain"
    assert values["uncertain_effort"]["value"] == 3 * 60


def test_the_subagent_s_own_completion_notice_shows_it_stopped() -> None:
    values = _continued({"kind": "final-context", "id": "a1", "ts": T.format(3), "source": "agent",
                         "session": "s1", "subagent": "a1", "tokens": 9})

    assert values["agent_effort"]["availability"] == "measured"
    assert values["uncertain_effort"]["value"] == 0
