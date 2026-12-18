"""A start that fails partway keeps its round through a rename (#1272, case 2).

`review start` counts a round on the issue before it saves the run. A start that
stopped between the two left the round only in that issue's folder, so renaming
the branch to another issue read it as never used and gave it back.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.test_review_agent_sign_off import fix, sign, terminal  # noqa: F401
from tests.test_review_rename import NEW, OLD, git, grant, repo, run, start_rounds  # noqa: F401
from wfctl import _review
from wfctl.cli import app
from wfctl.core import _paths


pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture(params=["default", "shared"])
def layout(
    request: pytest.FixtureRequest, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> str:
    if request.param == "shared":
        monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    return str(request.param)


def interrupted_start(monkeypatch: pytest.MonkeyPatch, at: str) -> None:
    """One `review start` that fails at `at`, after or before its round counts."""
    from wfctl.evidence import _deliveries

    write = _review.write_atomic

    def stop(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    def stop_on(name: str) -> Any:
        def guarded(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path.name == name:
                stop()
            return write(path, *args, **kwargs)
        return guarded

    with monkeypatch.context() as patch:
        if at == "run-folder":
            patch.setattr(_review, "latest_run", stop)
        else:
            patch.setattr(_review, "write_atomic", stop_on(at))
            patch.setattr(_deliveries, "write_atomic", stop_on(at))
        assert run("review", "start", "security").exit_code != 0


@pytest.mark.parametrize("at", ["run-folder", "run.json"])
def test_a_rename_keeps_an_interrupted_round(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch, at: str,  # noqa: F811
) -> None:
    interrupted_start(monkeypatch, at)
    git(repo, "branch", "-m", NEW)

    assert "round 2 of 4" in run("review", "start", "security").output


@pytest.mark.parametrize("at", ["run-folder", "run.json"])
def test_an_interrupted_round_and_a_finished_one_each_count_once(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch, at: str,  # noqa: F811
) -> None:
    start_rounds(1)
    interrupted_start(monkeypatch, at)
    git(repo, "branch", "-m", NEW)

    assert "round 3 of 4" in run("review", "start", "security").output


def test_a_round_with_no_saved_owner_does_not_hide_an_interrupted_one(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """An older wfctl saved no branch name in a shared folder's rounds."""
    start_rounds(1)
    for named in _paths.resolve_round_dir(repo, OLD).glob("rounds/security/001/round.json"):
        named.unlink()
    interrupted_start(monkeypatch, "run-folder")
    git(repo, "branch", "-m", NEW)

    assert "round 3 of 4" in run("review", "start", "security").output


def test_a_rename_is_charged_for_its_own_rounds_only(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Another branch on the same issue has rounds in the same folder."""
    git(repo, "checkout", "-q", "-b", "626-other")
    start_rounds(2)
    git(repo, "checkout", "-q", OLD)
    interrupted_start(monkeypatch, "run-folder")
    git(repo, "branch", "-m", NEW)

    assert "round 2 of 4" in run("review", "start", "security").output


def test_a_start_that_cannot_save_its_owner_uses_no_round(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """A round is counted and named in one step, so none is counted unnamed."""
    interrupted_start(monkeypatch, "round.json")

    assert "round 1 of 4" in run("review", "start", "security").output


def test_start_status_and_both_sign_offs_agree_on_an_interrupted_round(
    repo: Path, layout: str, monkeypatch: pytest.MonkeyPatch, terminal: None,  # noqa: F811
) -> None:
    start_rounds(3)
    interrupted_start(monkeypatch, "run-folder")
    git(repo, "branch", "-m", NEW)
    grant(repo, NEW)

    refused = run("review", "start", "security")
    assert refused.exit_code == 1, refused.output
    assert "4 of 4 rounds" in refused.output

    tip = fix(repo)
    assert sign(tip).exit_code == 1  # type: ignore[attr-defined]
    found = _review.pending_at_head(repo, NEW, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open

    signed = CliRunner().invoke(app, ["review", "sign-off", "--head", tip], input=f"{tip[:7]}\n")
    assert signed.exit_code == 0, signed.output
    record = json.loads(
        (_paths.resolve_agent_dir(repo, NEW) / "reviews" / "sign-off.json").read_text()
    )
    assert record["earlier"][OLD]["security"] == 4
    fix(repo)
    assert "round 1 of 4" in run("review", "start", "security").output


def test_a_shared_folder_at_the_default_place_still_counts_without_the_variable(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """A round that names a branch and no delivery isn't a sign of a lost record."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(_paths.resolve_agent_dir(repo, OLD).parent.parent))
    start_rounds(1)
    monkeypatch.delenv("WFCTL_STATE_DIR")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert "round 2 of 4" in result.output
