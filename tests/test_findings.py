"""Finding records: wfctl numbers each finding in a review run and checks that
every one has a record (#1159)."""
from __future__ import annotations

import hashlib
import json
import threading
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.measure import builders as b
from tests.test_review import commit, git, push_to_main, review_repo
from tests.conftest import BRANCH_ID
from wfctl import _review
from wfctl.cli import app
from wfctl.core import resolve_agent_dir
from wfctl._review_config import Group, Reviewer
from wfctl.evidence import ReviewFolders, _findings, review_folders
from wfctl.evidence._measure import _records as rec, _sources, _summary
from tests.conftest import folders_of

# The report texts the measure tests use, and the severity counts measure gave
# for each before the parser moved out of `_sources.py`.
runner = CliRunner()

REPORTS = {
    "rubric-bullets": (
        "Reviewed: f00\n\n### A\n- Severity: MAJOR\n\n- MINOR: b\n\nVerdict: Request changes\n",
        {"major": 1, "minor": 1},
    ),
    "relayed": (
        "Relayed: write denied\nRelayed-at: x\n\nBLOCKER: c\n\nVerdict: Request changes\n",
        {"blocker": 1},
    ),
    "code-rubric": (
        "Reviewed: f00\n\n| Severity | Location |\n|---|---|\n"
        "WARNING  cli.py:L20 — parses any int\nNIT      util.py:L5 — name\n"
        "- Severity: whatever\n\nVerdict: Request changes\n",
        {"warning": 1, "nit": 1},
    ),
    "security-rubric": (
        "Reviewed: f00\n\n# Vuln 1: x\n\n* Severity: High\n\n# Finding 1: y\n\n* Severity: Medium\n\n"
        "Warning: this note is prose\nNit: so is this\n\nVerdict: Request changes\n",
        {"high": 1, "medium": 1},
    ),
    "quoted-in-a-fence": (
        "Reviewed: f00\n\n```\nBLOCKER quoted from an earlier report\n```\n\n"
        "| Severity | critical |\n\nVerdict: Approve\n",
        {"blocker": 1, "critical": 1},
    ),
}


@pytest.mark.parametrize("name", REPORTS)
def test_measure_counts_each_report_as_it_did_before_the_parser_moved(
    name: str, tmp_path: Path,
) -> None:
    """C16. Historical counts are compared across releases, so moving the parser
    mustn't change one of them."""
    text, counts = REPORTS[name]
    b.write_run(tmp_path, "code", 1, reports={"c1": text}, head="f00", reviewers=[{"id": "c1", "model": "claude"}])

    [report] = [r for r in _sources.run_records(folders_of(tmp_path)) if r["kind"] == "review-report"]

    assert report["severities"] == counts
    # The command numbers findings by the same lines, so the two can't disagree.
    assert Counter(_findings.finding_lines(text)) == counts


def test_a_run_can_be_read_by_its_number(tmp_path: Path) -> None:
    """The finding command records an earlier run too, and `latest_run` only
    reaches the last one."""
    for number in (1, 2, 3):
        b.write_run(tmp_path, "code", number, head=f"h{number}", reviewers=[])

    found = _review.run_at(folders_of(tmp_path), "code", 2)

    assert found is not None and (found.number, found.head) == (2, "h2")
    assert _review.run_at(folders_of(tmp_path), "code", 4) is None


# --- recording a run's table ---------------------------------------------------


def group_of(name: str, skill: str = "code-review", count: int = 2) -> Group:
    return Group(name, skill, tuple(Reviewer(f"{name[0]}{i}", "claude", None) for i in range(1, count + 1)))


CODE = group_of("code")
SECURITY = group_of("security", "reviewing-security", 1)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    found = review_repo(tmp_path, monkeypatch)
    commit(found, "change")
    return found


@pytest.fixture
def state(tmp_path: Path) -> Path:
    found = tmp_path / "state"
    found.mkdir()
    return found


def report_text(head: str, lines: list[str], verdict: str | None = None) -> str:
    verdict = verdict or ("Request changes" if lines else "Approve")
    body = "\n\n".join(lines) or "No findings."
    return f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n"


def run_of(
    repo: Path, state: Path, group: Group = CODE,
    reports: dict[str, list[str]] | None = None, *, complete: bool = True,
    folders: ReviewFolders | None = None,
) -> _review.Run:
    """A run of `group` with a report per reviewer, completed unless only the
    slots named in `reports` get one. A test that runs the CLI after it passes
    the `folders` the CLI uses."""
    folders = folders or folders_of(state)
    started = _review.start(repo, folders, group, cap=9)
    assert started.run is not None
    if reports is None:
        reports = {"c1": ["WARNING a"], "c2": ["BLOCKER b", "NIT c"]}
    for slot in [r.id for r in group.reviewers] if complete else reports:
        started.run.new_file(f"{slot}.md").write_text(report_text(started.head, reports.get(slot, [])))
    assert _review.check(folders, group.name).complete == complete
    return started.run


def entry(slot: str, n: int, disposition: str = "rejected", kind: str = "code",
          ref: str | None = "wfctl/cli.py:1", **extra: object) -> dict:
    evidence = {"kind": kind} if ref is None else {"kind": kind, "ref": ref}
    return {"slot": slot, "n": n, "disposition": disposition, "evidence": evidence, **extra}


