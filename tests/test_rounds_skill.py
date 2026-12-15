"""The review instructions tell an agent when and how to record a round (#1182).

A command no instruction names never runs, and one that isn't granted stops at
a permission prompt nobody answers under auto-approve.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import typer

from wfctl.arch import _records as _arch
from wfctl.cli import app
from wfctl.evidence import REVIEWS

_AGENTS = Path(__file__).parents[1] / "wfctl" / "agents"
COMMAND = _AGENTS / "commands" / "plan-review.md"
TESTING = _AGENTS / "skills" / "testing-review" / "SKILL.md"
METHOD = _AGENTS / "skills" / "plan-review" / "SKILL.md"
PASSES = _AGENTS / "skills" / "design-passes" / "SKILL.md"

# What each file's reader records. The no-spec route has no plan review.
NAMED = {COMMAND: set(REVIEWS), TESTING: {"testing-review"}, PASSES: {"testing-review"}}


def flat(path: Path) -> str:
    return " ".join(path.read_text().split())


@pytest.mark.parametrize("path", NAMED, ids=lambda p: p.parent.name + "/" + p.name)
def test_each_file_names_the_command_with_options_it_takes(path: Path) -> None:
    """C29."""
    group = typer.main.get_command(app).commands["review"]  # type: ignore[attr-defined]
    takes = {o for p in group.commands["findings"].params for o in p.opts}

    found = re.findall(r"wfctl review findings (--report [^`\n]+)", path.read_text())

    assert {line.split()[1] for line in found} == NAMED[path]
    for line in found:
        assert "--file" in line and set(re.findall(r"--[a-z-]+", line)) <= takes, line


@pytest.mark.parametrize("path", NAMED, ids=lambda p: p.parent.name + "/" + p.name)
def test_each_file_says_to_record_at_both_points(path: Path) -> None:
    """C29. Recording only after the review leaves every decision out, and
    recording only before the next one loses a round nobody revised."""
    text = flat(path)

    assert "Once the review finishes" in text
    assert "Before a reviewer overwrites" in text


@pytest.mark.parametrize("path", [COMMAND, PASSES], ids=["plan-review", "design-passes"])
def test_the_recording_command_is_granted(path: Path) -> None:
    """C29. `allowed-tools` is a ceiling on the whole turn."""
    allowed = _arch._frontmatter(path.read_text()).get("allowed-tools", "")

    assert "Bash(wfctl review findings*)" in allowed


@pytest.mark.parametrize("path", [COMMAND, TESTING], ids=["plan-review", "testing-review"])
def test_the_table_is_written_where_wfctl_pushes_nothing(path: Path) -> None:
    """C49. The table can name a security finding's fix, which wfctl keeps out
    of the round file. `wfctl store state` pushes every file in the state
    directory, and `wfctl store specs` every file in the spec folder."""
    text = flat(path)

    assert "<state dir>" not in text
    assert "scratch file outside the state directory, the spec folder, and the repository" in text
    assert "--file <scratch folder>/round-table.json" in text


def test_the_revise_mode_points_to_the_recording_step() -> None:
    """C29. A revise run never reads past the sections its mode names."""
    text = COMMAND.read_text()
    revise = " ".join(text[text.index("## 3. The revise mode"):text.index("## 4. ")].split())

    assert "## Record each round's findings" in text
    assert "*Record each round's findings*" in revise


def test_the_method_leaves_recording_to_whoever_invoked_it() -> None:
    """C29. The reviewer decides no disposition, so it has none to record."""
    assert "whoever invoked the review records" in flat(METHOD)


def test_the_command_says_a_rejections_check_is_pushed() -> None:
    """C29. The command said the check stayed on the machine, which stopped
    being true once the round's record held it. An agent relying on that could
    put private text in a file `wfctl store specs` pushes."""
    text = flat(COMMAND)

    assert "stays only in the handoff line" not in text
    assert "A rejected MAJOR's check is in the round's record, which `wfctl store specs` pushes" in text


def test_the_command_says_to_write_the_record_and_the_handoff() -> None:
    """C29. `wfctl status` reads the round's record, and `/speckit.tasks` reads
    the handoff. An agent that writes only one leaves the two disagreeing."""
    text = flat(COMMAND)

    assert "read the handoff's `deferred` and `rejected` lines, so write both" in text
    assert "the line lists it until this round's table repeats the deferral" in text


def test_the_command_says_the_handoff_is_pushed_too() -> None:
    """C29. Saying that `wfctl store specs` doesn't push the handoff reads as a
    promise that it stays private, and `wfctl store state` pushes it."""
    assert "in the handoff line, which `wfctl store state` pushes" in flat(COMMAND)
