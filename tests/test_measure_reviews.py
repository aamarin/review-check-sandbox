"""Why each review ran and what it found, as the measurement reads it."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_review import commit, git, review_repo
from wfctl.cli import app
from wfctl.core import resolve_agent_dir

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
