"""What `wfctl measure` reports about plan review and testing review rounds (#1182)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.conftest import folders_of
from tests.test_findings import repo, sha_of, state, withheld_off
from tests.test_findings_measure import a_run, enrolled, found, ts
from tests.test_measure_collect import BRANCH, Branch, branch
from tests.test_rounds import THREE, decided, fix, plan_report, record, refused, reviewed, spec
from wfctl._plan_review import identity
from wfctl.evidence import _rounds
from wfctl.evidence._findings import FindingsRefused
from wfctl.evidence._measure import _collect, _records as rec, _sources, _summary
from wfctl.evidence._measure._render import render

__all__ = ["branch", "repo", "spec", "state"]

PLAN = "plan-review.md"


def held(name: str, severity: str = "major", status: str = "open", disposition: str | None = None,
         kind: str = "doc", **extra: object) -> dict:
    """One entry of a round, without the ID that names its round."""
    ref = {"doc": f"plan.md {'a' * 40}", "issue": "#12"}.get(kind, "wfctl/cli.py:1")
    decision = {"disposition": disposition, "evidence": {"kind": kind, "ref": ref}} if disposition else {}
    return {"finding": name, "severity": severity, "status": status, **decision, **extra}


def a_round(folder: Path, number: int, *entries: dict, minute: int, review: str = "plan-review") -> Path:
    """A round file, with nothing left of the report it was recorded from, as
    for every round but the last."""
    path = folder / "findings" / review / f"{number:03d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "format": "findings 1", "group": f"{review}.md", "run": number, "recorded_at": ts(minute),
        "reports": {f"{review}.md": "0" * 64},
        "entries": [{"id": f"{review}.md/{number:03d}/{e['finding']}", **e} for e in entries]}))
    return path


def a_pass(minute: int, kind: str = "plan") -> dict:
    return {"kind": "review-pass", "id": f"{kind}/{minute}", "ts": ts(minute), "source": "agent",
            "type": kind, "recorded": True}


def records(state: Path, folder: Path, *passes: dict, stored: rec.Records | None = None) -> rec.Records:
    return rec.merge(stored or rec.Records(), [
        enrolled(), *_sources.run_records(folders_of(state)), *_sources.finding_records(folders_of(state), folder), *passes])


def measured(state: Path, folder: Path, *passes: dict, stored: rec.Records | None = None) -> dict:
    return _summary.summarize(records(state, folder, *passes, stored=stored))


def passes(summary: dict) -> dict[str, dict]:
    return {r["name"]: r["dispositions"] for r in summary["reviews"]}


NOT_RECORDED = {"availability": "unavailable", "reason": "not-recorded"}


def test_each_rounds_findings_are_counted_by_what_became_of_them(state: Path, tmp_path: Path) -> None:
    """C22. #1182's fourth criterion."""
    a_round(tmp_path, 1, held("PR-001", "blocker", disposition="applied"), held("PR-002"),
            held("PR-003", "minor", disposition="deferred", kind="issue"), minute=2)
    a_round(tmp_path, 2, held("PR-001", "blocker", "fixed", same_as=f"{PLAN}/001/PR-001"),
            held("PR-002", same_as=f"{PLAN}/001/PR-002"), held("PR-004", status="fixed"),
            held("PR-005", disposition="rejected", kind="code"), minute=12)
    a_run(state, "testing-review", 1, [found("testing-review", 1)], slots=("t1",))

    summary = measured(state, tmp_path, a_pass(1), a_pass(11))

    assert passes(summary)["plan 1"] == {
        "availability": "measured", "round": 1, "raised": 3, "distinct": 3, "repeated": 0,
        "duplicates": 0, "fixed": 0, "undecided": 1,
        "by_disposition": {"applied": 1, "deferred": 1}, "by_evidence": {"doc": 1, "issue": 1}}
    second = passes(summary)["plan 2"]
    assert (second["round"], second["raised"], second["repeated"], second["distinct"]) == (2, 2, 1, 1)
    assert (second["fixed"], second["undecided"]) == (2, 1)
    groups = summary["findings"]["groups"]
    assert (groups[PLAN]["raised"], groups[PLAN]["repeated"]) == (5, 1)
    assert groups[PLAN]["by_disposition"] == {"applied": 1, "deferred": 1, "rejected": 1}
    assert groups["testing-review"]["raised"] == 1 and "undecided" not in groups["testing-review"]


def test_a_pass_nobody_recorded_is_unavailable(state: Path, tmp_path: Path) -> None:
    """C23. Counting it as 0 would say every finding was handled."""
    summary = measured(state, tmp_path, a_pass(1), a_pass(1, "testing"))

    assert passes(summary) == {"plan 1": NOT_RECORDED, "testing 1": NOT_RECORDED}


