"""`acceptance-coverage`: every agreed criterion has a test plan obligation.

On #1212 and #1181 a criterion went missing from the plan even though every
planned task had a test, and nothing compared the issue with the plan. These
cases run `wfctl scope check`, since that is where a reader sees the answer
(`docs/architecture/plan-covers-agreed-criteria.md`).
"""
from __future__ import annotations

# The `branch` fixture is imported, so every test that takes it redefines the
# name.
# ruff: noqa: F811

import pytest

from tests.test_scope import Branch, blob, branch  # noqa: F401  (fixture)

CRITERIA = (
    "A removal keeps discarded commits",
    "A restore works offline",
    "The bundle is listed",
    "A second removal adds nothing",
    "The hook reports a failure",
    "Old bundles are kept",
)


def scope_text(*criteria: str, heading: str = "## Acceptance criteria") -> str:
    items = "".join(f"- [ ] {c}\n" for c in criteria)
    return f"Keep discarded commits\n\n{heading}\n\n{items}"


SCOPE = scope_text(*CRITERIA)


def row(number: int, source: str, disposition: str = "planned") -> str:
    return f"| O{number} | {source} | outcome | unit | {disposition} | C{number} |"


def covering(*numbers: int) -> list[str]:
    return [row(n, f"AC{n}") for n in numbers]


def write_plan(
    branch: Branch, rows: list[str], *, inputs: str | None = None, agreed: str = SCOPE,
) -> None:
    identity = inputs if inputs is not None else f"| agreed-scope.md | {blob(agreed)} |"
    (branch.folder / "test-plan.md").write_text(
        "# Test plan\n\n## Inputs\n\n| Input | Identity |\n| --- | --- |\n"
        f"{identity}\n\n## Obligations\n\n"
        "| ID | Source | Expected outcome | Level | Disposition | Cases |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        + "".join(f"{r}\n" for r in rows)
    )


def agree_to(branch: Branch, text: str = SCOPE) -> None:
    branch.issue(text)
    branch.recorded(agreed=text)
    branch.rows(("2026-12-18", text, "agreed"))


def coverage(branch: Branch) -> tuple[int, list[str]]:
    """The exit code and every line the check prints after the scope's."""
    code, out = branch.run("check")
    lines = out.splitlines()
    start = next((i for i, line in enumerate(lines) if "acceptance-coverage" in line), len(lines))
    return code, lines[start:]


def check(branch: Branch, rows: list[str], text: str = SCOPE) -> tuple[int, list[str]]:
    agree_to(branch, text)
    write_plan(branch, rows, agreed=text)
    return coverage(branch)


ALL_COVERED = "✓ acceptance-coverage: 6 of 6 agreed criteria have an obligation in the test plan"


def test_a_criterion_no_obligation_names_is_reported_and_the_scope_still_matches(
    branch: Branch,
) -> None:
    """C1. The missing criterion is named with both ways out, and the exit code
    stays the scope's, so a caller doesn't try to record a scope change."""
    code, lines = check(branch, covering(1, 3, 4, 5, 6))

    assert code == 0
    assert lines == [
        "✗ acceptance-coverage: 1 of 6 agreed criteria has no obligation in the test plan",
        "    AC2  A restore works offline",
        "  add an obligation whose Source names AC2, or ask the maintainer to amend the issue",
    ]


def test_a_withdrawn_obligation_covers_nothing_and_is_named_with_its_reason(
    branch: Branch,
) -> None:
    """C2. A withdrawn row still names the criterion, so counting mentions
    would read it as covered."""
    rows = [*covering(1, 3, 4, 5, 6), row(5, "AC2", "withdrawn (merged into O2)")]

    _, lines = check(branch, rows)

    assert lines[1:3] == [
        "    AC2  A restore works offline",
        "         O5 named it and is withdrawn (merged into O2)",
    ]


