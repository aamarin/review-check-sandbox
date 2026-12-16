"""The skill that writes a threat model and the skill that reads one agree.

`architecture-decisions/references/threat-model.md` defines the section and
its four parts, and `reviewing-security` searches for them by heading. If the
two drift, the reviewer finds no threat model on a record that has one and
reports the change as missing it, or worse, judges against a part it can't see.
The design side has to send the author there, too, or the section is never
written (`design/799-threat-model-in-the-record.md`).
"""
import re
from importlib.resources import files
from pathlib import Path

from wfctl.evidence import PROMPTED

_SKILLS = Path(str(files("wfctl"))) / "agents" / "skills"
_REFERENCE = _SKILLS / "architecture-decisions" / "references" / "threat-model.md"
_REVIEWER = _SKILLS / "reviewing-security" / "SKILL.md"
_LINK_SUFFIX = "references/threat-model.md"
_TRIGGER = "adds, removes, loosens, or tightens"


def _part_headings() -> list[str]:
    """The `###` headings inside the reference's section skeleton."""
    skeleton = re.search(r"```markdown\n(## Threat model\n.*?)```", _REFERENCE.read_text(), re.S)
    assert skeleton, "the reference shows no `## Threat model` skeleton"
    return re.findall(r"^### (.+)$", skeleton.group(1), flags=re.M)


def test_the_reference_defines_the_four_parts_in_order() -> None:
    """The reviewer reads the parts by name, so their names and number are the
    contract. A fifth part, or a renamed one, has to change the reviewer too."""
    assert _part_headings() == [
        "Defends against", "Must keep catching", "Accepts", "Must let through",
    ]


def test_the_reviewer_names_the_section_and_every_part_the_reference_defines() -> None:
    """A part the reviewer doesn't name is a part it doesn't judge against."""
    reviewer = _REVIEWER.read_text()

    assert "## Threat model" in reviewer
    for part in _part_headings():
        assert f"`{part}`" in reviewer, part


def test_the_author_and_the_reviewer_both_link_the_one_reference() -> None:
    """The shape lives in one file so a change to it reaches both sides.
    `architecture-decisions` links it from inside its own folder, so the
    suffix is what all three share."""
    for skill in ("design-levels", "reviewing-security", "architecture-decisions"):
        assert _LINK_SUFFIX in (_SKILLS / skill / "SKILL.md").read_text(), skill


def test_both_guides_list_every_person_only_command() -> None:
    """An author who adds or changes one of these commands needs a threat model.
    Both guides left out `wfctl review authorize` when it was added (code review c1
    and c2 on #1207, run 001)."""
    guides = (_REFERENCE, _REFERENCE.with_name("threat-model-agent-commands.md"))
    for guide in guides:
        prose = " ".join(guide.read_text().split())
        for command in PROMPTED:
            assert f"`{command.text}`" in prose, (guide.name, command.text)


def test_every_design_skill_states_the_same_trigger() -> None:
    """Clarify settled that a tightened control counts as well as a loosened
    one. A skill still saying "narrows" sends a tightening past the threat
    model, which is how #769's change reached #792."""
    for skill in ("design-passes", "design-levels", "architecture-decisions", "reviewing-security"):
        assert _TRIGGER in (_SKILLS / skill / "SKILL.md").read_text(), skill


def test_the_reviewer_searches_the_trunk_for_threat_models_as_well_as_the_head() -> None:
    """A search at the head alone misses an accepted threat model the branch
    deleted, moved, or stripped of its heading, and the reviewer then judges
    against whatever the branch left. Two security reviewers found this on
    #799's own panel. The code panel then found that comparing against the
    trunk's tip reports every record accepted after the branch left as a
    deletion, so the branch is measured from its merge base, and the trunk is
    named on `origin` because a bare name can resolve to a tag."""
    reviewer = " ".join(_REVIEWER.read_text().split())

    assert "git grep -l '^## Threat model' <ref>" in reviewer
    assert "at the base, the trunk, and the head" in reviewer
    assert "Don't narrow the search to `wfctl arch-root`" in reviewer
    assert "git merge-base <trunk> <head>" in reviewer
    assert "--find-renames --name-status <base> <head>" in reviewer
    assert "`refs/remotes/origin/<name>`" in reviewer


def test_the_reviewer_fetches_a_trunk_the_clone_never_fetched() -> None:
    """`git ls-remote` names the default branch without fetching it. In a clone
    that fetched only the feature branch, `origin/main` doesn't exist, and the
    trunk search and the merge base both fail. CodeRabbit found this on #820,
    after it merged (#824). The fetch names its destination, since a plain
    `git fetch origin main` in a single-branch clone writes only `FETCH_HEAD`,
    and the reviewer stops the check when no trunk can be found at all."""
    reviewer = " ".join(_REVIEWER.read_text().split())

    assert "git rev-parse --verify refs/remotes/origin/<name>" in reviewer
    assert "git fetch origin refs/heads/<name>:refs/remotes/origin/<name>" in reviewer
    assert "it's incomplete because no trunk could be found" in reviewer


