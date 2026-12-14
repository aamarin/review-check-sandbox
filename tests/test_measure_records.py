"""The records file is the only copy of a measurement once the agent's logs are
gone, so these check that a collection adds to it and never loses from it, and
that a value wfctl couldn't measure never reads as 0."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from wfctl import cli
from wfctl.evidence._measure import READERS, _records as rec
from wfctl.evidence._measure._summary import summarize


def a_call(message_id: str, output: int = 5, **more: object) -> dict:
    return {"kind": "call", "id": message_id, "ts": "2026-12-10T01:00:00Z",
            "source": "agent", "output": output, **more}


def collected(path: Path, *records: dict) -> rec.Records:
    """One collection: read what's stored, merge what the sources return, write."""
    merged = rec.merge(rec.read_records(path), records)
    rec.write_records(path, merged)
    return rec.read_records(path)


def test_a_collection_after_the_logs_are_gone_keeps_every_record(tmp_path: Path) -> None:
    """C4. The #1062 script printed 0 calls for three deliveries whose logs had
    been deleted."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1"), a_call("m2"))

    after = collected(path)

    assert sorted(after.by_id) == [("call", "m1"), ("call", "m2")]


def test_a_second_collection_adds_no_duplicate(tmp_path: Path) -> None:
    """C44."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1"))
    first = path.read_text()

    collected(path, a_call("m1"))

    assert path.read_text() == first
    assert len(first.splitlines()) == 2


def test_a_newer_read_replaces_the_earlier_record(tmp_path: Path) -> None:
    """C45. A run that completes between two collections is one iteration, and
    a field a later read can't see any more isn't blanked."""
    path = tmp_path / "measurement-records.jsonl"
    open_run = {"kind": "review-run", "id": "code/1", "ts": "2026-12-10T01:00:00Z",
                "source": "review", "completed": None, "base": "abc"}
    collected(path, open_run)

    after = collected(path, {**open_run, "completed": "2026-12-10T01:05:00Z", "base": None})

    run = after.by_id[("review-run", "code/1")]
    assert (run["completed"], run["base"]) == ("2026-12-10T01:05:00Z", "abc")
    assert len(after.by_id) == 1


def test_a_damaged_line_is_kept_and_reported(tmp_path: Path) -> None:
    """C32."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1"))
    with path.open("a") as f:
        f.write('{"kind": "call", "id"\n')

    after = collected(path, a_call("m2"))

    assert '{"kind": "call", "id"' in path.read_text().splitlines()
    assert sorted(after.by_id) == [("call", "m1"), ("call", "m2")]
    assert after.warnings() == ["1 records line couldn't be read; it's kept, and totals are partial"]
    assert rec.usage_gap(after) == ("partial", "damaged-records")


@pytest.mark.parametrize("field, bad", [
    ("ts", "2026-12-10 01:00"), ("ts", 5), ("started", "yesterday"),
    ("completed", "2026-12-10T01:05:00+02:00"), ("start", "20261210T010000Z"),
    ("end", "2026-12-10T01:05"), ("cutoff", "soon"),
])
def test_a_stored_time_in_a_shape_wfctl_never_writes_is_a_damaged_line(
        field: str, bad: object, tmp_path: Path) -> None:
    """The summary compares stored times as instants, and only the readers
    check a time's shape, so a hand-edited records file holding a time Python
    can't parse stopped `wfctl measure` with a traceback. A damaged line is
    kept and reported, and the totals read as partial rather than as a crash."""
    path = tmp_path / "measurement-records.jsonl"
    full = {"session": "s1", "turn": 1, "subagent": None, "role": "main", "model": "m",
            "input": 1, "cache_write": 2, "cache_read": 3}
    step = {"kind": "event", "id": "e1", "ts": "2026-12-10T00:00:00Z", "source": "wfctl",
            "event": "start", "step": "plan"}
    collected(path, a_call("m1", **full), step)
    with path.open("a") as f:
        f.write(json.dumps(a_call("m2", **full, **{field: bad})) + "\n")

    after = rec.read_records(path)

    assert sorted(after.by_id) == [("call", "m1"), ("event", "e1")]
    assert rec.usage_gap(after) == ("partial", "damaged-records")
    summarize(after)


def test_a_records_file_of_a_newer_format_is_left_alone(tmp_path: Path) -> None:
    """An older wfctl rewriting a newer file would drop what it can't see."""
    path = tmp_path / "measurement-records.jsonl"
    path.write_text(json.dumps({"format": "measure-records 9"}) + "\n")

    with pytest.raises(rec.UnknownFormat, match="measure-records 9"):
        rec.read_records(path)