def test_a_criterion_only_an_escalated_obligation_names_waits_on_the_maintainer(
    branch: Branch,
) -> None:
    """C3. Only the maintainer can settle it, so the agent isn't told to add a
    row."""
    rows = [*covering(1, 2, 3, 5, 6), row(7, "AC4", "escalated")]

    _, lines = check(branch, rows)

    assert lines == [
        "⚠ acceptance-coverage: 5 of 6 agreed criteria have an obligation; "
        "1 waits on the maintainer",
        "    AC4  A second removal adds nothing",
        "         O7 is escalated. Decides: maintainer",
    ]


def test_a_plan_written_from_an_earlier_scope_is_not_counted(
    branch: Branch,
) -> None:
    """C4. A plan that never read a later criterion can't be counted against it."""
    agree_to(branch)
    write_plan(branch, covering(1), inputs=f"| agreed-scope.md | {blob('older')} |")

    _, lines = coverage(branch)

    assert lines == [
        "⚠ acceptance-coverage: the test plan was written against an earlier agreed scope, "
        "so coverage isn't checked",
        "  run: /test-planning",
    ]


def test_an_obligation_naming_a_criterion_that_does_not_exist_is_reported(
    branch: Branch,
) -> None:
    """C5. A typo in a number would otherwise leave a criterion uncovered with
    no hint why."""
    rows = [*covering(1, 2, 3, 5, 6), row(4, "AC4, AC9")]

    _, lines = check(branch, rows)

    assert lines == [
        "✗ acceptance-coverage: O4 names AC9, and the agreed scope has 6 criteria",
    ]


def test_a_fully_covered_plan_prints_one_count_line(
    branch: Branch,
) -> None:
    """C6."""
    _, lines = check(branch, covering(1, 2, 3, 4, 5, 6))

    assert lines == [ALL_COVERED]


def test_no_test_plan_is_reported_and_leaves_the_exit_code_alone(
    branch: Branch,
) -> None:
    """C7. A missing plan must not read as covered."""
    agree_to(branch)

    code, lines = coverage(branch)

    assert code == 0
    assert lines == ["ℹ acceptance-coverage: no test plan yet, so there is nothing to check"]


@pytest.mark.parametrize("text, expected", [
    (
        "Title\n\n## acceptance criteria\n\n- [x] Done one\n- [ ] Two\n\n"
        "## Notes\n\n- [ ] Not a criterion\n",
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ),
    (
        "Title\n\n## Tasks\n\n- [ ] One\n",
        "ℹ acceptance-coverage: the agreed scope lists no acceptance criteria, "
        "so there is nothing to cover",
    ),
], ids=["checked-and-later-heading", "no-heading"])
def test_the_criteria_are_the_checkboxes_under_the_acceptance_heading(
    branch: Branch, text: str, expected: str,
) -> None:
    """C8. A ticked item is still a criterion, and a later section isn't."""
    _, lines = check(branch, covering(1, 2), text)

    assert lines == [expected]


def test_several_sources_in_one_cell_count_and_a_longer_number_does_not(
    branch: Branch,
) -> None:
    """C9. `AC20` contains `AC2`, so a text match would cover the wrong one."""
    rows = [*covering(1, 4, 5, 6), row(2, "AC3, FR-003"), row(3, "AC20")]

    _, lines = check(branch, rows)

    assert "    AC2  A restore works offline" in lines
    assert "    AC3  The bundle is listed" not in lines


@pytest.mark.parametrize("plan", [
    "# Test plan\n\n## Inputs\n\n| Input | Identity |\n| --- | --- |\n{inputs}\n",
    "# Test plan\n\n## Inputs\n\n| Input | Identity |\n| --- | --- |\n{inputs}\n\n"
    "## Obligations\n\n| ID | Source | Expected outcome | Level | Disposition | Cases |\n"
    "| --- | --- | --- | --- | --- | --- |\n| O1 | AC1 |\n",
], ids=["no-heading", "short-row"])
def test_a_plan_with_no_readable_obligation_covers_nothing(
    branch: Branch, plan: str,
) -> None:
    """C18. A broken table must not read as covered, and must not crash."""
    agree_to(branch)
    (branch.folder / "test-plan.md").write_text(
        plan.format(inputs=f"| agreed-scope.md | {blob(SCOPE)} |")
    )

    code, lines = coverage(branch)

    assert code == 0
    assert lines[:1] == [
        "✗ acceptance-coverage: 6 of 6 agreed criteria have no obligation in the test plan",
    ]


