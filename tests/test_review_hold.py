"""`wfctl review hold`, which keeps a security finding the project wouldn't let
wfctl file (#1175).

Until now the details went only into the conversation, and were gone with it.
`tests/test_private_folder.py` covers where the command refuses to write.
"""
from __future__ import annotations

import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.state_repo import BRANCH, PRIVATE, PROJECT, Env, files_at, make_env
from tests.test_review import git
from wfctl.cli import app
from wfctl.core import private_root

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


@pytest.mark.parametrize("fetched", [False, True])
def test_two_machines_first_findings_both_reach_the_remote(
    env: Env, monkeypatch: pytest.MonkeyPatch, fetched: bool,
) -> None:
    """Both are number 001 on their own machine. The store never replaces a
    report, so with one name the second finding would never be sent (C54)."""
    env.sync()
    other_home = env.tmp / "other-machine"

    def clone() -> Env:
        state = other_home / "wfctl"
        subprocess.run(["git", "clone", "-q", str(env.remote), str(state)], check=True)
        for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
            git(state, "config", key, val)
        return Env(env.tmp, env.repo, state, env.remote)

    other = None if fetched else clone()
    assert hold("One", "from the first machine\n").exit_code == 0
    stored = env.store(PRIVATE)
    assert stored.code == 0, stored.text

    other = other or clone()
    monkeypatch.setenv("XDG_STATE_HOME", str(other_home))
    assert private_root() == other_home / "wfctl-private"
    assert hold("Two", "from the second machine\n").exit_code == 0
    stored = other.store(PRIVATE)
    assert stored.code == 0, stored.text

    folder = f"{PROJECT}/{BRANCH}/held-findings/001-"
    sent = [f for f in files_at(env.remote) if f.startswith(folder)]
    texts = "".join(git(env.remote, "show", f"main:{f}") for f in sent)
    assert len(sent) == 2 and "first machine" in texts and "second machine" in texts
    shutil.rmtree(other_home)
