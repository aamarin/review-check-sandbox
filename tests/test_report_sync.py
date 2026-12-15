"""`wfctl store state` and the removal hook leave review reports on the machine
unless the project allows them to sync (#1175).

Each test builds a project with an `origin`, and a state repository at
`$XDG_STATE_HOME/wfctl` with a bare upstream. A fake `gh` on `PATH` writes a
file when it's called, so a test can tell whether wfctl asked GitHub.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import init_git
from tests.test_review import commit, git, report, review_repo
from wfctl.cli import app
from wfctl.core import private_dir

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "637-x"


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@dataclass(frozen=True)
class Env:
    tmp: Path
    repo: Path
    state: Path  # the state repository
    remote: Path

    @property
    def branch_state(self) -> Path:
        return self.state / self.repo.name / BRANCH

    @property
    def private(self) -> Path:
        return private_dir(self.repo, BRANCH)

    @property
    def asked_github(self) -> bool:
        return (self.tmp / "gh-called").exists()

    def upstream_files(self) -> set[str]:
        return set(git(self.remote, "ls-tree", "-r", "--name-only", "main").splitlines())

    def handoff(self, text: str = "handoff\n") -> None:
        self.branch_state.mkdir(parents=True, exist_ok=True)
        (self.branch_state / "session-summary.md").write_text(text)

    def review(self, group: str = "security") -> Path:
        """Run one complete review, and return the folder its reports are in."""
        started = run("review", "start", group)
        assert started.exit_code == 0, started.output
        line = next(x for x in started.output.splitlines() if x.startswith("reports: "))
        folder = Path(line.removeprefix("reports: "))
        for n in (1, 2, 3):
            (folder / f"{group[0]}{n}.md").write_text(report(git(self.repo, "rev-parse", "HEAD")))
        checked = run("review", "check", group)
        assert checked.exit_code == 0, checked.output
        return folder


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    repo = review_repo(tmp_path, monkeypatch)
    commit(repo, "change")
    remote = tmp_path / "state-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    state = init_git(tmp_path / "xdg" / "wfctl")
    git(state, "checkout", "-q", "-B", "main")
    (state / "README.md").write_text("state\n")
    git(state, "add", "-A")
    git(state, "commit", "-q", "-m", "init")
    git(state, "remote", "add", "origin", str(remote))
    git(state, "push", "-q", "-u", "origin", "main")
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(f"#!/bin/sh\ntouch '{tmp_path}/gh-called'\nexit 1\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{gh.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    return Env(tmp_path, repo, state, remote)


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
    files = env.upstream_files()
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
    files = env.upstream_files()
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