def test_the_reviewer_judges_an_edit_to_an_accepted_threat_model_with_no_code_change() -> None:
    """The reviewer once kept only records naming a control the commits
    changed, so a branch that moved a form between lists, or narrowed who the
    control defends against, without touching code went unjudged. PR review
    on #799 found both."""
    reviewer = " ".join(_REVIEWER.read_text().split())

    assert "whether or not the commits change a control" in reviewer
    assert "That covers the `Defends against` part as well as the lists" in reviewer


def test_a_listed_form_with_no_test_is_a_finding_and_may_precede_its_test() -> None:
    """The threat model comes before code, so the reference can't require a
    form's test to exist when the form is written down. The reviewer reports
    the missing test instead, once the change claims to be done."""
    reference = " ".join(_REFERENCE.read_text().split())
    reviewer = " ".join(_REVIEWER.read_text().split())

    assert "a form can go in the list before its test exists" in reference
    assert "A `Must keep catching` form with no test at the head is a finding" in reviewer


def test_a_successor_record_is_a_note_not_a_finding_every_round() -> None:
    """A successor the user accepted on the branch would otherwise draw the
    same findings each round and spend the round cap on a bar the user
    already agreed to, which is the #792 loop this change exists to stop."""
    reviewer = " ".join(_REVIEWER.read_text().split())

    assert "These notes don't by themselves make your verdict `Request changes`" in reviewer


def test_the_reference_gives_each_list_item_a_code_and_its_drawing_a_marker() -> None:
    """`wfctl doctor` and `wfctl arch accept` compare the codes at the start of
    each item with the markers on the record's SVG (#947). An author who never
    reads the item form writes items the check can't read, and the record is
    refused for "items have no codes" with nothing in the page to say why."""
    reference = " ".join(_REFERENCE.read_text().split())

    # FR-001: the code in parentheses at the start of the item.
    assert "1. (I1) A token printed to the first-boot log: `print(token)`" in reference
    assert "starts with its code in parentheses" in reference
    # FR-002: the letter and the counter.
    for letter in ("`S`", "`T`", "`R`", "`I`", "`D`", "`E`", "`L`"):
        assert letter in reference, letter
    assert "starts at 1 for each letter" in reference
    assert "across `Must keep catching` and `Accepts` together" in reference
    # FR-003: a bare code is the record's own, and another model is named.
    assert "A bare code always means this record's own threat" in reference
    assert "threat T1 in `THREAT_MODEL.md`" in reference
    # FR-004: the marker on the flow.
    assert "puts a marker with the item's code on the flow the item targets" in reference
    # FR-005: accepted records aren't backfilled.
    assert "needs a superseding record" in reference
    # #255 FR-013: the reason is the reviewers' bar, not the rule #255 retired.
    assert "the bar the security reviewers judge against" in reference
    assert "edits accepted text" not in reference
    assert "immutable" not in reference


def test_the_reference_tells_the_author_to_show_the_drawing_before_an_accept() -> None:
    """The check compares codes but can't tell which flow a marker sits on, so
    a clean check would otherwise read as "the drawing is right". The plan
    walkthrough found nothing put the drawing in front of the user (FR-024)."""
    reference = " ".join(_REFERENCE.read_text().split())

    assert "render its drawing in light and dark mode" in reference
    assert "show both images to the user" in reference
    assert "wfctl doesn't check which flow a marker sits on" in reference


def test_design_levels_sends_one_control_to_the_record_and_the_system_to_the_baseline() -> None:
    """Upstream's `threat-model` builds a whole-system map and spawns a batch of
    subagents over several minutes. A design session about one control that
    loads it writes the wrong artifact, slowly. `design-levels` names
    `/threat-baseline` as the whole-system skill and sends the agent there
    first when no baseline is committed (FR-015, PR-010)."""
    text = (_SKILLS / "design-levels" / "SKILL.md").read_text()

    assert "`/threat-baseline`" in text
    assert "THREAT_MODEL.md" in text
    assert "Don't load `threat-model`" in text


def test_the_reference_sends_a_removed_controls_forms_to_accepts() -> None:
    """`wfctl doctor` warns about, and accept refuses, a proposed threat model
    with nothing under `Must keep catching` or `Accepts` (#960). The page told
    a record that removes a control to leave the first list empty, and said
    nothing about the second, so it has to say where the forms go instead."""
    reference = " ".join(_REFERENCE.read_text().split())

    assert "A change that removes a control leaves this list empty and says so." not in reference
    assert "lists the forms it no longer catches under `Accepts`" in reference
