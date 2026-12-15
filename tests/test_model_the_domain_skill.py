"""The `model-the-domain` skill says what #1096's comparison found missing.

#464 adapted the skill from two books, and the comparison with them was left
unfinished. These tests read each passage inside the section that owns its
topic, and look for the short phrases that carry each rule, so most of a passage
can be reworded and a dropped rule fails. Rewording one of those phrases means
changing it here too.
"""
from __future__ import annotations

import re
from pathlib import Path

from wfctl.arch import _contexts

_SKILL = Path(__file__).parents[1] / "wfctl" / "agents" / "skills" / "model-the-domain"
_REFS = _SKILL / "references"
_SKILLS = _SKILL.parent


def _section(path: Path, heading: str) -> str:
    """The text under `heading`, up to the next heading of its level or higher."""
    text = path.read_text()
    level = len(heading) - len(heading.lstrip("#"))
    start = re.search(rf"^{re.escape(heading)}\b.*$", text, re.MULTILINE)
    assert start, f"{path.name} has no {heading!r} section"
    rest = text[start.end():]
    end = re.search(rf"^#{{1,{level}}} ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def _flat(text: str) -> str:
    """Line breaks folded, so a rewrapped paragraph still matches."""
    return " ".join(text.split())


def _missing(text: str, *terms: str) -> list[str]:
    return [term for term in terms if term.lower() not in _flat(text).lower()]


def _page(arch: Path, header: str) -> Path:
    page = arch / "domain" / "booking.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"# Booking domain model\n\n{header}\n\n## Domain vision statement\n")
    return arch


def test_tactical_design_says_when_a_fact_earns_a_domain_event() -> None:
    """The skill had one table row on events, so an agent could name an event
    nothing reacts to, or leave out what happens when one arrives late. The
    terms cover each part of FR-001 to FR-004."""
    tactical = _section(_REFS / "process.md", "## 4. Tactical design")

    assert _missing(
        tactical,
        "If nothing reacts",
        "past-tense name",
        "identity",
        "when it happened",
        "facts a consumer needs",
        "late, twice, or out of order",
        "event is lost",
        "crosses a context is a contract",
        "Context Map",
        "message broker",
        "Event Sourcing",
    ) == []


def test_the_event_rules_reach_each_place_an_event_is_written() -> None:
    """The template had room only for an event's name, a Strategic round never
    reads section 4, and the pointer to the other building blocks had ended up
    inside the event subsection, where a reader with no event skips it."""
    template = _section(_SKILL / "domain-model-template.md", "## Invariants and Aggregates")
    strategic = _section(_REFS / "process.md", "## 3. Strategic design")
    events = _section(_REFS / "process.md", "### When something else has to react")
    tactical = _section(_REFS / "process.md", "## 4. Tactical design")

    assert _missing(template, "each with the facts it carries and who consumes it") == []
    assert _missing(strategic, "When something else has to react") == []
    assert "Choose each building block" in tactical
    assert "Choose each building block" not in events


def test_the_sketch_table_pairs_each_question_with_its_sketch() -> None:
    """A round drew a sketch because the method told it to, not because a
    question needed one. The table has to lead a question to the right sketch
    and offer drawing nothing, and the round's own step can't still require a
    sketch, or the two would disagree."""
    choice = _section(_REFS / "visual-language.md", "## Every sketch answers a named question")
    rows = dict(re.findall(r"^\| (?!The question|-)(.+?) \| (.+?) \|$", choice, re.MULTILINE))
    drawn_for = {
        "stay consistent together": "Aggregate",
        "meaning, authority, and translation": "Context Map",
        "what order": "Event timeline",
        "transitions": "State",
        "authoritative": "Data flow",
        "one term mean": "nothing",
    }

    assert rows, "the section has no question table"
    for question, sketch in drawn_for.items():
        found = [drawn for asked, drawn in rows.items() if question in asked]
        assert len(found) == 1 and sketch in found[0], (question, found)
    crunching = _section(_REFS / "process.md", "## 2. Knowledge crunching")
    assert _missing(crunching, "where a sketch answers a question") == []


def test_the_evidence_reference_lists_the_lines_wfctl_reads(tmp_path: Path) -> None:
    """An editor can't tell that a header line is read by a tool, and a page
    whose `State` is anything but `accepted` silently loses its names. The text
    and the reader have to give the same answer, so both are checked here."""
    lines = _section(_REFS / "evidence.md", "## Which lines wfctl reads")
    assert set(re.findall(r"^- `([^`]+)`:", lines, re.MULTILINE)) == {
        "State", "Contexts", "Outside parties",
    }
    assert _missing(lines, "exact value `accepted`", "`reflects accepted records`") == []

    names = "Contexts: sales\nOutside parties: bank"
    accepted = _page(tmp_path / "a", f"State: accepted\n{names}")
    reflecting = _page(tmp_path / "b", f"State: reflects accepted records\n{names}")
    assert _contexts.names(accepted) == {"sales", "bank"}
    assert _contexts.names(reflecting) is None


def test_the_evidence_reference_says_how_an_accepted_page_stays_current() -> None:
    """`domain/wfctl.md` invented its own amendment line because the skill never
    said who updates an accepted page or when. The terms cover each part of
    FR-007, including the two cases where the page is left alone."""
    current = _section(_REFS / "evidence.md", "## Keeping an accepted page current")

    assert _missing(
        current,
        "same PR",
        "run a round",
        "already settles it",
        "Last checked against the code",
        "ask the person who knows the domain",
        "`Amended`",
        "no domain page",
        "nothing to update",
        "reopen level 2",
    ) == []


def test_a_renamed_context_says_what_else_has_to_change() -> None:
    """The rename rule named only the `Amended` line. An agent following it left
    the old name in `Contexts`, and `wfctl doctor` reported an error for each
    record still using a name that was gone, with nothing saying how to fix it."""
    current = _section(_REFS / "evidence.md", "## Keeping an accepted page current")

    assert _missing(
        current,
        "`Contexts` or `Outside parties` line",
        "Bounded Contexts table",
        "Context Map",
        "component view",
        "`wfctl doctor`",
        "`governs`",
    ) == []


def test_a_settled_change_still_leads_to_the_upkeep_rules() -> None:
    """A change an accepted record already settles skips this method, and it's the
    one that most often needs only a page edit. Each place that sends the change
    past the method has to point to the upkeep rules, or the page goes stale."""
    skill = (_SKILL / "SKILL.md").read_text()
    not_for = skill[skill.index("**Not for**"):skill.index("## Authority")]
    levels = (_SKILLS / "design-levels" / "SKILL.md").read_text()
    skip = levels[levels.index("Skip the method when"):levels.index("**Decide which contexts")]
    passes = _section(_SKILLS / "design-passes" / "SKILL.md", "### 2. Level 2")

    for passage in (not_for, skip, passes):
        assert _missing(passage, "Keeping an accepted page current") == []


def test_the_skill_and_template_lead_to_the_upkeep_rules() -> None:
    """The upkeep rules shipped with nothing pointing to them, and `SKILL.md`
    described `evidence.md` only as a way to judge a claim, so an agent updating
    a page had no reason to open it (found by the #1096 walkthrough)."""
    skill = (_SKILL / "SKILL.md").read_text()
    loads = _section(_SKILL / "SKILL.md", "## Load what the task needs")
    template = (_SKILL / "domain-model-template.md").read_text()

    assert re.search(r"^\| to update an accepted page.*evidence\.md", loads, re.MULTILINE)
    assert "references/evidence.md" in template.split("## Domain vision statement")[0]
    assert "Which lines wfctl reads" in skill


def test_the_heuristics_claim_only_what_clean_code_carries() -> None:
    """`ddd-heuristics.md` sent a reader to `clean-code` for stated assertions,
    and the source map says nobody carries them."""
    heuristics = (_REFS / "ddd-heuristics.md").read_text()
    supple = next(line for line in (_REFS / "source-map.md").read_text().splitlines()
                  if line.startswith("| 10 Supple Design"))

    assert "Assertions" in supple and "not carried" in supple
    assert "stated assertions" not in _flat(heuristics)


def test_the_templates_amended_line_leaves_the_context_names_alone(tmp_path: Path) -> None:
    """The line sits among the header lines wfctl reads, so a page that uses it
    must give the same names as one that doesn't. The line is taken from the
    shipped template, since a line written here would pass without it."""
    template = (_SKILL / "domain-model-template.md").read_text()
    offered = [line for line in template.splitlines() if line.startswith("Amended:")]
    assert len(offered) == 1

    header = "State: accepted\nContexts: sales, billing\nPerson who knows the domain: Ana"
    plain = _page(tmp_path / "plain", header)
    filled = re.sub(r"<.*>", "2026-12-15, billing added, accepted by Ana", offered[0])
    amended = _page(tmp_path / "amended", f"{header}\n{filled}")
    assert _contexts.names(plain) == _contexts.names(amended) == {"sales", "billing"}


def test_the_source_map_says_where_events_are_and_what_distillation_leaves_open() -> None:
    """The source map is where a maintainer checks whether a chapter was covered
    or left out on purpose, so a row that names the wrong file, or is silent
    about an open part, answers that wrongly."""
    rows = [line for line in (_REFS / "source-map.md").read_text().splitlines()
            if line.startswith("| ")]
    events = next(row for row in rows if "Domain Events" in row)
    distillation = next(row for row in rows if "15 Distillation" in row)

    assert _missing(events, "`process.md` §4", "out-of-order", "Event Sourcing") == []
    assert _missing(
        distillation, "Highlighted Core", "Cohesive Mechanisms", "Segregated Core", "#1096"
    ) == []
