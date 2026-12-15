"""Why each review ran and what it found, as the measurement reads it."""
from __future__ import annotations

import json
import os
import signal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.measure import builders as b
from tests.test_review import commit, git, review_repo
from wfctl.cli import app
from wfctl.core import resolve_agent_dir
from wfctl.evidence._measure import _claude, _records as rec, _render, _sources, _summary
from tests.conftest import same_folder

runner = CliRunner()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    found = review_repo(tmp_path, monkeypatch)
    commit(found, "change")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(found)
    return found


def runs(repo: Path, group: str = "security") -> list[dict]:
    folder = resolve_agent_dir(repo, "637-x") / "reviews" / group / "runs"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*/run.json"))]


def start(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["review", "start", "security", *args])
    return result.exit_code, result.output


def test_a_run_saves_why_it_was_started_and_the_method_it_ran_with(repo: Path) -> None:
    """C16 and C31. The method can change between runs, so each run keeps its
    own."""
    code, out = start("--reason", "correction", "--from-fixes", "2")

    assert code == 0, out
    [run] = runs(repo)
    assert (run["reason"], run["from_fixes"]) == ("correction", 2)
    assert set(run["method"]) == {"wfctl", "bundle", "trunk_config"}
    assert run["method"]["wfctl"]


def test_a_run_started_without_them_records_neither(repo: Path) -> None:
    """A missing answer must never read as 0 findings from earlier fixes."""
    start()

    [run] = runs(repo)
    assert "reason" not in run and "from_fixes" not in run


@pytest.mark.parametrize("args, said", [
    (("--reason", "because"), "first, correction, changed-input, asked, other"),
    (("--from-fixes", "-1"), "0 or more"),
    (("--from-fixes", "two"), "two"),
], ids=["unknown-reason", "negative", "not-a-number"])
def test_a_refused_value_writes_no_run_and_uses_no_round(args: tuple, said: str, repo: Path) -> None:
    """C33."""
    code, out = start(*args)

    assert code != 0
    assert said in out
    assert runs(repo) == []
    assert git(repo, "status", "--porcelain") == ""
    _, after = start()
    assert "round 1" in after


# --- reading the review records ------------------------------------------------

T = "2026-12-10T01:{:02d}:00Z"


def enrolled() -> dict:
    return {"kind": "enrollment", "id": "recovery/None", "ts": None, "source": "recovery",
            "start": None, "end": None}


def run_folder(state: Path, group: str, number: int, minute: int, *, completed: int | None = None,
               reports: dict[str, str] | None = None, **extra: object) -> None:
    b.write_run(state, group, number, reports=reports, head="f00", base="b00", commits=["f00"],
                reviewers=[{"id": f"{group[0]}1", "model": "claude", "state": "expected"},
                           {"id": f"{group[0]}2", "model": "codex", "state": "unavailable"}],
                started_at=T.format(minute),
                completed_at=None if completed is None else T.format(completed), **extra)


def reviews(*records: dict) -> dict[str, dict]:
    found = _summary.summarize(rec.merge(rec.Records(), [enrolled(), *records]))["reviews"]
    return {r["name"]: r for r in found}


