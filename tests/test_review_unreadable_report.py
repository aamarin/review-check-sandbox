"""A report wfctl can't read at the round cap keeps the maintainer's stop (#1232).

`last_run_blocker` read the report without catching the OS error, so `wfctl
status --json` printed no payload, and `wfctl review start` broke off before
its remedy.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._review_rounds import capped_under_auto_approve, review_cwd, run, state_of


def break_reports(tmp_path: Path) -> list[Path]:
    """Take read access from the reports of the security group's last run."""
    reports = sorted(tmp_path.rglob("security/runs/004/s*.md"))
    for report in reports:
        report.chmod(0)
    return reports


def test_an_unreadable_report_at_the_cap_still_asks_the_maintainer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = review_cwd(tmp_path, monkeypatch)
    capped_under_auto_approve(tmp_path, repo, monkeypatch)
    state = state_of(tmp_path)
    reports = break_reports(tmp_path)
    assert reports
    before = sorted(p for p in state.rglob("*sign-off*"))

    status = run("status", "--json")
    started = run("review", "start", "security")

    for report in reports:
        report.chmod(0o600)
    assert status.exit_code == 0, status.output
    payload = json.loads(status.output)
    assert payload["attention"]["step"] == "review"
    assert started.exit_code == 1, started.output
    assert "wfctl review sign-off" in started.output
    assert "Traceback" not in started.output
    assert sorted(p for p in state.rglob("*sign-off*")) == before


def test_an_unsearchable_report_folder_at_the_cap_still_asks_the_maintainer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding the report raises before reading it does, when its folder can't
    be searched."""
    repo = review_cwd(tmp_path, monkeypatch)
    capped_under_auto_approve(tmp_path, repo, monkeypatch)
    folders = sorted({report.parent for report in tmp_path.rglob("security/runs/004/s*.md")})
    assert folders
    for folder in folders:
        folder.chmod(0o600)

    status = run("status", "--json")
    for folder in folders:
        folder.chmod(0o700)

    assert status.exit_code == 0, status.output
    assert json.loads(status.output)["attention"]["step"] == "review"


@pytest.mark.parametrize("command", ["check", "relay"])
def test_an_unsearchable_report_folder_is_said_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    """Both commands look a report up before reading or writing it."""
    repo = review_cwd(tmp_path, monkeypatch)
    capped_under_auto_approve(tmp_path, repo, monkeypatch)
    source = tmp_path / "report.md"
    source.write_text("Verdict: Approve\n")
    args = {
        "check": ["review", "check", "security"],
        "relay": ["relay", "s1", "--reason", "write denied", "--from", str(source)],
    }[command]
    folders = sorted({report.parent for report in tmp_path.rglob("security/runs/004/s*.md")})
    assert folders
    for folder in folders:
        folder.chmod(0o600)

    result = run(*args)
    for folder in folders:
        folder.chmod(0o700)

    assert not isinstance(result.exception, OSError), result.output
    assert "can't read" in result.output
