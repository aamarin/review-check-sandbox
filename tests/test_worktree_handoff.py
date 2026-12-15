"""`state-dir --branch` resolves a branch that is not checked out, and the
`worktree-handoff` skill's own copy of that invocation still runs.

The flag exists for one caller: a session writing a handoff into the state dir
of a branch it has never been on. If the skill's prose drifts from
the flag it names, the handoff ends in the wrong directory rather than with an
error.
"""
import re
import shlex
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import git_repo
from wfctl import _review_gate
from wfctl.cli import app

runner = CliRunner()

_SKILL = (
    Path(str(files("wfctl"))) / "agents" / "skills" / "worktree-handoff" / "SKILL.md"
)


def _wfctl_binary() -> str | None:
    """Resolved beside this interpreter first. A bare `wfctl` takes whatever wins
    the PATH race, so a developer with an older `uv tool install wfctl` ahead of
    the venv would see these tests blame the code for a stale binary."""
    return shutil.which("wfctl", path=str(Path(sys.executable).parent)) or shutil.which(
        "wfctl"
    )


@pytest.fixture
def xdg_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose state resolves through XDG, the default."""
    repo = git_repo(tmp_path / "repo")
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("WFCTL_BRANCH", "100-active")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo))
    return repo


def test_branch_resolves_a_branch_that_is_not_checked_out(xdg_repo: Path) -> None:
    """The whole point: the child branch does not exist yet at handoff time."""
    active = runner.invoke(app, ["state-dir"])
    other = runner.invoke(app, ["state-dir", "--branch", "200-never-created"])
    assert other.exit_code == 0
    assert other.stdout.strip() != active.stdout.strip()
    assert Path(other.stdout.strip()).name == "200-never-created"
    assert Path(other.stdout.strip()).is_dir()


def test_a_shared_folder_still_answers_for_the_active_branch(
    xdg_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--branch "$(git branch --show-current)"` has to print what the command
    prints with no flag. `test_shared_state_folder.py` covers another branch."""
    shared = tmp_path / "shared"
    monkeypatch.setenv("WFCTL_STATE_DIR", str(shared))
    result = runner.invoke(app, ["state-dir", "--branch", "100-active"])
    assert result.exit_code == 0
    assert result.stdout.strip() == str(shared / "repo" / "100-active")


def test_a_branch_name_git_would_reject_does_not_become_a_path(
    xdg_repo: Path
) -> None:
    """The name arrives as an argument, not from git, and is about to be a path
    component. `..` would resolve outside the project's state dir entirely."""
    result = runner.invoke(app, ["state-dir", "--branch", "../../escaped"])
    assert result.exit_code == 1
    assert "not a valid branch name" in result.output


def test_a_name_git_allows_but_an_argv_parser_would_not_is_refused(
    xdg_repo: Path
) -> None:
    """`git check-ref-format refs/heads/-x` exits 0 — a leading dash is a legal
    ref. It is not a legal argument: the caller's next line is `wm add <branch>`,
    where `-x` parses as flags. git's parser is the authority on refs, not on
    what is safe to pass along."""
    result = runner.invoke(app, ["state-dir", "--branch=-x"])
    assert result.exit_code == 1
    assert "not a valid branch name" in result.output


def test_a_refusal_never_reaches_stdout(xdg_repo: Path, monkeypatch) -> None:
    """stdout is this command's entire contract — `cd "$(wfctl state-dir)"`, and
    the handoff writer, which copies to the path `wfctl state-dir --branch X`
    prints. A refusal printed to stdout becomes that path, so the error text
    turns into a destination instead of stopping the write."""
    wfctl = _wfctl_binary()
    if wfctl is None:
        pytest.skip("wfctl is not installed in this environment")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(xdg_repo / "pinned"))
    for bad in (["--branch=-x"], ["--branch", "../escaped"]):
        out = subprocess.run(
            [wfctl, "state-dir", *bad], capture_output=True, text=True, cwd=xdg_repo
        )
        assert out.returncode == 1
        assert out.stdout.strip() == "", f"{bad} leaked a refusal onto stdout"
        assert out.stderr.strip()


