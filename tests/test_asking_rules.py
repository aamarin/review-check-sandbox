"""The rules for asking the user, and the skills that send an agent to them.

wfctl ships one copy of the rules, in
`start-session/references/asking-the-user.md`, and every skill that asks links
to it (`questions-asked-by-shared-method`,
`1181-asking-rules-reference-file`). An agent that follows a link to nothing
asks without the rules and reports no error, so a link can break without anyone
noticing (#1181).

These check that the text is there and can be reached. Whether an agent asks
better questions with it is in the evaluation recorded in the feature's spec
folder.
"""
from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_start_session_asks_conditionally import _step_eight
from wfctl.cli import app

# Through `files("wfctl")` rather than `install.BUNDLE_ROOT`, since conftest's
# autouse `bundle` fixture repoints that at a fake tree.
_PACKAGE = Path(str(files("wfctl")))
_AGENTS = _PACKAGE / "agents"
_SKILLS = _AGENTS / "skills"

_RELATIVE = "references/asking-the-user.md"
_INSTALLED = f".agents/skills/start-session/{_RELATIVE}"
_RULES = _SKILLS / "start-session" / _RELATIVE

_LINKING = [
    _AGENTS / "commands" / "speckit.clarify.md",
    _SKILLS / "speckit-orchestrate" / "SKILL.md",
    _SKILLS / "speckit-brainstorm" / "SKILL.md",
    _SKILLS / "architecture-decisions" / "SKILL.md",
]

# Any path that ends in the file's name, so a link to the wrong folder is found
# and compared rather than passed over.
_ANY_PATH = re.compile(r"[\w./-]*asking-the-user\.md")


def _wrong_paths(text: str) -> list[str]:
    """The paths in `text` that name the rules file but not where it installs."""
    return [path for path in _ANY_PATH.findall(text) if path != _INSTALLED]


def test_step_eight_sends_the_agent_to_rules_that_ship() -> None:
    """C1. Every session loads `start-session`, so step 8 is the one place that
    reaches an agent working outside the spec pipeline."""
    assert f"`{_RELATIVE}`" in _step_eight()
    assert _RULES.is_file()


@pytest.mark.parametrize("source", _LINKING, ids=lambda p: p.relative_to(_AGENTS).as_posix())
def test_each_skill_that_asks_names_the_installed_path(source: Path) -> None:
    """C2. A skill with no link fails as well as one with a wrong path, since
    either leaves the agent asking without the rules."""
    text = source.read_text()
    assert _INSTALLED in text
    assert _wrong_paths(text) == []


@pytest.mark.parametrize("path", [
    ".agents/skills/speckit-clarify/references/asking-the-user.md",
    ".agents/skills/start-session/asking-the-user.md",
    "../start-session/references/asking-the-user.md",
    "asking-the-user.md",
])
def test_a_link_to_the_wrong_place_is_reported(path: str) -> None:
    """C2. A search for the file's name alone would accept each of these."""
    assert _wrong_paths(f"Read `{path}` before you ask.") == [path]


def test_the_rules_leave_findings_and_scope_to_their_own_skill() -> None:
    """C8. `resolving-engineering-findings` already says who decides a finding
    or a scope change. A second answer here could disagree with it."""
    rules = " ".join(_RULES.read_text().split()) if _RULES.is_file() else ""
    sentence = next((s for s in re.split(r"(?<=\.) ", rules) if "review finding" in s), "")
    assert "scope" in sentence
    assert ".agents/skills/resolving-engineering-findings/SKILL.md" in sentence


def test_a_question_that_can_wait_goes_to_its_issue() -> None:
    """On PFMS #1470, six questions about later server work held up a frontend
    PR, and the agent never said why they needed answers then. A question moved
    without a record is lost, and one this work depends on can't move at all."""
    rules = " ".join(_RULES.read_text().split())
    explain = rules.split("## Explain the decision")[1].split(" ## ")[0]
    assert "what can't go ahead until it's answered" in explain
    assert "If nothing in the current work depends on the answer, don't ask for it now" in explain
    assert "record the question there" in explain
    never = next((s for s in re.split(r"(?<=\.) ", explain) if "Never put off" in s), "")
    for kept in ("security requirements", "acceptance criteria", "architectural decisions"):
        assert kept in never


def test_a_question_put_off_is_checked_for_a_security_finding() -> None:
    """The security review of #1181 found that the rules sent a question
    straight to the tracker. One that describes a weakness would then be
    published, since wfctl can't notice a missing `--security`."""
    rules = " ".join(_RULES.read_text().split())
    record = next(s for s in re.split(r"(?<=\.) ", rules) if "record the question there" in s)
    assert ".agents/skills/writing-an-issue/SKILL.md" in record
    assert "security finding" in record
    assert (_SKILLS / "writing-an-issue" / "SKILL.md").is_file()


def test_unattended_clarify_records_open_questions_before_it_stops() -> None:
    """In the #1181 evaluation, three unattended runs asked with `wfctl ask` and
    stopped before they recorded the question the repository couldn't settle.
    The hold kept the step from reaching its own rule for that question."""
    text = (_AGENTS / "commands" / "speckit.clarify.md").read_text()
    how = " ".join(text.split("## How to ask")[1].split("\n## ")[0].split())
    assert "Under auto-approve" in how
    assert "Don't run `wfctl ask` or end your turn on a question until the step is finished" in how
    assert "record every one it leaves open as `Outstanding` in the scan file" in how


def test_every_link_opens_the_rules_in_an_installed_project(
    agent_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C13. Installed from the real bundle, because an agent follows the link in
    its own project. The source tree can hold a file the install leaves out."""
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", _PACKAGE)
    result = CliRunner().invoke(app, ["install-skills", "--agent", "claude", "--yes"])
    assert result.exit_code == 0, result.output

    root = tmp_path
    broken = []
    linking = set()
    for md in sorted([*(root / ".agents").rglob("*.md"), *(root / ".claude").rglob("*.md")]):
        for path in _ANY_PATH.findall(md.read_text()):
            linking.add(md.relative_to(root).as_posix())
            # A skill names its own files from its own folder, and any other
            # skill's from the root of the project.
            base = root if path.startswith(".agents/") else md.parent
            if not (base / path).is_file():
                broken.append((md.relative_to(root).as_posix(), path))

    assert broken == []
    assert {
        ".agents/skills/start-session/SKILL.md",
        ".agents/skills/speckit-orchestrate/SKILL.md",
        ".agents/skills/speckit-brainstorm/SKILL.md",
        ".agents/skills/architecture-decisions/SKILL.md",
        ".claude/commands/speckit.clarify.md",
    } <= linking