def three(**first: object) -> list[dict]:
    """A complete table for `run_of`'s default reports."""
    return [{**entry("c1", 1), **first}, entry("c2", 1), entry("c2", 2)]


def record(repo: Path, state: Path, table: object, group: str = "code",
           number: int | None = None) -> _findings.Recorded:
    path = state.parent / "table.json"
    path.write_text(table if isinstance(table, str) else json.dumps(table))
    return _findings.record_findings(folders_of(state), repo, group, path, number)


def refused(repo: Path, state: Path, table: object, group: str = "code",
            number: int | None = None) -> str:
    with pytest.raises(_findings.FindingsRefused) as caught:
        record(repo, state, table, group, number)
    return str(caught.value)


def stored(run: _review.Run) -> dict:
    return json.loads(run.new_file("findings.json").read_text())


def by_id(run: _review.Run) -> dict[str, dict]:
    return {e["id"]: e for e in stored(run)["entries"]}


def sha_of(repo: Path, rev: str = "HEAD") -> str:
    return git(repo, "rev-parse", rev)


def trunk_setting(tmp_path: Path, repo: Path, value: object) -> None:
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps(value))


def test_a_complete_table_is_written_beside_the_reports(repo: Path, state: Path) -> None:
    """C1. #1159's first criterion: every numbered finding has a record."""
    run = run_of(repo, state)

    done = record(repo, state, three())

    found = stored(run)
    assert done.count == 3
    assert (found["format"], found["group"], found["run"]) == ("findings 1", "code", 1)
    assert [e["id"] for e in found["entries"]] == ["code/001/c1/1", "code/001/c2/1", "code/001/c2/2"]
    assert [e["severity"] for e in found["entries"]] == ["warning", "blocker", "nit"]
    assert found["entries"][1] == {
        "id": "code/001/c2/1", "slot": "c2", "n": 1, "severity": "blocker",
        "disposition": "rejected", "evidence": {"kind": "code", "ref": "wfctl/cli.py:1"}}
    assert found["reports"] == {
        slot: hashlib.sha256(run.new_file(f"{slot}.md").read_bytes()).hexdigest()
        for slot in ("c1", "c2")}


def test_a_table_missing_a_finding_names_it_and_writes_nothing(repo: Path, state: Path) -> None:
    """C2. A table with a row left out is the failure the record exists to catch."""
    run = run_of(repo, state)

    said = refused(repo, state, three()[:-1])

    assert "code/001/c2/2 has no entry" in said
    assert not run.new_file("findings.json").exists()


@pytest.mark.parametrize("bad, said", [
    (entry("c1", 9), "c1/9"),
    (entry("c1", 1, "fixed"), "fixed"),
    (entry("c1", 1, kind="guess"), "guess"),
    (entry("c9", 1), "c9"),
    (entry("c1", 0), "n must"),
    (entry("c1", 1, extra=1), "extra"),
    (entry("c1", 1, vulnerability="maybe"), "maybe"),
    ({"slot": "c1", "n": 1, "evidence": {"kind": "code", "ref": "x"}}, "disposition"),
    ({"slot": "c1", "n": "1", "disposition": "rejected", "evidence": {"kind": "code", "ref": "x"}}, "n must"),
    ({"slot": "c1", "n": 1, "disposition": "rejected", "evidence": "code"}, "evidence"),
    (entry("c1", 1, rule="fixed the thing"), "rule"),
    (entry("c1", 1, summary=3), "summary"),
    ("row", "object"),
], ids=["unnumbered", "disposition", "kind", "slot", "n-zero", "extra-field", "vulnerability",
        "missing-field", "n-text", "evidence-shape", "rule", "summary-type", "not-an-object"])
def test_a_bad_entry_is_refused_with_its_reason(bad: object, said: str, repo: Path, state: Path) -> None:
    """C7, C28, C38, C39, C58. The table is hand-written JSON, so a slip has to
    come back as a line to fix, not a traceback."""
    run = run_of(repo, state)

    text = refused(repo, state, [bad, *three()[1:]])

    assert said in text
    assert not run.new_file("findings.json").exists()


@pytest.mark.parametrize("table", ["not json", '{"slot": "c1"}'], ids=["not-json", "not-a-list"])
def test_a_table_that_isnt_a_json_list_is_refused(table: str, repo: Path, state: Path) -> None:
    """C39."""
    run_of(repo, state)

    assert "JSON list" in refused(repo, state, table)


def test_two_entries_for_one_finding_are_refused(repo: Path, state: Path) -> None:
    """C38."""
    run_of(repo, state)

    assert "code/001/c1/1 has 2 entries" in refused(repo, state, [*three(), entry("c1", 1)])


@pytest.mark.parametrize("bad, said", [
    (entry("c1", 1, "deferred", "test"), "issue"),
    (entry("c1", 1, "applied", "none", None), "none"),
    (entry("c1", 1, "unverified", "held"), "held"),
    (entry("c1", 1, ref=None), "ref"),
], ids=["deferred-without-issue", "none-on-applied", "held-outside-security", "no-ref"])
def test_evidence_that_doesnt_fit_its_disposition_is_refused(
    bad: dict, said: str, repo: Path, state: Path,
) -> None:
    """C28. These pairings are the rules resolving findings states as rules."""
    run_of(repo, state)

    assert said in refused(repo, state, [bad, *three()[1:]])


