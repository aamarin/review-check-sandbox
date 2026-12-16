"""Round records: every finding of a plan review or testing review round has an
entry, decided or not (#1182)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_findings import WITHHELD, repo, sha_of, trunk_setting, withheld_off
from tests.test_review import commit, git, push_to_main
from wfctl._plan_review import identity
from wfctl.cli import app
from wfctl.evidence import _rounds
from wfctl.evidence._findings import FindingsRefused

__all__ = ["repo"]

runner = CliRunner()
ISSUE = {"kind": "issue", "ref": "#12"}
CODE = {"kind": "code", "ref": "wfctl/cli.py:1"}


@pytest.fixture
def spec(repo: Path) -> Path:
    found = repo / "specs" / "637-x"
    found.mkdir(parents=True)
    (found / "plan.md").write_text("# Plan\n\nThe first version.\n")
    return found


def plan_report(*findings: tuple[str, str, str], inputs: dict[str, str] | None = None,
                counts: dict[str, int] | None = None, state: str = "completed") -> str:
    """A report in the shape `plan-review/references/report-format.md` gives."""
    counted = {p: sum(1 for _, q, s in findings if q == p and s.startswith("open"))
               for p in ("BLOCKER", "MAJOR", "MINOR")} | (counts or {})
    rows = "".join(f"| {name} | {value} | input |\n" for name, value in (inputs or {}).items())
    body = "\n".join(
        f"### {name}: A gap\n\n- Priority: {priority}\n- Category: Gap\n- Status: {status}\n"
        for name, priority, status in findings) or "None identified.\n"
    return (f"# Plan Review Report\n\nReview state: {state}\n\n## Reviewed inputs\n\n"
            f"| Artifact | Content identity | Role |\n| --- | --- | --- |\n{rows}\n## Summary\n\n"
            + "".join(f"{p}: {n}\n" for p, n in counted.items())
            + f"\n## Findings\n\n{body}\n## Strengths worth preserving\n\n- None.\n")


def tr_report(*findings: tuple[str, str, str], inputs: dict[str, str] | None = None) -> str:
    rows = "".join(f"| {name} | {value} | input |\n" for name, value in (inputs or {}).items())
    body = "\n".join(f"### {name} · {priority} · {status}\n\n- About: O1\n"
                     for name, priority, status in findings) or "None.\n"
    return (f"# Testing review\n\n## Reviewed inputs\n\n| Input | Identity | Role |\n"
            f"| --- | --- | --- |\n{rows}\n## Findings\n\n{body}\n## Disagreements\n\nNone.\n")


def reviewed(spec: Path, text: str, review: str = "plan-review") -> None:
    (spec / f"{review}.md").write_text(text)


def record(repo: Path, spec: Path, table: object, review: str = "plan-review") -> _rounds.RecordedRound:
    path = repo.parent / "round-table.json"
    path.write_text(json.dumps(table))
    return _rounds.record_round(repo, spec, review, path)


def refused(repo: Path, spec: Path, table: object, review: str = "plan-review") -> str:
    with pytest.raises(FindingsRefused) as caught:
        record(repo, spec, table, review)
    return str(caught.value)


def stored(spec: Path, number: int = 1, review: str = "plan-review") -> dict:
    return json.loads((spec / "findings" / review / f"{number:03d}.json").read_text())


def entries(spec: Path, number: int = 1, review: str = "plan-review") -> dict[str, dict]:
    path = spec / "findings" / review / f"{number:03d}.json"
    return {e["finding"]: e for e in stored(spec, number, review)["entries"]} if path.exists() else {}


def files(spec: Path) -> list[str]:
    return sorted(p.name for p in spec.glob("findings/*/*"))


def decided(name: str, disposition: str = "rejected", evidence: dict | None = None, **extra: object) -> dict:
    return {"id": name, "disposition": disposition, "evidence": evidence or CODE, **extra}


def fix(name: str, path: str, value: str, **extra: object) -> dict:
    return decided(name, "applied", {"kind": "doc", "ref": f"{path} {value}"}, **extra)


THREE = (("PR-001", "BLOCKER", "open"), ("PR-002", "MAJOR", "open"), ("PR-003", "MINOR", "open"))


# --- one entry for each finding ----------------------------------------------------


def test_every_finding_has_an_entry_when_only_one_was_decided(repo: Path, spec: Path) -> None:
    """C1. On #434, 14 findings stayed open and nothing showed that nobody had
    decided them."""
    reviewed(spec, plan_report(*THREE))

    done = record(repo, spec, [decided("PR-001", "deferred", ISSUE)])

    found = entries(spec)
    assert [(n, e["severity"], e["status"]) for n, e in found.items()] == [
        ("PR-001", "blocker", "open"), ("PR-002", "major", "open"), ("PR-003", "minor", "open")]
    assert found["PR-001"]["disposition"] == "deferred" and found["PR-001"]["evidence"] == ISSUE
    assert found["PR-001"]["id"] == "plan-review.md/001/PR-001"
    assert "disposition" not in found["PR-002"] and "disposition" not in found["PR-003"]
    assert (done.round, done.count, done.undecided) == (1, 3, 2)
    assert (stored(spec)["format"], stored(spec)["group"], stored(spec)["run"]) == (
        "findings 1", "plan-review.md", 1)


def test_reconciling_names_the_finding_whose_entry_is_gone(repo: Path, spec: Path) -> None:
    """C2. #1182's first criterion."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    reported = _rounds.read_findings("plan-review", (spec / "plan-review.md").read_text())
    whole = stored(spec)
    assert _rounds.missing_entries(reported, whole) == []

    whole["entries"] = [e for e in whole["entries"] if e["finding"] != "PR-002"]

    assert _rounds.missing_entries(reported, whole) == ["PR-002"]


def test_a_testing_report_is_read_from_its_headings(repo: Path, spec: Path) -> None:
    """C3."""
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "MINOR", "fixed")), "testing-review")

    record(repo, spec, [], "testing-review")

    assert [(n, e["severity"], e["status"]) for n, e in entries(spec, 1, "testing-review").items()] == [
        ("TR-001", "major", "open"), ("TR-002", "minor", "fixed")]


def test_only_a_testing_finding_can_be_escalated(repo: Path, spec: Path) -> None:
    """C4."""
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open")), "testing-review")
    record(repo, spec, [decided("TR-001", "escalated", ISSUE)], "testing-review")
    assert entries(spec, 1, "testing-review")["TR-001"]["disposition"] == "escalated"

    reviewed(spec, plan_report(("PR-001", "MAJOR", "open")))
    said = refused(repo, spec, [decided("PR-001", "escalated", ISSUE)])
    assert "escalated is only for a testing review finding" in said


def test_an_empty_table_gives_no_finding_a_disposition(repo: Path, spec: Path) -> None:
    """C5."""
    reviewed(spec, plan_report(*THREE))

    assert record(repo, spec, []).undecided == 3
    assert not any("disposition" in e or "evidence" in e for e in entries(spec).values())


def test_an_unknown_id_and_a_doubled_one_are_refused(repo: Path, spec: Path) -> None:
    """C8."""
    reviewed(spec, plan_report(*THREE))

    assert "PR-009" in refused(repo, spec, [decided("PR-009")])
    assert "PR-001 has 2 entries" in refused(repo, spec, [decided("PR-001"), decided("PR-001")])
    assert "unknown field: slot" in refused(repo, spec, [decided("PR-001", slot="c1")])
    assert files(spec) == []


def test_a_report_with_no_findings_is_recorded_as_none(repo: Path, spec: Path) -> None:
    """C31. It isn't the same as a round nobody recorded."""
    reviewed(spec, plan_report())

    assert record(repo, spec, []).count == 0
    assert stored(spec)["entries"] == []


# --- reading a report --------------------------------------------------------------


def problems(text: str, review: str = "plan-review") -> list[str]:
    with pytest.raises(FindingsRefused) as caught:
        _rounds.read_findings(review, text)
    return caught.value.problems