def test_every_run_is_listed_with_what_made_it_due_and_how_it_ended(tmp_path: Path) -> None:
    """C14 and C42."""
    state = tmp_path / "state"
    run_folder(state, "code", 1, 0, completed=4, reason="first", method={"wfctl": "1.0"})
    run_folder(state, "code", 2, 10)
    run_folder(state, "code", 3, 20, completed=25, from_fixes=1)
    run_folder(state, "code", 4, 40, completed=45)
    run_folder(state, "code", 5, 50)
    before = {p: p.read_text() for p in state.rglob("*") if p.is_file()}

    events = _sources.event_records([{"ts": T.format(30), "event": "review-sign-off", "sha": "f00"}])
    found = reviews(*_sources.run_records(same_folder(state)), *events)

    assert [found[f"code {n}"]["due"] for n in range(1, 6)] == [
        "first", "new commits", "last run unfinished", "after a sign-off", "new commits"]
    assert [found[f"code {n}"]["ended"] for n in range(1, 6)] == [
        "completed", "replaced by a later run", "completed", "completed", "open at the cutoff"]
    assert found["code 1"]["reason"] == "first"
    assert found["code 2"]["reason"] == "unavailable"
    assert (found["code 2"]["from_fixes"], found["code 1"]["from_fixes"]) == (1, "unavailable")
    assert found["code 5"]["from_fixes"] == "unavailable"
    assert found["code 1"]["seconds"]["value"] == 240
    assert found["code 2"]["seconds"]["availability"] == "unavailable"
    assert {p: p.read_text() for p in state.rglob("*") if p.is_file()} == before


def test_a_signed_off_run_says_who_signed_off(tmp_path: Path) -> None:
    """C42."""
    run_folder(tmp_path, "code", 1, 0)
    events = _sources.event_records([{"ts": T.format(5), "event": "review-agent-sign-off", "sha": "f00"}])

    assert reviews(*_sources.run_records(same_folder(tmp_path)), *events)["code 1"]["ended"] == "signed off by the agent"


def test_a_run_whose_start_isnt_utc_is_summarized_beside_a_sign_off(tmp_path: Path) -> None:
    """A run whose start isn't UTC keeps no time, and matching it against a
    sign-off compared None with text. The records file keeps the run, so every
    later summary on the branch raised TypeError."""
    run_folder(tmp_path, "code", 1, 0, completed=4)
    b.write_run(tmp_path, "code", 2, head="f00", base="b00", commits=["f00"],
                reviewers=[{"id": "c1", "model": "claude", "state": "expected"}],
                started_at="2026-12-10T01:10:00+00:00", completed_at=None)
    events = _sources.event_records([{"ts": T.format(20), "event": "review-sign-off", "sha": "f00"}])

    found = reviews(*_sources.run_records(same_folder(tmp_path)), *events)

    assert found["code 2"]["due"] == "unavailable"
    assert found["code 2"]["ended"] == "open at the cutoff"


def test_commits_after_a_run_are_unavailable_when_the_next_one_has_no_start(tmp_path: Path) -> None:
    """The next run's start bounds the count. With none, every later commit
    was counted against the run, including ones the next run reviewed."""
    run_folder(tmp_path, "code", 1, 0, completed=4)
    b.write_run(tmp_path, "code", 2, head="f00", base="b00", commits=["f00"],
                reviewers=[{"id": "c1", "model": "claude", "state": "expected"}],
                started_at="2026-12-10T01:10:00+00:00", completed_at=T.format(15))
    commits = [{"kind": "commit", "id": sha, "ts": T.format(minute), "source": "git", "sha": sha}
               for sha, minute in (("a1", 5), ("a2", 20))]

    found = reviews(*_sources.run_records(same_folder(tmp_path)), *commits)

    assert found["code 1"]["commits_after"] == "unavailable"


def test_a_completed_run_with_no_start_leaves_review_time_partial(tmp_path: Path) -> None:
    """Such a run can't be placed in an enrollment interval, so it was left out
    of the total, which still read measured, and the run's own time said it
    never completed."""
    run_folder(tmp_path, "code", 1, 0, completed=4)
    b.write_run(tmp_path, "code", 2, head="f00", base="b00", commits=["f00"],
                reviewers=[{"id": "c1", "model": "claude", "state": "expected"}],
                started_at="2026-12-10T01:10:00+00:00", completed_at=T.format(15))
    records = rec.merge(rec.Records(), [enrolled(), *_sources.run_records(same_folder(tmp_path))])

    summary = _summary.summarize(records)

    assert (summary["values"]["review_time"]["value"],
            summary["values"]["review_time"]["availability"]) == (240, "partial")
    second = {r["name"]: r for r in summary["reviews"]}["code 2"]["seconds"]
    assert (second["availability"], second["reason"]) == ("unavailable", "start-not-utc")


