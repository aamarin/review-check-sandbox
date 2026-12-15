"""`wfctl status` reports an undecided MAJOR plan finding and holds nothing (#1182)."""
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_rounds import decided, plan_report
from wfctl._plan_review import identity
from wfctl.cli import app
from wfctl.evidence import _rounds

runner = CliRunner()
NAME = "plan findings decided"
OPEN = (("PR-001", "MAJOR", "fixed"), ("PR-002", "MAJOR", "open"), ("PR-003", "MINOR", "open"))


def payload() -> dict:
    return json.loads(runner.invoke(app, ["status", "--json"]).output)


def fact(found: dict | None = None) -> tuple[str, str]:
    facts = {f["name"]: f for f in (found or payload())["facts"]}
    return (facts[NAME]["value"], facts[NAME]["detail"]) if NAME in facts else ("missing", "")


def review(spec_dir: Path, *findings: tuple[str, str, str]) -> None:
    (spec_dir / "plan-review.md").write_text(
        plan_report(*findings, inputs={"plan.md": identity(spec_dir / "plan.md")}))


def decide(storyctl_dir: types.SimpleNamespace, *table: dict) -> None:
    path = storyctl_dir.repo_root.parent / "status-table.json"
    path.write_text(json.dumps(table))
    _rounds.record_round(storyctl_dir.repo_root, storyctl_dir.spec_dir, "plan-review", path)


def plan_step(found: dict) -> dict:
    return next(s for s in found["steps"] if s["name"] == "plan")


@pytest.fixture
def planned(storyctl_dir: types.SimpleNamespace) -> types.SimpleNamespace:
    storyctl_dir.stage_upstream_of("tasks")
    review(storyctl_dir.spec_dir, *OPEN)
    return storyctl_dir


def test_an_undecided_major_is_named_while_the_pass_reads_done(planned: types.SimpleNamespace) -> None:
    """C26. #1182's fifth criterion. A fixed finding needs no decision."""
    decide(planned)

    found = payload()

    assert plan_step(found)["state"] == "done"
    assert fact(found) == ("unmet", "1 open MAJOR finding has no disposition: PR-002")
    assert NAME in runner.invoke(app, ["status"]).output


def test_the_line_follows_the_report_and_its_round(planned: types.SimpleNamespace) -> None:
    """C27."""
    undecided = ("unmet", "1 open MAJOR finding has no disposition: PR-002")
    assert fact() == undecided

    decide(planned, decided("PR-002"))
    assert fact() == ("met", "every open MAJOR finding has a disposition")

    review(planned.spec_dir, *OPEN, ("PR-004", "MINOR", "open"))
    assert fact() == undecided

    round_file = planned.spec_dir / "findings" / "plan-review" / "001.json"
    round_file.write_text("{ nope")
    value, detail = fact()
    assert value == "unmet" and "001.json" in detail

    (planned.spec_dir / "plan-review.md").write_text("# Plan Review Report\n")
    value, detail = fact()
    assert value == "unmet" and "plan-review.md" in detail

    (planned.spec_dir / "plan-review.md").unlink()
    assert fact() == ("n/a", "no plan review report")


def test_the_line_reads_the_same_before_the_pass_is_done(planned: types.SimpleNamespace) -> None:
    """C27. `readiness-is-not-a-step-state`: no line is derived from a step."""
    review(planned.spec_dir, *OPEN, ("PR-004", "BLOCKER", "open"))

    found = payload()

    assert plan_step(found)["state"] != "done"
    assert fact(found) == ("unmet", "1 open MAJOR finding has no disposition: PR-002")


def test_a_branch_with_no_spec_folder_has_nothing_to_decide(storyctl_dir: types.SimpleNamespace) -> None:
    """C27."""
    storyctl_dir.spec_dir.rmdir()

    assert fact() == ("n/a", "no plan review report")


def test_an_undecided_major_holds_nothing(planned: types.SimpleNamespace) -> None:
    """C28. #100 decides whether it should."""
    undecided = payload()
    review(planned.spec_dir, OPEN[0])
    clean = payload()

    assert (undecided["steps"], undecided["next_command"], undecided["attention"]) == (
        clean["steps"], clean["next_command"], clean["attention"])