@pytest.mark.parametrize("before, after, said", [
    ("### PR-001: A gap", "### PR-001 to PR-012", "### PR-001 to PR-012"),
    ("### PR-001: A gap", "#### PR-001: A gap", "#### PR-001: A gap"),
    ("### PR-001: A gap", "## PR-001: A gap", "## PR-001: A gap"),
    ("- Priority: BLOCKER\n", "", "Priority"),
    ("- Priority: BLOCKER", "- Priority: HIGH", "Priority"),
    ("- Status: open\n", "", "Status"),
    ("- Status: open", "- Status: unsure", "Status"),
], ids=["a range", "too deep", "too shallow", "no priority", "unknown priority", "no status", "unknown status"])
def test_a_finding_wfctl_cant_read_is_refused_by_line(before: str, after: str, said: str) -> None:
    """C9. Skipping it would leave a finding with no entry."""
    text = plan_report(*THREE).replace(before, after, 1)
    line = next(i for i, found in enumerate(text.splitlines(), 1) if "PR-001" in found)

    found = problems(text)

    assert any(f"plan-review.md line {line}" in p and said in p for p in found), found


def test_a_doubled_id_is_refused_by_line() -> None:
    """C9."""
    text = plan_report(("PR-001", "MAJOR", "open"), ("PR-001", "MAJOR", "open"))

    assert any("PR-001 appears twice" in p and "line" in p for p in problems(text))


@pytest.mark.parametrize("heading", [
    "### TR-001 to TR-004", "### TR-001: MAJOR, open", "### TR-001 · MAJOR", "### TR-001 · HIGH · open",
])
def test_a_testing_heading_wfctl_cant_read_is_refused(heading: str) -> None:
    """C9."""
    text = tr_report(("TR-001", "MAJOR", "open")).replace("### TR-001 · MAJOR · open", heading)

    assert any(heading in p and "testing-review.md line" in p for p in problems(text, "testing-review"))


def test_a_report_that_holds_no_whole_review_is_refused() -> None:
    """C10. Each would otherwise record as a round with nothing to decide."""
    assert "## Findings" in problems("# Plan Review Report\n\n## Summary\n")[0]
    assert "didn't run" in problems(plan_report(state="not run"))[0]
    found = problems(plan_report(*THREE, counts={"MINOR": 4}))
    assert "MINOR: 4" in found[0] and "1" in found[0]


@pytest.mark.parametrize("line", [
    "MAJOR: 1 (one carried)", "**MAJOR:** 1", "- MAJOR: 1", "", "MAJOR: 1\nMAJOR: 1",
], ids=["a note", "bold", "a list item", "no line", "two lines"])
def test_a_plan_report_without_one_readable_count_is_refused(line: str) -> None:
    """C50. The counts are the only sign of a finding written as a paragraph.
    A count line wfctl skipped let an open MAJOR go missing while `status` said
    that every one had a disposition."""
    text = plan_report(("PR-001", "MAJOR", "open")).replace("MAJOR: 1", line, 1)

    assert any("MAJOR: <n>" in p and "## Summary" in p for p in problems(text))


def test_a_plan_report_with_no_summary_is_refused() -> None:
    """C50."""
    found = problems(plan_report(*THREE).replace("## Summary", "## Totals"))

    assert [p for p in found if "BLOCKER: <n>" in p] and [p for p in found if "MINOR: <n>" in p]


@pytest.mark.parametrize("heading", [
    "###TR-002 · BLOCKER · open", " ### TR-002 · BLOCKER · open", "**TR-002 · BLOCKER · open**",
    "- **TR-002** (BLOCKER, open)", "    - TR-002 · BLOCKER · open", "### TR-002 · BLOCKER · fixed-in-part",
])
def test_a_testing_finding_in_another_form_is_refused_by_line(heading: str) -> None:
    """C51. A testing review states no counts, so a finding dropped here would
    leave no sign of it."""
    text = tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "BLOCKER", "open")).replace(
        "### TR-002 · BLOCKER · open", heading)
    line = next(i for i, found in enumerate(text.splitlines(), 1) if "TR-002" in found)

    assert any(f"testing-review.md line {line}" in p for p in problems(text, "testing-review"))


@pytest.mark.parametrize("lost", [
    "1. {id} · BLOCKER · open", "2) **{id}** · BLOCKER · open", "**{id}: no test (BLOCKER, open)**",
    "**{id}** · open · BLOCKER", "**{id}**\n\n- Priority: BLOCKER\n- Status: open",
    "| {id} | BLOCKER | open |", "{id} (BLOCKER, open): no test", "## Notes\n\n**{id} · BLOCKER · open**",
    "**BLOCKER {id} open**: no test", "Finding {id} · BLOCKER · open", "[blocker] {id} open",
    "{id}: the secret has no test", "The secret has no test, which is __{id}__.",
    "**tr-002 · BLOCKER · open**", "**Tr-002 · BLOCKER · open**",
    "**TR\N{NON-BREAKING HYPHEN}002 · BLOCKER · open**", "**TR\N{EN DASH}002 · BLOCKER · open**",
    "**TR\N{MINUS SIGN}002 · BLOCKER · open**",
], ids=["numbered", "numbered bold", "a title between", "status first", "fields below", "a table row",
        "a plain line", "another section", "the priority first", "a word first", "a tag first",
        "no priority or status", "the ID last", "lower case", "mixed case", "a non-breaking hyphen",
        "an en dash", "a minus sign"])
def test_a_finding_wfctl_has_no_entry_for_is_refused_in_any_form(lost: str) -> None:
    """C60. Each form a pattern missed was dropped with no message, so wfctl
    looks for an ID that no heading gives, wherever the line has it."""
    text = tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "BLOCKER", "open")).replace(
        "### TR-002 · BLOCKER · open", lost.format(id="TR-002"))

    assert any("TR-002" in p and "line" in p for p in problems(text, "testing-review"))


@pytest.mark.parametrize("heading", [
    "###PR-002: A gap", " ### PR-002: A gap", "**PR-002: A gap**", "- PR-002: A gap",
])
def test_a_fixed_plan_finding_in_another_form_is_refused(heading: str) -> None:
    """C61. The counts cover open findings only, so a fixed one was dropped and
    the round before it left the finding undecided."""
    text = plan_report(("PR-001", "MAJOR", "open"), ("PR-002", "MAJOR", "fixed")).replace(
        "### PR-002: A gap", heading)

    assert any("PR-002" in p and "line" in p for p in problems(text))


@pytest.mark.parametrize("prose", [
    "- Response: same cause as\n  TR-002 (MAJOR, fixed), which added it.\n",
    "1. TR-002 asked for the maintainer's answer.\n",
    "- Response: STR-004 and TR-x aren't finding IDs.\n",
], ids=["a listed ID with its priority", "a listed ID in a list", "a longer word"])
def test_a_finding_that_mentions_another_is_still_read(prose: str) -> None:
    """C51. The other outcome: prose can name any finding the report lists."""
    text = tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "MAJOR", "fixed")).replace(
        "- About: O1\n", f"- About: O1\n{prose}", 1)

    assert [f.id for f in _rounds.read_findings("testing-review", text)] == ["TR-001", "TR-002"]


def test_a_repeats_link_can_name_a_finding_the_report_dropped() -> None:
    """C64. `/plan-review` tells the user which link names a finding that's
    gone, so refusing the report would leave that round unrecorded."""
    heading = "### PR-002: A gap\n\n"
    text = plan_report(("PR-002", "MAJOR", "open"))
    assert heading in text

    linked = text.replace(heading, heading + "- Repeats: PR-001 (stale cross-reference)\n")
    named = text.replace(heading, heading + "- Cause: as PR-001 says\n")

    assert [f.id for f in _rounds.read_findings("plan-review", linked)] == ["PR-002"]
    assert any("PR-001" in p for p in problems(named))