def test_a_scan_heading_that_names_no_real_time_is_skipped() -> None:
    """The heading pattern checks only the digits' shape, and the method lookup
    parses the time, so a heading such as February 30 stopped every collection
    on the branch until someone edited the scan."""
    text = "## Review 2026-02-30T01:05Z\n\n- Verdict: satisfied\n\n## Review 2026-12-10T24:05Z\n"

    assert _sources.scan_sections(text) == []


def test_a_plan_review_headed_to_the_minute_is_stored_with_its_seconds() -> None:
    """plan-review heads a section to the minute, and a pass no write took kept
    that time, a shape every other stored time is refused for."""
    [section] = _sources.scan_sections("## Review 2026-12-10T01:05Z\n\n- Verdict: satisfied\n")

    assert section["ts"] == "2026-12-10T01:05:00Z"
    assert rec.is_utc(section["ts"])


def test_findings_are_counted_by_severity_for_each_report(tmp_path: Path) -> None:
    """C41 and C43. A relayed report counts, and nothing says whether a finding
    is new or repeated."""
    text = "Reviewed: f00\n\n### A\n- Severity: MAJOR\n\n- MINOR: b\n\nVerdict: Request changes\n"
    run_folder(tmp_path, "code", 1, 0, completed=4, reports={
        "c1": text, "c2": "Relayed: write denied\nRelayed-at: x\n\nBLOCKER: c\n\nVerdict: Request changes\n"})

    [run] = reviews(*_sources.run_records(same_folder(tmp_path))).values()

    assert run["findings"] == {"blocker": 1, "major": 1, "minor": 1}
    assert [(r["id"], r["relayed"], r["findings"]) for r in run["reports"]] == [
        ("c1", False, {"major": 1, "minor": 1}), ("c2", True, {"blocker": 1})]
    assert [r["model"] for r in run["reviewers"]] == ["claude", "codex"]
    assert not {"new", "repeated", "quality", "asked_by"} & set(run)
    assert reviews() == {}


def test_a_plan_scan_section_gives_its_reason_and_count() -> None:
    """C17 and C31. A value that isn't allowed reads as unavailable."""
    text = ("## Review 2026-12-10T01:05Z\n\n- Verdict: unsatisfied\n- Reason: correction\n"
            "- From fixes: 3\n\n## Review 2026-12-10T01:30Z\n\n- Verdict: satisfied\n"
            "- Reason: vibes\n- From fixes: many\n")

    first, second = _sources.scan_sections(text)

    assert (first["ts"], first["verdict"], first["reason"], first["from_fixes"]) == (
        "2026-12-10T01:05:00Z", "unsatisfied", "correction", 3)
    assert (second["reason"], second["from_fixes"]) == (None, None)


def test_a_scan_sections_reviewed_line_is_kept_only_as_a_digest() -> None:
    """The records are published with the specs, and the `Reviewed` line is
    text an agent typed, so it could carry a path or a token. Only whether two
    passes read the same inputs is ever asked of it, which a digest answers."""
    text = "".join(f"## Review 2026-12-10T01:{m:02d}Z\n\n- Verdict: satisfied\n- Reviewed: {line}\n\n"
                   for m, line in ((1, "plan.md aaa https://u:secret@host/x"),
                                   (2, "plan.md aaa https://u:secret@host/x"), (3, "plan.md bbb")))

    first, second, third = _sources.scan_sections(text)

    assert "secret" not in str(first["inputs"]) and "plan.md" not in str(first["inputs"])
    assert first["inputs"] == second["inputs"] != third["inputs"]


def logged(tmp_path: Path) -> rec.Records:
    records, skipped = _claude.read_logs([(tmp_path, False)], b.BRANCH)
    return rec.merge(rec.Records(), records, skipped)