@pytest.mark.parametrize("disposition", ["applied", "accepted"])
def test_a_fix_stores_its_commit_on_the_branch(disposition: str, repo: Path, state: Path) -> None:
    """C4, C51. An abbreviation is stored in full, so a later reader can follow it."""
    run = run_of(repo, state)
    head = sha_of(repo)

    record(repo, state, three(disposition=disposition, commits=[head[:7]]))

    assert by_id(run)["code/001/c1/1"]["commits"] == [head]


@pytest.mark.parametrize("commits, said", [
    (None, "names no commit"),
    ([], "names no commit"),
    (["trunk"], "isn't on this branch"),
    (["deadbeef1234"], "isn't a commit"),
    (["HEAD"], "isn't a commit"),
], ids=["none", "empty", "on-trunk", "unknown", "a-ref-not-a-sha"])
def test_a_fix_without_a_commit_on_the_branch_is_refused(
    commits: list[str] | None, said: str, repo: Path, state: Path,
) -> None:
    """C4, C5, C51. The check reads git, not the table's claim."""
    run_of(repo, state)
    if commits == ["trunk"]:
        commits = [sha_of(repo, "main")]
    extra = {} if commits is None else {"commits": commits}

    assert said in refused(repo, state, three(disposition="applied", **extra))


@pytest.mark.parametrize("lines, verdict, said", [
    (["WARNING a", "**Medium — the cache key is wrong**"], "Request changes", "can't number"),
    (["WARNING a", "Severity: important"], "Request changes", "can't number"),
    (["WARNING a", "# Finding 2: the key\n\nIt's wrong."], "Request changes", "can't number"),
    (["3. minor: the name is wrong"], "Request changes", "can't number"),
    (["Nit: rename x"], "Request changes", "can't number"),
    ([], "Request changes", "with no finding"),
], ids=["shape-1", "shape-2", "shape-3", "numbered", "title-case", "change-request-without-findings"])
def test_a_report_wfctl_cant_number_refuses_the_table_and_keeps_the_original(
    lines: list[str], verdict: str, said: str, repo: Path, state: Path,
) -> None:
    """C23, C24, C55, C61. A finding it can't number would go unrecorded without
    anyone noticing, and the kept copy stops a correction skipping the check."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    text = report_text(run.head, lines, verdict)
    run.new_file("c1.md").write_text(text)

    message = refused(repo, state, [entry("c1", 1)])

    assert said in message and "c1.md" in message
    assert run.new_file("c1.before-format.md").read_text() == text
    assert not run.new_file("findings.json").exists()


def test_prose_that_only_looks_like_a_finding_is_left_alone(repo: Path, state: Path) -> None:
    """C25, C55. A refusal on prose would send every report back for a format fix."""
    lines = [
        "Minor note, not a finding: the name reads well.", "`Blocker: none`",
        "```\nSeverity: important\n```", "    warning: str | None", "## Findings",
        "# Finding 2\n\nSeverity: Low",
    ]
    run = run_of(repo, state, reports={"c1": lines})

    record(repo, state, [entry("c1", 1)])

    assert by_id(run)["code/001/c1/1"]["severity"] == "low"


def test_a_clean_report_records_no_entry(repo: Path, state: Path) -> None:
    """C24."""
    run = run_of(repo, state, reports={})

    record(repo, state, [])

    assert stored(run)["entries"] == [] and set(stored(run)["reports"]) == {"c1", "c2"}


def test_a_second_record_replaces_the_first(repo: Path, state: Path) -> None:
    """C20."""
    run = run_of(repo, state)
    record(repo, state, three())

    record(repo, state, three(disposition="unverified"))

    assert by_id(run)["code/001/c1/1"]["disposition"] == "unverified"


def test_a_refused_table_leaves_the_earlier_record_as_it_was(repo: Path, state: Path) -> None:
    """C40."""
    run = run_of(repo, state)
    record(repo, state, three())
    before = run.new_file("findings.json").read_bytes()

    refused(repo, state, three()[:1])

    assert run.new_file("findings.json").read_bytes() == before


def test_a_run_that_isnt_complete_is_refused(repo: Path, state: Path) -> None:
    """C18."""
    run = run_of(repo, state, reports={"c1": ["x"]}, complete=False)

    assert "complete" in refused(repo, state, [], number=1)
    assert not run.new_file("findings.json").exists()


def test_a_report_that_stopped_counting_refuses_the_table(repo: Path, state: Path) -> None:
    """C29. A run stays complete when a report changes, and numbering it would
    record findings in text the run never accepted."""
    run = run_of(repo, state)
    run.new_file("c1.md").write_text(report_text("0" * 40, ["WARNING a"]))

    said = refused(repo, state, three())

    assert "c1" in said and "0000000" in said


def test_the_latest_completed_run_is_recorded_unless_one_is_named(repo: Path, state: Path) -> None:
    """C32."""
    first = run_of(repo, state)
    commit(repo, "two")
    second = run_of(repo, state)
    commit(repo, "three")
    run_of(repo, state, reports={"c1": ["x"]}, complete=False)

    record(repo, state, three())
    assert second.new_file("findings.json").exists() and not first.new_file("findings.json").exists()

    record(repo, state, three(), number=1)
    assert stored(first)["run"] == 1


TESTING = {"review": {"groups": [
    {"group": "testing", "skill": "testing-review", "reviewers": [{"name": "claude", "count": 1}]}]}}


def test_escalated_is_only_for_a_group_that_runs_the_testing_review(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C19, C33. Only the trunk can widen it, since the agent edits the branch."""
    trunk_setting(tmp_path, repo, TESTING)
    commit(repo, "wfctl.json", json.dumps(
        {"review": {"groups": [{"group": "code", "skill": "testing-review"}]}}))
    run_of(repo, state)
    assert "escalated" in refused(repo, state, three(disposition="escalated"))

    testing = run_of(repo, state, group_of("testing", "testing-review", 1), reports={"t1": ["MAJOR a"]})
    record(repo, state, [entry("t1", 1, "escalated")], "testing")

    assert by_id(testing)["testing/001/t1/1"]["disposition"] == "escalated"