def damage(path: Path, how: str) -> None:
    table = json.loads(path.read_text())
    if how == "empty":
        path.write_text("")
    elif how == "truncated":
        path.write_text(path.read_text()[:60])
    else:
        table["entries"] = 3 if how == "wrong type" else table["entries"]
        if how in ("status", "disposition", "severity"):
            table["entries"][0][how] = "unheard-of"
        elif how == "no status":
            del table["entries"][0]["status"]
        elif how == "no format":
            del table["format"]
        elif how == "doubled":
            table["entries"].append({**table["entries"][0], "status": "fixed"})
        elif how == "format":
            table["format"] = "findings 9"
        path.write_text(json.dumps(table))
    stamp = datetime(2026, 12, 10, 1, 3, tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))


@pytest.mark.parametrize("how, reason", [
    ("empty", "unparsable"), ("truncated", "unparsable"), ("wrong type", "unparsable"),
    ("format", "unknown-format"), ("status", "invalid-entry"), ("no status", "invalid-entry"),
    ("disposition", "invalid-entry"), ("severity", "invalid-entry"),
    ("no format", "unparsable"), ("doubled", "invalid-entry"),
])
def test_a_round_file_that_cant_be_read_is_unavailable(
    how: str, reason: str, state: Path, tmp_path: Path,
) -> None:
    """C24. The earlier collection's counts must not stand in for it."""
    path = a_round(tmp_path, 1, held("PR-001", disposition="applied"), held("PR-002"), minute=2)
    before = records(state, tmp_path, a_pass(1))
    assert passes(_summary.summarize(before))["plan 1"]["raised"] == 2
    damage(path, how)

    for stored in (None, before):
        summary = measured(state, tmp_path, a_pass(1), stored=stored)
        assert passes(summary)["plan 1"] == {"availability": "unavailable", "reason": reason}
        assert PLAN not in summary["findings"]["groups"]


@pytest.mark.parametrize("change, entry", [
    ({"recorded_at": None}, {}), ({"reports": []}, {}),
    ({}, {"finding": "PR-009"}), ({}, {"severity": "warning"}), ({}, {"same_as": "junk"}),
    ({}, {"security": "yes"}), ({}, {"evidence": {"kind": "none"}}), ({}, {"evidence": {"kind": "code"}}),
    ({}, {"evidence": {"kind": "code", "ref": 7}}), ({}, {"disposition": "deferred"}),
    ({}, {"disposition": "escalated"}), ({}, {"disposition": "applied"}),
    ({}, {"disposition": "applied", "evidence": {"kind": "doc", "ref": "plan.md"}}),
    ({}, {"disposition": "applied", "commits": ["not a commit"]}),
    ({}, {"withheld": ["everything"]}),
], ids=["no time", "reports in a list", "another finding's ID", "a code review's severity",
        "a link to no finding", "a mark in words", "a rejection with no evidence", "no ref",
        "a ref that isn't text", "a deferral with no issue", "an escalated plan finding",
        "a fix with no commit", "a file with no identity", "a commit that isn't one",
        "an unknown withheld field"])
