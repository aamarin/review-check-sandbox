"""`wfctl store state` and the removal hook leave review reports on the machine
unless the project allows them to sync (#1175).

A fake `gh` on `PATH` writes a file when it's called, so a test that runs the
command can tell whether wfctl asked GitHub.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.state_repo import BRANCH, Env, files_at, make_env, run
from tests.test_review import git

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def review_files(files: set[str]) -> set[str]:
    """The files under a run folder, without the record of commits and counts."""
    return {f for f in files if "/runs/" in f and not f.endswith("/run.json")}


def test_a_store_pushes_the_handoff_and_no_report(env: Env) -> None:
    """User Story 1. A user whose state repository is public published every
    security finding a review raised, with no setting to stop it (C7)."""
    env.review()
    env.handoff()

    stored = run("store", "state")

    assert stored.exit_code == 0, stored.output
    files = files_at(env.remote)
    assert f"work/{BRANCH}/session-summary.md" in files
    assert review_files(files) == set()
    assert "review report" not in stored.output
    assert not env.asked_github


def test_a_worktree_removal_pushes_the_state_and_no_report(env: Env, tmp_path: Path) -> None:
    """The hook stores with no command typed, so nobody would see a report
    leave (C8)."""
    env.review()
    env.handoff()
    git(env.repo, "push", "-q", "origin", BRANCH)
    git(env.repo, "checkout", "-q", "main")
    worktree = tmp_path / "wt" / BRANCH
    git(env.repo, "worktree", "add", "-q", str(worktree), BRANCH)

    removed = run("hook", "worktree-remove", str(worktree), BRANCH)

    assert removed.exit_code == 0, removed.output
    files = files_at(env.remote)
    assert f"work/{BRANCH}/session-summary.md" in files
    assert review_files(files) == set()
    assert "review report" not in removed.output
    assert not env.asked_github


def test_a_store_with_no_reports_never_asks_github(env: Env) -> None:
    """SC-003. Most stores have nothing to ask about, and the call costs a
    network round trip (C18)."""
    env.handoff()

    assert run("store", "state").exit_code == 0

    assert not env.asked_github