@pytest.mark.parametrize("review, text", [
    ("testing-review", tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "BLOCKER", "open"))),
    ("plan-review", plan_report(("PR-001", "MAJOR", "open"), ("PR-002", "MINOR", "fixed"))),
], ids=["testing", "plan"])
def test_a_finding_below_another_section_is_refused(review: str, text: str) -> None:
    """C51. The section ends at the next heading, so the finding was dropped."""
    second = next(line for line in text.splitlines() if re.match(r"### [PT]R-002", line))

    found = problems(text.replace(second, f"## Notes\n\n{second}"), review)

    assert any("outside `## Findings`" in p and second in p for p in found), found


def test_a_fence_that_never_closes_is_refused() -> None:
    """C52. It hides every finding after it."""
    text = tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "BLOCKER", "open")).replace(
        "- About: O1\n", "- About: O1\n\n```text\n", 1)

    assert any("never closes" in p and "line 14" in p for p in problems(text, "testing-review"))


def test_a_fence_line_with_an_info_string_closes_nothing() -> None:
    """C52. Read as a close, the quoted line turned the block's real end into
    an opening, which hid the next finding."""
    text = tr_report(("TR-001", "MAJOR", "open"), ("TR-002", "BLOCKER", "open")).replace(
        "- About: O1\n", "- About: O1\n\n```markdown\n```json\n```\n", 1)

    assert [f.id for f in _rounds.read_findings("testing-review", text)] == ["TR-001", "TR-002"]


def test_a_hyphenated_status_isnt_read_as_its_first_word() -> None:
    """C53. `fixed-in-part` read as `fixed` and left the undecided list."""
    assert any("PR-001 needs a Status" in p for p in problems(
        plan_report(("PR-001", "MINOR", "fixed-in-part"))))


@pytest.mark.parametrize("review, count", [("plan-review", 2), ("testing-review", 2)])
def test_the_shipped_example_report_can_be_recorded(review: str, count: int) -> None:
    """C54. A reviewer copies the example, and wfctl refused the plan review's
    own because its counts didn't match the findings it showed."""
    path = Path(__file__).parents[1] / f"wfctl/agents/skills/{review}/references/report-format.md"
    blocks = re.findall(r"^(`{3,})markdown\n(# .*?)^\1$", path.read_text(), re.DOTALL | re.MULTILINE)
    example = next(body for _, body in blocks if "## Findings" in body)

    assert len(_rounds.read_findings(review, example)) == count


def test_a_fenced_heading_is_an_example_and_status_is_its_first_word() -> None:
    """C11. Three stored reports say what fixed a finding on its Status line."""
    text = plan_report(("PR-001", "MAJOR", "fixed in 6c67500")).replace(
        "- Category: Gap\n", "- Category: Gap\n\n```markdown\n### PR-002: An example\n```\n")

    assert _rounds.read_findings("plan-review", text) == [_rounds.Reported("PR-001", "major", "fixed")]


# --- which round -------------------------------------------------------------------


def test_the_report_decides_the_round(repo: Path, spec: Path) -> None:
    """C12."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    first = stored(spec)["recorded_at"]
    record(repo, spec, [decided("PR-001")])
    assert files(spec) == ["001.json"] and stored(spec)["recorded_at"] == first

    reviewed(spec, plan_report(*THREE[:2]))
    assert record(repo, spec, []).round == 2

    assert files(spec) == ["001.json", "002.json"]
    assert entries(spec)["PR-001"]["disposition"] == "rejected"


def test_a_second_table_keeps_what_it_doesnt_mention(repo: Path, spec: Path) -> None:
    """C13."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001"), decided("PR-002", summary="an old reason")])

    record(repo, spec, [decided("PR-002", "deferred", ISSUE)])

    found = entries(spec)
    assert found["PR-001"]["disposition"] == "rejected"
    assert found["PR-002"]["disposition"] == "deferred" and "summary" not in found["PR-002"]


@pytest.mark.parametrize("text", [
    "", '{"format": "findings 1", "entr', "[]",
    '{"format": "findings 1", "group": "plan-review.md", "run": 1, "recorded_at": "x", "reports": [], "entries": 3}',
    '{"format": "findings 9", "group": "plan-review.md", "run": 1, "reports": {}, "entries": []}',
    '{"format": "findings 1", "group": "plan-review.md", "run": 1, "recorded_at": "x", "reports": {}, "entries": '
    '[{"id": "plan-review.md/001/PR-001", "finding": "PR-001", "severity": "major", "status": "unsure"}]}',
], ids=["empty", "truncated", "a list", "wrong types", "newer format", "an edited entry"])
def test_a_damaged_round_file_is_refused_and_left_alone(text: str, repo: Path, spec: Path) -> None:
    """C37. Its decisions and its security marks can't be known."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    path = spec / "findings" / "plan-review" / "001.json"
    path.write_text(text)

    assert "001.json" in refused(repo, spec, [])
    assert path.read_text() == text and files(spec) == ["001.json"]


# --- the checksum list (#1190) -----------------------------------------------------


def checksums(spec: Path) -> dict[str, str]:
    return json.loads((spec / "plan-review.rounds.json").read_text())["rounds"]


def saved(spec: Path) -> dict[str, str]:
    """What the list should hold when every round is whole."""
    return {p.stem: hashlib.sha256(p.read_bytes()).hexdigest() for p in spec.glob("findings/plan-review/*.json")}


def test_each_save_lists_the_rounds_checksum(repo: Path, spec: Path) -> None:
    """C74. Saving a decision rewrites the file, so its checksum has to follow."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    first = checksums(spec)
    record(repo, spec, [decided("PR-001")])
    assert checksums(spec) == saved(spec) != first

    reviewed(spec, plan_report(*THREE, ("PR-004", "MINOR", "open")))
    record(repo, spec, [])
    assert checksums(spec) == saved(spec) and sorted(checksums(spec)) == ["001", "002"]
    assert json.loads((spec / "plan-review.rounds.json").read_text())["format"] == "rounds 1"


@pytest.mark.parametrize("next_report", [THREE, THREE[:2]], ids=["the same report", "the next report"])
def test_a_lost_rounds_number_is_never_reused(next_report: tuple, repo: Path, spec: Path) -> None:
    """C75. The next save took the deleted round's number, so nothing showed the
    loss, and a fix recorded there was never counted."""
    reviewed(spec, plan_report(("PR-001", "BLOCKER", "open")))
    record(repo, spec, [])
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001")])
    (spec / "findings" / "plan-review" / "002.json").unlink()

    reviewed(spec, plan_report(*next_report))

    assert record(repo, spec, []).round == 3
    assert files(spec) == ["001.json", "003.json"] and sorted(checksums(spec)) == ["001", "002", "003"]


def test_nothing_is_saved_while_a_round_is_changed(repo: Path, spec: Path) -> None:
    """C71. Recording wrote a lost entry again as undecided, which hid the loss.
    Saving goes on once the file is restored, or moved out."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    path = spec / "findings" / "plan-review" / "001.json"
    older = path.read_text()
    record(repo, spec, [decided("PR-001")])
    whole, listed = path.read_text(), checksums(spec)
    reviewed(spec, plan_report(*THREE[:2]))

    for damage in (older, json.dumps(json.loads(whole) | {"entries": []})):
        path.write_text(damage)
        assert "001.json changed after wfctl saved it" in refused(repo, spec, [])
        assert (path.read_text(), files(spec), checksums(spec)) == (damage, ["001.json"], listed)

    path.unlink()
    assert record(repo, spec, []).round == 2

    path.write_text(whole)
    assert record(repo, spec, []).round == 2


def test_a_round_from_before_the_list_never_gets_a_checksum(repo: Path, spec: Path) -> None:
    """C76. Adding a decision to it rewrites the file, and a checksum for that
    would vouch for entries nobody checked. Its number is listed, so losing the
    file later still shows."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    (spec / "plan-review.rounds.json").unlink()

    record(repo, spec, [decided("PR-001")])
    assert checksums(spec) == {"001": ""}

    reviewed(spec, plan_report(*THREE[:2]))
    record(repo, spec, [])
    assert checksums(spec) == {"001": "", "002": saved(spec)["002"]}