def test_a_reviewers_usage_links_to_its_slot_by_the_report_it_wrote(tmp_path: Path) -> None:
    """C35. A relayed report writes no file, so its slot's usage stays unknown."""
    report = "/s/reviews/code/runs/002/c1.md"
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), b.call(T.format(1), "m1")])
    b.write_subagent(tmp_path, "s1", "a1", [
        b.call(T.format(2), "r1"), b.call(T.format(3), "r2", writes=report)], model="opus")
    b.write_subagent(tmp_path, "s1", "a2", [b.call(T.format(4), "r3")])

    calls = {r["id"]: r for r in logged(tmp_path).by_id.values() if r["kind"] == "call"}

    assert [(calls[i].get("group"), calls[i].get("run"), calls[i].get("slot")) for i in ("r1", "r2")] == [
        ("code", 2, "c1")] * 2
    assert calls["r3"].get("slot") is None
    assert "/s/" not in json.dumps(list(logged(tmp_path).by_id.values()))


def passes(tmp_path: Path, sections: str = "", *, installs: list[dict] = []) -> list[dict]:
    records = list(logged(tmp_path).by_id.values()) + installs
    return sorted(_sources.pass_records(records, _sources.scan_sections(sections)), key=lambda p: p["ts"])


def shape(found: list[dict]) -> list[tuple]:
    return [(p["type"], p["writer"], p["recorded"]) for p in found]


def writes(minute: int, message: str, name: str) -> dict:
    return b.call(T.format(minute), message, writes=f"/specs/7/{name}")


def skill_read(minute: int, message: str, skill: str) -> dict:
    return b.call(T.format(minute), message, reads=f"/r/.agents/skills/{skill}/SKILL.md")


def test_an_interrupted_plan_review_is_listed_beside_the_one_that_finished(tmp_path: Path) -> None:
    """C54 and C15."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a2", [writes(8, "r2", "plan-review.md")])

    found = passes(tmp_path, "## Review 2026-12-10T01:09Z\n- Verdict: satisfied\n")

    assert shape(found) == [("plan", "a1", False), ("plan", "a2", True)]
    assert [p["attribution"] for p in found] == ["inferred", "inferred"]


def test_a_pass_collected_before_it_finished_is_listed_once_after(tmp_path: Path) -> None:
    """C55."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    early = passes(tmp_path)
    late = passes(tmp_path, "## Review 2026-12-10T01:01Z\n- Verdict: satisfied\n")

    merged = rec.merge(rec.merge(rec.Records(), early), late)

    assert [(p["recorded"], p["verdict"]) for p in merged.by_id.values()] == [(True, "satisfied")]


@pytest.mark.parametrize("name", ["plan-review", "testing-review"])
def test_a_reviewer_that_wrote_no_report_is_listed_as_unrecorded(name: str, tmp_path: Path) -> None:
    """C56."""
    b.write_subagent(tmp_path, "s1", "a1", [skill_read(1, "r1", name)])

    assert shape(passes(tmp_path)) == [(name.split("-")[0], "a1", False)]


def test_a_testing_review_is_recorded_once_it_rewrote_the_assessment(tmp_path: Path) -> None:
    """C57 and C58. A subagent and a session in place each finish one, and a
    reviewer that stopped before the plan is unrecorded."""
    b.write_subagent(tmp_path, "s1", "a1", [skill_read(1, "r1", "testing-review"),
                                            writes(2, "r2", "testing-review.md"),
                                            writes(3, "r3", "test-plan.md")])
    b.write_session(tmp_path, "s2", [writes(10, "m1", "testing-review.md"), writes(11, "m2", "test-plan.md")])
    b.write_subagent(tmp_path, "s1", "a3", [writes(20, "r4", "testing-review.md")])

    assert shape(passes(tmp_path)) == [
        ("testing", "a1", True), ("testing", None, True), ("testing", "a3", False)]