def test_a_plan_that_read_the_issue_instead_of_the_saved_scope_is_counted(
    branch: Branch,
) -> None:
    """C22. Plans written before the scope was saved list `issue #<n>`."""
    agree_to(branch)
    write_plan(branch, covering(1, 2, 3, 4, 5, 6), inputs=f"| issue #42 | {blob(SCOPE)} |")

    _, lines = coverage(branch)

    assert lines == [ALL_COVERED]


def test_an_issue_row_older_than_the_agreed_scope_is_not_counted(
    branch: Branch,
) -> None:
    """After an amendment renumbers the criteria, an old `AC1` names another one."""
    agree_to(branch)
    write_plan(branch, covering(1, 2, 3, 4, 5, 6), inputs=f"| issue #42 | {blob('other')} |")

    _, lines = coverage(branch)

    assert lines == [
        "⚠ acceptance-coverage: the test plan was written against an earlier agreed scope, "
        "so coverage isn't checked",
        "  run: /test-planning",
    ]


def test_uncovered_criteria_print_before_waiting_ones(
    branch: Branch,
) -> None:
    """C26. The one the agent can fix comes first."""
    rows = [*covering(1, 3, 5), row(7, "AC4", "escalated")]

    _, lines = check(branch, rows)

    assert [line for line in lines if not line.startswith(" ")] == [
        "✗ acceptance-coverage: 2 of 6 agreed criteria have no obligation in the test plan",
        "⚠ acceptance-coverage: 3 of 6 agreed criteria have an obligation; "
        "1 waits on the maintainer",
    ]


def test_a_branch_with_no_agreed_scope_prints_no_coverage_line(
    branch: Branch,
) -> None:
    """C27. The scope check already says nothing is saved."""
    write_plan(branch, covering(1))

    code, out = branch.run("check")

    assert code == 2
    assert "no agreed scope is recorded" in out
    assert "acceptance-coverage" not in out


@pytest.mark.parametrize("break_scope, expected_code", [
    ("changed", 1), ("unread", 2),
])
def test_coverage_prints_and_the_scope_still_sets_the_exit_code(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
    break_scope: str, expected_code: int,
) -> None:
    """C31. A changed or unreadable issue keeps its own code, and the reader
    still learns about the missing criterion."""
    agree_to(branch)
    write_plan(branch, covering(1, 3, 4, 5, 6))
    if break_scope == "changed":
        branch.issue(SCOPE + "- [ ] One more\n")
    else:
        branch.unread("failed", monkeypatch)

    code, lines = coverage(branch)

    assert code == expected_code
    assert lines[:2] == [
        "✗ acceptance-coverage: 1 of 6 agreed criteria has no obligation in the test plan",
        "    AC2  A restore works offline",
    ]


NO_PLAN: list[str] = []
STATES = {
    "covered": (SCOPE, covering(1, 2, 3, 4, 5, 6), "✓ acceptance-coverage: 6 of 6"),
    "uncovered": (SCOPE, covering(1), "✗ acceptance-coverage: 5 of 6"),
    "waiting": (
        SCOPE, [*covering(1, 2, 3, 4, 5), row(6, "AC6", "escalated")],
        "⚠ acceptance-coverage: 5 of 6",
    ),
    "unknown-number": (
        SCOPE, [*covering(1, 2, 3, 4, 5, 6), row(9, "AC9")], "✗ acceptance-coverage: O9 names AC9",
    ),
    "earlier-scope": (SCOPE, covering(1), "⚠ acceptance-coverage: the test plan was written"),
    "no-plan": (SCOPE, NO_PLAN, "ℹ acceptance-coverage: no test plan yet"),
    "no-criteria": (
        "Title\n\nSome prose.\n", covering(1), "ℹ acceptance-coverage: the agreed scope lists no",
    ),
}