@pytest.mark.parametrize("damage", ["cut short", "another round"])
@pytest.mark.parametrize("earlier", [1, 2])
def test_a_refused_round_from_before_the_list_keeps_its_number(
    earlier: int, damage: str, repo: Path, spec: Path,
) -> None:
    """wfctl refused a round it couldn't read before it listed the number. Once
    the file was moved out, the next save took the number, and nothing showed
    the loss."""
    for size in range(earlier):
        reviewed(spec, plan_report(*THREE[:size + 1]))
        record(repo, spec, [])
    (spec / "plan-review.rounds.json").unlink()
    path = spec / "findings" / "plan-review" / f"{earlier:03d}.json"
    path.write_text(path.read_text()[:40] if damage == "cut short" else path.read_text().replace('"run": ', '"run": 9'))

    assert path.name in refused(repo, spec, [])
    path.unlink()
    record(repo, spec, [])

    assert _rounds.damaged_rounds(spec)[earlier] == "is lost: its file is missing"


def test_a_list_that_cant_be_read_stops_the_save(repo: Path, spec: Path) -> None:
    """C77. Writing a new one over it would drop the only sign of a lost round."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    path = spec / "plan-review.rounds.json"
    path.write_text("{")

    assert "plan-review.rounds.json" in refused(repo, spec, [decided("PR-001")])
    assert path.read_text() == "{"


def test_withholding_an_earlier_rounds_details_keeps_it_listed(tmp_path: Path, repo: Path, spec: Path) -> None:
    """C80. wfctl's own edit of an earlier round isn't damage."""
    withheld_off(tmp_path, repo)
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001")])
    before = checksums(spec)["001"]
    reviewed(spec, plan_report(*THREE, ("PR-004", "MINOR", "open")))

    record(repo, spec, [decided("PR-001", "unverified", {"kind": "test"}, security=True)])

    assert entries(spec, 1)["PR-001"]["withheld"]
    assert checksums(spec) == saved(spec) and checksums(spec)["001"] != before


@pytest.mark.parametrize("stops", ["before the round", "after the round"])
@pytest.mark.parametrize("rewritten", ["the latest round", "an earlier round"])
def test_a_save_that_stops_partway_leaves_the_round_with_no_checksum(
    rewritten: str, stops: str, tmp_path: Path, repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list kept the old checksum, so a round wfctl had just written read as
    changed. wfctl refused every later save and said to restore the old file,
    which can hold details it had just withheld."""
    withheld_off(tmp_path, repo)
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001")])
    table = [decided("PR-002", evidence={"kind": "code", "ref": "a.py:1"})]
    if rewritten == "an earlier round":
        reviewed(spec, plan_report(*THREE, ("PR-004", "MINOR", "open")))
        table = [decided("PR-001", "unverified", {"kind": "test"}, security=True)]
    write, done = _rounds.core.write_atomic, []

    def stop(path: Path, text: str) -> None:
        is_round = path.parent.name == "plan-review"
        if (is_round and stops == "before the round") or (done and not is_round):
            raise OSError("stopped")
        write(path, text)
        if is_round:
            done.append(path)

    with monkeypatch.context() as patched:
        patched.setattr(_rounds.core, "write_atomic", stop)
        with pytest.raises(OSError, match="stopped"):
            record(repo, spec, table)

    no_checksum = "has no checksum, so nothing shows it's whole"
    assert _rounds.damaged_rounds(spec)[1] == no_checksum
    record(repo, spec, table)
    assert _rounds.damaged_rounds(spec)[1] == no_checksum


def test_a_half_saved_round_keeps_its_number(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The interrupted save took the number off the list. When the round's file
    was then lost, the next save reused the number, and nothing showed the loss."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001")])
    write = _rounds.core.write_atomic

    def stop(path: Path, text: str) -> None:
        if path.parent.name == "plan-review":
            raise OSError("stopped")
        write(path, text)

    with monkeypatch.context() as patched:
        patched.setattr(_rounds.core, "write_atomic", stop)
        with pytest.raises(OSError, match="stopped"):
            record(repo, spec, [decided("PR-002")])
    (spec / "findings" / "plan-review" / "001.json").unlink()

    record(repo, spec, [])

    assert files(spec) == ["002.json"]
    assert _rounds.damaged_rounds(spec) == {1: "is lost: its file is missing"}


# The rounds saved before the save that stops, whether the list is gone, and
# whether that save is for a new report.
SAVES = {
    "the first round": (0, False, True),
    "the latest round again": (1, False, False),
    "a new round": (1, False, True),
    "a round with no list again": (1, True, False),
    "a new round after one with no list": (1, True, True),
    "a new round that rewrites two earlier ones": (2, False, True),
}


