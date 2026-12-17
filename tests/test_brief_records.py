"""The brief built from the finding records `wfctl review findings` writes.

Every case records a run through the CLI and reads the next run's `brief.md`,
so the writer's format and the brief's reader can't drift apart unseen.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_review import commit, push_to_main, report
from tests.test_review_cli import private_runs, repo, run, runs  # noqa: F401  (`repo` is a fixture)


pytestmark = pytest.mark.usefixtures("ask_rules_installed")


def folder(tmp_path: Path, group: str, number: int) -> Path:
    return runs(tmp_path, group) / f"{number:03d}"


def reports(repo: Path, group: str, number: int) -> Path:  # noqa: F811
    """Where the run's reports and the files built from them are."""
    return private_runs(repo, group) / f"{number:03d}"


def start(group: str = "code") -> str:
    result = run("review", "start", group)
    assert result.exit_code == 0, result.output
    return result.output


def complete(
    tmp_path: Path, group: str, head: str, findings: dict[str, list[str]],
) -> None:
    """Start run 001 of `group` and complete it, each reviewer reporting the
    severity lines `findings` gives its slot."""
    start(group)
    path = folder(tmp_path, group, 1)
    for reviewer in json.loads((path / "run.json").read_text())["reviewers"]:
        lines = findings.get(reviewer["id"], [])
        text = report(head, verdict="Verdict: Request changes" if lines else "Verdict: Approve")
        body = "\n\n".join(lines) or "No findings."
        (reports(tmp_path / "work", group, 1) / f"{reviewer['id']}.md").write_text(text.replace("No findings.", body))
    result = run("review", "check", group)
    assert result.exit_code == 0, result.output


def record(tmp_path: Path, group: str, table: list[dict]) -> None:
    path = tmp_path / "table.json"
    path.write_text(json.dumps(table))
    result = run("review", "findings", group, "--file", str(path))
    assert result.exit_code == 0, result.output


def entry(slot: str, n: int = 1, disposition: str = "rejected", kind: str = "code",
          ref: str | None = "wfctl/cli.py:1", **extra: object) -> dict:
    evidence = {"kind": kind} if ref is None else {"kind": kind, "ref": ref}
    return {"slot": slot, "n": n, "disposition": disposition, "evidence": evidence, **extra}


def brief(tmp_path: Path, group: str = "code", number: int = 2) -> list[str]:
    return (reports(tmp_path / "work", group, number) / "brief.md").read_text().splitlines()


def findings_of(lines: list[str]) -> list[str]:
    start_at = lines.index("## Findings") + 1
    return lines[start_at:lines.index("", start_at)]


