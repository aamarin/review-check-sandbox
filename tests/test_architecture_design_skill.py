"""The design skill proposes to `architecture-decisions` and judges nothing.

Both halves of that fail silently. A handoff naming a skill that moved is a
dead end the agent reads past, and a verdict word grown here would be wfctl's
third answer to the question #96 and #98 already answer differently — #100 owns
gate verdicts, and this skill was written to consume that vocabulary rather than
mint one.
"""
import re
from importlib.resources import files
from pathlib import Path

import pytest

_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL = _AGENTS / "skills" / "architecture-design" / "SKILL.md"

_REFERENCE = re.compile(r"\.agents/skills/([a-z0-9][a-z0-9-]*)")

# The verdict tokens already in force in the bundle: `speckit-implement`
# reports PASS/FAIL, and `code-review` grades a
# finding BLOCKER. Case-sensitive because the skill legitimately uses two of
# these words in lower case — "pass" three times for a design pass, and
# "inconclusive" once while disclaiming the vocabulary it belongs to. Upper case
# is what distinguishes a verdict being minted from prose about one.
_VERDICTS = re.compile(r"\b(PASS|FAIL|BLOCKER)\b")


def test_architecture_design_hands_its_proposal_to_the_record_skill() -> None:
    """The handoff is the only thing that turns a proposed boundary into a
    record.

    Same shape as the level-2 gate: eleven designs carried an instruction to
    write the answer somewhere and none of them did. A skill that ends by
    naming no successor ends by leaving the proposal in the transcript. Presence
    is the invariant, not count — a second pointer to the same skill breaks
    nothing.
    """
    assert "architecture-decisions" in set(_REFERENCE.findall(_SKILL.read_text()))


def test_architecture_design_mints_no_verdict_of_its_own() -> None:
    """A `PASS` here would make three skills answer "did this clear the gate?"

    #100 exists to settle that question once, and the cost of a competing
    vocabulary is not a contradiction anyone reads — it is an agent closing an
    iteration with a word that looks authoritative and binds nothing.
    """
    minted = _VERDICTS.findall(_SKILL.read_text())

    assert minted == []


def _passage(step: int, after: str, before: str) -> list[str]:
    """The paragraphs of one step between two that were there first.

    The tests below read only the boundary guidance, because the rest of each
    step already says "three", "direct design", and "assumption". A search over
    the whole step would still pass with the guidance deleted.
    """
    body = re.search(
        rf"^### {step}\. .*?(?=^### )", _SKILL.read_text(), re.MULTILINE | re.DOTALL
    )
    assert body is not None, f"step {step} is missing"
    paragraphs = [" ".join(p.split()) for p in body.group().split("\n\n")]
    starts = [i for i, p in enumerate(paragraphs) if p.startswith(after)]
    ends = [i for i, p in enumerate(paragraphs) if p.startswith(before)]
    assert len(starts) == 1 and len(ends) == 1, "a paragraph around the guidance moved"
    return paragraphs[starts[0] + 1 : ends[0]]


def _comparing() -> list[str]:
    return _passage(3, "Before comparing, ask once", "For each approach, state")


def _checking() -> list[str]:
    return _passage(5, "When the decision protects", "If a finding invalidates")


def _items(paragraphs: list[str]) -> list[str]:
    """The numbered items of the passage, so a term has to sit in the right one."""
    return [
        item
        for p in paragraphs
        if p.startswith("1. ")
        for item in re.split(r" (?=\d\. \*\*)", p)
    ]


def _says(rule: str, text: str) -> bool:
    return re.search(rule, text, re.IGNORECASE) is not None


_NOT = r"(don't|do not|never)"
_EASIER_TESTS = r"easier tests[^.]*\bnot a port\b"
# Anchored to its sentence, so "Never keep" doesn't match.
_DIRECT_DEFAULT = r"(?:^|\. )keep the direct design when it already meets the need"
_STAYS_PUT = (
    rf"{_NOT} move a transaction or an authorization check just to make a rule "
    r"easier to test"
)
_NO_LAYERS = r"(without requiring|(doesn't|does not) require) its layers"
_NO_ADAPTER = rf"{_NOT} ask for an adapter test where no adapter exists"
_NO_SUBSTITUTE = r"one check (doesn't|does not|can't) stand in for another"
_UNRUN = r"check nobody has run stays an assumption"
_ADDS_CHECKS = r"add to the fitness function above and never replace it"
_NO_RECORD = r"moves no boundary[^.]*needs no level-2 record"


def test_step_3_pairs_each_need_with_one_approach_and_defaults_to_the_direct_design() -> None:
    """Naming three patterns makes agents reach for them.

    The pairing is what stops that: a pattern with no stated need beside it is
    the pick-by-name habit this guidance replaces. The invariants are named too,
    since the rule whose failure costs most is often not the top-ranked driver.
    """
    passage = _comparing()
    text = " ".join(passage)

    assert _says(r"every material driver and every business invariant", text)
    assert _says(r"not only the top-ranked driver", text)

    items = _items(passage)
    assert len(items) == 3
    assert _says(r"without the technology.*functional separation", items[0])
    assert _says(r"replaceable.*ports and adapters", items[1])
    assert _says(r"independently of the core.*extension contract", items[2])

    assert _says(_DIRECT_DEFAULT, text)
    assert _says(r"no driver or invariant states one", text)