def test_a_plan_pass_counts_the_findings_its_section_left_open(tmp_path: Path) -> None:
    """C41 and C43. The summary listed every plan and testing pass with no
    findings, so six plan reviews that raised blockers read as clean. A plan
    pass takes its counts from the section's `Open` line, a stated 0 included,
    and a testing pass, whose report has no such line, reads unavailable."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a2", [writes(10, "r2", "testing-review.md"),
                                            writes(11, "r3", "test-plan.md")])
    sections = ("## Review 2026-12-10T01:01Z\n\n- Verdict: unsatisfied\n"
                "- Open: BLOCKER 2 · MAJOR 5 · MINOR 0 · Fixed since the earlier review: 1\n")

    found = reviews(*passes(tmp_path, sections))

    assert found["plan 1"]["findings"] == {"blocker": 2, "major": 5, "minor": 0}
    assert found["testing 1"]["findings"] == "unavailable"


def test_a_plan_section_with_no_logged_write_is_a_recorded_pass(tmp_path: Path) -> None:
    """G7, for O4 and O47. Once a session's logs are gone, the scan section is
    all that's left of its pass, and its method comes from the last install
    before it. The report shows what it can't say as unavailable, not blank."""
    sections = ("## Review 2026-12-10T01:05Z\n\n- Verdict: satisfied\n"
                "- Open: BLOCKER 0 · MAJOR 1 · MINOR 0\n")
    install = {"kind": "install", "id": "s0/i", "ts": T.format(1), "source": "agent", "session": "s0",
               "version": "0.31.0", "origin": "working copy"}

    [found] = passes(tmp_path, sections, installs=[install])
    report = _render.render(_summary.summarize(rec.merge(rec.Records(), [enrolled(), found])))

    assert (found["recorded"], found["writer"], found["method"]["wfctl"]) == (True, None, "0.31.0")
    assert "| plan 1 | 1 major | unavailable | satisfied |" in report
    assert "| plan 1 | unavailable | unavailable |" in report


def test_a_plan_pass_after_an_interrupted_one_was_due_to_it(tmp_path: Path) -> None:
    """C42. An interrupted pass records no inputs, so the pass after it read
    `unavailable`, where a review run in the same place reads `last run
    unfinished`. The interrupted pass itself has nothing to compare, and the
    pass after the next compares its inputs again."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a2", [writes(5, "r2", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a3", [writes(10, "r3", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a4", [writes(20, "r4", "plan-review.md")])
    sections = "".join(f"## Review 2026-12-10T01:{m:02d}Z\n\n- Verdict: unsatisfied\n- Reviewed: {i}\n\n"
                       for m, i in ((1, "plan.md aaa"), (10, "plan.md bbb"), (20, "plan.md bbb")))

    found = reviews(*passes(tmp_path, sections))

    assert [found[f"plan {n}"]["due"] for n in (1, 2, 3, 4)] == [
        "first", "unavailable", "last run unfinished", "unchanged input"]


def test_a_post_code_testing_reviewer_is_counted_under_its_run_only(tmp_path: Path) -> None:
    """C59."""
    b.write_subagent(tmp_path, "s1", "a1", [skill_read(1, "r1", "testing-review"),
                                            writes(2, "r2", "reviews/testing/runs/001/t1.md")])

    assert passes(tmp_path) == []


def test_each_pass_carries_the_method_of_its_own_time(tmp_path: Path) -> None:
    """C53. A pass older than every record has no known method."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a2", [writes(12, "r2", "plan-review.md")])
    b.write_subagent(tmp_path, "s1", "a3", [writes(32, "r3", "plan-review.md")])
    installs = [{"kind": "extraction", "id": T.format(m), "ts": T.format(m), "source": "wfctl",
                 "extractor": f"wfctl {v}", "layers": {"base": {"content_hash": h}}}
                for m, v, h in ((10, "1.0", "aaa"), (30, "2.0", "bbb"))]

    found = passes(tmp_path, installs=installs)

    assert [(p["method"]["wfctl"], p["method"]["bundle"]) for p in found] == [
        (None, None), ("1.0", "aaa"), ("2.0", "bbb")]