@pytest.mark.parametrize("name", SAVES)
def test_a_save_that_stops_anywhere_leaves_every_round_listed(
    name: str, tmp_path: Path, repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new round went on the list only after its file was written. If the save
    stopped in between and the file was then lost, nothing showed the loss, and
    the count was known and too low."""
    withheld_off(tmp_path, repo)
    earlier, no_list, new = SAVES[name]

    def report(number: int) -> None:
        reviewed(spec, plan_report(*THREE, *((f"PR-{n:03d}", "MINOR", "open") for n in range(4, 4 + number))))

    for number in range(earlier):
        report(number)
        record(repo, spec, [decided("PR-001")])
    if no_list:
        (spec / "plan-review.rounds.json").unlink()
    if new:
        report(earlier)
    table = [decided("PR-001", "unverified", {"kind": "test"}, security=True)] if earlier == 2 else [decided("PR-002")]
    write, kept, stopped = _rounds.core.write_atomic, tmp_path / "kept", tmp_path / "stopped"
    shutil.copytree(spec, kept)

    def back_to(folder: Path) -> None:
        shutil.rmtree(spec)
        shutil.copytree(folder, spec)

    def stops_at(step: int, after: bool) -> bool:
        """Run the save, stopping it before or after its write number `step`."""
        back_to(kept)
        done: list[Path] = []

        def stop(path: Path, text: str) -> None:
            done.append(path)
            if len(done) == step and not after:
                raise OSError("stopped")
            write(path, text)
            if len(done) == step:
                raise OSError("stopped")

        with monkeypatch.context() as patched:
            patched.setattr(_rounds.core, "write_atomic", stop)
            try:
                record(repo, spec, table)
            except OSError:
                return True
        return False

    step, seen = 1, 0
    while stops_at(step, after=False):
        for after in (False, True):
            stops_at(step, after)
            if (step, after) == (1, False):
                assert (saved(spec), (spec / "plan-review.rounds.json").exists()) == (
                    saved(kept), (kept / "plan-review.rounds.json").exists()), "nothing was written yet"
                continue
            listed = checksums(spec) if (spec / "plan-review.rounds.json").exists() else {}
            assert set(saved(spec)) <= set(listed), (step, after)
            assert _rounds.CHANGED not in _rounds.damaged_rounds(spec).values(), (step, after)
            shutil.rmtree(stopped, ignore_errors=True)
            shutil.copytree(spec, stopped)
            for again in (False, True):
                for lost in saved(stopped):
                    back_to(stopped)
                    if again:
                        record(repo, spec, table)
                    (spec / "findings" / "plan-review" / f"{lost}.json").unlink()
                    record(repo, spec, [])
                    assert int(lost) in _rounds.damaged_rounds(spec), (step, after, again)
                    seen += 1
        step += 1
    assert step > 3 and seen


@pytest.mark.parametrize("security", [False, True], ids=["plain", "details already withheld"])
def test_a_save_vouches_only_for_the_rounds_it_wrote(
    security: bool, tmp_path: Path, repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end of a save took every round's checksum again, so a round that
    another process changed during the save was listed as whole. It still did
    that for a round with a security finding whose details were already gone."""
    withheld_off(tmp_path, repo)
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001", "unverified", {"kind": "test"}, security=True)] if security else [])
    reviewed(spec, plan_report(*THREE, ("PR-004", "MINOR", "open")))
    first, write = spec / "findings" / "plan-review" / "001.json", _rounds.core.write_atomic

    def change_the_first(path: Path, text: str) -> None:
        write(path, text)
        if path.name == "002.json":
            first.write_text(first.read_text() + "\n")

    with monkeypatch.context() as patched:
        patched.setattr(_rounds.core, "write_atomic", change_the_first)
        record(repo, spec, [])

    assert _rounds.damaged_rounds(spec) == {1: _rounds.CHANGED}


def test_a_testing_review_keeps_no_list(repo: Path, spec: Path) -> None:
    """Nothing counts its rounds."""
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open")), "testing-review")
    record(repo, spec, [], "testing-review")

    assert [p.name for p in spec.glob("*rounds*")] == []


@pytest.mark.parametrize("change", [
    {"entries": {}}, {"evidence": {}}, {"evidence": {"kind": "unheard-of"}}, "doubled",
], ids=["entries in no list", "no evidence kind", "an unknown evidence kind", "a doubled finding"])
def test_a_stored_decision_wfctl_cant_trust_is_refused(
    change: dict | str, repo: Path, spec: Path,
) -> None:
    """C66. Status counted a rejection with no evidence as decided, and recording
    the round again kept it."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-002")])
    assert _rounds.undecided_majors(spec) == []
    path, table = spec / "findings" / "plan-review" / "001.json", stored(spec)
    if change == "doubled":
        table["entries"].append({**table["entries"][1], "status": "fixed"})
    elif "entries" in change:
        table |= change
    else:
        table["entries"][1] |= change
    path.write_text(json.dumps(table))
    before = path.read_text()

    assert "001.json" in refused(repo, spec, [])
    with pytest.raises(FindingsRefused):
        _rounds.undecided_majors(spec)
    assert path.read_text() == before


def test_two_recordings_at_once_keep_both_decisions(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C67. Both read the round before either wrote it, and the second write
    dropped the first one's decision with no error."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [])
    tables = {name: repo.parent / f"{name}.json" for name in ("PR-001", "PR-002")}
    for name, path in tables.items():
        path.write_text(json.dumps([decided(name)]))
    first_has_read, second_is_done = threading.Event(), threading.Event()
    read_table = _rounds.read_table

    def paused(path: Path) -> list[object]:
        if path == tables["PR-001"]:
            first_has_read.set()
            # Times out when the second recording waits for this one, as it should.
            second_is_done.wait(1)
        return read_table(path)

    monkeypatch.setattr(_rounds, "read_table", paused)
    first = threading.Thread(
        target=_rounds.record_round, args=(repo, spec, "plan-review", tables["PR-001"]))
    first.start()
    assert first_has_read.wait(10)

    def second() -> None:
        _rounds.record_round(repo, spec, "plan-review", tables["PR-002"])
        second_is_done.set()

    other = threading.Thread(target=second)
    other.start()
    first.join(30)
    other.join(30)

    assert second_is_done.is_set()
    assert [n for n, e in entries(spec).items() if "disposition" in e] == ["PR-001", "PR-002"]
    # `wfctl store specs` pushes whatever is in the spec folder.
    assert files(spec) == ["001.json"]


# --- repeats and links --------------------------------------------------------------


def rounds(repo: Path, spec: Path, *reports: tuple, tables: list[list[dict]] | None = None) -> None:
    for n, findings in enumerate(reports):
        # The input row makes each report differ when its findings don't.
        reviewed(spec, plan_report(*findings, inputs={"spec.md": f"{n:040d}"}))
        record(repo, spec, tables[n] if tables else [])


def test_a_finding_repeated_with_no_decision_links_back_every_time(repo: Path, spec: Path) -> None:
    """C14. #1182's second criterion, from #434."""
    major = (("PR-002", "MAJOR", "open"),)

    rounds(repo, spec, major, major, major)

    assert "same_as" not in entries(spec, 1)["PR-002"]
    assert entries(spec, 2)["PR-002"]["same_as"] == "plan-review.md/001/PR-002"
    assert entries(spec, 3)["PR-002"]["same_as"] == "plan-review.md/002/PR-002"
    assert not any("disposition" in entries(spec, n)["PR-002"] for n in (1, 2, 3))


def test_an_earlier_decision_isnt_carried_into_the_next_round(repo: Path, spec: Path) -> None:
    """C15. It was made against an older plan."""
    major = (("PR-002", "MAJOR", "open"),)

    rounds(repo, spec, major, major, tables=[[decided("PR-002", "deferred", ISSUE)], []])

    assert entries(spec, 1)["PR-002"]["disposition"] == "deferred"
    assert "disposition" not in entries(spec, 2)["PR-002"]


def test_same_as_links_to_an_earlier_round_first_and_then_this_one(repo: Path, spec: Path) -> None:
    """C16."""
    second = (("PR-001", "MAJOR", "open"), ("PR-008", "MAJOR", "open"), ("PR-009", "MINOR", "open"),
              ("PR-010", "MINOR", "open"))

    rounds(repo, spec, THREE[:1] + (("PR-004", "MAJOR", "open"),), second, tables=[
        [], [decided("PR-008", same_as="PR-004"), decided("PR-009", same_as="PR-001"),
             decided("PR-010", same_as="PR-008")]])

    found = entries(spec, 2)
    assert found["PR-008"]["same_as"] == "plan-review.md/001/PR-004"
    assert found["PR-009"]["same_as"] == "plan-review.md/001/PR-001"
    assert found["PR-010"]["same_as"] == "plan-review.md/002/PR-008"


@pytest.mark.parametrize("table, said", [
    ([decided("PR-008", same_as="PR-009"), decided("PR-009", same_as="PR-008")], "loop"),
    ([decided("PR-008", same_as="PR-008")], "itself"),
    ([decided("PR-001", same_as="PR-008")], "PR-001"),
    ([decided("PR-008", same_as="PR-077")], "PR-077"),
    ([decided("PR-008", same_as="TR-001")], "TR-001"),
], ids=["a loop", "itself", "a repeated finding", "an unknown ID", "the other review's ID"])
def test_a_link_that_cant_hold_is_refused(table: list[dict], said: str, repo: Path, spec: Path) -> None:
    """C16."""
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open")), "testing-review")
    record(repo, spec, [], "testing-review")
    rounds(repo, spec, THREE[:1])
    reviewed(spec, plan_report(THREE[0], ("PR-008", "MAJOR", "open"), ("PR-009", "MAJOR", "open")))

    assert said in refused(repo, spec, table)
    assert not (spec / "findings" / "plan-review" / "002.json").exists()


def test_a_loop_through_a_kept_decision_is_refused(repo: Path, spec: Path) -> None:
    """C16. The first link is stored by an earlier recording of the same round."""
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001", same_as="PR-002")])

    assert "loop" in refused(repo, spec, [decided("PR-002", same_as="PR-001")])


@pytest.mark.parametrize("status", ["fixed/pending", "fixed / pending", "fixed, pending"])
@pytest.mark.parametrize("review", ["plan-review", "testing-review"])
def test_a_status_with_more_than_its_word_isnt_read_as_fixed(review: str, status: str) -> None:
    """C68. The word before the slash was read, so the finding left the
    undecided list. Only a hyphen had been ruled out."""
    text = (plan_report(("PR-001", "MAJOR", status)) if review == "plan-review"
            else tr_report(("TR-001", "MAJOR", status)))

    assert any("001" in p for p in problems(text, review))


def test_a_status_can_still_be_followed_by_words_or_space() -> None:
    """C68. The other outcome: the report format allows both."""
    plan = plan_report(("PR-001", "MAJOR", "fixed in 6c67500"), ("PR-002", "MAJOR", "fixed (6c67500)"))
    testing = tr_report(("TR-001", "MAJOR", "fixed  "))

    assert [f.status for f in _rounds.read_findings("plan-review", plan)] == ["fixed", "fixed"]
    assert [f.status for f in _rounds.read_findings("testing-review", testing)] == ["fixed"]


# --- what a fix cites ----------------------------------------------------------------


def review_of_plan(spec: Path, *findings: tuple[str, str, str]) -> str:
    """Write a report that read the plan as it is now, and return that identity."""
    before = identity(spec / "plan.md")
    reviewed(spec, plan_report(*(findings or THREE), inputs={"plan.md": before}))
    return before


def test_a_plan_fix_cites_the_plans_new_identity(repo: Path, spec: Path) -> None:
    """C17. #1182's third criterion."""
    review_of_plan(spec)
    (spec / "plan.md").write_text("# Plan\n\nThe second version.\n")
    now = identity(spec / "plan.md")

    record(repo, spec, [fix("PR-001", "plan.md", now)])

    found = entries(spec)["PR-001"]
    assert found["evidence"] == {"kind": "doc", "ref": f"plan.md {now}"}
    assert "commits" not in found and "commit_count" not in found


def test_a_ref_that_isnt_the_fixed_file_is_refused(repo: Path, spec: Path) -> None:
    """C18."""
    before = review_of_plan(spec)
    assert "the review read" in refused(repo, spec, [fix("PR-001", "plan.md", before)])
    assert "the review read" in refused(repo, spec, [fix("PR-001", "./plan.md", before)])

    (spec / "plan.md").write_text("# Plan\n\nThe second version.\n")
    assert "current" in refused(repo, spec, [fix("PR-001", "plan.md", "a" * 40)])
    assert "PR-001" in refused(repo, spec, [decided("PR-001", "applied", {"kind": "doc", "ref": "plan.md"})])
    assert "PR-001" in refused(repo, spec, [decided("PR-001", "applied", {"kind": "doc"})])
    assert "gone.md" in refused(repo, spec, [fix("PR-001", "gone.md", "a" * 40)])

    outside = spec.parent / "outside.md"
    outside.write_text("elsewhere\n")
    (spec / "link.md").symlink_to(outside)
    for path in ("../outside.md", str(outside), "link.md"):
        assert "spec folder" in refused(repo, spec, [fix("PR-001", path, identity(outside))])
    assert files(spec) == []


def test_a_file_name_the_system_cant_look_up_is_refused(repo: Path, spec: Path) -> None:
    """C48. Looking it up raises, and a traceback would name no finding."""
    review_of_plan(spec)

    assert "PR-001: can't read" in refused(repo, spec, [fix("PR-001", "plan\0.md", "a" * 40)])
    assert files(spec) == []


def test_an_identity_already_stored_survives_a_later_plan_edit(repo: Path, spec: Path) -> None:
    """C19. The plan is edited again for the next finding."""
    review_of_plan(spec)
    (spec / "plan.md").write_text("second\n")
    second = identity(spec / "plan.md")
    record(repo, spec, [fix("PR-001", "plan.md", second)])
    (spec / "plan.md").write_text("third\n")
    third = identity(spec / "plan.md")

    record(repo, spec, [fix("PR-001", "plan.md", second), fix("PR-002", "plan.md", third)])

    found = entries(spec)
    assert found["PR-001"]["evidence"]["ref"] == f"plan.md {second}"
    assert found["PR-002"]["evidence"]["ref"] == f"plan.md {third}"
    assert "current" in refused(repo, spec, [fix("PR-003", "plan.md", second)])


TEST_PLAN = "# Test plan\n\n## Cases\n\n{cases}\n\n## Assessment\n\n{assessment}\n"


def planned_part(spec: Path) -> str:
    """What the testing review skill's own command prints."""
    command = ("cat test-plan.md | sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' "
               "-e '/^## Implementation$/,$d' | git hash-object --stdin")
    skill = Path(__file__).parents[1] / "wfctl/agents/skills/testing-review/SKILL.md"
    assert command in skill.read_text()
    return subprocess.run(["sh", "-c", command], cwd=spec, check=True, capture_output=True,
                          text=True).stdout.strip()


def linked(spec: Path, name: str, text: str) -> Path:
    """Make `name` a link to a file elsewhere in the spec folder, and return that file."""
    path = spec / "versions" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    (spec / name).unlink(missing_ok=True)
    (spec / name).symlink_to(Path("versions") / name)
    return path


def test_a_test_plan_fix_is_identified_by_its_planned_part(repo: Path, spec: Path) -> None:
    """C35. The reviewer writes `Assessment` after it reads the plan, so the
    whole file always differs from the one reviewed."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="pending"))
    before = planned_part(spec)
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open"), inputs={
        "test-plan.md (planned part)": before}), "testing-review")

    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    assert "the review read" in refused(
        repo, spec, [fix("TR-001", "test-plan.md", planned_part(spec))], "testing-review")
    assert "current" in refused(
        repo, spec, [fix("TR-001", "test-plan.md", identity(path))], "testing-review")

    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="gaps"))
    record(repo, spec, [fix("TR-001", "test-plan.md", planned_part(spec))], "testing-review")
    assert entries(spec, 1, "testing-review")["TR-001"]["evidence"]["ref"].endswith(planned_part(spec))


def test_a_test_plan_with_no_later_section_is_all_planned(repo: Path, spec: Path) -> None:
    """C35. A plan written before the testing review has no `Assessment`."""
    path = spec / "test-plan.md"
    path.write_text("# Test plan\n\nC1\n")
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open"),
                             inputs={"test-plan.md (planned part)": "a" * 40}), "testing-review")

    record(repo, spec, [fix("TR-001", "test-plan.md", identity(path))], "testing-review")

    assert planned_part(spec) == identity(path)


def test_a_plan_review_fix_cant_cite_an_unchanged_test_plan(repo: Path, spec: Path) -> None:
    """C36. The other outcome is a planned part that changed since the review."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": planned_part(spec)}))

    assert "the review read" in refused(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])

    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="gaps"))
    record(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])
    assert entries(spec)["PR-001"]["disposition"] == "applied"