@pytest.mark.parametrize("state", STATES)
def test_every_coverage_state_prints_its_line_and_exits_0(
    branch: Branch, state: str,
) -> None:
    """C32. Exit 0 alone is also what the command returns with no coverage
    code, so each state's line is asserted beside it (PR-022)."""
    text, rows, starts = STATES[state]
    agree_to(branch, text)
    if rows:
        inputs = f"| agreed-scope.md | {blob('older')} |" if state == "earlier-scope" else None
        write_plan(branch, rows, inputs=inputs, agreed=text)

    code, lines = coverage(branch)

    assert code == 0
    assert lines and lines[0].startswith(starts), lines


def test_only_the_first_table_under_a_heading_is_read(branch: Branch) -> None:
    """C33. A second table, such as a note's, must not add coverage."""
    rows = [*covering(1, 2, 3, 4, 5), "", "A note.", "", row(6, "AC6")]

    _, lines = check(branch, rows)

    assert lines[:2] == [
        "✗ acceptance-coverage: 1 of 6 agreed criteria has no obligation in the test plan",
        "    AC6  Old bundles are kept",
    ]


def test_a_criterion_with_a_terminal_escape_prints_it_as_text(
    branch: Branch,
) -> None:
    """Anyone who can edit the issue reaches this terminal."""
    text = scope_text("Hide \x1b[2K this")

    _, lines = check(branch, [row(1, "FR-1")], text)

    assert "    AC1  Hide \\x1b[2K this" in lines


def test_an_escaped_pipe_stays_inside_its_cell(branch: Branch) -> None:
    """A shifted column would read a withdrawn obligation as covering."""
    rows = [*covering(1, 2, 3, 4, 5),
            r"| O6 | AC6 | a \| b | unit | withdrawn (merged into O1) | C6 |"]

    _, lines = check(branch, rows)

    assert "         O6 named it and is withdrawn (merged into O1)" in lines


@pytest.mark.parametrize("text", [
    "Title\n\n### Acceptance criteria\n\n* [ ] One\n+ [ ] Two\n\n### Notes\n\n- [ ] No\n",
    "Title\n\n## Acceptance criteria\n\n1. [ ] One\n```\n## not a heading\n- [ ] not one\n```\n"
    "- [ ] Two\n",
], ids=["deeper-heading-other-markers", "numbered-and-fenced"])
def test_the_criteria_are_read_in_the_other_ways_markdown_writes_them(
    branch: Branch, text: str,
) -> None:
    """A list this reader misses passes unchecked, and GitHub's issue forms
    write `###` headings."""
    _, lines = check(branch, covering(1, 2), text)

    assert lines == [
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ]


def test_a_withdrawn_obligation_may_name_a_criterion_that_was_removed(
    branch: Branch,
) -> None:
    """The maintainer removes a criterion and the agent withdraws its row, so
    nothing is left to fix."""
    rows = [*covering(1, 2, 3, 4, 5, 6), row(9, "AC9", "withdrawn (removed)")]

    _, lines = check(branch, rows)

    assert lines == [ALL_COVERED]


def test_a_capitalized_disposition_covers_nothing(branch: Branch) -> None:
    """`Withdrawn` must not read as covered."""
    rows = [*covering(1, 2, 3, 4, 5), row(6, "AC6", "Withdrawn (merged)")]

    _, lines = check(branch, rows)

    assert "         O6 named it and is withdrawn (merged)" in lines