def test_recorded_findings_reach_the_next_runs_brief(tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """The records carry no file or line, and a summary only when the
    coordinator gave one, so the brief says what is missing and fills nothing
    in."""
    head = commit(repo, "a")
    complete(tmp_path, "code", head,
             {"c1": ["WARNING report-marker one"], "c2": ["BLOCKER two", "NIT three"]})
    fix = commit(repo, "b")
    record(tmp_path, "code", [
        entry("c1", disposition="applied", kind="test", ref="tests/test_a.py::test_x",
              commits=[fix], summary="the lock is never released", rule="review/lock"),
        entry("c2", 1, same_as="code/001/c1/1"),
        entry("c2", 2, "deferred", "issue", "#1200"),
    ])

    output = start()
    lines = brief(tmp_path)

    assert findings_of(lines) == [
        "- code/001/c1/1 · run 001 · warning · applied",
        '  summary: "the lock is never released"',
        '  rule: "review/lock"',
        '  reason (test): "tests/test_a.py::test_x"',
        f"  corrected by {fix[:7]} (in this run)",
        "- code/001/c2/1 · run 001 · blocker · rejected · same as code/001/c1/1",
        "  summary: not recorded",
        '  check (code): "wfctl/cli.py:1"',
        "- code/001/c2/2 · run 001 · nit · deferred",
        "  summary: not recorded",
        "  issue: #1200",
    ]
    assert f"- {fix[:7]} · corrects code/001/c1/1" in lines
    assert not any("report-marker" in line for line in lines)
    assert ("earlier: run 001 · 3 findings (1 applied, 1 rejected, 1 deferred) · brief.md"
            in output.splitlines())
    record_of = json.loads((folder(tmp_path, "code", 2) / "run.json").read_text())
    assert record_of["brief"]["runs"] == [{"run": 1, "findings": "recorded"}]


def test_a_security_findings_withheld_details_stay_withheld(tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """A withheld commit list is not an empty one, so no commit in the run can
    be said to have no earlier finding, and nothing is recovered from git."""
    head = commit(repo, "a")
    complete(tmp_path, "security", head, {"s1": ["Severity: HIGH report-marker"]})
    fix = commit(repo, "b")
    record(tmp_path, "security", [entry("s1", disposition="applied", ref=None, commits=[fix])])

    start("security")
    lines = brief(tmp_path, "security")

    assert findings_of(lines) == [
        "- security/001/s1/1 · run 001 · high · applied · security",
        "  details withheld",
        "  corrected by 1 commit, withheld",
    ]
    assert f"- {fix[:7]} · no recorded finding" in lines
    assert not any("report-marker" in line for line in lines)


def test_a_security_finding_never_corrected_claims_no_withheld_commit(
    tmp_path: Path, repo: Path,  # noqa: F811
) -> None:
    """The record marks `commits` withheld on every security finding, so the
    brief reported a correction for one that was rejected with none."""
    head = commit(repo, "a")
    complete(tmp_path, "security", head, {"s1": ["Severity: HIGH"]})
    later = commit(repo, "b")
    record(tmp_path, "security", [entry("s1", ref=None)])

    start("security")
    lines = brief(tmp_path, "security")

    assert findings_of(lines) == [
        "- security/001/s1/1 · run 001 · high · rejected · security",
        "  details withheld",
    ]
    assert f"- {later[:7]} · no earlier finding" in lines


def test_an_opted_in_security_findings_text_stays_out_of_the_brief(tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """The opt-in lets the record hold the text. The brief is one more copy,
    and the finding-record contract keeps a reader off a security summary."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"file_security_findings": True}))
    head = commit(repo, "a")
    complete(tmp_path, "security", head, {"s1": ["Severity: HIGH x"]})
    record(tmp_path, "security", [entry(
        "s1", ref="secret-ref", summary="secret-summary", rule="secret/rule",
    )])

    commit(repo, "b")

    start("security")

    assert not any("secret" in line for line in brief(tmp_path, "security"))


def test_a_report_changed_after_recording_makes_the_findings_partial(tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """The records may no longer match what the reviewers wrote, so a commit
    outside them can't be said to have no earlier finding."""
    head = commit(repo, "a")
    complete(tmp_path, "code", head, {"c1": ["NIT one"]})
    record(tmp_path, "code", [entry("c1")])
    changed = reports(repo, "code", 1) / "c1.md"
    changed.write_text(changed.read_text().replace("NIT one", "BLOCKER one"))
    later = commit(repo, "b")

    output = start()
    lines = brief(tmp_path)

    assert findings_of(lines)[:2] == [
        "- run 001 · findings partial: a report changed after they were recorded",
        "- code/001/c1/1 · run 001 · nit · rejected",
    ]
    assert f"- {later[:7]} · no recorded finding" in lines
    assert any("findings partial for run 001" in line for line in output.splitlines())
    record_of = json.loads((folder(tmp_path, "code", 2) / "run.json").read_text())
    assert record_of["brief"]["runs"] == [{"run": 1, "findings": "partial"}]


def _damage(path: Path, how: str) -> None:
    stored = json.loads(path.read_text())
    if how == "absent":
        path.unlink()
        return
    if how == "unparsable":
        path.write_text("{")
        return
    if how == "unknown format":
        stored["format"] = "findings 2"
    if how == "invalid entry":
        stored["entries"][0]["disposition"] = "fixed"
    if how == "entries an object":
        stored["entries"] = {}
    if how == "entries a string":
        stored["entries"] = ""
    if how == "another run's":
        stored["run"] = 7
    if how == "a slot outside the folder":
        stored["reports"] = {"../../c1": "0" * 64}
    path.write_text(json.dumps(stored))


@pytest.mark.parametrize("how", [
    "absent", "unparsable", "unknown format", "invalid entry", "another run's",
    "a slot outside the folder", "entries an object", "entries a string",
])
def test_findings_that_cannot_be_read_are_unrecorded(how: str, tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """Never zero findings, and never the entries that did parse: a table with
    one unreadable entry is unreadable as a whole."""
    head = commit(repo, "a")
    complete(tmp_path, "code", head, {"c1": ["NIT one"], "c2": ["NIT two"]})
    record(tmp_path, "code", [entry("c1"), entry("c2")])
    commit(repo, "b")
    _damage(reports(repo, "code", 1) / "findings.json", how)

    output = start()

    assert findings_of(brief(tmp_path)) == ["- run 001 · findings unrecorded"]
    assert "earlier: run 001 · findings unrecorded · brief.md" in output.splitlines()


def test_a_finding_linked_to_a_security_finding_is_withheld_too(tmp_path: Path, repo: Path) -> None:  # noqa: F811
    """`same_as` says the two are one defect, so printing one's text prints the
    other's."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"file_security_findings": True}))
    head = commit(repo, "a")
    complete(tmp_path, "code", head, {"c1": ["NIT one"], "c2": ["NIT two"]})
    record(tmp_path, "code", [
        entry("c1", summary="secret-summary", ref="secret-ref"),
        entry("c2", same_as="code/001/c1/1", security=True),
    ])

    commit(repo, "b")

    start()

    assert not any("secret" in line for line in brief(tmp_path))