@pytest.mark.parametrize("testing", ["none", "no row", "another round's row"])
def test_a_test_plan_fix_needs_the_planned_part_its_own_review_read(
    testing: str, repo: Path, spec: Path,
) -> None:
    """C65. A plan review report from before it listed the planned part gives the
    whole file's hash, which an edit to `Assessment` changes. No testing report
    can stand in for the missing row, since it can be from another round."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md": identity(path)}))
    if testing != "none":
        rows = {"test-plan.md (planned part)": "a" * 40} if testing == "another round's row" else {}
        reviewed(spec, tr_report(inputs=rows), "testing-review")
    path.write_text(TEST_PLAN.format(cases="C1", assessment="none"))

    said = refused(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])

    assert "no row in plan-review.md" in said
    assert "can't tell whether test-plan.md changed" in said and "leave PR-001 out" in said
    assert files(spec) == []
    record(repo, spec, [])
    assert "disposition" not in entries(spec)["PR-001"]


def test_a_plan_fix_needs_the_identity_the_review_read(repo: Path, spec: Path) -> None:
    """C65. The plan review is about `plan.md`, so a report with no row for it
    can't show that the file changed."""
    reviewed(spec, plan_report(*THREE))

    assert "can't tell whether plan.md changed" in refused(
        repo, spec, [fix("PR-001", "plan.md", identity(spec / "plan.md"))])


def test_a_test_plan_the_review_found_absent_can_be_the_fix(repo: Path, spec: Path) -> None:
    """C65. The other outcome: the file didn't exist, so writing it is a change."""
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": "absent"}))
    (spec / "test-plan.md").write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))

    record(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])

    assert entries(spec)["PR-001"]["disposition"] == "applied"