# --- same_as -------------------------------------------------------------------


@pytest.mark.parametrize("target", [
    "code/002/c9/1", "code/003/c1/1", "security/001/s1/1", "code/002/c1/1", "nonsense",
], ids=["unrecorded", "later-run", "other-group", "itself", "not-an-id"])
def test_a_link_to_a_finding_with_no_earlier_record_is_refused(
    target: str, repo: Path, state: Path,
) -> None:
    """C8. A link accepted on trust would count two defects as one."""
    run_of(repo, state)
    record(repo, state, three())
    run_of(repo, state, SECURITY, reports={"s1": ["Severity: High"]})
    record(repo, state, [entry("s1", 1, "unverified", "none", None)], "security")
    commit(repo, "two")
    run_of(repo, state)

    assert "same_as" in refused(repo, state, three(same_as=target))


def test_a_loop_of_links_is_refused(repo: Path, state: Path) -> None:
    """C8."""
    run_of(repo, state)
    table = [entry("c1", 1, same_as="code/001/c2/1"), entry("c2", 1, same_as="code/001/c1/1"),
             entry("c2", 2)]

    assert "loop" in refused(repo, state, table)


def test_a_link_to_an_earlier_run_is_stored(repo: Path, state: Path) -> None:
    """C3's record half."""
    run_of(repo, state)
    record(repo, state, three())
    commit(repo, "two")
    second = run_of(repo, state)

    record(repo, state, three(same_as="code/001/c2/1"))

    assert by_id(second)["code/002/c1/1"]["same_as"] == "code/001/c2/1"


# --- security findings ---------------------------------------------------------


def withheld_off(tmp_path: Path, repo: Path) -> None:
    trunk_setting(tmp_path, repo, {"file_security_findings": False})


WITHHELD = ["summary", "evidence.ref", "rule", "commits"]
HIGH = {"s1": ["Severity: High"]}