@pytest.mark.parametrize("fence", [
    "```a``` is inline code\n",
    "````\n```\n## still code\n````\n",
    "~~~\n```\n~~~\n",
], ids=["inline-backticks", "shorter-inner-fence", "other-inner-fence"])
def test_only_a_real_fence_hides_the_criteria_after_it(branch: Branch, fence: str) -> None:
    """A criterion skipped as code passes unchecked."""
    text = f"Title\n\n## Acceptance criteria\n\n- [ ] One\n{fence}- [ ] Two\n"

    _, lines = check(branch, covering(1, 2), text)

    assert lines == [
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ]


@pytest.mark.parametrize("text", [
    "Title\n\n### Why acceptance criteria get lost\n\nProse.\n\n## Acceptance criteria\n\n"
    "- [ ] One\n- [ ] Two\n",
    "Title\n\n## Acceptance criteria\n\n- [ ] One\n\n    ```\n\n- [ ] Two\n",
    "Title\n\n## Acceptance criteria\n\n- [ ] One\n- [ ] Two\n\n# Notes\n\n- [ ] Not one\n",
    "Title\n\n# Acceptance criteria\n\n- [ ] One\n- [ ] Two\n",
    "Title\n\nAcceptance criteria\n===\n\n- [ ] One\n- [ ] Two\n",
], ids=[
    "heading-that-only-mentions", "indented-code", "top-level-heading-ends",
    "level-1-heading", "underlined-heading",
])
def test_the_criteria_are_read_the_way_github_renders_them(
    branch: Branch, text: str,
) -> None:
    """A real list hidden from the check passes unchecked."""
    _, lines = check(branch, covering(1, 2), text)

    assert lines == [
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ]


@pytest.mark.parametrize("quoted", [
    "> ## Example\n",
    "> - [ ] not one of ours\n",
], ids=["quoted-heading", "quoted-item"])
def test_a_quoted_block_neither_ends_the_list_nor_adds_to_it(
    branch: Branch, quoted: str,
) -> None:
    """A quoted example is someone else's list, not the agreed one."""
    text = (
        "Title\n\n> ## Acceptance criteria\n> - [ ] old\n\n## Acceptance criteria\n\n"
        f"- [ ] One\n\n{quoted}\n- [ ] Two\n"
    )

    _, lines = check(branch, covering(1, 2), text)

    assert lines == [
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ]


def test_a_bullet_without_a_checkbox_is_not_a_criterion(branch: Branch) -> None:
    """An issue often explains a criterion in a plain bullet beside it, which
    would otherwise ask the plan to cover the explanation."""
    text = "Title\n\n## Acceptance criteria\n\n- [ ] One\n- a note about it\n- [ ] Two\n"

    _, lines = check(branch, covering(1, 2), text)

    assert lines == [
        "✓ acceptance-coverage: 2 of 2 agreed criteria have an obligation in the test plan",
    ]


@pytest.mark.parametrize("words", [("planned", "escalated"), ("escalated", "planned")])
def test_a_covered_criterion_still_reports_the_obligation_that_waits(
    branch: Branch, words: tuple[str, str],
) -> None:
    """One planned row beside an escalated one read as fully covered, so the
    held part of the criterion was reported nowhere."""
    rows = [*covering(2, 3, 4, 5, 6), row(7, "AC1", words[0]), row(8, "AC1", words[1])]
    held = 7 + words.index("escalated")

    _, lines = check(branch, rows)

    assert lines == [
        "⚠ acceptance-coverage: 6 of 6 agreed criteria have an obligation; "
        "1 waits on the maintainer",
        "    AC1  A removal keeps discarded commits",
        f"         O{held} is escalated. Decides: maintainer",
    ]


@pytest.mark.parametrize("word", ["", "someday", "plannedd", "TBD"])
def test_a_disposition_the_contract_does_not_list_covers_nothing(
    branch: Branch, word: str,
) -> None:
    """Any word but `withdrawn` or `escalated` counted as covered, so an empty
    cell read as planned work."""
    _, lines = check(branch, [*covering(2, 3, 4, 5, 6), row(7, "AC1", word)])

    assert lines[0] == (
        f"✗ acceptance-coverage: O7 has the disposition '{word}', which covers nothing"
    )
    assert "1 of 6 agreed criteria has no obligation" in lines[1]