def test_a_summary_with_an_unknown_schema_is_refused(tmp_path: Path) -> None:
    """C24."""
    path = tmp_path / "measurement.json"
    path.write_text(json.dumps({"schema": 9}))

    with pytest.raises(rec.UnknownFormat, match="schema 9"):
        rec.read_summary(path)


def test_each_value_carries_unit_source_availability_and_attribution() -> None:
    """C6."""
    assert rec.value(3, "tokens", "agent", attribution="inferred") == {
        "value": 3, "unit": "tokens", "source": "agent",
        "availability": "measured", "attribution": "inferred"}
    assert rec.unavailable("seconds", "agent", "not-recorded") == {
        "value": None, "unit": "seconds", "source": "agent", "availability": "unavailable",
        "attribution": "recorded", "reason": "not-recorded"}


def test_a_total_with_a_gap_is_partial() -> None:
    """C6. A sum that silently left out a source would read as the whole cost."""
    parts = [rec.value(3, "tokens", "agent"), rec.unavailable("tokens", "agent", "no-logs")]

    result = rec.total(parts, "tokens", "agent")

    assert (result["value"], result["availability"]) == (3, "partial")


def test_a_total_of_nothing_measured_is_unavailable() -> None:
    """C6. Two missing sources add up to no figure, not to 0."""
    gap = rec.unavailable("tokens", "agent", "no-logs")

    result = rec.total([gap, gap], "tokens", "agent")

    assert (result["value"], result["availability"], result["reason"]) == (None, "unavailable", "no-logs")


def test_an_observed_zero_is_measured() -> None:
    """A source that was read and held nothing is a different fact from a
    source that couldn't be read."""
    result = rec.total([rec.value(0, "calls", "agent")], "calls", "agent")

    assert (result["value"], result["availability"]) == (0, "measured")


def test_every_installable_agent_has_a_reader_entry() -> None:
    """C34. An agent added to the install list without one would be measured as
    if it had used nothing."""
    assert set(READERS) == set(cli._AGENT_TARGETS) - {"none"}


@pytest.mark.parametrize("stamp", [{}, {"ts": None}])
def test_a_stored_scan_section_with_no_time_is_a_damaged_line(
        stamp: dict, tmp_path: Path) -> None:
    """The passes are rebuilt from stored scan sections by their times, so one
    with no time stopped every later collection once its scan file was gone."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1"))
    with path.open("a") as f:
        f.write(json.dumps({"kind": "scan-section", "id": "plan/1", "source": "agent", **stamp}) + "\n")

    after = rec.read_records(path)

    assert sorted(after.by_id) == [("call", "m1")]
    assert len(after.damaged) == 1


@pytest.mark.parametrize("kind", ["install", "extraction", "call"])
def test_a_stored_record_with_no_time_is_a_damaged_line(kind: str, tmp_path: Path) -> None:
    """A pass's method is looked up among these by time, so one with a null
    time stopped every later collection."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1"))
    with path.open("a") as f:
        f.write(json.dumps({"kind": kind, "id": "x", "ts": None, "source": "agent"}) + "\n")

    after = rec.read_records(path)

    assert sorted(after.by_id) == [("call", "m1")]
    assert len(after.damaged) == 1


def test_a_report_of_a_run_with_no_start_time_is_not_damage(tmp_path: Path) -> None:
    """A report takes its run's start as its time. Read back as damaged, it
    added a damaged line on every collection and left totals partial."""
    path = tmp_path / "measurement-records.jsonl"
    report = {"kind": "review-report", "id": "code/1/c1", "ts": None, "source": "review"}
    collected(path, report)

    after = collected(path, report)

    assert after.damaged == []
    assert list(after.by_id) == [("review-report", "code/1/c1")]


