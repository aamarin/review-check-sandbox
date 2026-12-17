"""The `/store-state` command, which has an agent run `wfctl store state` (#1262).

The command is text, so a wrong rule in it raises no error. An agent follows it
and tells the user their state is backed up when it isn't, or pushes a second
time after the host refused. These check that each rule is in the text that
ships. What an agent does with the text is shown by the walkthroughs recorded
in the feature's spec folder.

Each rule is its own case, so one missing rule can't hide behind another.
"""
from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path
from typing import get_args

import pytest
from typer.testing import CliRunner

from wfctl.arch import _records as _arch
from wfctl.cli import app
from wfctl.session import _state_store
from wfctl.session._state_store import StateStoreResult, report_line

# Through `files("wfctl")` rather than `install.BUNDLE_ROOT`, since conftest's
# autouse `bundle` fixture repoints that at a fake tree.
_PACKAGE = Path(str(files("wfctl")))
_COMMAND = _PACKAGE / "agents" / "commands" / "store-state.md"

_BASH_BLOCK = re.compile(r"^```bash\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_NEVER = r"(?:Don't|Do not|Never)"


def _bash_lines(text: str) -> list[str]:
    """Every command in the `bash` blocks, which is what an agent copies out and runs."""
    return [line for block in _BASH_BLOCK.findall(text) for line in block.splitlines() if line]


def _prose(text: str) -> str:
    """The body on one line, so where a sentence wraps doesn't decide a match."""
    return " ".join(text.split("---", 2)[2].split())


def _after_a_refusal() -> str:
    """The text from the first mention of a refusal on. A rule stated only for
    a failed store doesn't tell the agent what to do when the store never ran."""
    prose = _prose(_COMMAND.read_text())
    return prose[prose.index("host refuses"):]


@pytest.mark.parametrize("folder", [".agents/commands", ".claude/commands"])
def test_an_install_gives_both_hosts_a_command_that_only_stores(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, folder: str,
) -> None:
    """C1. Installed from the real bundle, because the agent reads the copy in
    its own project. A file the install leaves out is a command that doesn't exist."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _PACKAGE)
    result = CliRunner().invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    assert result.exit_code == 0, result.output

    installed = agent_dir.parent / folder / "store-state.md"
    assert _bash_lines(installed.read_text()) == ["wfctl store state"]


def test_the_command_runs_the_store_once_and_nothing_else() -> None:
    """C2. A second line in the block is a second push, or a commit made outside
    the checks wfctl runs on whose repository it is."""
    assert _bash_lines(_COMMAND.read_text()) == ["wfctl store state"]


@pytest.mark.parametrize("rule", [
    pytest.param(r"Repeat the output word for word", id="repeat the output"),
    pytest.param(r"Wait for (?:it|the store) to finish", id="wait for it"),
    pytest.param(rf"{_NEVER} run the store again", id="no retry"),
    pytest.param(r"Leave any step the output suggests to the user", id="leave a suggested step"),
    pytest.param(rf"{_NEVER} run [^.]*`git add`", id="no git add"),
    pytest.param(rf"{_NEVER} run [^.]*`git commit`", id="no git commit"),
    pytest.param(rf"{_NEVER} run [^.]*`git push`", id="no git push"),
])
def test_the_text_keeps_the_agent_to_one_store(rule: str) -> None:
    """C2. The Git rules match only a sentence that forbids the command, since
    text telling the agent to push by hand names `git push` too."""
    assert re.search(rule, _prose(_COMMAND.read_text()))


@pytest.mark.parametrize("rule", [
    pytest.param(r"[Tt]ell the user what the host said", id="report what it said"),
    pytest.param(r"the state isn't backed up", id="say it isn't backed up"),
    pytest.param(r"[Tt]hen stop", id="stop"),
    pytest.param(rf"{_NEVER} push another way", id="no other push"),
])
def test_a_refusal_is_reported_and_ends_the_command(rule: str) -> None:
    """C2. wfctl never starts when the host refuses, so there is no output to
    go by, and pushing another way would go around the only gate on the push."""
    assert re.search(rule, _after_a_refusal())


@pytest.mark.parametrize("rule", [
    pytest.param(
        r"starts with `✓` and names the remote branch[^.]*\. The state is backed up\.",
        id="backed up needs the remote branch",
    ),
    pytest.param(
        r"names no remote branch\. [^#]*claim nothing about a backup or a remote",
        id="no claim without a remote branch",
    ),
    pytest.param(
        r"starts with anything else[^.]*\. The state isn't backed up, even when the command exits 0",
        id="exit 0 is not enough",
    ),
    pytest.param(r"including output you don't recognize", id="unrecognized output"),
    pytest.param(r"say the state is already stored", id="already stored"),
    pytest.param(r"say nothing was stored", id="nothing was stored"),
])
def test_the_text_says_when_the_state_is_backed_up(rule: str) -> None:
    """C3. Three outcomes exit 0 with nothing on a remote, and one `✓` line names
    no remote. An agent that goes by either alone reports a backup nobody has."""
    assert re.search(rule, _prose(_COMMAND.read_text()))


@pytest.mark.parametrize("key", ["allowed-tools", "disable-model-invocation"])
def test_the_command_leaves_out_a_key_that_would_change_who_decides(key: str) -> None:
    """C4. `allowed-tools` would approve the push for the user, and
    `disable-model-invocation` would stop a request made in plain words."""
    assert key not in _arch._frontmatter(_COMMAND.read_text())


def test_the_description_is_the_only_key() -> None:
    """C4. Any other key is a setting nobody decided on, and hosts don't agree
    on what an unknown one does."""
    assert set(_arch._frontmatter(_COMMAND.read_text())) == {"description"}


@pytest.mark.parametrize("rule", [
    pytest.param(r"Use only when the user asks", id="only on request"),
    pytest.param(rf"{_NEVER} start it on your own", id="never on its own"),
])
def test_the_description_limits_the_command_to_a_request(rule: str) -> None:
    """C4. An agent reads only the description when it decides whether to start
    a command, so a limit in the body comes too late."""
    assert re.search(rule, _arch._frontmatter(_COMMAND.read_text())["description"])


@pytest.mark.parametrize("name", ["wfctl report-block", "speckit-orchestrate"])
def test_the_text_names_no_pipeline_command(name: str) -> None:
    """C5. `store-specs` uses both, so a copy of its text would bring them along.
    Here a block would hold a pipeline step that has nothing to do with the state."""
    assert name not in _COMMAND.read_text()


@pytest.mark.parametrize("rule", [
    pytest.param(r"every worktree on this machine", id="covers every worktree"),
    pytest.param(
        r"only one worktree's state, [^.]*before you run", id="answers a request for one",
    ),
])
def test_the_coverage_comes_before_the_store(rule: str) -> None:
    """C11. The push can't be taken back, so a user who asked for one worktree's
    state has to hear that it covers all of them while they can still stop it."""
    before = _COMMAND.read_text().split("```bash", 1)[0]
    assert re.search(rule, _prose(before))


def test_the_command_passes_on_what_the_user_typed() -> None:
    """C11. Without the block, a host drops the words after `/store-state`, and
    the agent never learns the user wanted only one worktree's state."""
    assert "```text\n$ARGUMENTS\n```" in _COMMAND.read_text()


# The outcomes that leave the state on a remote, each with an upstream to name.
_ON_A_REMOTE = {"stored", "pushed", "up_to_date"}


def _result(outcome: _state_store.Outcome, upstream: str | None) -> StateStoreResult:
    return StateStoreResult(
        outcome, path="/s", top="/s", files=1, pushed=1, sha="a1b2c3d",
        upstream=upstream, file="f.md", reason="nope",
    )


@pytest.mark.parametrize("upstream", ["origin/main", None])
@pytest.mark.parametrize("outcome", get_args(_state_store.Outcome))
def test_a_check_mark_and_a_remote_branch_mean_the_state_is_on_a_remote(
    outcome: _state_store.Outcome, upstream: str | None,
) -> None:
    """C21. The text and `report_line` have to agree, and nothing else compares
    them. A new outcome that prints both without reaching a remote fails here."""
    line = report_line(_result(outcome, upstream))[0]
    reads_as_backed_up = line.startswith("✓") and "origin/main" in line
    assert reads_as_backed_up == (outcome in _ON_A_REMOTE and upstream is not None)


def test_a_check_mark_alone_is_not_a_backup() -> None:
    """C21. This is the line that makes the remote branch part of the rule. If
    it stops printing `✓`, the rule in the text can be simpler."""
    line = report_line(_result("up_to_date", None))[0]
    assert line.startswith("✓")
    assert "origin/" not in line