@pytest.mark.parametrize("word", [
    "reused", "exemption claimed", "accepted risk (maintainer, issue #42)", "**planned**",
])
def test_every_disposition_the_contract_lists_covers(branch: Branch, word: str) -> None:
    """The stricter reading keeps accepting what a plan is told to write."""
    _, lines = check(branch, [*covering(2, 3, 4, 5, 6), row(7, "AC1", word)])

    assert lines == [ALL_COVERED]


@pytest.mark.parametrize("cases", ["", "—", "none yet"])
def test_a_planned_obligation_with_no_case_covers_nothing(branch: Branch, cases: str) -> None:
    """Naming a criterion in `Source` was enough, with nothing planned to show
    it."""
    bare = f"| O7 | AC1 | outcome | unit | planned | {cases} |"

    _, lines = check(branch, [*covering(2, 3, 4, 5, 6), bare])

    assert lines[0] == "✗ acceptance-coverage: O7 names a criterion and lists no case"
    assert "1 of 6 agreed criteria has no obligation" in lines[1]


@pytest.mark.parametrize("aside", [
    "## Notes about acceptance criteria", "### Acceptance criteria history",
])
def test_a_heading_that_mentions_the_criteria_does_not_hide_the_real_list(
    branch: Branch, aside: str,
) -> None:
    """The first heading that mentioned the words won, so a checkbox under a
    notes heading replaced every real criterion."""
    text = f"Title\n\n{aside}\n\n- [ ] an aside\n\n" + scope_text(*CRITERIA).split("\n\n", 1)[1]

    _, lines = check(branch, covering(1), text)

    assert lines[0] == (
        "✗ acceptance-coverage: 5 of 6 agreed criteria have no obligation in the test plan"
    )


@pytest.mark.parametrize("disposition", [
    "accepted risk",
    "accepted risk pending approval",
    "accepted risk (maintainer)",
    "accepted risk (, issue #42)",
    "accepted risk (maintainer, )",
    "accepted risk (<person>, <where>)",
    "accepted risk (maintainer, pending)",
    "accepted risk (maintainer, issue #42) pending approval",
    "accepted risk (maintainer) declined, see the thread (#43)",
    "accepted risk (maintainer, issue #42) was declined (#43)",
])
def test_an_incomplete_accepted_risk_covers_nothing(branch: Branch, disposition: str) -> None:
    """The word alone covered the criterion, so a risk nobody had accepted read
    as settled."""
    _, lines = check(branch, [*covering(2, 3, 4, 5, 6), row(7, "AC1", disposition)])

    assert lines[0] == (
        f"✗ acceptance-coverage: O7 has the disposition '{disposition}', which covers nothing. "
        "An accepted risk reads `accepted risk (<person>, <where>)`"
    )
    assert "1 of 6 agreed criteria has no obligation" in lines[1]


@pytest.mark.parametrize("disposition", [
    "accepted risk (maintainer, https://github.com/acme/todo-api/issues/4)",
    "accepted risk (maintainer, the todo-api tracker, issue 4)",
    "accepted risk (maintainer, PR #12 (second thread))",
])
def test_a_complete_accepted_risk_covers_its_criterion(branch: Branch, disposition: str) -> None:
    """A repository named for a word such as "todo" read as a pending approval."""
    _, lines = check(branch, [*covering(2, 3, 4, 5, 6), row(7, "AC1", disposition)])

    assert lines == ["✓ acceptance-coverage: 6 of 6 agreed criteria have an obligation in the test plan"]


def test_a_bolded_withdrawn_gives_its_reason_without_the_word(branch: Branch) -> None:
    """The reason was cut from the cell by the word's length, asterisks and all."""
    rows = [*covering(1, 3, 4, 5, 6), row(5, "AC2", "**withdrawn** (merged into O2)")]

    _, lines = check(branch, rows)

    assert "         O5 named it and is withdrawn (merged into O2)" in lines