def test_an_earlier_testing_report_and_a_later_assessment_dont_show_a_fix(repo: Path, spec: Path) -> None:
    """C72. wfctl compared the planned part with the testing report's row, which
    can be from an earlier round, and the whole file with the plan review's row,
    which any edit below the planned part changes. Both differed here with
    nothing fixed."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, tr_report(inputs={"test-plan.md (planned part)": planned_part(spec)}), "testing-review")
    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": planned_part(spec)}))
    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="edited by hand"))

    said = refused(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])

    assert "the review read" in said and "plan-review.md" in said
    assert files(spec) == []
    path.write_text(TEST_PLAN.format(cases="C1 to C3", assessment="edited by hand"))
    record(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])
    assert entries(spec)["PR-001"]["disposition"] == "applied"


@pytest.mark.parametrize("cited", ["plan.md", "versions/plan.md"])
def test_a_linked_plan_needs_a_change_to_be_the_fix(cited: str, repo: Path, spec: Path) -> None:
    """C74. A plan can be a link to a version of it elsewhere in the spec folder.
    wfctl looked for a row naming that other file, found none, and took the
    unchanged plan as one the fix had added."""
    path = linked(spec, "plan.md", "# Plan\n\nThe first version.\n")
    reviewed(spec, plan_report(*THREE, inputs={"plan.md": identity(path)}))

    assert "the review read" in refused(repo, spec, [fix("PR-001", cited, identity(path))])
    assert files(spec) == []

    path.write_text("# Plan\n\nThe second version.\n")
    record(repo, spec, [fix("PR-001", cited, identity(path))])
    assert entries(spec)["PR-001"]["disposition"] == "applied"


@pytest.mark.parametrize("cited", ["test-plan.md", "versions/test-plan.md"])
@pytest.mark.parametrize("review, name", [("plan-review", "PR-001"), ("testing-review", "TR-001")])
def test_a_linked_test_plan_needs_a_changed_planned_part_to_be_the_fix(
    review: str, name: str, cited: str, repo: Path, spec: Path,
) -> None:
    """C74. The same for the test plan. wfctl also took the whole file's
    identity, which a new assessment changes with nothing fixed."""
    path = linked(spec, "test-plan.md", TEST_PLAN.format(cases="C1", assessment="gaps"))
    inputs = {"test-plan.md (planned part)": planned_part(spec)}
    reviewed(spec, plan_report(*THREE, inputs=inputs) if review == "plan-review"
             else tr_report(("TR-001", "MAJOR", "open"), inputs=inputs), review)

    assert "the review read" in refused(repo, spec, [fix(name, cited, planned_part(spec))], review)
    path.write_text(TEST_PLAN.format(cases="C1", assessment="none"))
    assert "the review read" in refused(repo, spec, [fix(name, cited, planned_part(spec))], review)
    assert "current identity" in refused(repo, spec, [fix(name, cited, identity(path))], review)
    assert files(spec) == []

    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="none"))
    record(repo, spec, [fix(name, cited, planned_part(spec))], review)
    assert entries(spec, 1, review)[name]["disposition"] == "applied"


@pytest.mark.parametrize("listed", ["plan.md", "versions/plan.md"])
@pytest.mark.parametrize("cited", ["plan.md", "versions/plan.md"])
def test_a_link_and_its_file_share_the_row_a_report_gives_either(
    listed: str, cited: str, repo: Path, spec: Path,
) -> None:
    """C74. A testing report doesn't have to list `plan.md`, so a missing row
    isn't refused there. The row for the file it links to has to count."""
    path = linked(spec, "plan.md", "# Plan\n\nThe first version.\n")
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open"), inputs={listed: identity(path)}), "testing-review")

    assert "the review read" in refused(
        repo, spec, [fix("TR-001", cited, identity(path))], "testing-review")


def test_a_linked_plan_leaves_the_check_on_other_files_alone(repo: Path, spec: Path) -> None:
    """C74. The other outcome: a file the review listed still needs a change, and
    one it didn't list can still be one the fix added."""
    path = linked(spec, "plan.md", "# Plan\n\nThe first version.\n")
    for name in ("research.md", "added.md"):
        (spec / name).write_text(f"# {name}\n")
    research, added = identity(spec / "research.md"), identity(spec / "added.md")
    reviewed(spec, plan_report(*THREE, inputs={"plan.md": identity(path), "research.md": research}))

    assert "the review read" in refused(repo, spec, [fix("PR-001", "research.md", research)])

    record(repo, spec, [fix("PR-001", "added.md", added)])
    assert entries(spec)["PR-001"]["disposition"] == "applied"


def test_a_plan_review_that_lists_no_test_plan_cant_show_its_fix(repo: Path, spec: Path) -> None:
    """C69. Only the plan review's own row shows which test plan it read."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, tr_report(inputs={"test-plan.md (planned part)": "a" * 40}), "testing-review")
    reviewed(spec, plan_report(*THREE))

    said = refused(repo, spec, [fix("PR-001", "test-plan.md", planned_part(spec))])

    assert "no row in plan-review.md" in said


def test_a_testing_finding_cant_use_the_plan_reviews_absent_row(repo: Path, spec: Path) -> None:
    """C69. The testing review read a test plan, whatever an earlier plan review
    found, so a report with no row for it can't show a change."""
    (spec / "test-plan.md").write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": "absent"}))
    reviewed(spec, tr_report(("TR-001", "MAJOR", "open")), "testing-review")

    assert "can't tell whether test-plan.md changed" in refused(
        repo, spec, [fix("TR-001", "test-plan.md", planned_part(spec))], "testing-review")


def test_a_stored_test_plan_fix_survives_the_next_testing_review(repo: Path, spec: Path) -> None:
    """C55. The testing reviewer reads the fixed plan and lists its identity
    before the plan review's round is recorded again. wfctl then refused the
    whole table, saying the fix showed no change."""
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": planned_part(spec)}))
    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="gaps"))
    fixed = fix("PR-001", "test-plan.md", planned_part(spec))
    record(repo, spec, [fixed])
    reviewed(spec, tr_report(inputs={"test-plan.md (planned part)": planned_part(spec)}), "testing-review")

    record(repo, spec, [fixed, {**fixed, "id": "PR-003"}])

    found = entries(spec)
    assert found["PR-001"]["evidence"] == found["PR-003"]["evidence"] == fixed["evidence"]


@pytest.mark.parametrize("by_commit", [False, True], ids=["rejected", "fixed by a commit"])
def test_an_identity_stored_unchecked_doesnt_show_a_fix(repo: Path, spec: Path, by_commit: bool) -> None:
    """C58. wfctl checks an identity only on a fix with no commit. Any other
    decision can store the identity the review read, and recording the finding
    again as fixed then passed with the file unchanged."""
    read = review_of_plan(spec, *THREE)
    unchanged = fix("PR-001", "plan.md", read)
    first = ({**unchanged, "commits": [commit(repo, "a fix")]} if by_commit
             else {**unchanged, "disposition": "rejected"})
    record(repo, spec, [first])
    before = entries(spec)["PR-001"]

    assert "the review read" in refused(repo, spec, [unchanged])
    assert entries(spec)["PR-001"] == before


def test_a_withheld_fix_recorded_again_says_to_leave_it_out(
    repo: Path, spec: Path, tmp_path: Path,
) -> None:
    """C59. wfctl doesn't keep a security fix's identity, so once the file
    changes again it can't match the one given before. The refusal gave no way
    to record the rest of the table."""
    withheld_off(tmp_path, repo)
    path = spec / "test-plan.md"
    path.write_text(TEST_PLAN.format(cases="C1", assessment="gaps"))
    reviewed(spec, plan_report(*THREE, inputs={"test-plan.md (planned part)": planned_part(spec)}))
    path.write_text(TEST_PLAN.format(cases="C1 and C2", assessment="gaps"))
    fixed = fix("PR-001", "test-plan.md", planned_part(spec), security=True)
    record(repo, spec, [fixed])
    before = entries(spec)["PR-001"]
    record(repo, spec, [fixed])
    assert entries(spec)["PR-001"] == before
    path.write_text(TEST_PLAN.format(cases="C1 to C3", assessment="gaps"))
    way_out = "leave PR-001 out of the table"

    assert way_out in refused(repo, spec, [fixed, decided("PR-002")])
    assert "out of the table" not in refused(repo, spec, [{**fixed, "id": "PR-003"}])

    record(repo, spec, [decided("PR-002")])
    assert entries(spec)["PR-001"] == before
    assert entries(spec)["PR-002"]["disposition"] == "rejected"