def test_code_review_severities_are_counted_and_nothing_else_is(tmp_path: Path) -> None:
    """The code-review rubric reports BLOCKER, WARNING and NIT. A table header
    and a severity word nobody uses are text in the report, not findings."""
    text = ("Reviewed: f00\n\n| Severity | Location |\n|---|---|\n"
            "WARNING  cli.py:L20 — parses any int\nNIT      util.py:L5 — name\n"
            "- Severity: whatever\n\nVerdict: Request changes\n")
    run_folder(tmp_path, "code", 1, 0, completed=4, reports={"c1": text})

    [run] = reviews(*_sources.run_records(same_folder(tmp_path))).values()

    assert run["findings"] == {"warning": 1, "nit": 1}


def test_a_run_reason_outside_the_allowed_ones_reads_unavailable(tmp_path: Path) -> None:
    """`run.json` is a file anyone can edit, and the records are published, so
    its reason is held to the same values the scan's is."""
    run_folder(tmp_path, "code", 1, 0, completed=4, reason="see https://u:secret@host/")

    assert reviews(*_sources.run_records(same_folder(tmp_path)))["code 1"]["reason"] == "unavailable"


def test_a_restart_counts_only_when_its_send_succeeded() -> None:
    """A send that couldn't reach the pane typed nothing, so the session went on."""
    events = _sources.event_records([
        {"ts": T.format(1), "event": "session-restart-send", "text": "/clear", "exit": -1},
        {"ts": T.format(2), "event": "session-restart-send", "text": "/clear", "exit": 0}])

    summary = _summary.summarize(rec.merge(rec.Records(), [enrolled(), *events]))

    assert summary["values"]["restarts"]["value"] == 1


def test_a_scan_section_keeps_only_a_known_verdict_and_a_timestamp_heading() -> None:
    """Both are typed text. A heading that isn't a time is no section wfctl wrote."""
    text = ("## Review 2026-12-10T01:05Z\n\n- Verdict: https://u:secret@host/\n\n"
            "## Review https://u:secret@host/\n\n- Verdict: satisfied\n")

    sections = _sources.scan_sections(text)

    assert [(s["ts"], s["verdict"]) for s in sections] == [("2026-12-10T01:05:00Z", None)]


def test_a_section_written_by_script_links_to_the_reviewer_that_read_the_skill(tmp_path: Path) -> None:
    """A reviewer that writes the scan through a script logs no write, only its
    read of the skill. It is the section's pass, not an interrupted one, and the
    coordinator's later edit of the review is no pass at all."""
    b.write_subagent(tmp_path, "s1", "a1", [skill_read(1, "r1", "plan-review")])
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), writes(5, "m1", "plan-review.md")])

    found = passes(tmp_path, "## Review 2026-12-10T01:02Z\n- Verdict: satisfied\n")

    assert shape(found) == [("plan", "a1", True)]


def test_a_pass_with_no_model_on_its_calls_still_summarizes(tmp_path: Path) -> None:
    """A call whose log names no model can't be sorted beside one that does."""
    nameless = writes(1, "r1", "testing-review.md")
    nameless["message"].pop("model")
    b.write_subagent(tmp_path, "s1", "a1", [nameless, writes(2, "r2", "test-plan.md")])
    records = logged(tmp_path)

    summary = _summary.summarize(rec.merge(records, [enrolled(), *_sources.pass_records(
        list(records.by_id.values()), [])]))

    assert [r["observed"] for p in summary["reviews"] for r in p["reviewers"]] == [[b.MODEL]]


