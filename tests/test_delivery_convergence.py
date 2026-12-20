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


def _before_the_first_finding() -> str:
    text = (_SKILL / "SKILL.md").read_text()
    start = text.index("\n## Before the first finding")
    return " ".join(text[start : text.index("\n## 1. ")].split())


@pytest.mark.parametrize(
    ("step", "rule"),
    [
        # FR-014's added rules, after C26's agent called a broken requirement
        # nonmaterial because it looked only at the issue's text.
        (2, "look for the requirement it might break"),
        (2, "Tracked in an existing or new issue, even when the fix is trivial"),
        (2, "A defect that was already in the base isn't automatically out of scope"),
        (8, "Each row names the requirement or consequence the finding affects, the evidence, and who decides"),
        # FR-040, after #1175's agent recommended keeping an acceptance whose
        # condition it had just shown to be false.
        (2, "Low likelihood alone doesn't justify dismissing a demonstrated violation"),
        (2, "Correct a violation inside the responsibility the system has agreed to"),
        (2, "Keep optional hardening apart from mandatory corrections"),
        (3, "A limitation the maintainer accepted holds only while the conditions and assumptions behind it do"),
        # C66 and C41: each agent acted on the rule and never said so.
        (2, "When you leave one unfixed, give that cost as part of the reason"),
        (6, "name the checks you ran and the ones you left alone because their evidence is still valid"),
    ],
)
def test_the_findings_skill_holds_each_agreed_rule_in_its_step(step: int, rule: str) -> None:
    """The agent takes a finding through the steps in order, so a rule in the
    wrong step is read too late to change the outcome."""
    assert rule in _step(step)


def test_an_open_scope_question_holds_only_the_findings_that_depend_on_it() -> None:
    """The skill held every finding until the scope was settled, which stopped
    work the question couldn't change. The maintainer narrowed it."""
    section = _before_the_first_finding()
    assert "hold only the findings whose outcome depends on the answer" in section
    assert "Otherwise you'd judge the findings against an outcome nobody agreed to" not in section


def test_a_fix_that_left_another_path_broken_goes_to_the_reassessment_page() -> None:
    """The count can be below two there, so without its own trigger the agent
    fixes the next path the same way (#1258, #1263)."""
    step = _step(4)
    assert "another path still breaks the same promise" in step
    assert "even when the count is below two" in step


@pytest.mark.parametrize(
    "part",
    [
        "The promised behavior is unclear",
        "The responsibility is split across components",
        "An implementation path missed the rule",
        "The test couldn't tell correct behavior from incorrect",
        "don't work through all four in order",
        "which behavior is still at risk",
        "what evidence would settle it",
        "why a local fix or a broader change fits",
        "still needs the maintainer's authorization",
        "#1258",
        "#1263",
    ],
)
def test_the_reassessment_page_asks_which_assumption_failed(part: str) -> None:
    text = (_SKILL / "references" / "reassessment.md").read_text()
    heading = "\n## Which assumption failed\n"
    assert heading in text
    start = text.index(heading)
    assert part in " ".join(text[start : text.index("\n## ", start + 1)].split())


def test_the_reassessment_page_opens_for_both_ways_in() -> None:
    """It opened as if the count had reached two. An agent sent there after one
    fix would write a full reassessment and restart the count early (TR-061)."""
    text = (_SKILL / "references" / "reassessment.md").read_text()
    opening = " ".join(text[: text.index("\n## ")].split())
    assert "If the count is below two, answer only" in opening
    assert "Don't write the five answers or add a `Reassessed` trailer" in opening


def test_step_four_points_to_the_count_across_the_delivery() -> None:
    """C64's agent counted one correction for each of four rules and fixed
    them all, although two of its findings came from earlier corrections.
    Step 4 named only the count for one rule, and the delivery-wide count
    lived only in the reference page, which it never opened."""
    step = _step(4)
    assert "When corrections have caused two material defects" in step
    assert "A count of one for each rule doesn't mean the count across the delivery is below two" in step


def test_the_convergence_page_says_where_the_finding_records_are() -> None:
    """C67's agent read that the finding records are a source for the count,
    never looked for them, and traced the causes from the commits instead. The
    page named the records but not where they are, and no command prints the
    code review folder, so an agent couldn't tell missing records from
    records it hadn't found."""
    page = _prose(_CONVERGENCE)
    assert "`findings/<review>/<round>.json`" in page
    assert "`$XDG_STATE_HOME/wfctl-private/<project>/<branch>/reviews/<group>/runs/`" in page
    assert "Look in both places and cite what you find" in page