def test_a_fix_to_a_file_no_row_names_needs_only_its_current_identity(repo: Path, spec: Path) -> None:
    """C43. A fix can add a file the review never read."""
    review_of_plan(spec)
    (spec / "contracts").mkdir()
    added = spec / "contracts" / "cli.md"
    added.write_text("# CLI\n")

    assert "current" in refused(repo, spec, [fix("PR-001", "contracts/cli.md", "b" * 40)])
    record(repo, spec, [fix("PR-001", "contracts/cli.md", identity(added))])

    assert entries(spec)["PR-001"]["evidence"]["ref"] == f"contracts/cli.md {identity(added)}"


def test_a_fix_nobody_can_trace_is_refused(repo: Path, spec: Path) -> None:
    """C33."""
    reviewed(spec, plan_report(*THREE))
    git(repo, "checkout", "-q", "-b", "elsewhere", "main")
    off_branch = commit(repo, "elsewhere")
    git(repo, "checkout", "-q", "637-x")

    assert "PR-001" in refused(repo, spec, [decided("PR-001", "applied")])
    assert "isn't on this branch" in refused(repo, spec, [decided("PR-001", "applied", commits=[off_branch])])
    assert "deferred needs evidence kind issue" in refused(repo, spec, [decided("PR-001", "deferred")])
    assert files(spec) == []


def test_a_fix_can_name_a_commit(repo: Path, spec: Path) -> None:
    """C34."""
    reviewed(spec, plan_report(*THREE))

    record(repo, spec, [decided("PR-001", "applied", commits=[sha_of(repo)[:10]])])

    assert entries(spec)["PR-001"]["commits"] == [sha_of(repo)]


# --- security findings ---------------------------------------------------------------


@pytest.mark.parametrize("setting", ["off", "branch", "unreadable"])
def test_a_security_findings_details_are_refused_until_the_trunk_opts_in(
    setting: str, tmp_path: Path, repo: Path, spec: Path,
) -> None:
    """C20."""
    if setting == "unreadable":
        push_to_main(tmp_path, repo, "wfctl.json", "{ nope")
    else:
        withheld_off(tmp_path, repo)
    if setting == "branch":
        commit(repo, "wfctl.json", json.dumps({"file_security_findings": True}))
    reviewed(spec, plan_report(*THREE))

    leaky = decided("PR-001", security=True, summary="the token leaks", rule="auth/token")
    said = refused(repo, spec, [leaky])

    assert all(name in said for name in ("summary", "evidence.ref", "rule"))
    record(repo, spec, [decided("PR-001", "applied", {"kind": "test"}, security=True, commits=[sha_of(repo)])])
    found = entries(spec)["PR-001"]
    assert found["withheld"] == WITHHELD and found["commit_count"] == 1 and "commits" not in found


def test_an_opted_in_trunk_stores_the_details(tmp_path: Path, repo: Path, spec: Path) -> None:
    """C20."""
    trunk_setting(tmp_path, repo, {"file_security_findings": True})
    reviewed(spec, plan_report(*THREE))

    record(repo, spec, [decided("PR-001", security=True, summary="the token leaks")])

    found = entries(spec)["PR-001"]
    assert found["summary"] == "the token leaks" and found["security"] is True and "withheld" not in found


def test_a_security_mark_holds_across_tables_and_rounds(tmp_path: Path, repo: Path, spec: Path) -> None:
    """C21."""
    withheld_off(tmp_path, repo)
    major = (("PR-002", "MAJOR", "open"), ("PR-003", "MINOR", "open"))
    rounds(repo, spec, major, tables=[[
        decided("PR-002", "unverified", {"kind": "test"}, security=True),
        decided("PR-003", summary="a name")]])

    assert "summary" in refused(repo, spec, [decided("PR-002", summary="now a detail")])
    record(repo, spec, [decided("PR-002", "unverified", {"kind": "test"})])
    assert entries(spec)["PR-002"]["security"] is True

    reviewed(spec, plan_report(*major))
    assert "summary" in refused(repo, spec, [decided("PR-002", summary="now a detail")])
    record(repo, spec, [decided("PR-003", "unverified", {"kind": "test"}, vulnerability="confirmed")])

    assert entries(spec, 2)["PR-002"]["withheld"] == WITHHELD
    assert "summary" not in entries(spec, 1)["PR-003"] and "ref" not in entries(spec, 1)["PR-003"]["evidence"]


def test_a_mark_reaches_a_decision_this_round_already_stored(tmp_path: Path, repo: Path, spec: Path) -> None:
    """C21. The linked finding's details were stored before the mark."""
    withheld_off(tmp_path, repo)
    reviewed(spec, plan_report(*THREE))
    record(repo, spec, [decided("PR-001", summary="a detail", same_as="PR-002")])

    record(repo, spec, [decided("PR-002", "unverified", {"kind": "test"}, security=True)])

    found = entries(spec)["PR-001"]
    assert "summary" not in found and "ref" not in found["evidence"] and found["withheld"] == WITHHELD


def test_a_plan_fix_to_a_security_finding_stores_only_its_kind(
    tmp_path: Path, repo: Path, spec: Path,
) -> None:
    """C42. Refused with its ref and refused without one, it couldn't be
    recorded at all."""
    withheld_off(tmp_path, repo)
    before = review_of_plan(spec)
    (spec / "plan.md").write_text("second\n")

    assert "the review read" in refused(repo, spec, [fix("PR-001", "plan.md", before, security=True)])
    assert "current" in refused(repo, spec, [fix("PR-001", "plan.md", "c" * 40, security=True)])
    record(repo, spec, [fix("PR-001", "plan.md", identity(spec / "plan.md"), security=True)])

    found = entries(spec)["PR-001"]
    assert found["disposition"] == "applied" and found["evidence"] == {"kind": "doc"}
    assert found["withheld"] == WITHHELD
    (spec / "plan.md").write_text("third\n")
    record(repo, spec, [decided("PR-002")])
    assert entries(spec)["PR-001"] == found


# --- the command ----------------------------------------------------------------------


def command(repo: Path, monkeypatch: pytest.MonkeyPatch, *args: str, table: object = ()) -> tuple[int, str]:
    monkeypatch.chdir(repo)
    path = repo.parent / "command-table.json"
    path.write_text(json.dumps(list(table) if isinstance(table, tuple) else table))
    result = runner.invoke(app, ["review", "findings", *args, "--file", str(path)])
    return result.exit_code, result.output


def test_the_command_records_a_round_and_says_what_is_undecided(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C6."""
    reviewed(spec, plan_report(*THREE))

    code, said = command(repo, monkeypatch, "--report", "plan-review", table=[decided("PR-001")])

    assert code == 0, said
    assert "✓ recorded 3 findings for plan-review round 001, 2 undecided" in said
    assert "001.json" in said and entries(spec)["PR-001"]["disposition"] == "rejected"


@pytest.mark.parametrize("args, said", [
    (("code", "--report", "plan-review"), "not both"),
    ((), "--report"),
    (("--report", "plan-review", "--run", "1"), "--run"),
    (("--report", "code"), "testing-review"),
], ids=["both", "neither", "a run", "another name"])
def test_the_command_takes_a_group_or_a_report(
    args: tuple[str, ...], said: str, repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C6."""
    reviewed(spec, plan_report(*THREE))

    code, output = command(repo, monkeypatch, *args)

    assert code == 1 and "✗" in output and said in output
    assert files(spec) == []


def test_the_command_names_every_problem_and_writes_nothing(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C38."""
    code, said = command(repo, monkeypatch, "--report", "plan-review")
    assert code == 1 and said.count("✗") == 1 and "plan-review.md" in said

    reviewed(spec, plan_report(*THREE).replace("- Status: open\n", ""))
    code, said = command(repo, monkeypatch, "--report", "plan-review")

    assert code == 1 and said.count("✗") >= 3 and files(spec) == []
