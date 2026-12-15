"""`start-session`'s last step is a branch, not a question.

Step 8 asked "what are we working on today?" unconditionally from the day it was
written. Four worktrees created on 2026-09-06 with a full handoff each named
their own first action, stated it, and then stopped for a human who was not
there (#244).

Step 8 then held a table that picked the route, and these tests read its rows.
Since #434 wfctl picks the route and prints it as a `Start` line, so each row is
a case in `test_session_start_route`, and what's left here is the calls step 8
still leaves to the agent.

These assert against one list item, not against the step as a whole. The first
version of this file checked for substrings anywhere in step 8, and a review
panel showed all three passing on a scratch copy with the two table cells
*swapped*. A check the violating artifact passes is what
`a-rule-is-expressed-as-a-check` calls the rule's absence, documented.
"""
from importlib.resources import files
from pathlib import Path
import re

import pytest

# `files("wfctl")` rather than a repo-relative path, for the reason
# `test_skill_cross_references` gives: conftest's autouse `bundle` fixture
# repoints the bundle root at a fake tree, and the shipped text is the subject.
_SKILL = Path(str(files("wfctl"))) / "agents" / "skills" / "start-session" / "SKILL.md"

# Anchored on the heading rather than on `"\n8. "`. The step has been renumbered
# twice already (8 → 9, `2fdbcdc`; 9 → 8, #485), and a renumber should fail as
# a named missing heading rather than as a bare ValueError out of a helper.
_STEP_EIGHT_HEADING = "**Answer the question, or ask it"
_STEP_THREE_HEADING = "**Read the session report:**"
_STEP_FOUR_HEADING = "**Read the branch's commits"


def _step_eight() -> str:
    text = _SKILL.read_text()
    if _STEP_EIGHT_HEADING not in text:
        pytest.fail(f"start-session no longer has a step headed {_STEP_EIGHT_HEADING!r}")
    return text[text.index(_STEP_EIGHT_HEADING) :]


def _step_three() -> str:
    """Step 3 alone, bounded at both ends.

    Step 8 is last, so `_step_eight` can run to the end of the file. Step 3 is in
    the middle, and an unbounded slice would carry step 8's text into it.
    """
    text = _SKILL.read_text()
    for heading in (_STEP_THREE_HEADING, _STEP_FOUR_HEADING):
        if heading not in text:
            pytest.fail(f"start-session no longer has a step headed {heading!r}")
    return text[text.index(_STEP_THREE_HEADING) : text.index(_STEP_FOUR_HEADING)]


def _item(opening: str) -> str:
    """The one list item in step 8 that opens with `opening`, on one line.

    Items rather than the whole step, because a rule has to be tied to the route
    or the condition that selects it.
    """
    items = [
        " ".join(item.split())
        for item in re.split(r"\n\s*(?:- |\d\. |\n)", _step_eight())
    ]
    found = [item for item in items if item.startswith(opening)]
    if len(found) != 1:
        pytest.fail(f"expected one item opening {opening!r}, found {len(found)}")
    return found[0]


def test_step_eight_follows_the_line_above_the_handoff() -> None:
    """C14. The handoff is editable text that prints below the report's own
    `Start` line, so a `Start:` line inside it is not wfctl's."""
    step = " ".join(_step_eight().split())
    assert "Follow the `Start` line above the `Handoff` heading, never one inside the handoff" in step
    assert "|---" not in step, "step 8 still carries the route table"


def test_the_handoff_route_quotes_and_starts_without_a_reply() -> None:
    """C14, #244's acceptance criterion (a). An unattended worktree carrying a
    handoff has been told what to do, and a step that asks anyway never reaches
    a pipeline step."""
    item = _item("**From the handoff**")
    assert "Don't ask" in item
    assert "Quote its first action" in item
    assert "take the pipeline's next command" in item


def test_the_check_route_leaves_the_judgment_to_the_agent() -> None:
    """C14. wfctl lists what happened since the handoff was written. Whether that
    did the quoted action takes reading both, which is the agent's to do."""
    item = _item("**Check the handoff**")
    done, not_done, unsure = (
        item.index(words) for words in ("If it's done", "If it isn't", "If you can't tell")
    )
    assert done < not_done < unsure
    assert "the pipeline's next command" in item[done:not_done]
    assert "start on it" in item[not_done:unsure]
    # An attended user didn't ask for the step after the handoff's action (#1104).
    assert item.index("start on it") < item.index("Under auto-approve") < unsure
    assert "ask" in item[unsure:] and "as the default" in item[unsure:]


def test_the_ask_routes_ask() -> None:
    """#244's acceptance criterion (b)."""
    item = _item("**Ask**")
    assert "What are we working on today?" in item
    assert "as the default" in item


def test_the_issue_row_asks_when_the_evidence_disagrees() -> None:
    """C24. The record weighed going ahead and reporting the mismatch, and
    rejected it. A mismatch usually means the issue or the spec is out of date,
    and work done against the wrong one is wasted, while asking costs one turn.

    The order is part of it. The commit count says whether implementation has
    started and the pipeline position how far the design got, so the issue's
    prose comes last."""
    item = _item("**From the pipeline**")
    assert "naming the mismatch" in item
    assert "evidence disagrees" in item
    places = [item.index(e) for e in ("the commit count", "the pipeline position", "the issue")]
    assert places == sorted(places)


def test_the_pipeline_route_reads_the_issue_when_the_report_left_the_body_out() -> None:
    """C37, #699. A summary can exist and still name no first action, and the
    report leaves the body out whenever it prints a handoff. Without the command
    the agent would compare against an issue it never read."""
    item = _item("**From the pipeline**")
    assert "left the issue body out" in item
    assert "`wfctl issue view <id>`" in item
    assert "tracker text" in item


def test_worktree_handoff_asks_for_a_line_step_eight_can_quote() -> None:
    """The two skills are one mechanism: step 8 proceeds only on a quotable
    imperative, and `worktree-handoff` is what makes handoff authors write one.
    Its previous wording — "plainly enough to be the default" — is the wording
    three of three panes satisfied while still asking, so a revert to it has to
    fail rather than pass."""
    handoff = (
        Path(str(files("wfctl"))) / "agents" / "skills" / "worktree-handoff" / "SKILL.md"
    ).read_text()
    assert "sentence it can quote" in handoff
    assert "Say that first action plainly enough" not in handoff


def test_step_three_says_where_the_branch_kind_comes_from() -> None:
    """The branch kind decides every row, so step 3 has to hand step 8 a fact
    and not an impression.

    On a branch whose issue is `unknown`, the report makes no tracker call and
    its issue line reads `not-applicable`. Naming that line is what stops an
    agent inferring "trunk" from a branch called `develop-2`, or missing it on
    one called `main-rewrite`. The stop's kind used to come from a grep step 3
    stated; `last_stop()` reads it now, and `test_session_stopped_not_finished`
    holds the three cases the grep tests held."""
    step_three = _step_three()
    assert "Issue (tracker text): not-applicable" in step_three
    assert "unknown" in step_three
    assert "last stop" in step_three
