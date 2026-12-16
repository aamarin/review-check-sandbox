"""The findings skill tells the agent when another review or fix isn't worth it.

On #1181 and #1121, the agent kept asking for another review round, although
each round found defects the last fix had caused. These tests check that the
shipped skills carry the instructions that prevent this (#1183). Walkthroughs
check whether an agent follows them.
"""
from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest

from wfctl.arch import _records as _arch

# Resolved through `files("wfctl")`, since conftest's autouse `bundle` fixture
# repoints the install bundle at a fake tree and this file reads the real one.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL = _AGENTS / "skills" / "resolving-engineering-findings"
_CONVERGENCE = _SKILL / "references" / "delivery-convergence.md"


def _prose(path: Path) -> str:
    """Whitespace collapsed, so a rewrap can't fail an unchanged instruction."""
    return " ".join(path.read_text().split())


def _step(number: int) -> str:
    """One numbered step of the findings skill, so a phrase elsewhere can't pass."""
    text = (_SKILL / "SKILL.md").read_text()
    start = text.index(f"\n## {number}. ")
    end = text.find("\n## ", start + 1)
    return " ".join(text[start:end].split())


@pytest.mark.parametrize(
    "trigger",
    [
        "a review round that no rule requires",
        "any other verification that no rule requires",
        "corrections have caused two material defects",
        "a check still misses cases",
        "correction history is missing",
        "a finding, an approval, or a dependency is unresolved",
    ],
)
def test_the_checking_step_names_when_to_open_the_convergence_page(trigger: str) -> None:
    """`/plan-review` follows this step by name. If a trigger is missing here,
    the agent never opens the page in that situation. The plan's own list left
    out the second and the last one."""
    step = _step(1)
    assert "`references/delivery-convergence.md`" in step
    assert trigger in step


def test_implementation_looks_for_held_work_before_the_first_task() -> None:
    """In a walkthrough of #1183, the agent edited skill files while three
    findings on them were open. `/speckit.implement` didn't point to the page
    that says which work has to wait, so the agent never opened it."""
    text = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    heading = "\n## Find the work that has to wait\n"
    assert heading in text
    start = text.index(heading)
    assert start < text.index("\n## Read this feature's design records\n")
    section = " ".join(text[start : text.index("\n## ", start + 1)].split())
    page = "resolving-engineering-findings/references/delivery-convergence.md"
    assert f"`.agents/skills/{page}`" in section
    assert f"`../skills/{page}`" in section
    assert "Before the first task, on every run" in section
    assert "When something is unresolved" in section
    assert "\n## When something is unresolved\n" in _CONVERGENCE.read_text()


def test_every_known_finding_is_settled_before_another_review() -> None:
    """If a round starts with findings still open, its reviewers report the same
    ones again."""
    assert "Before another review of the same work, settle every finding" in _step(1)


def test_a_second_correction_of_one_rule_still_goes_to_a_reassessment() -> None:
    """The delivery count is separate from the count for one rule, and adding it
    must not replace the older one."""
    step = _step(4)
    assert "If the count reaches two" in step
    assert "`references/reassessment.md`" in step


@pytest.mark.parametrize(
    "option",
    [
        "Focused verification",
        "Targeted review",
        "Simplification",
        "Redesign",
        "Broader independent review",
    ],
)
def test_the_convergence_page_compares_all_five_options(option: str) -> None:
    """If the page lists only kinds of review, the agent never considers making
    the change smaller."""
    assert f"**{option}.**" in _prose(_CONVERGENCE)


@pytest.mark.parametrize(
    "rule",
    [
        # FR-034
        "repeats a rule that another component, record, or skill owns",
        "one supported setup causes most of the findings",
        "only because another branch is changing it",
        # FR-035
        "A detection rate or a pass rate isn't evidence that a check is enough",
        "Passing tests don't replace the review",
        # FR-037
        "Missing or incomplete history is unknown, not zero",
    ],
)
def test_the_convergence_page_holds_the_rules_past_deliveries_lacked(rule: str) -> None:
    """Each rule answers a mistake an agent made on #1104, #1121, #1175, or #1181."""
    assert rule in _prose(_CONVERGENCE)


def test_a_reassessment_asks_who_owns_the_rule_and_how_big_the_evaluation_is() -> None:
    """#1121 spent four rounds fixing one check, and nobody asked whether another
    component should own it."""
    text = _prose(_SKILL / "references" / "reassessment.md")
    assert "Which component should own the rule" in text
    assert "evaluation is larger than the outcome needs" in text


def test_the_agent_shows_the_failure_before_asking_for_a_test_order_exception() -> None:
    """Without it, the maintainer can't tell a test committed late from a test
    that can't fail."""
    text = _prose(_AGENTS / "skills" / "test-planning" / "references" / "implementing-the-plan.md")
    assert "`wfctl fault run`" in text
    assert text.index("`wfctl fault run`") < text.index("ask the maintainer for the exception")


@pytest.mark.parametrize("path", ["commands/speckit.implement.md", "skills/design-passes/SKILL.md"])
def test_each_route_that_writes_code_may_run_a_fault(path: str) -> None:
    """Both routes follow that page. An unattended run stops at the first command
    its caller doesn't grant (P7)."""
    grants = _arch._frontmatter((_AGENTS / path).read_text()).get("allowed-tools", "")
    assert "Bash(wfctl fault run*)" in grants