def test_the_skill_runs_the_command_it_tells_the_agent_to_run(
    xdg_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The skill spells `wfctl state-dir --branch <branch>` into a shell block.
    A renamed flag leaves the prose passing every other test in this suite and
    failing only in the worktree of whoever followed it."""
    invocations = re.findall(r"wfctl state-dir [^\n\"')]*", _SKILL.read_text())
    assert invocations, "skill no longer names the command it depends on"
    wfctl = _wfctl_binary()
    if wfctl is None:
        pytest.skip("wfctl is not installed in this environment")
    for inv in invocations:
        cmd = [wfctl, *inv.replace("<branch>", "200-derived-from-the-skill").split()[1:]]
        out = subprocess.run(cmd, capture_output=True, text=True, cwd=xdg_repo)
        assert out.returncode == 0, out.stderr
        assert Path(out.stdout.strip()).name == "200-derived-from-the-skill"


@pytest.mark.skipif(shutil.which("mktemp") is None, reason="mktemp is not installed")
def test_the_skill_creates_its_handoff_file_with_a_template_gnu_accepts(
    tmp_path: Path,
) -> None:
    """GNU `mktemp -t` takes a template, not a prefix, and exits 1 with no file
    on a name without X's, so an agent on Linux following Step 3 had no file to
    fill. BSD and macOS accept the same template, so one line serves both."""
    lines = re.findall(r"^mktemp .*$", _SKILL.read_text(), re.M)
    assert lines, "skill no longer creates the handoff file with mktemp"
    for line in lines:
        out = subprocess.run(
            line.split(), capture_output=True, text=True, env={"TMPDIR": str(tmp_path)}
        )
        assert out.returncode == 0, out.stderr
        assert Path(out.stdout.strip()).is_file()


@pytest.mark.parametrize("branch", ["200-literal", "$B", '"$branch"'])
def test_the_worktree_guard_lets_every_command_in_the_skill_through(branch: str) -> None:
    """An agent creating several worktrees in a loop puts the branch in a
    variable. With `wfctl state-dir --branch $B` inside a `$(…)`, the guard
    refused the skill's copy as all three person-only commands, and the
    handoff never reached the state dir (#937). The skill now resolves the
    path in its own command and copies to the path it printed, so each block
    has to pass the guard whatever the branch is spelled as."""
    blocks = re.findall(r"```bash\n(.*?)```", _SKILL.read_text(), re.S)
    assert blocks, "skill no longer shows the commands it tells the agent to run"
    for block in blocks:
        command = block.replace("<branch>", branch)
        command = re.sub(r"<[^>\n]+>", "/home/u/.local/state/wfctl/repo/200-x", command)
        refused, _ = _review_gate.read(command)
        assert refused == [], f"guard refuses the skill's command:\n{command}"


def test_a_path_with_a_space_stays_one_argument_in_every_command() -> None:
    """`wfctl state-dir` prints whatever `XDG_STATE_HOME` or the home directory
    holds, spaces included, and `mktemp` does the same with `TMPDIR`. With the
    placeholders unquoted, `cp` read such a path as two arguments and exited 1,
    so the handoff never reached the state dir. The inline form this skill
    replaced quoted both paths, so splitting it into separate commands must
    not lose that."""
    paths = {
        "<handoff file>": "/tmp/my dir/handoff.Ab12Cd",
        "<state dir>": "/home/u/state files/wfctl/repo/200-x",
    }
    blocks = re.findall(r"```bash\n(.*?)```", _SKILL.read_text(), re.S)
    lines = [ln for b in blocks for ln in b.splitlines() if any(p in ln for p in paths)]
    assert lines, "skill no longer writes a path placeholder in its commands"
    for line in lines:
        command = line.replace("<branch>", "200-x")
        for placeholder, path in paths.items():
            command = command.replace(placeholder, path)
        words = shlex.split(command)
        for placeholder, path in paths.items():
            if placeholder in line:
                assert any(w.startswith(path) for w in words), (
                    f"{placeholder} splits into several arguments in: {line}"
                )