def test_a_copied_compaction_keeps_the_session_of_a_deleted_log(tmp_path: Path) -> None:
    """A fork copies a compaction. With the original log deleted, the later read
    moved it to the fork, and the original session's own record counted again."""
    path = tmp_path / "measurement-records.jsonl"
    compaction = {"kind": "compaction", "id": "u1", "ts": "2026-12-10T01:00:00Z", "source": "agent"}
    collected(path, {**compaction, "session": "s1"})

    after = collected(path, {**compaction, "session": "s2"})

    assert after.by_id[("compaction", "u1")]["sessions"] == ["s1", "s2"]


def test_an_earlier_copy_of_a_stored_call_moves_it_to_where_it_happened(tmp_path: Path) -> None:
    """A fork's copy can be stored before the log it was copied from is found.
    The earlier record is better evidence of where the call happened, so it
    corrects the stored one, and a later copy never undoes that."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1", ts="2026-12-10T01:05:00Z", session="fork", turn=4))

    collected(path, a_call("m1", session="original", turn=2))
    after = collected(path, a_call("m1", ts="2026-12-10T01:05:00Z", session="fork", turn=4))

    call = after.by_id[("call", "m1")]
    assert (call["ts"], call["session"], call["turn"]) == ("2026-12-10T01:00:00Z", "original", 2)


def test_a_reread_of_the_same_log_still_updates_a_stored_call(tmp_path: Path) -> None:
    """A message collected while it was still being written has its final usage
    in the next read of the same log, which is a correction, not a copy."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1", output=5, session="s1", turn=1))

    after = collected(path, a_call("m1", output=800, session="s1", turn=1))

    assert after.by_id[("call", "m1")]["output"] == 800


@pytest.mark.parametrize("count", [None, "8", -1, True])
def test_a_host_line_whose_count_was_edited_is_a_damaged_line(count: object, tmp_path: Path) -> None:
    """A collection keeps the larger of a host's stored and new line counts, so
    a stored line with no count, or one that isn't a count, ended every later
    collection."""
    path = tmp_path / "measurement-records.jsonl"
    host = {"kind": "host", "id": "2.1.341", "ts": None, "source": "agent", "version": "2.1.341", "records": 8}
    collected(path, host)
    rows = path.read_text().splitlines()
    edited = {**host, "records": count} if count is not None else {k: v for k, v in host.items() if k != "records"}
    path.write_text("\n".join([rows[0], json.dumps(edited, sort_keys=True)]) + "\n")

    after = collected(path, {**host, "records": 4})

    assert after.by_id[("host", "2.1.341")]["records"] == 4
    assert len(after.damaged) == 1


