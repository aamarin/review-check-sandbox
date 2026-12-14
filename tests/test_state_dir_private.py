"""`state-dir --private` prints the folder an unfixed security finding's
details go in, outside the state repository (`private-findings-stay-local`).

The skill writes there and `wfctl store state` refuses a repository that
contains it, so both read the location from the one function this command
prints.
"""
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo
from wfctl import core
from wfctl.cli import app

runner = CliRunner()


@pytest.fixture
def xdg_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = git_repo(tmp_path / "repo")
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("WFCTL_BRANCH", "100-active")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo))
    return repo


def test_the_private_folder_sits_outside_the_state_dir_and_only_the_user_can_read_it(
    xdg_repo: Path, tmp_path: Path,
) -> None:
    """I1. The state dir is a repository the store pushes, so a finding kept
    anywhere under it can reach a public upstream. The private folder is a
    sibling of wfctl's state folder, and on a shared machine nobody else can
    list it."""
    result = runner.invoke(app, ["state-dir", "--private"])

    assert result.exit_code == 0, result.output
    path = Path(result.stdout.strip())
    root = tmp_path / "state" / "wfctl-private"
    assert path == root / core.project_name(xdg_repo) / "100-active"
    assert path.is_dir()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    state_dir = Path(runner.invoke(app, ["state-dir"]).stdout.strip())
    assert not path.is_relative_to(state_dir)


def test_each_branch_gets_its_own_private_folder_when_the_state_dir_is_pinned(
    xdg_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I2. With `WFCTL_STATE_DIR` set, every branch shares one state dir, and
    the first version wrote every branch's findings to one file there, so one
    branch could delete another's entry, the only copy (code run 009). The pin
    names the state dir, not the private folder, so `--branch` still answers."""
    pinned = tmp_path / "pinned"
    monkeypatch.setenv("WFCTL_STATE_DIR", str(pinned))

    mine = runner.invoke(app, ["state-dir", "--private"])
    other = runner.invoke(app, ["state-dir", "--private", "--branch", "200-other"])

    assert mine.exit_code == 0, mine.output
    assert other.exit_code == 0, other.output
    mine_path, other_path = Path(mine.stdout.strip()), Path(other.stdout.strip())
    assert mine_path.name == "100-active"
    assert other_path.name == "200-other"
    assert not mine_path.is_relative_to(pinned)
    assert not other_path.is_relative_to(pinned)


def test_a_branch_name_git_would_reject_is_refused_for_the_private_folder(
    xdg_repo: Path,
) -> None:
    """The name becomes a path component, and `..` would put the private file
    somewhere the store doesn't check."""
    result = runner.invoke(app, ["state-dir", "--private", "--branch", "../../escaped"])

    assert result.exit_code == 1
    assert "not a valid branch name" in result.output