def test_step_3_limits_what_easier_testing_can_justify() -> None:
    """Wanting an easier test is how a port nobody needs gets in.

    It's also how a check leaves the transaction it protects, which makes the
    rule testable and the write unsafe.
    """
    text = " ".join(_comparing())

    assert _says(_EASIER_TESTS, text)
    assert _says(_STAYS_PUT, text)


def test_step_3_says_who_owns_a_contract_and_what_an_extension_cannot_decide() -> None:
    """A port shaped by its vendor, or an extension that can approve itself, has
    the pattern's name and none of its protection.
    """
    items = _items(_comparing())
    assert len(items) == 3

    port, extension = items[1], items[2]
    assert _says(r"the application owns the contract", port)
    assert _says(r"one adapter per technology translates", port)
    assert _says(r"dependencies point toward the rule", port)
    assert _says(_NO_LAYERS, port)

    assert _says(r"configuration and built-in dispatch first, as one approach", extension)
    assert _says(r"who versions the contract", extension)
    assert _says(r"when an extension fails", extension)
    assert _says(r"which decisions an extension can't make", extension)


def test_step_5_pairs_each_approach_with_its_own_checks() -> None:
    """A design that separates a rule and then tests only the rule has checked
    half of what it changed, so each approach names both of its sides.
    """
    items = _items(_checking())

    assert len(items) == 3
    assert _says(r"functional separation.*rule on its own.*integration", items[0])
    assert _says(
        r"ports and adapters.*contract the application owns.*against the real dependency",
        items[1],
    )
    assert _says(
        r"microkernel.*compatibility.*failure.*decisions the core keeps", items[2]
    )


def test_step_5_asks_only_for_the_checks_the_approach_owes() -> None:
    """An adapter test demanded of a design with no adapter is how the guidance
    would grow the structure it tells agents to leave out. The limit covers this
    list only, since a bare "no others" would also cancel the fitness function
    the paragraph above asks for.
    """
    text = " ".join(_checking())

    assert _says(r"from this list, name only the checks for what the chosen approach uses", text)
    assert _says(_ADDS_CHECKS, text)
    assert _says(_NO_ADAPTER, text)
    assert _says(_NO_SUBSTITUTE, text)
    assert _says(_UNRUN, text)


def test_the_boundary_guidance_points_to_the_skills_that_own_the_next_question() -> None:
    """Without the pointers, this passage becomes a second place that says how to
    arrange code and choose tests, and the two copies drift apart.
    """
    assert "clean-code" in _REFERENCE.findall(" ".join(_comparing()))
    assert "test-planning" in _REFERENCE.findall(" ".join(_checking()))


def test_the_boundary_guidance_names_no_issue() -> None:
    """Other repositories install this skill, and `#1219` there is a different
    issue or none. Missing text names no issue either, so presence comes first.
    """
    for passage in (_comparing(), _checking()):
        assert passage, "the boundary guidance is missing"
        assert re.findall(r"#\d+", " ".join(passage)) == []


def test_step_3_covers_every_need_in_each_alternative_and_stays_at_three() -> None:
    """Three needs at once would otherwise ask for four approaches, and the agent
    would drop a need or the limit without saying which.
    """
    text = " ".join(_comparing())

    assert _says(r"each alternative to the direct design covers all of them", text)
    assert _says(r"three or fewer", text)


def test_step_3_passes_a_missing_or_stale_fact_to_the_separated_rule() -> None:
    """A rule that receives only good values makes its caller invent one when the
    lookup fails, and the decision moves back into the I/O.
    """
    items = _items(_comparing())

    assert len(items) == 3
    assert _says(r'plain facts, including "unknown" and "stale"', items[0])


def test_step_3_says_separating_a_rule_needs_no_level_2_record() -> None:
    """Otherwise a local refactor can end as a binding architecture record.

    "Level-2" stays in the rule, because a level-3 record can still be owed.
    """
    assert _says(_NO_RECORD, " ".join(_comparing()))


@pytest.mark.parametrize(
    ("rule", "reversed_text"),
    [
        (_EASIER_TESTS, "Wanting easier tests justifies the first approach or a port."),
        (_DIRECT_DEFAULT, "Never keep the direct design when it already meets the need."),
        (_STAYS_PUT, "Move a transaction or an authorization check to test a rule."),
        (
            _STAYS_PUT,
            "Don't move a transaction or an authorization check unless it makes a rule "
            "easier to test.",
        ),
        (_NO_LAYERS, "Dependencies point toward the rule, requiring its layers."),
        (_NO_ADAPTER, "Ask for an adapter test where no adapter exists."),
        (_NO_SUBSTITUTE, "One check can stand in for another."),
        (_ADDS_CHECKS, "Name the checks for what the chosen approach uses, and no others."),
        (_UNRUN, "A check nobody has run counts as evidence."),
        (
            _NO_RECORD,
            "Separating a rule moves no boundary, but it needs a level-2 record.",
        ),
    ],
)
def test_a_reversed_rule_does_not_satisfy_its_check(rule: str, reversed_text: str) -> None:
    """A check that matched only the nouns would pass on text that tells the
    agent to do the opposite.
    """
    assert not _says(rule, reversed_text)
