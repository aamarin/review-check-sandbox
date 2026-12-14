"""The summary. It's rebuilt from the records file alone, so a delivery's
figures can be reproduced after its logs and state folder are gone."""
from __future__ import annotations

from pathlib import Path

import pytest

from wfctl.evidence._measure import _records as rec
from wfctl.evidence._measure import _sources, _summary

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
    """C3."""
    records = make(enrollment(), extraction(), prompt(0, 1), call("m1", 1),
                   *_sources.event_records([event(2, "verify", kind="full", exit=0)]))
    path = tmp_path / "measurement-records.jsonl"
    rec.write_records(path, records)

    first = _summary.summarize(records)
    again = _summary.summarize(rec.read_records(path))

    assert first["values"]["tokens.output"]["value"] == 10
    assert again["digest"] == first["digest"]
    assert _summary.summarize(make(*records.by_id.values(), call("m2", 3)))["digest"] != first["digest"]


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


def test_after_a_review_starts_a_write_is_correction_and_a_read_is_review() -> None:
    """G5, for O36. The stage rules decide how much of a delivery's cost the
    report puts on corrections."""
    events = _sources.event_records([event(0, "start", step="implement"),
                                     event(2, "review-start", group="code", run=1)])
    records = make(enrollment(), extraction(), prompt(0, 1), *events, call("m1", 1), call("m2", 3),
                   call("m3", 4, writes=True), call("m4", 5, role="subagent"))

    stages = _summary.summarize(records)["breakdowns"]["stage"]

    assert {name: row["calls"] for name, row in stages.items()} == {
        "implementation": 1, "review": 1, "correction": 2}


@pytest.mark.parametrize("printed, numbers", [
    ("#41 Promote the extractor", [41]), ("", []), ("no PR", [])])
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


@pytest.mark.parametrize("review_began, events, stage", [
    ("2026-12-10T01:02:00Z", [], "correction"),
    (None, [{"event": "start", "step": "implement", "ts": "2026-12-10T01:02:00Z"}], "implementation"),
], ids=["after the review began", "after a step started"])
def test_a_call_in_the_same_second_as_what_it_follows_takes_its_stage(
        review_began: str | None, events: list[dict], stage: str) -> None:
    """Claude Code writes milliseconds and wfctl writes whole seconds, and as
    text `.500Z` sorts before `Z`, so a call half a second after a review or a
    step began took the stage before it."""
    found = _summary._stage({"ts": "2026-12-10T01:02:00.500Z", "role": "subagent"}, events, review_began)

    assert found == stage
