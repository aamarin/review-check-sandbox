"""`opening-a-change` writes bodies that lead with value and evidence (#1109).

The skill names no template heading line (`test_skill_cross_references.py`
guards that), so what these tests pin is the guidance the skill carries
alongside the template: which evidence belongs in a body, where each
disclosure goes when the template has the new sections and when it has the
old ones, and what stays out of collapsed blocks.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_AGENTS = Path(__file__).resolve().parent.parent / "wfctl" / "agents"
_SKILL = _AGENTS / "skills" / "opening-a-change" / "SKILL.md"
_TEST_PLANNING = _AGENTS / "skills" / "test-planning"


def _skill() -> str:
    return _SKILL.read_text()


def _paragraphs(text: str) -> list[str]:
    """Each paragraph, with each list item its own, so a new name in one bullet
    can't stand in for the old name's fallback in another."""
    return [" ".join(p.split()) for p in re.split(r"\n\s*\n|\n\s*(?=[-*] |\d+\. )", text)]


def _step(text: str, number: int) -> str:
    start = text.index(f"## Step {number}:")
    end = text.index("\n## ", start + 1)
    return text[start:end]


@pytest.mark.parametrize(
    "information",
    [
        "Research effort, time, or token cost",
        "Expected vs. actual metrics",
        "Formal verification",
        "Mutation testing",
        "Performance benchmarks",
        "Architecture visuals",
        "Deployment actions",
    ],
)
def test_the_skill_carries_each_row_of_the_conditional_reporting_table(information: str) -> None:
    """C8. The maintainer agreed metrics and research effort are conditional,
    so the skill says when each kind of evidence belongs, row by row."""
    assert f"| {information} |" in _skill()


def test_the_skill_never_collects_evidence_to_fill_a_section() -> None:
    """C8. A template section is no reason to run a benchmark or count tokens;
    the evidence comes from the methods the change applied (FR-007)."""
    assert "never collect a metric, run a benchmark, or do research only to fill a section" in (
        " ".join(_skill().split())
    )


def test_the_default_shape_names_the_seven_sections() -> None:
    """C20. With no template in the repo, the skill states the same shape the
    shipped template has (FR-011)."""
    step = " ".join(_step(_skill(), 3).split())
    for section in (
        "Summary", "Before / After", "Capabilities delivered", "Limitations and decisions",
        "Validation", "Engineering details", "Related work",
    ):
        assert section in step, section
    assert "Additional context" not in step


def test_the_skill_keeps_required_disclosures_out_of_collapsed_blocks() -> None:
    """C23. `check-body` counts a disclosure only where the reader sees it, so
    the skill says so before the agent collapses anything (FR-010)."""
    text = " ".join(_skill().split())
    assert "Keep every disclosure `check-body` requires outside HTML comments and `<details>` blocks" in text
    assert "Collapse only supporting detail" in text


def test_the_summary_names_each_unmet_success_criterion() -> None:
    """C31. #1085's 8 of 15 against 13 of 15 sat at the bottom of its body. The
    summary names each unmet success criterion in one line, so it reaches the
    reader first even when capabilities come between (FR-008, SC-002)."""
    assert "name each unmet success criterion in one line" in " ".join(_skill().split())


@pytest.mark.parametrize(
    ("new", "old"),
    [("Limitations and decisions", "Additional Context"), ("Validation", "Test Details")],
)
@pytest.mark.parametrize(
    "path",
    [
        _SKILL,
        _TEST_PLANNING / "references" / "plan-contract.md",
        _TEST_PLANNING / "examples" / "cross-boundary-feature.md",
        _TEST_PLANNING / "examples" / "non-behavioral-edit.md",
    ],
    ids=["opening-a-change", "plan-contract", "cross-boundary-example", "non-behavioral-example"],
)
def test_the_new_section_comes_before_the_old_name_as_a_fallback(
    path: Path, new: str, old: str,
) -> None:
    """C18. Repositories seeded before #1109 still have the old sections, so
    the old name stays as a fallback, and the new one is named first wherever a
    disclosure is routed (FR-008, FR-009)."""
    for paragraph in _paragraphs(path.read_text()):
        if old in paragraph:
            assert new in paragraph and paragraph.index(new) < paragraph.index(old), paragraph


def test_a_text_only_change_leaves_before_after_out() -> None:
    """Code review run 001 (c2): the template's omit line drops Before / After
    for a text-only edit, and the drawing section still told the agent to
    write `N/A` there, so one case had two instructions."""
    start = _skill().index("**A change that only rewords or reorders text takes no drawing.**")
    paragraph = " ".join(_skill()[start:].split("\n\n", 1)[0].split())
    assert "reads `N/A`" not in paragraph
    assert "leave Before / After out" in paragraph


def test_a_deferred_acceptance_criterion_counts_as_unmet() -> None:
    """Late case, from the #1085 walkthrough: a criterion deferred to another
    issue is a shortfall the reader should meet in the summary."""
    text = " ".join(_skill().split())
    assert "An acceptance criterion the change deferred to another issue counts as unmet" in text


def test_start_session_leaves_the_stock_template_note_for_the_user() -> None:
    """Late case, from security review run 003 (s1): doctor's note prints an
    `install-config github --force` line, which overwrites the project's
    template, so an unattended session must report it rather than run it."""
    guide = (_AGENTS / "skills" / "start-session" / "references" / "doctor-repair.md").read_text()
    text = " ".join(guide.split())
    assert "is the PR template wfctl" in text
    assert "**Don't run it.**" in text


def test_one_rule_routes_every_kind_of_disclosure_with_its_fallbacks() -> None:
    """Code review run 011 (c2): FR-008 sends five kinds of disclosure to the
    section for limitations and decisions, then Additional Context, then the
    last section. The skill gave the records the agent accepted no section,
    and gave unmet criteria and material risks no fallback, so each could
    land anywhere in the body."""
    rule = next(
        (p for p in _paragraphs(_step(_skill(), 4)) if "Route every disclosure a reviewer decides on" in p),
        "",
    )
    for kind in (
        "unmet success criterion",
        "material risk",
        "record the agent accepted",
        "problem `wfctl pre-open` lists as needing a person",
        "open question",
    ):
        assert kind in rule, kind
    assert rule.index("Limitations and decisions") < rule.index("Additional Context") < rule.index("last section")
