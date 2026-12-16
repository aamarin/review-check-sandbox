"""`wfctl review hold`, which keeps a security finding the project wouldn't let
wfctl file (#1175).

Until now the details went only into the conversation, and were gone with it.
`tests/test_private_folder.py` covers where the command refuses to write.
"""
from __future__ import annotations

import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.state_repo import Env, files_at, make_env
from wfctl.cli import app

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def hold(title: str, details: str) -> Result:
    return CliRunner().invoke(app, ["review", "hold", "--title", title], input=details)


def held(env: Env) -> list[Path]:
    return sorted((env.private / "held-findings").glob("*"))


def test_a_held_finding_is_saved_where_only_the_user_can_read_it(env: Env) -> None:
    """(C25)"""
    result = hold("A token is logged", "The client prints its token.\n")

    assert result.exit_code == 0, result.output
    [path] = held(env)
    assert path.name.startswith("001-") and path.suffix == ".md"
    assert result.output == f"✓ held finding {path.stem}: {path}\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = path.read_text()
    assert "A token is logged" in text and "The client prints its token." in text


def test_a_second_finding_doesnt_replace_the_first(env: Env) -> None:
    """The same title twice is two findings until a person says otherwise
    (C25)."""
    assert hold("A token is logged", "first\n").exit_code == 0
    [first] = held(env)
    before = first.read_bytes()

    assert hold("A token is logged", "second\n").exit_code == 0

    assert [p.name[:4] for p in held(env)] == ["001-", "002-"]
    assert first.read_bytes() == before


@pytest.mark.parametrize(("title", "details", "says"), [
    ("", "details\n", "title"), ("  ", "details\n", "title"),
    ("A token is logged", "", "details"), ("A token is logged", " \n", "details"),
])
def test_a_finding_with_nothing_in_it_isnt_saved(
    env: Env, title: str, details: str, says: str,
) -> None:
    """A pipe that failed sends empty input, and a saved file would read as a
    finding that's safe (C36)."""
    result = hold(title, details)

    assert result.exit_code == 1, result.output
    assert result.output.startswith("✗ ") and says in result.output
    assert held(env) == []


def test_two_machines_first_findings_have_different_names(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both are number 001 on their own machine. With one name, the second
    would be lost once reports can sync (C54)."""
    assert hold("One", "from the first machine\n").exit_code == 0
    [first] = held(env)

    monkeypatch.setenv("XDG_STATE_HOME", str(env.tmp / "other-machine"))
    assert hold("Two", "from the second machine\n").exit_code == 0
    [second] = held(env)

    assert first.name.startswith("001-") and second.name.startswith("001-")
    assert first.name != second.name


def test_a_held_finding_stays_when_the_project_allows_sync(env: Env) -> None:
    """A held finding is one the project doesn't let wfctl publish (C54)."""
    env.sync()
    assert hold("One", "details\n").exit_code == 0
    handoff = env.handoff()

    stored = env.store()

    assert stored.code == 1 and "review reports stayed on this machine" in stored.text
    there = files_at(env.remote)
    assert handoff in there and not [f for f in there if "held-findings" in f]