def test_a_security_report_counts_its_severities_as_the_rubric_writes_them(tmp_path: Path) -> None:
    """The security rubric writes `* Severity: High`, and a prose line that
    starts with "Warning:" or "Nit:" is no finding."""
    text = ("Reviewed: f00\n\n# Vuln 1: x\n\n* Severity: High\n\n# Finding 1: y\n\n* Severity: Medium\n\n"
            "Warning: this note is prose\nNit: so is this\n\nVerdict: Request changes\n")
    run_folder(tmp_path, "security", 1, 0, completed=4, reports={"s1": text})

    [run] = reviews(*_sources.run_records(same_folder(tmp_path))).values()

    assert run["findings"] == {"high": 1, "medium": 1}


def test_an_inconclusive_plan_review_keeps_its_verdict() -> None:
    """plan-review writes `inconclusive` when spec.md or plan.md is missing."""
    [section] = _sources.scan_sections("## Review 2026-12-10T01:05Z\n\n- Verdict: inconclusive\n")

    assert section["verdict"] == "inconclusive"


def test_a_coordinators_write_in_the_sections_minute_leaves_it_to_the_reviewer(tmp_path: Path) -> None:
    """The coordinator writes the scan section, and its write can land in the
    same minute as the reviewer's. The section is the reviewer's."""
    b.write_subagent(tmp_path, "s1", "a1", [writes(1, "r1", "plan-review.md")])
    b.write_session(tmp_path, "s1", [b.prompt(T.format(0)), writes(2, "m1", "plan-review.md")])

    found = passes(tmp_path, "## Review 2026-12-10T01:02Z\n- Verdict: satisfied\n")

    assert shape(found) == [("plan", "a1", True)]


def test_an_event_whose_time_isnt_utc_is_skipped() -> None:
    """The records file keeps every record, and the summary compares times as
    UTC text, so an event at a time that isn't one would break every summary."""
    events = [{"ts": "not-a-time", "event": "verify"}, {"ts": "2026-12-10T06:00:00+05:00", "event": "verify"},
              {"ts": "2026-12-10T01:00:00Z", "event": "verify"}]

    assert [r["ts"] for r in _sources.event_records(events)] == ["2026-12-10T01:00:00Z"]


def test_a_run_whose_times_arent_utc_keeps_neither(tmp_path: Path) -> None:
    """A run's times are compared with every call's, as UTC text."""
    run = tmp_path / "reviews" / "code" / "runs" / "001" / "run.json"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"run": 1, "group": "code", "started_at": "yesterday",
                               "completed_at": "2026-12-10T06:00:00+05:00"}))

    found = [r for r in _sources.run_records(same_folder(tmp_path)) if r["kind"] == "review-run"]

    assert [(r["started"], r["completed"]) for r in found] == [(None, None)]


def test_a_pass_in_the_same_second_as_an_install_ran_with_that_install() -> None:
    """A pass's time is Claude Code's, to the millisecond, and an install's is
    wfctl's, to the second. As text `.500Z` sorts before `Z`, so a pass half a
    second after an install was recorded with the version before it."""
    records = [{"kind": "install", "ts": "2026-12-10T01:00:00Z", "version": "1.0"},
               {"kind": "install", "ts": "2026-12-10T01:02:00Z", "version": "2.0"}]

    found = _sources._method_at(records, "2026-12-10T01:02:00.500Z", lambda ts: None)

    assert found["wfctl"] == "2.0"


@pytest.mark.parametrize(("group", "ended"), [
    ("rabbit", "signed off by a person"), ("code", "open at the cutoff")])
def test_a_first_group_sign_off_covers_that_group_only(group: str, ended: str, tmp_path: Path) -> None:
    """Reading every sign-off as covering every group reported an approval of
    a code run that the person never gave."""
    run_folder(tmp_path, group, 1, 0)
    run_folder(tmp_path, "other", 1, 0, completed=4)
    run_folder(tmp_path, "other", 2, 40)
    events = _sources.event_records(
        [{"ts": T.format(20), "event": "review-first-sign-off", "group": "rabbit", "head": "f00"}])

    found = reviews(*_sources.run_records(same_folder(tmp_path)), *events)

    assert found[f"{group} 1"]["ended"] == ended
    assert found["other 2"]["due"] == "new commits"