def test_a_forks_final_usage_replaces_a_call_stored_mid_stream(tmp_path: Path) -> None:
    """A call collected while still streaming holds partial usage. With the
    original log deleted, only a fork's copy has the final figure."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1", output=5, session="original"))

    after = collected(path, a_call("m1", output=800, session="fork"))

    call = after.by_id[("call", "m1")]
    assert (call["output"], call["session"]) == (800, "original")


def test_an_earlier_copy_with_partial_usage_doesnt_lower_a_stored_call(tmp_path: Path) -> None:
    """The earlier copy says where the call happened, but usage only grows while
    a message streams, so the larger count is the complete one."""
    path = tmp_path / "measurement-records.jsonl"
    collected(path, a_call("m1", output=800, ts="2026-12-10T01:05:00Z", session="fork"))

    after = collected(path, a_call("m1", output=5, session="original"))

    call = after.by_id[("call", "m1")]
    assert (call["output"], call["session"]) == (800, "original")


@pytest.mark.parametrize("sessions", [8, "s1", [8], [["s1"]]])
def test_a_compaction_line_whose_sessions_were_edited_is_a_damaged_line(
        sessions: object, tmp_path: Path) -> None:
    """A collection reads the stored sessions to merge them, so `sessions: 8`
    ended every later collection with a TypeError."""
    path = tmp_path / "measurement-records.jsonl"
    compaction = {"kind": "compaction", "id": "u1", "ts": "2026-12-10T01:00:00Z",
                  "source": "agent", "session": "s1"}
    collected(path, compaction)
    header = path.read_text().splitlines()[0]
    path.write_text(header + "\n" + json.dumps({**compaction, "sessions": sessions}) + "\n")

    after = collected(path, compaction)

    assert len(after.damaged) == 1
    assert ("compaction", "u1") in after.by_id


def test_a_reread_event_replaces_the_stored_values() -> None:
    """C25. The event log is an event's only source, so a later read is never
    a copy from another session."""
    stored = {"kind": "event", "id": "t/verify/x", "ts": "2026-12-10T01:00:00Z", "source": "wfctl",
              "event": "verify", "exit": 0}
    merged = rec.merge(rec.merge(rec.Records(), [stored]), [{**stored, "seconds": 42, "exit": 1}])

    assert (merged.by_id[("event", "t/verify/x")]["seconds"],
            merged.by_id[("event", "t/verify/x")]["exit"]) == (42, 1)


@pytest.mark.parametrize(("step", "kept"), [
    ("implement 27/27 done  light pass needed at 2cdae44 — run `wfctl verify --light`", "implement"),
    ("pre-open 0/3 checks — run `wfctl pre-open`", "pre-open"),
])
def test_a_stored_end_step_is_trimmed_even_when_its_log_is_gone(tmp_path: Path, step: str,
                                                                 kept: str) -> None:
    """C25. Records collected before #1180 hold the status line, and the log
    that would re-read it can be deleted, so the next merge trims what's stored."""
    path = tmp_path / "measurement-records.jsonl"
    old = {"kind": "event", "id": "t/end/x", "ts": "2026-12-10T01:00:00Z", "source": "wfctl",
           "event": "end", "step": step}
    rec.write_records(path, rec.Records({("event", "t/end/x"): old}, {}, []))

    after = collected(path)

    assert after.by_id[("event", "t/end/x")]["step"] == kept
    assert "run `" not in path.read_text()


def test_a_reread_commit_and_call_take_the_new_corrects_and_measurement() -> None:
    """C28. A commit's ID is its sha and a call's its message ID, so a stored
    record from before #1180 takes the fields this change adds or corrects."""
    commit = {"kind": "commit", "id": "abc", "ts": "2026-12-10T01:00:00Z", "source": "git",
              "sha": "abc"}
    measured = a_call("m1", session="s1", measurement=True)
    stored = rec.merge(rec.Records(), [commit, measured])

    merged = rec.merge(stored, [{**commit, "corrects": True}, {**measured, "measurement": False}])

    assert merged.by_id[("commit", "abc")]["corrects"] is True
    assert merged.by_id[("call", "m1")]["measurement"] is False


def test_a_stored_end_step_with_no_step_name_is_dropped(tmp_path: Path) -> None:
    """C25. A status line that names no step has nothing safe to keep, and
    the line can hold a command."""
    path = tmp_path / "measurement-records.jsonl"
    old = {"kind": "event", "id": "t/end/x", "ts": "2026-12-10T01:00:00Z", "source": "wfctl",
           "event": "end", "step": "— run `wfctl status`"}
    rec.write_records(path, rec.Records({("event", "t/end/x"): old}, {}, []))

    after = collected(path)

    assert "step" not in after.by_id[("event", "t/end/x")]


def test_a_stored_event_number_that_isnt_finite_is_dropped_on_merge(tmp_path: Path) -> None:
    """C25. A stored record keeps a field its re-read lacks, so a NaN stored
    before the collector dropped it would reach the summary on every run."""
    path = tmp_path / "measurement-records.jsonl"
    old = {"kind": "event", "id": "t/verify/x", "ts": "2026-12-10T01:00:00Z", "source": "wfctl",
           "event": "verify", "exit": float("nan"), "seconds": 4}
    rec.write_records(path, rec.Records({("event", "t/verify/x"): old}, {}, []))

    after = collected(path)

    assert "exit" not in after.by_id[("event", "t/verify/x")]
    assert after.by_id[("event", "t/verify/x")]["seconds"] == 4