@pytest.mark.parametrize("extra, said", [
    ({"summary": "the guard lets a notes push through"}, "summary"),
    ({"rule": "guard/notes-write"}, "rule"),
    ({"evidence": {"kind": "test", "ref": "tests/test_guard.py::test_notes_push"}}, "evidence.ref"),
], ids=["summary", "rule", "ref"])
def test_a_security_entry_refuses_what_would_disclose_it(
    extra: dict, said: str, tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C9. W1 to W3: the record is pushed with the specs."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state, SECURITY, reports=HIGH)

    text = refused(repo, state, [{**entry("s1", 1, "unverified", "test", None), **extra}], "security")

    assert said in text and not run.new_file("findings.json").exists()


def test_a_security_fix_stores_a_count_and_not_its_commit(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C9, W4. A SHA beside a security finding names the fix before it ships."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state, SECURITY, reports=HIGH)

    record(repo, state, [entry("s1", 1, "applied", "test", None, commits=[sha_of(repo)])], "security")

    [found] = stored(run)["entries"]
    assert found["commit_count"] == 1 and found["withheld"] == WITHHELD and found["security"] is True
    assert "commits" not in found and sha_of(repo) not in run.new_file("findings.json").read_text()


def test_a_security_fix_still_has_to_be_on_the_branch(tmp_path: Path, repo: Path, state: Path) -> None:
    """C9."""
    withheld_off(tmp_path, repo)
    run_of(repo, state, SECURITY, reports=HIGH)
    table = [entry("s1", 1, "applied", "test", None, commits=[sha_of(repo, "main")])]

    assert "isn't on this branch" in refused(repo, state, table, "security")


@pytest.mark.parametrize("mark", [
    {"security": True}, {"vulnerability": "confirmed"}, {"vulnerability": "weakness"},
], ids=["marked", "confirmed", "weakness"])
def test_a_code_finding_called_security_is_withheld(
    mark: dict, tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C34, C41. W5 and W6."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state)

    leaky = three(disposition="unverified", evidence={"kind": "test"}, summary="injection", **mark)
    assert "summary" in refused(repo, state, leaky)
    fixed = entry("c1", 1, "applied", "test", None, commits=[sha_of(repo)], **mark)
    record(repo, state, [fixed, *three()[1:]])

    found = by_id(run)["code/001/c1/1"]
    assert found["withheld"] == WITHHELD and found["commit_count"] == 1 and found["security"] is True


def test_not_security_keeps_its_summary(tmp_path: Path, repo: Path, state: Path) -> None:
    """C34."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state)

    record(repo, state, three(vulnerability="not-security", summary="a name"))

    assert by_id(run)["code/001/c1/1"]["summary"] == "a name"
    assert "security" not in by_id(run)["code/001/c1/1"]


AUDIT = {"review": {"groups": [
    {"group": "audit", "skill": "reviewing-security", "reviewers": [{"name": "claude", "count": 1}]}]}}
AUDIT_GROUP = group_of("audit", "reviewing-security", 1)


def test_a_security_group_the_branch_adds_still_withholds(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """C41, W7. The branch can only make the record hold less."""
    withheld_off(tmp_path, repo)
    commit(repo, "wfctl.json", json.dumps(AUDIT))
    run_of(repo, state, AUDIT_GROUP, reports={"a1": ["Severity: High"]})

    table = [entry("a1", 1, "unverified", "test", None, summary="x")]
    assert "summary" in refused(repo, state, table, "audit")


def test_a_wfctl_json_that_doesnt_parse_withholds_rather_than_opens(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """PR-044. A group lookup that returned nothing would let a security
    group's details through."""
    trunk_setting(tmp_path, repo, AUDIT)
    commit(repo, "wfctl.json", "{ not json")
    run_of(repo, state, AUDIT_GROUP, reports={"a1": ["Severity: High"]})

    table = [entry("a1", 1, "unverified", "test", None, summary="x")]
    assert "summary" in refused(repo, state, table, "audit")


def test_a_duplicate_of_a_security_finding_is_one_too(tmp_path: Path, repo: Path, state: Path) -> None:
    """C42. It describes the same defect."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state)
    table = [entry("c1", 1, "unverified", "test", None, security=True),
             entry("c2", 1, "applied", "test", None, same_as="code/001/c1/1", commits=[sha_of(repo)]),
             entry("c2", 2)]

    assert "summary" in refused(repo, state, [table[0], {**table[1], "summary": "x"}, table[2]])
    record(repo, state, table)

    assert by_id(run)["code/001/c2/1"]["withheld"] == WITHHELD


def test_a_security_finding_cant_be_deferred(tmp_path: Path, repo: Path, state: Path) -> None:
    """C27."""
    withheld_off(tmp_path, repo)
    run_of(repo, state, SECURITY, reports=HIGH)

    said = refused(repo, state, [entry("s1", 1, "deferred", "issue", None)], "security")

    assert "unverified" in said and "held" in said


def test_a_filed_security_finding_records_with_no_ref(tmp_path: Path, repo: Path, state: Path) -> None:
    """C45."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state, SECURITY, reports=HIGH)

    record(repo, state, [entry("s1", 1, "unverified", "issue", None)], "security")

    assert by_id(run)["security/001/s1/1"]["evidence"] == {"kind": "issue"}


def opted_entry(repo: Path) -> dict:
    return entry("s1", 1, "applied", "test", "tests/test_g.py::t", commits=[sha_of(repo)],
                 summary="the guard", rule="guard/notes-write")


def test_an_opted_in_repository_keeps_the_full_record(tmp_path: Path, repo: Path, state: Path) -> None:
    """C59. The findings are public once filed. PR-050: it is still a security
    finding, and still can't be deferred."""
    trunk_setting(tmp_path, repo, {"file_security_findings": True})
    run = run_of(repo, state, SECURITY, reports=HIGH)

    record(repo, state, [opted_entry(repo)], "security")

    [found] = stored(run)["entries"]
    assert (found["summary"], found["rule"], found["commits"]) == (
        "the guard", "guard/notes-write", [sha_of(repo)])
    assert found["evidence"]["ref"] == "tests/test_g.py::t"
    assert found["security"] is True and "withheld" not in found
    deferred = {**opted_entry(repo), "disposition": "deferred", "evidence": {"kind": "issue", "ref": "#1"}}
    assert "deferred" in refused(repo, state, [deferred], "security")


def test_only_the_trunk_can_opt_a_repository_in(tmp_path: Path, repo: Path, state: Path) -> None:
    """C60, W9."""
    withheld_off(tmp_path, repo)
    commit(repo, "wfctl.json", json.dumps({"file_security_findings": True}))
    run_of(repo, state, SECURITY, reports=HIGH)

    assert "summary" in refused(repo, state, [opted_entry(repo)], "security")


def test_a_trunk_wfctl_cant_read_withholds(tmp_path: Path, repo: Path, state: Path) -> None:
    """C60, W10."""
    trunk_setting(tmp_path, repo, {"file_security_findings": True})
    run_of(repo, state, SECURITY, reports=HIGH)
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")

    assert "summary" in refused(repo, state, [opted_entry(repo)], "security")


# --- a format correction -------------------------------------------------------


ORIGINAL = ["WARNING a", "**Medium — x**", "Severity: important — y",
            "BLOCKER kept", "# Finding 9: z"]
CORRECTED = ["WARNING a", "Severity: Medium — x", "Severity: Low — y",
             "BLOCKER kept", "# Finding 9: z\nSeverity: Low"]


def corrected_run(repo: Path, state: Path, corrected: list[str]) -> _review.Run:
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    run.new_file("c1.before-format.md").write_text(report_text(run.head, ORIGINAL))
    run.new_file("c1.md").write_text(report_text(run.head, corrected))
    return run


def all_entries(n: int) -> list[dict]:
    return [entry("c1", i) for i in range(1, n + 1)]


def test_a_correction_that_only_changes_the_format_records(repo: Path, state: Path) -> None:
    """C37, C56. The roster counts only `<slot>.md`."""
    run = corrected_run(repo, state, CORRECTED)

    record(repo, state, all_entries(5))

    assert stored(run)["reports"]["c1"] == hashlib.sha256(run.new_file("c1.md").read_bytes()).hexdigest()
    assert [e.id for e in _review.check(folders_of(state), "code").entries] == ["c1", "c2"]


@pytest.mark.parametrize("corrected", [
    ["NIT a", *CORRECTED[1:]],
    [*CORRECTED, "BLOCKER added"],
    [CORRECTED[0], "Severity: Low — x", *CORRECTED[2:]],
    [CORRECTED[0], CORRECTED[1], "Severity: Low — changed", *CORRECTED[3:]],
    [*CORRECTED[:3], "NIT kept", CORRECTED[4]],
    CORRECTED[:4],
], ids=["changes-a-line", "adds-a-finding", "lowers-the-word", "changes-the-text", "lowers-a-blocker",
        "drops-a-finding"])
def test_a_correction_that_changes_more_than_format_is_refused(
    corrected: list[str], repo: Path, state: Path,
) -> None:
    """C56. wfctl compares, since the coordinator asked for the correction."""
    corrected_run(repo, state, corrected)

    said = refused(repo, state, all_entries(5))

    assert "c1.before-format.md at line " in said


def test_a_second_refusal_keeps_the_first_copy_and_publishes_none_of_it(
    repo: Path, state: Path,
) -> None:
    """C61."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    first = report_text(run.head, ["**Medium — the seeded defect**", "**Low — second**"])
    run.new_file("c1.md").write_text(first)
    refused(repo, state, all_entries(2))
    run.new_file("c1.md").write_text(report_text(
        run.head, ["Severity: Medium — the seeded defect", "**Low — second**"]))

    refused(repo, state, all_entries(2))
    assert run.new_file("c1.before-format.md").read_text() == first

    run.new_file("c1.md").write_text(report_text(
        run.head, ["Severity: Medium — the seeded defect", "Severity: Low — second"]))
    record(repo, state, all_entries(2))

    assert "seeded defect" not in run.new_file("findings.json").read_text()
    assert "seeded defect" not in json.dumps(_sources.finding_records(folders_of(state)))
    assert run.new_file("c1.before-format.md").exists()


def test_recording_is_not_part_of_completing_a_run(repo: Path, state: Path) -> None:
    """C50. The agent's sign-off reads a run the same way with neither file."""
    run = run_of(repo, state)
    before = _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID)
    run.new_file("c1.before-format.md").write_text("BLOCKER planted\n")

    assert _review.last_run_blocker(folders_of(state), CODE, BRANCH_ID) == before
    assert _review.check(folders_of(state), "code").complete


# --- the command ---------------------------------------------------------------


def command(repo: Path, table: object, *args: str) -> tuple[int, str]:
    path = repo.parent / "table.json"
    path.write_text(table if isinstance(table, str) else json.dumps(table))
    result = runner.invoke(app, ["review", "findings", "code", "--file", str(path), *args])
    return result.exit_code, result.output


def test_the_command_records_a_table_and_says_where(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """contracts/review-findings.md."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    state = resolve_agent_dir(repo, "637-x")
    run = run_of(repo, state, folders=review_folders(repo, "637-x", state))

    code, out = command(repo, three())

    assert code == 0, out
    assert "✓ recorded 3 findings for code run 001" in out
    assert "findings.json" in out and run.new_file("findings.json").exists()


@pytest.mark.parametrize("table", ["not json", three()[:1]], ids=["not-json", "short"])
def test_the_command_refuses_with_a_line_for_each_problem(
    table: object, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C39. A traceback would leave the agent with nothing to fix."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    state = resolve_agent_dir(repo, "637-x")
    run_of(repo, state, folders=review_folders(repo, "637-x", state))

    code, out = command(repo, table)

    assert code == 1
    assert "✗ " in out and "Traceback" not in out


# --- gap analysis: refusals no case above reaches -------------------------------


@pytest.mark.parametrize("group, number, said", [
    ("../code", None, "not a review group name"),
    ("code", 7, "code has no run 7"),
    ("security", None, "no security run is complete"),
], ids=["bad-name", "no-such-run", "nothing-complete"])
def test_a_run_that_cant_be_picked_is_refused(
    group: str, number: int | None, said: str, repo: Path, state: Path,
) -> None:
    run_of(repo, state)

    assert said in refused(repo, state, three(), group, number)


@pytest.mark.parametrize("bad, said", [
    (entry("c1", 1, ref=" "), "needs evidence.ref as text"),
    (entry("c1", 1, security="yes"), "needs security as true or false"),
    (entry("c1", 1, commits="abc1234"), "needs commits as a list"),
    (entry("c1", 1, "deferred"), "deferred needs evidence kind issue"),
], ids=["blank-ref", "security-text", "commits-text", "deferred-without-issue"])
def test_a_field_of_the_wrong_shape_is_refused(
    bad: dict, said: str, repo: Path, state: Path,
) -> None:
    run_of(repo, state)

    assert said in refused(repo, state, [bad, *three()[1:]])


@pytest.mark.parametrize("extra_in", ["before", "after"], ids=["line-dropped-from-the-end",
                                                                "line-added-at-the-end"])
def test_a_correction_that_changes_the_report_length_is_refused(
    extra_in: str, repo: Path, state: Path,
) -> None:
    """A correction that drops or appends a line after the verdict would
    otherwise pass the line-by-line comparison."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    original = report_text(run.head, ["**Medium — a**"])
    corrected = report_text(run.head, ["Severity: Medium — a"])
    if extra_in == "before":
        original += "Extra.\n"
    else:
        corrected += "\nBLOCKER added\n\nVerdict: Request changes\n"
    run.new_file("c1.before-format.md").write_text(original)
    run.new_file("c1.md").write_text(corrected)

    assert "c1.before-format.md" in refused(repo, state, [entry("c1", 1)])


def test_a_fence_opened_with_more_marks_hides_a_shorter_one(repo: Path, state: Path) -> None:
    """A quoted report can hold its own fence, and its lines aren't findings."""
    run = run_of(repo, state, reports={"c1": []})
    run.new_file("c1.md").write_text(
        f"Reviewed: {run.head[:7]}\n\n````\n```\n**Medium — quoted**\n```\n````\n\nVerdict: Approve\n")

    assert record(repo, state, []).count == 0


def test_a_later_security_mark_reaches_every_finding_linked_to_it(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """W4. Two repeats of one earlier finding share its defect, and so does the
    earlier record, which still held the SHA that fixes it."""
    withheld_off(tmp_path, repo)
    first = run_of(repo, state)
    record(repo, state, three(disposition="applied", commits=[sha_of(repo)],
                              summary="seeded", rule="guard/notes-write"))
    commit(repo, "two")
    second = run_of(repo, state)
    repeat = {"same_as": "code/001/c1/1"}

    record(repo, state, [
        entry("c1", 1, "unverified", "held", None, vulnerability="confirmed", **repeat),
        entry("c2", 1, "unverified", "held", None, **repeat),
        entry("c2", 2),
    ])

    assert by_id(second)["code/002/c2/1"]["withheld"] == WITHHELD
    original = by_id(first)["code/001/c1/1"]
    assert original["withheld"] == WITHHELD and original["security"] is True
    assert (original["commit_count"], original["evidence"]) == (1, {"kind": "code"})
    assert not {"summary", "rule", "commits"} & set(original)
    assert by_id(first)["code/001/c2/1"]["evidence"]["ref"] == "wfctl/cli.py:1"

    commit(repo, "three")
    run_of(repo, state)
    said = refused(repo, state, three(summary="x", **repeat))
    assert "code/003/c1/1 gives summary" in said


def test_a_security_group_nobody_committed_still_withholds(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """W7. `review start` takes a group's skill from the working tree, so the
    committed files may never name the rubric the run used."""
    withheld_off(tmp_path, repo)
    run_of(repo, state, AUDIT_GROUP, reports={"a1": ["Severity: High"]})

    table = [entry("a1", 1, "unverified", "test", None, summary="x")]
    assert "summary" in refused(repo, state, table, "audit")


def test_a_correction_cant_drop_a_line_that_stops_the_sign_off(repo: Path, state: Path) -> None:
    """A security report's `Severity:` line stops the agent's sign-off whatever
    its word, so rewriting it as a bare `NIT` would remove the stop."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    run.new_file("c1.before-format.md").write_text(
        report_text(run.head, ["Severity: Informational — x"]))
    run.new_file("c1.md").write_text(report_text(run.head, ["NIT — x"]))

    assert "c1.before-format.md at line " in refused(repo, state, all_entries(1))


# --- corrections a reviewer is likely to make -----------------------------------


def corrected_after_refusal(
    repo: Path, state: Path, original: list[str], corrected: list[str],
) -> _review.Run:
    """A run whose `c1` report was refused for its format and then rewritten."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    path = run.new_file("c1.md")
    path.write_text(report_text(run.head, original, "Request changes"))
    refused(repo, state, all_entries(1))
    path.write_text(report_text(run.head, corrected, "Request changes"))
    return run


PROSE = "The lock is never released."


@pytest.mark.parametrize("original, corrected", [
    ([PROSE], [PROSE, "Severity: Medium — the lock"]),
    (["# Finding 9: z", "body"], ["# Finding 9: z", "Severity: Low", "body"]),
    (["# Finding 9: z\nSeverity: important"], ["# Finding 9: z\nSeverity: Low"]),
], ids=["prose-only-concern", "blank-line-before-the-severity", "bad-word-under-the-heading"])
def test_a_likely_format_correction_records(
    original: list[str], corrected: list[str], repo: Path, state: Path,
) -> None:
    """Each was refused, which left every finding in the run unrecordable."""
    run = corrected_after_refusal(repo, state, original, corrected)

    record(repo, state, all_entries(1))

    assert len(stored(run)["entries"]) == 1


@pytest.mark.parametrize("original, corrected", [
    ([PROSE], ["Severity: Medium — the lock"]),
    ([PROSE], [PROSE, "Severity: Medium — the lock", "more prose"]),
    (["# Finding 9: z", "body"], ["# Finding 9: z", "Severity: Low", "Severity: Low", "body"]),
    (["# Finding 9: z", "body"], ["# Finding 9: z", "an added line", "body"]),
], ids=["drops-the-prose", "adds-prose", "two-lines-under-one-heading", "adds-prose-under-a-heading"])
def test_a_correction_that_adds_or_drops_text_is_still_refused(
    original: list[str], corrected: list[str], repo: Path, state: Path,
) -> None:
    corrected_after_refusal(repo, state, original, corrected)

    assert "c1.before-format.md at line " in refused(repo, state, all_entries(1))


@pytest.mark.parametrize("lines, advised", [
    (["**Medium — x**"], False),
    ([PROSE], True),
], ids=["a-flagged-line", "prose-only"])
def test_only_a_report_that_takes_added_lines_is_told_to_add_them(
    lines: list[str], advised: bool, repo: Path, state: Path,
) -> None:
    """A flagged report was told to add a severity line, and doing so was
    refused."""
    run = run_of(repo, state, reports={"c1": ["WARNING x"]})
    run.new_file("c1.md").write_text(report_text(run.head, lines, "Request changes"))

    said = refused(repo, state, all_entries(1))

    assert ("add a severity line" in said) is advised


def test_opting_in_keeps_every_security_disposition_rule(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """TR-022. Opting in changes only what is stored. An opted-in entry that
    read as an ordinary finding would lose its mark and could be deferred."""
    trunk_setting(tmp_path, repo, {"file_security_findings": True})
    run = run_of(repo, state, SECURITY, reports=HIGH)
    unmarked = {**entry("s1", 1, "deferred", "issue", "#1")}

    assert "deferred" in refused(repo, state, [unmarked], "security")

    record(repo, state, [entry("s1", 1, "unverified", "held", "private, until fixed")], "security")

    [found] = stored(run)["entries"]
    assert found["security"] is True and found["evidence"]["kind"] == "held"
    counted = _summary.summarize(rec.merge(rec.Records(), [
        *_sources.run_records(folders_of(state)), *_sources.finding_records(folders_of(state))]))["findings"]["security"]
    assert counted["by_disposition"] == {"unverified": 1}



def test_two_recordings_at_once_keep_a_security_mark(
    tmp_path: Path, repo: Path, state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both read the run's marks before either wrote, and the first one's later
    write put back the details the second had withheld."""
    withheld_off(tmp_path, repo)
    run = run_of(repo, state)
    plain, marked = tmp_path / "plain.json", tmp_path / "marked.json"
    plain.write_text(json.dumps(three(summary="the token leaks")))
    marked.write_text(json.dumps(
        [{**entry("c1", 1, "unverified", "test", None), "security": True}, *three()[1:]]))
    first_has_read, second_is_done = threading.Event(), threading.Event()
    read_table = _findings.read_table

    def paused(path: Path) -> list[object]:
        if path == plain:
            first_has_read.set()
            # Times out when the second recording waits for this one, as it should.
            second_is_done.wait(1)
        return read_table(path)

    monkeypatch.setattr(_findings, "read_table", paused)

    def second() -> None:
        _findings.record_findings(folders_of(state), repo, "code", marked)
        second_is_done.set()

    first = threading.Thread(target=_findings.record_findings, args=(folders_of(state), repo, "code", plain))
    other = threading.Thread(target=second)
    first.start()
    assert first_has_read.wait(10)
    other.start()
    first.join(30)
    other.join(30)

    assert second_is_done.is_set()
    found = by_id(run)["code/001/c1/1"]
    assert found["security"] is True and "summary" not in found and "ref" not in found["evidence"]


def test_recording_again_keeps_the_runs_own_security_mark(repo: Path, state: Path) -> None:
    """The run's first record wasn't read, so a second table that left the mark
    off stored the summary and ref the first one withheld."""
    run_of(repo, state, reports={"c1": ["WARNING x"]})
    record(repo, state, [entry("c1", 1, "unverified", "held", None, security=True)])
    again = entry("c1", 1, "rejected", "code", "wfctl/cli.py:1", summary="the guard")

    assert "summary" in refused(repo, state, [again])


def test_recording_again_after_a_report_changed_is_refused(repo: Path, state: Path) -> None:
    """A finding inserted ahead of another took that finding's ID, and a later
    run's `same_as` then named the wrong defect."""
    run = run_of(repo, state, reports={"c1": ["WARNING a"]})
    record(repo, state, all_entries(1))
    record(repo, state, [entry("c1", 1, "unverified", ref="wfctl/cli.py:2")])

    run.new_file("c1.md").write_text(report_text(run.head, ["WARNING inserted", "WARNING a"]))

    assert "c1.md changed since" in refused(repo, state, all_entries(2))