def test_three_plan_sections_in_one_minute_stay_three_passes(tmp_path: Path) -> None:
    """With no reviewer's write to tell them apart, the second and third took
    one identity, so the merge dropped a pass."""
    sections = "".join(f"## Review 2026-12-10T01:09Z\n- Verdict: satisfied\n- Reason: {reason}\n"
                       for reason in ("first", "correction", "asked"))

    found = passes(tmp_path, sections)

    assert len({p["id"] for p in found}) == 3


def test_a_from_fixes_count_that_isnt_a_plain_number_is_left_unknown() -> None:
    """`²` passed the digit check and then stopped the collection."""
    [section] = _sources.scan_sections("## Review 2026-12-10T01:05Z\n\n- From fixes: ²\n")

    assert section["from_fixes"] is None


def test_an_unfinished_runs_commits_after_are_unavailable(tmp_path: Path) -> None:
    """With no completion time there is nothing to count from, and 0 read as a
    measured count."""
    run_folder(tmp_path, "code", 1, 0, completed=None)
    commit = {"kind": "commit", "id": "a1", "ts": T.format(5), "source": "git", "sha": "a1"}

    found = reviews(*_sources.run_records(same_folder(tmp_path)), commit)

    assert found["code 1"]["commits_after"] == "unavailable"


def test_plan_sections_headed_alike_get_short_distinct_ids() -> None:
    """Each clash appended the time again, so the records file grew with the
    square of the number of sections sharing a heading."""
    sections = _sources.scan_sections("## Review 2026-12-10T01:05Z\n\n- Verdict: satisfied\n\n" * 40)

    ids = [p["id"] for p in _sources.pass_records([], sections)]

    assert len(set(ids)) == 40
    assert max(map(len, ids)) < 60


@pytest.mark.parametrize("pipe", ["run.json", "c1.md"])
def test_a_review_file_that_is_a_pipe_does_not_stall_the_read(pipe: str, tmp_path: Path) -> None:
    """Opening a pipe with no writer waits forever, and no error is raised."""
    folder = tmp_path / "reviews" / "code" / "runs" / "001"
    folder.mkdir(parents=True)
    if pipe != "run.json":
        (folder / "run.json").write_text(json.dumps({"run": 1, "group": "code", "reviewers": [{"id": "c1"}]}))
    os.mkfifo(folder / pipe)

    def stalled(*_: object) -> None:
        raise AssertionError("the read waited on the pipe")

    previous = signal.signal(signal.SIGALRM, stalled)
    signal.alarm(20)
    try:
        _sources.run_records(same_folder(tmp_path))
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_a_count_too_long_to_read_is_left_out() -> None:
    """`int` raises past 4300 digits, which ended the collection."""
    huge = "9" * 5000
    text = f"## Review 2026-12-10T01:05Z\n\n- From fixes: {huge}\n- Open: BLOCKER {huge} · MAJOR 2\n"

    [section] = _sources.scan_sections(text)

    assert section["from_fixes"] is None
    assert section["severities"] == {"major": 2}


def test_commits_after_a_run_are_unavailable_when_no_commit_was_read(tmp_path: Path) -> None:
    """A reviewed branch has commits, so none on record means they couldn't be
    read, such as with no known trunk. 0 would claim nothing followed."""
    run = {"kind": "review-run", "id": "code/1", "ts": "2026-12-10T01:00:00Z", "source": "review",
           "group": "code", "run": 1, "completed": "2026-12-10T01:05:00Z", "reviewers": []}
    assert reviews(run)["code 1"]["commits_after"] == "unavailable"
