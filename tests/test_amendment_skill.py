"""The skills describe what the record gate does with an accepted record (#255).

Before #255, `architecture-decisions` said an accepted record's body is never
edited, while 35 accepted records carried `amended` Log lines and the accept
already wrote a new `accepted` line after one. An agent reading the skill and
an agent reading the records learned opposite rules, and the gate enforced
neither. These tests hold the skills to the rule the gate now enforces
(`docs/architecture/amended-record-needs-new-accept.md`).
"""
from importlib.resources import files
from pathlib import Path

_SKILLS = Path(str(files("wfctl"))) / "agents" / "skills"


def _read(*parts: str) -> str:
    """The file with its whitespace collapsed, so a phrase wrapped across two
    lines still matches."""
    return " ".join((_SKILLS.joinpath(*parts)).read_text().split())


def test_architecture_decisions_says_when_an_accepted_record_is_amended() -> None:
    """FR-012 and FR-017. The author chooses between an amendment and a new
    record while reading this skill, so it names both paths, the line the guard
    looks for, and the accept the user gives."""
    text = _read("architecture-decisions", "SKILL.md")

    assert "## Amending an accepted record" in text
    assert "append an `amended` line" in text
    assert "the user accepts the record again with `wfctl arch accept`" in text
    assert "A changed decision is a new record" in text
    assert "An amendment doesn't change the record's `## Threat model` section" in text
    assert "The body is never edited" not in text
    assert "immutable" not in text
    assert "since an accepted record isn't edited" not in text


def test_architecture_decisions_names_the_guards_base_and_every_ending_status() -> None:
    """Security review rounds 1 and 2 had the skill say the guard compares
    against the trunk, where it compares against the commit the branch left
    from, and leave out `rejected`, which the code reads as ending a record.
    Code review round 3 (c1) found no test held either phrase."""
    text = _read("architecture-decisions", "SKILL.md")

    assert "its copy at the commit where the branch left the trunk" in text
    assert "`superseded`, `retired`, or `rejected`" in text


def test_both_skills_say_to_check_an_amendment_before_asking_for_the_accept() -> None:
    """An older record with no drawing or `diagram` field fails the accept, so
    an amendment to one held the PR on an accept that couldn't succeed (code
    review round 2, c2). The fix is these two sentences, and code review
    round 3 (c1, c2) found no test held them."""
    decisions = _read("architecture-decisions", "SKILL.md")
    opening = _read("opening-a-change", "SKILL.md")

    assert "Run `wfctl arch check-accept <slug>` before you ask the user" in decisions
    assert "An amendment is the exception" in decisions
    assert "run `wfctl arch check-accept <slug>`, and fix what it lists" in opening
    assert "superseded, retired, or rejected" in opening


def test_opening_a_change_accepts_every_agreed_record_with_one_command() -> None:
    """Issue #756. Claude Code asks the user once for each command, so an agent
    that runs one command for each record still makes them approve each one.
    The check takes several names too, and runs first."""
    text = _read("opening-a-change", "SKILL.md")

    assert "run `wfctl arch check-accept <slug>...` with every record you'll ask about" in text
    assert "run `wfctl arch accept <slug>...` once, naming every record they agreed to" in text


def test_opening_a_change_says_what_to_do_for_each_new_refusal() -> None:
    """FR-018. The agent meets the refusals when it opens the PR, and the
    unaccepted entry used to send it to `agent-accept`, which refuses every
    amended trunk record."""
    text = _read("opening-a-change", "SKILL.md")

    assert "**An accepted record edited without its `Log`.**" in text
    assert "with no amended line" in text
    assert "changes or deletes a Log line" in text
    assert "and also marks it" in text
    assert "`(amended, not accepted since)`" in text
    assert "`agent-accept` refuses a record that was on the trunk" in text


def test_testing_policy_and_level_3_records_keep_the_supersede_path_for_their_own_reason() -> None:
    """FR-019. Both skills gave "an accepted record isn't edited" as the reason,
    which is the rule #255 retired, so the supersede path had no reason left."""
    testing = _read("testing-strategy", "SKILL.md")
    design = _read("software-design-decisions", "SKILL.md")

    assert "An accepted record isn't edited" not in testing
    assert "the bar every change's tests are judged against" in testing
    assert "its body is not edited" not in design
    assert "no check holds a PR until the user accepts a change to one" in design