def test_a_round_wfctl_cant_have_written_is_refused_by_every_reader(
    change: dict, entry: dict, repo: Path, spec: Path, state: Path,
) -> None:
    """C70. Recording, status, and measurement each had their own list of checks,
    so one counted a decision with no evidence while another refused the file."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-002")])
    path = spec / "findings" / "plan-review" / "001.json"
    table = json.loads(path.read_text()) | change
    table["entries"][1] |= entry
    path.write_text(json.dumps(table))

    assert "001.json" in refused(repo, spec, [])
    with pytest.raises(FindingsRefused):
        _rounds.undecided_majors(spec)
    [kept] = _sources.finding_records(folders_of(state), spec)
    assert (kept["availability"], kept["reason"]) == ("unavailable", "invalid-entry")


def test_every_decision_wfctl_stores_can_be_read_back(
    repo: Path, spec: Path, state: Path, tmp_path: Path,
) -> None:
    """C70. The other outcome: withholding leaves decisions whose details are
    gone, and a deferral can turn out to be a security finding later."""
    withheld_off(tmp_path, repo)
    names = [f"PR-00{n}" for n in range(1, 7)]
    inputs = {"plan.md": identity(spec / "plan.md")}
    reviewed(spec, plan_report(*((name, "MAJOR", "open") for name in names), inputs=inputs))
    (spec / "plan.md").write_text("second\n")
    record(repo, spec, [
        decided("PR-001", "applied", {"kind": "test"}, security=True, commits=[sha_of(repo)]),
        fix("PR-002", "plan.md", identity(spec / "plan.md"), security=True),
        decided("PR-003", "deferred", {"kind": "issue", "ref": "#12"}, summary="a detail"),
        decided("PR-004", "unverified", {"kind": "held"}, security=True),
        decided("PR-005", "unverified", {"kind": "none"}),
        decided("PR-006", "applied", {"kind": "test", "ref": "tests/test_x.py"}, commits=[sha_of(repo)]),
    ])
    reviewed(spec, plan_report(("PR-003", "MAJOR", "open"), inputs=inputs))
    record(repo, spec, [decided("PR-003", "unverified", {"kind": "test"}, security=True)])

    record(repo, spec, [])

    assert _rounds.undecided_majors(spec) == []
    tables = [r for r in _sources.finding_records(folders_of(state), spec) if r["kind"] == "finding-table"]
    assert [t["availability"] for t in tables] == ["measured", "measured"]
    first = {e["finding"]: e for e in json.loads(
        (spec / "findings" / "plan-review" / "001.json").read_text())["entries"]}
    assert first["PR-003"]["disposition"] == "deferred" and "ref" not in first["PR-003"]["evidence"]


def test_a_summary_and_a_ref_never_reach_the_records(
    repo: Path, spec: Path, state: Path, tmp_path: Path,
) -> None:
    """C25. The records are published with the specs."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001", "rejected", {"kind": "code", "ref": "a/private/path.py:1"},
                                summary="words someone typed")])

    path = tmp_path / "records.jsonl"
    rec.write_records(path, records(state, spec))

    text = path.read_text()
    assert "plan-review.md/001/PR-001" in text
    assert "private" not in text and "someone typed" not in text


def test_a_round_belongs_to_the_pass_before_it_was_recorded(state: Path, tmp_path: Path) -> None:
    """C39. Matching by position would give the first pass the second's round."""
    a_round(tmp_path, 1, held("PR-001"), held("PR-002"), minute=12)
    a_round(tmp_path, 1, held("TR-001"), minute=5, review="testing-review")

    found_passes = passes(measured(state, tmp_path, a_pass(1), a_pass(11), a_pass(4, "testing")))

    assert found_passes["plan 1"] == NOT_RECORDED
    assert found_passes["plan 2"]["raised"] == 2 and found_passes["testing 1"]["raised"] == 1


def test_a_finding_decided_in_a_later_round_isnt_undecided_in_the_total(state: Path, tmp_path: Path) -> None:
    """C41."""
    a_round(tmp_path, 1, held("PR-002"), minute=2)
    a_round(tmp_path, 2, held("PR-002", disposition="deferred", kind="issue",
                              same_as=f"{PLAN}/001/PR-002"), minute=12)

    assert measured(state, tmp_path)["findings"]["groups"][PLAN]["undecided"] == 0


def test_the_total_counts_a_finding_once_by_its_latest_round(state: Path, tmp_path: Path) -> None:
    """C45. The other direction from the test above."""
    a_round(tmp_path, 1, held("PR-001", disposition="applied"),
            held("PR-002", disposition="deferred", kind="issue"), minute=2)
    for number in (2, 3):
        a_round(tmp_path, number, held("PR-001", status="fixed", same_as=f"{PLAN}/{number - 1:03d}/PR-001"),
                held("PR-002", same_as=f"{PLAN}/{number - 1:03d}/PR-002"), minute=number * 10)

    group = measured(state, tmp_path)["findings"]["groups"][PLAN]

    assert (group["fixed"], group["undecided"]) == (1, 1)


@pytest.mark.parametrize("second, fixed, undecided", [
    (held("PR-007", disposition="rejected", kind="code"), 0, 0),
    (held("PR-007"), 0, 1),
    (held("PR-007", status="fixed"), 1, 0),
], ids=["decided", "undecided", "fixed"])
def test_a_finding_raised_again_under_a_new_id_counts_once(
    second: dict, fixed: int, undecided: int, state: Path, tmp_path: Path,
) -> None:
    """C56. `same_as` links the two, so the later round says what became of
    the defect. Counting by ID left the first one undecided for good."""
    a_round(tmp_path, 1, held("PR-002"), minute=2)
    a_round(tmp_path, 2, {**second, "same_as": f"{PLAN}/001/PR-002"}, minute=12)

    group = measured(state, tmp_path)["findings"]["groups"][PLAN]

    assert (group["distinct"], group["fixed"], group["undecided"]) == (1, fixed, undecided)


