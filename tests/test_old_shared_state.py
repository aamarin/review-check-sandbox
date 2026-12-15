"""State an older wfctl left at the top of a shared `WFCTL_STATE_DIR` (#1212).

Every branch once wrote there, and most of those files name no branch, so wfctl
can't tell whose they are. They grant nothing and never change. Their review
rounds do count, as the lowest count any issue starts from, so that an upgrade
doesn't give back rounds already used (`state-folder-per-branch`).
"""
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from tests.conftest import BRANCH_ID
from wfctl import _review
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

LAYOUTS = ["tally", "runs", "both"]


def old_tally(folder: Path, group: str, count: int) -> None:
    for n in range(1, count + 1):
        (folder / "rounds" / group / f"{n:03d}").mkdir(parents=True)


def old_runs(folder: Path, group: str, count: int) -> None:
    for n in range(1, count + 1):
        run = folder / "reviews" / group / "runs" / f"{n:03d}"
        run.mkdir(parents=True)
        (run / "run.json").write_text(json.dumps({
            "group": group, "run": n, "head": "a" * 40, "commits": [],
            "reviewers": [], "started_at": "2026-01-01T00:00:00Z", "completed_at": None,
        }))


def old_rounds(folder: Path, count: int, layout: str, group: str = "code") -> Path:
    """Leave `count` old rounds, and return the folder that holds them. With
    both layouts present, the runs hold one fewer, so the tally's count applies."""
    if layout in ("tally", "both"):
        old_tally(folder, group, count)
    if layout == "runs":
        old_runs(folder, group, count)
        return folder / "reviews" / group / "runs"
    if layout == "both":
        old_runs(folder, group, max(0, count - 1))
    return folder / "rounds" / group


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("count", [0, 3, 4, 5])
def test_old_rounds_are_the_lowest_count_an_issue_starts_from(
    shared_worktrees: types.SimpleNamespace, count: int, layout: str,
) -> None:
    """C9. Moving to a folder for each branch would otherwise start every issue
    at 0, whatever it had used."""
    old_rounds(shared_worktrees.folder, count, layout)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    if count < 4:
        assert result.exit_code == 0, result.output
        assert f"round {count + 1} of 4" in result.output
    else:
        assert result.exit_code == 1, result.output
        assert f"code has run {count} " in result.output


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_cap_names_the_folder_holding_the_old_rounds(
    shared_worktrees: types.SimpleNamespace, layout: str,
) -> None:
    """C10. The branch may have run no review, so a refusal that gives only the
    count looks like a bug to the user."""
    held = old_rounds(shared_worktrees.folder, 4, layout)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert (
        f"  4 of these rounds are from an older wfctl and name no branch: {held}"
        in result.output.splitlines()
    )


def test_run_numbers_continue_after_the_old_ones(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C19. A finding is filed under its run's number, so a second `code/1`
    would give two runs one name."""
    old_runs(shared_worktrees.folder, "code", 1)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "code run 002" in result.output


@pytest.mark.parametrize("largest", ["tally", "runs", "old"])
def test_start_and_status_count_the_same_rounds(
    shared_worktrees: types.SimpleNamespace, largest: str,
) -> None:
    """C26. If `start` and status counted differently, status would send an
    agent into a refusal."""
    shared = shared_worktrees
    root = shared.use("11-aaa")
    agent = _paths.resolve_agent_dir(root, "11-aaa")
    rounds = _paths.resolve_round_dir(root, "11-aaa")
    counts = {name: 4 if name == largest else 2 for name in ("tally", "runs", "old")}
    old_runs(agent, "code", counts["runs"])
    old_tally(rounds, "code", counts["tally"])
    for n in range(1, counts["old"] + 1):
        (shared.folder / "rounds" / "code" / f"{n:03d}").mkdir(parents=True, exist_ok=True)

    coverage = _review.pending_at_head(root, "11-aaa", for_status=True)
    refused = shared.run("11-aaa", "review", "start", "code")

    assert coverage.capped == ("code",)
    assert _review.rounds_in_window(agent, "code", BRANCH_ID, rounds) == 4
    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output