@pytest.mark.parametrize("last, fixed", [
    (held("PR-002", disposition="rejected", kind="code"), 0), (held("PR-002", status="fixed"), 1),
], ids=["decided", "fixed"])
def test_a_damaged_round_doesnt_split_a_finding_in_two(
    last: dict, fixed: int, state: Path, tmp_path: Path,
) -> None:
    """C62. The last round links to the damaged one, so following `same_as`
    alone left the first round's entry undecided for good."""
    a_round(tmp_path, 1, held("PR-002"), minute=2)
    damage(a_round(tmp_path, 2, held("PR-002", same_as=f"{PLAN}/001/PR-002"), minute=12), "truncated")
    a_round(tmp_path, 3, {**last, "same_as": f"{PLAN}/002/PR-002"}, minute=22)

    group = measured(state, tmp_path)["findings"]["groups"][PLAN]

    assert (group["fixed"], group["undecided"]) == (fixed, 0)


def test_a_confirmed_finding_counts_once_across_a_damaged_round(state: Path, tmp_path: Path) -> None:
    """C62. The security counts follow the same links."""
    confirmed = held("PR-002", security=True, vulnerability="confirmed")
    a_round(tmp_path, 1, confirmed, minute=2)
    damage(a_round(tmp_path, 2, held("PR-002"), minute=12), "truncated")
    a_round(tmp_path, 3, {**confirmed, "same_as": f"{PLAN}/002/PR-002"}, minute=22)

    assert measured(state, tmp_path)["findings"]["security"]["confirmed"] == 1


def test_a_rejected_duplicate_leaves_the_original_undecided(state: Path, tmp_path: Path) -> None:
    """C56. Both are in one round, so neither is later than the other."""
    a_round(tmp_path, 1, held("PR-004"), held("PR-009", disposition="rejected", kind="code",
                                              same_as=f"{PLAN}/001/PR-004"), minute=2)

    assert measured(state, tmp_path)["findings"]["groups"][PLAN]["undecided"] == 1


def test_a_readable_round_wins_over_a_damaged_one_in_the_same_window(state: Path, tmp_path: Path) -> None:
    """C44. The damaged file is the later of the two, so taking the latest
    file would lose the recorded round."""
    a_round(tmp_path, 1, held("PR-001"), minute=2)
    damage(a_round(tmp_path, 2, held("PR-001"), minute=2), "truncated")

    summary = measured(state, tmp_path, a_pass(1))

    assert passes(summary)["plan 1"]["round"] == 1


def test_a_security_finding_in_a_round_counts_under_no_slot(state: Path, tmp_path: Path) -> None:
    """C22. A round has no reviewer slots, and `None` isn't one."""
    a_round(tmp_path, 1, held("PR-001", disposition="unverified", kind="test", security=True), minute=2)

    raised = measured(state, tmp_path)["findings"]["security"]["raised"]

    assert raised == {"per_run": {f"{PLAN}/1": 1}, "per_slot": {}}


def test_a_fixed_security_finding_isnt_raised_again(state: Path, tmp_path: Path) -> None:
    """C57. A report carries each fixed finding forward, and every round it was
    carried through counted it as raised and as unclassified."""
    a_round(tmp_path, 1, held("PR-001", "blocker", security=True), minute=2)
    for number in (2, 3):
        a_round(tmp_path, number, held("PR-001", "blocker", "fixed", security=True,
                                       same_as=f"{PLAN}/{number - 1:03d}/PR-001"), minute=number * 10)

    security = measured(state, tmp_path)["findings"]["security"]

    assert security["raised"]["per_run"] == {f"{PLAN}/1": 1}
    assert security["unknown_classification"] == 1


def test_a_round_with_no_findings_measures_as_none_raised(state: Path, tmp_path: Path) -> None:
    """C31."""
    a_round(tmp_path, 1, minute=2)

    counts = passes(measured(state, tmp_path, a_pass(1)))["plan 1"]

    assert (counts["availability"], counts["raised"], counts["undecided"]) == ("measured", 0, 0)


def test_the_report_shows_each_round_once_one_is_recorded(state: Path, tmp_path: Path) -> None:
    """C22, C23."""
    assert "## Review rounds" not in render(measured(state, tmp_path, a_pass(1)))
    a_round(tmp_path, 1, held("PR-001", disposition="applied"), held("PR-002"), minute=12)

    shown = render(measured(state, tmp_path, a_pass(1), a_pass(11)))

    assert "| plan 1 | unavailable | unavailable | unavailable | unavailable | not-recorded |" in shown
    assert "| plan 2 | 2 | 0 | 0 | 1 | 1 applied |" in shown


def test_a_collection_reads_the_branchs_own_rounds(branch: Branch) -> None:
    """C22. The reader is no use until `wfctl measure` hands it the folder."""
    a_round(branch.folder, 1, held("PR-001"), minute=2)

    summary = _collect.collect(branch.repo, BRANCH).summary

    assert summary["findings"]["groups"][PLAN]["undecided"] == 1
