"""The `plan-review` skill and the `/plan-review` command stay on their own
sides of the line `plan-review-boundaries` draws.

The skill holds the review method and names no runner. The command holds
everything tied to this pipeline: which mode a run is in, where the report and
the plan copy go, and the scan file. Both are prose under `wfctl/agents/`, which
`install-skills` copies and nothing else reads, so a line that drifts across the
boundary, or a report example that drifts from the two lines wfctl reads, ships
green unless a test here reads the shipped files.
"""
from __future__ import annotations

import json
import re
import shlex
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_review import commit, push_to_main, review_repo
from wfctl._plan_review import COPY_NAME, REPORT_NAME, read_report
from wfctl.arch import _records as _arch
from wfctl.cli import app
from wfctl.evidence import _plan_corrections

# Resolved through `files("wfctl")` for `test_skill_cross_references`' reason:
# conftest's autouse `bundle` fixture repoints `install.BUNDLE_ROOT` at a fake
# tree, and reading the real shipped one is this file's whole purpose.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL_DIR = _AGENTS / "skills" / "plan-review"
_WRAPPER = _AGENTS / "commands" / "plan-review.md"

# The runner's vocabulary, which the method must never carry (FR-019). The
# first three are the ones the design record's Verification names. `wfctl` is
# the runner itself, and a method that names it reads correctly under one
# pipeline only, which is the baseline the record rejected.
_RUNNER_WORDS = ("/speckit.", "[NEEDS CLARIFICATION", "checklists/", "wfctl")

# A bold list head in upper case, such as `1. **BLOCKER** means ...`. The
# skill writes its priorities in this form and nothing else in it, so the
# pattern reads the priority list without depending on its surrounding words.
_PRIORITY_HEAD = re.compile(r"^\s*(?:\d+\.|-) \*\*([A-Z]{3,})\*\*", re.M)

_IDENTITY = re.compile(r"^[0-9a-f]{40}$")
_PATH = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*$")


def _method_files() -> list[Path]:
    """`SKILL.md` and every reference beside it, which together are the method."""
    skill = _SKILL_DIR / "SKILL.md"
    assert skill.exists(), f"the plan-review skill does not ship: {skill}"
    return [skill, *sorted((_SKILL_DIR / "references").glob("*.md"))]


def _wrapper() -> str:
    assert _WRAPPER.exists(), f"the /plan-review command does not ship: {_WRAPPER}"
    return _WRAPPER.read_text()


def _example() -> str:
    """The report example in `references/report-format.md`: the one fenced
    markdown block that carries a `## Reviewed inputs` section."""
    text = (_SKILL_DIR / "references" / "report-format.md").read_text()
    blocks = [
        b for b in re.findall(r"```markdown\n(.*?)```", text, re.DOTALL)
        if "## Reviewed inputs" in b
    ]
    assert len(blocks) == 1, f"expected one report example, found {len(blocks)}"
    return blocks[0]


def _input_rows(example: str) -> list[list[str]]:
    """The cells of every data row in the example's `## Reviewed inputs` table,
    header and separator left out."""
    lines = example.splitlines()
    start = lines.index("## Reviewed inputs")
    rows = []
    for line in lines[start + 1:]:
        if line.startswith("#"):
            break
        if line.startswith("|"):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return [r for r in rows[1:] if not all(set(c) <= {"-", ":"} for c in r)]


def _verdict_rule() -> str:
    """The wrapper's verdict rule, from its `**Verdict` lead to the paragraph's end."""
    text = _wrapper()
    start = text.index("**Verdict")
    end = text.find("\n\n", start)
    return text[start:] if end == -1 else text[start:end]


def test_the_method_names_no_runner() -> None:
    """FR-019 and SC-005, as `plan-review-boundaries` § Verification states them.

    The way the split fails is drift back into the skill: a later edit adds a
    `/speckit.tasks` line to the method because it was the nearest file, and
    nothing flags that edit at review time. The skill then reads correctly under
    one pipeline only, and a renamed step has to touch the method again.
    """
    offenders = [
        f"{path.relative_to(_SKILL_DIR)}:{n}: {word}"
        for path in _method_files()
        for n, line in enumerate(path.read_text().splitlines(), 1)
        for word in _RUNNER_WORDS
        if word in line
    ]
    assert not offenders, offenders


def test_the_report_example_carries_both_lines_wfctl_reads(tmp_path: Path) -> None:
    """FR-007: the constants in `_plan_review` hold against the example the
    same wheel ships.

    `BLOCKER_COUNT_LINE` takes the whole line and `PLAN_IDENTITY_ROW` takes
    exactly `plan.md` in the first cell and 40 lowercase hex characters in the
    second. An example written as `BLOCKER: 0 (none open)` or with a placeholder
    identity teaches every review to write a report the reader cannot read, and
    the pass then holds on "records no BLOCKER count" after every clean review.
    """
    report = tmp_path / REPORT_NAME
    report.write_text(_example())

    read = read_report(report)

    assert read.plan_identity is not None and _IDENTITY.match(read.plan_identity)
    assert read.open_blockers is not None


def test_the_other_input_rows_are_spelled_the_way_the_wrapper_checks_them() -> None:
    """contracts/report-format.md § The other input rows.

    wfctl never reads these rows, but the wrapper does, to choose between
    revising and reviewing. A row whose identity cell says `missing`, or holds a
    placeholder, is one the input check reads as changed on every run, so every
    `/plan-review` with a BLOCKER open reviews instead of revising, with no error
    to say why. The candidate skill spelled an absent input `missing`.

    The report records no row for itself, since a row naming the file it sits
    in can never match.
    """
    rows = _input_rows(_example())
    others = [r for r in rows if r[0] != "plan.md"]

    assert others, "the example records no input beside plan.md"
    bad = [
        r[:2] for r in others
        if not _PATH.match(r[0]) or not (_IDENTITY.match(r[1]) or r[1] == "absent")
    ]
    assert not bad, bad
    assert any(r[1] == "absent" for r in others), "no row shows how an absent input is spelled"
    assert not any("missing" in r[1] for r in rows)
    assert REPORT_NAME not in [r[0] for r in rows]


def test_the_skill_and_the_verdict_rule_name_the_same_three_priorities() -> None:
    """FR-013 and FR-016, as `plan-review-severity` § Verification states them.

    A fourth priority added to the skill and not to the verdict rule is a
    finding the verdict never reads, which is the QUESTION the record removed,
    back under another name. The report's summary count lines are the third
    place the list is written, so they are held to it too.
    """
    skill = (_SKILL_DIR / "SKILL.md").read_text()
    priorities = _PRIORITY_HEAD.findall(skill)
    summary = _example().split("## Summary", 1)[1].split("\n## ", 1)[0]

    assert priorities == ["BLOCKER", "MAJOR", "MINOR"]
    assert set(re.findall(r"\b[A-Z]{4,}\b", _verdict_rule())) == set(priorities)
    assert re.findall(r"^([A-Z]+): ", summary, re.M) == priorities


def test_no_question_priority_survives_anywhere_in_the_pass() -> None:
    """`plan-review-severity`: a missing answer is a `Missing Information`
    finding graded by what it blocks, never a grade of its own.

    Checked across every file rather than only in the priority list, because
    the candidate named QUESTION in its rubric, its report format, its summary
    step, and a lens, and a single survivor tells a reviewer the grade exists.
    """
    offenders = [
        str(path.relative_to(_AGENTS))
        for path in [*_method_files(), _WRAPPER]
        if "QUESTION" in path.read_text()
    ]
    assert not offenders, offenders


def test_the_command_names_the_skill_by_path_and_the_agent_may_invoke_it() -> None:
    """FR-020, and `plan-review-boundaries` § Verification's second test.

    A wrapper that names the skill by phrase rather than path reaches it only
    when the agent happens to search for the phrase, and a wrapper carrying
    `disable-model-invocation` is refused on exactly the unattended route
    `wfctl status` hands it (#473). Either one stops the pipeline at the pass
    with the pass still reading outstanding.
    """
    assert ".agents/skills/plan-review/SKILL.md" in _wrapper()
    assert "disable-model-invocation" not in _arch._frontmatter(_wrapper())


def test_the_command_writes_where_the_reader_reads() -> None:
    """The report and copy names are `_plan_review`'s constants, and the
    wrapper is the only place a path for either is written (research R7).

    A rename on one side alone leaves the reader looking for a report no review
    writes, and every feature then reads "no report" after a finished review.
    """
    text = _wrapper()

    assert f"FEATURE_DIR/{REPORT_NAME}" in text
    assert f"FEATURE_DIR/{COPY_NAME}" in text


def test_the_command_is_granted_every_command_it_tells_the_agent_to_run() -> None:
    """contracts/plan-review-command.md § Frontmatter.

    `allowed-tools` is a ceiling on the whole turn, so an instruction without its
    grant reads correctly and cannot run. Under auto-approve that is a permission
    prompt nobody answers, one tool call into the pass. `cp` and
    `git diff --no-index` are the two research R7 added for the plan copy, and
    `git hash-object` is the one the input check and the copy check both need.
    """
    allowed = _arch._frontmatter(_wrapper()).get("allowed-tools", "")
    needed = (
        "Read", "Glob", "Write", "Edit",
        "Bash(wfctl status*)", "Bash(wfctl feature-paths*)",
        "Bash(git hash-object*)", "Bash(mkdir*)",
        "Bash(cp*)", "Bash(git diff --no-index*)", "Bash(wfctl review findings*)",
    )
    missing = [grant for grant in needed if grant not in allowed]
    assert not missing, missing
    # Since #598 the scan file sits in the spec folder and isn't committed, so a
    # grant for the commit or the check is a grant nothing asks for.
    for gone in ("Bash(git commit*)", "Bash(wfctl arch check*)"):
        assert gone not in allowed, gone


def test_the_skill_is_never_mirrored() -> None:
    """Research R13. `mirror-supersedes-the-wrapper` drops a mirrored skill's
    wrapper on the Claude layer and requires that the wrapper carry nothing its
    skill does not. This wrapper carries the pipeline half of the pass by
    design, so mirroring the skill would delete the mode choice, the paths, and
    the scan file on the layer where the pass is used most, and nothing would
    report it.
    """
    from wfctl.cli import _MIRRORED_SKILLS

    assert "plan-review" not in _MIRRORED_SKILLS


def test_none_of_the_candidates_runner_files_ship() -> None:
    """FR-021. The candidate carried a Codex `agents/` metadata file, a
    `wfctl.json.fragment` declaring the pass, a JSON sidecar, and a
    `wfctl-integration.md` reference. The pass is built in, so the fragment
    would declare a pass that collides with wfctl's own, and the integration
    notes are the wrapper's content under a name the method would read.
    """
    _method_files()
    shipped = [p.relative_to(_SKILL_DIR) for p in _SKILL_DIR.rglob("*") if p.is_file()]
    offenders = [
        str(p) for p in shipped
        if "agents" in p.parts
        or p.suffix == ".json"
        or p.name in {"wfctl.json.fragment", "wfctl-integration.md"}
    ]
    assert not offenders, offenders


def test_an_open_test_plan_blocker_sends_the_next_run_to_review() -> None:
    """Revise mode edits only `plan.md`, and `test-plan.md` is not a checked
    input row, so a BLOCKER citing the test plan was revised on every run with
    nothing changed until the stall count stopped the pipeline, as CodeRabbit
    found on PR #924. Routing such a finding to review lets a refined test plan
    clear it."""
    text = _WRAPPER.read_text()
    start = text.index("### The input check, before choosing\n")
    check = " ".join(text[start : text.index("\n## ", start)].split())
    assert "cites `test-plan.md`" in check


def test_the_mode_table_sends_an_open_test_plan_blocker_to_review() -> None:
    """The mode table is what an agent reads to choose a mode. A rule that
    lived only in the prose below it left the table's revise row choosing
    revise for a test-plan BLOCKER, as both code reviewers found."""
    rows = [line for line in _WRAPPER.read_text().splitlines() if line.startswith("| ")]
    assert any("cites `test-plan.md`" in row and row.rstrip().endswith("| review |") for row in rows)


def test_a_review_refines_the_test_plan_before_it_rereads_an_open_finding() -> None:
    """Routing a test-plan BLOCKER to review isn't enough on its own. Review
    mode ran `/test-planning` only for a missing file, so an unattended
    pipeline reviewed the same test plan until the review cap stopped it."""
    text = " ".join(_WRAPPER.read_text().split())
    section4 = text[text.index("## 4. What this pipeline names") : text.index("## 5. Where the review writes")]
    assert "an open BLOCKER that cites `test-plan.md`" in section4


def test_a_blocker_citing_both_plans_is_revised_in_both() -> None:
    """A BLOCKER citing `test-plan.md` went to review on every run, and review
    can't edit `plan.md`. A finding that also needed a `plan.md` change then
    stayed open with each run repeating the same route, as CodeRabbit found
    on PR #924. Revise mode takes such a finding, edits `plan.md`, and runs
    `/test-planning` for the test plan's half."""
    text = _WRAPPER.read_text()
    rows = [line for line in text.splitlines() if line.startswith("| ")]
    assert any("cites `test-plan.md` and not `plan.md`" in row and row.rstrip().endswith("| review |") for row in rows)
    flat = " ".join(text.split())
    revise = flat[flat.index("## 3. The revise mode") : flat.index("## 4. What this pipeline names")]
    assert "cites both `plan.md` and `test-plan.md`" in revise
    assert "/test-planning" in revise


def test_the_mode_list_says_a_revision_can_refine_the_test_plan() -> None:
    """The mode list said a revision writes nothing but `plan.md`. A BLOCKER
    citing both `plan.md` and `test-plan.md` goes to revise mode, which runs
    `/test-planning` for its test plan half, so the list contradicted the mode
    table below it."""
    text = _WRAPPER.read_text()
    head = " ".join(text.split("The method lives in")[0].split())
    assert "writes nothing else" not in head
    assert "/test-planning" in head


# #1065 items 1 and 2: a `done` pass with nothing changed reviews nothing, and
# the input check names the rows it runs on. The helpers read the shipped
# wrapper rather than a fixture, since the wrapper is what the agent follows.


def _mode_rows() -> list[str]:
    """Every data row of section 1's mode table, as written."""
    text = _wrapper()
    table = text[text.index("| The pass reads | Mode |") : text.index("### The input check")]
    return [line for line in table.splitlines() if line.startswith("| `")]


def _outcome(row: str) -> str:
    """The mode cell, the row's last."""
    return row.rstrip().rstrip("|").split("|")[-1].strip()


def _flat(start: str, end: str) -> str:
    """The wrapper's text from `start` to `end`, whitespace collapsed, so a
    phrase wrapped across lines still matches."""
    text = " ".join(_wrapper().split())
    begin = text.index(start)
    return text[begin : text.index(end, begin)]


def _input_check() -> str:
    return _flat("### The input check, before choosing", "## 2. The method")


def _below_the_table() -> str:
    return _flat("`no review recorded` means", "### The input check")


def test_the_input_check_names_its_rows_and_never_the_scan_row() -> None:
    """#1065 item 2 (C1). The check ran "on the first two rows", which read
    literally are the scan row and the revise row, so a scan run with a changed
    input could turn writing a missing scan section into a review round."""
    check = _input_check()

    assert "first two rows" not in check
    assert "`N BLOCKER findings open` rows" in check
    assert "`done` rows" in check
    assert "scan row never runs" in check


def test_the_report_lists_the_test_plan_by_its_planned_part() -> None:
    """The report gave the whole file's hash, which any edit to `Assessment`
    changes. `wfctl review findings` then had to compare a test plan fix with
    another review's report, and took an unchanged test plan as the fix (#1182).
    The input check has to skip the new row, since its name isn't a path."""
    text = " ".join(_wrapper().split())
    item = text[text.index("6. The test plan, `FEATURE_DIR/test-plan.md`"):text.index("7. The testing review's report")]
    skipped = text[text.index("The checked rows are every row except four"):text.index("For each checked row")]

    assert "`test-plan.md (planned part)`" in item and "planned part command in section 1" in item
    assert "`absent`" in item
    assert "`test-plan.md (planned part)`" in skipped


def test_a_done_pass_with_nothing_changed_reviews_nothing() -> None:
    """#1065 item 1 (C2). The one `done` row chose review on every run, so a
    restarted session replaying `/plan-review` from its handoff spent a review
    round, and under auto-approve one of the cap's three, re-reading a plan
    nothing had changed."""
    rows = [r for r in _mode_rows() if r.startswith("| `done` ")]

    assert any(
        "every checked input row matches" in r and _outcome(r).startswith("none:")
        for r in rows
    ), rows


def test_a_done_pass_with_something_new_still_reviews() -> None:
    """C3. Splitting the `done` row must not lose a review that's owed: a
    changed input, a refined test plan, or a testing review that never ran.
    Without this row, the no-run row would let a changed `spec.md` through
    unreviewed, which `plan-edit-requires-new-review` forbids."""
    rows = [r for r in _mode_rows() if r.startswith("| `done` ")]

    assert any(
        "does not match" in r
        and "testing review is owed" in r
        and _outcome(r).startswith("review of the same plan")
        for r in rows
    ), rows


def test_the_blocker_rows_still_revise_on_a_match_and_review_on_a_change() -> None:
    """C16, a guard that passes before and after. The change edits the
    sentence that names which rows run the input check, and a rewrite there
    could drop the revise row's condition with C10 and C11 still green, since
    those two read only the test plan BLOCKER routing."""
    rows = [r for r in _mode_rows() if "`N BLOCKER findings open`" in r]

    assert any(
        "every checked input row matches" in r and _outcome(r) == "revise" for r in rows
    ), rows
    assert any("does not match" in r and _outcome(r) == "review" for r in rows), rows


def test_the_no_run_writes_nothing_and_the_old_done_reason_is_gone() -> None:
    """C5. The paragraph under the table said a person runs the command on a
    `done` pass to have the plan reviewed again, and that this is no reason to
    write nothing. A restart replays the command the same way, so that reason
    sent every replay to review."""
    text = _below_the_table()

    assert "A person runs this command on a `done` pass to have the plan reviewed again" not in text
    assert "Neither is a reason to write nothing" not in text
    assert "starts no testing reviewer" in text
    assert "no plan copy" in text
    assert "no scan file section" in text


def test_the_arguments_start_no_review_on_an_unchanged_done_pass() -> None:
    """C13. A handoff can quote `/plan-review` with arguments and a restart
    replays them, so an argument that started a review would let a restart
    spend a round with nothing to review. The maintainer left a forced review
    out of this change (test plan E1, answered)."""
    text = _below_the_table()

    assert "arguments don't change this, including a request to review again" in text


def test_the_hand_back_covers_a_run_that_reviewed_nothing() -> None:
    """C14. Section 8 handed back once the scan section was written or
    `plan.md` edited, and the no-run does neither, so it had no way out."""
    hand_back = _flat("## 8. Hand back", "## What this command does not say")

    assert "`done`" in hand_back
    assert "nothing changed" in hand_back


def test_the_plan_md_exclusion_covers_a_sign_off() -> None:
    """C6. A sign-off can leave a `done` pass over a `plan.md` edited since
    the report, and the exclusion's reason (the plan matches the review) is
    false there. The `done` rows need the reason that holds for both."""
    check = _input_check()
    item = check[check.index("1. `plan.md`.") : check.index("2. `plan-review.plan.md`.")]

    assert "sign-off" in item


def test_a_report_the_check_cannot_compare_counts_as_changed() -> None:
    """C15. On the `done` rows a false match skips a review that was owed,
    where before it only chose review over revise. A sign-off can leave a
    `done` pass over a report with no `## Reviewed inputs` table, and
    "every row matches" holds trivially when there are no rows."""
    check = _input_check()

    assert "no `## Reviewed inputs` table" in check
    assert "no row left to check" in check
    assert "counts as changed" in check
    for kept in (
        "The hash differs from the row's second cell",
        "the file is now gone",
        "says `absent`, and the file now exists",
        "neither 40 lowercase hex characters nor `absent`",
    ):
        assert kept in check, kept
    assert "only ever chooses review" not in check


def test_an_owed_testing_review_is_the_check_implement_runs() -> None:
    """Code review c3 on run 003. The `done` rows read three conditions for an
    owed testing review, none of which looked at the test plan's `Assessment`.
    A pending or unrecognized `Assessment` over a matching `testing-review.md`
    read as the no-run, and `/speckit.implement` then stopped and named
    `/plan-review` again, so neither command moved the pipeline. One rule,
    the one implement runs, keeps the two commands in step."""
    check = _input_check()
    assert "a testing review is owed unless" in check
    start = check.index("a testing review is owed unless")
    rule = check[start:]
    sentence = rule[: rule.index(". ")]

    assert "`Assessment`" in sentence
    assert "`Reviewed: test-plan.md (planned part)" in sentence
    assert "`/speckit.implement`" in rule[: rule.index("One row that does not match")]
    assert "a testing review is owed when" not in check
    assert "`test-plan.md (planned part)` row, or one that isn't 40 lowercase hex characters" not in check


def test_the_done_rows_read_only_the_inputs_and_the_owed_review() -> None:
    """The `done` rows named the planned part comparison beside the owed
    review, and that comparison read `testing-review.md`, which can match
    while `Assessment` names an older plan. The owed review covers a refined
    test plan, so the rows name only the two conditions."""
    rows = [r for r in _mode_rows() if r.startswith("| `done` ")]

    assert rows and all("planned part" not in r for r in rows), rows


def test_the_testing_review_md_comparison_names_its_rows() -> None:
    """Code review c1, c2 and c3 on run 004. The paragraph that compares the
    planned part with `testing-review.md` named no rows, so an agent on a
    `done` pass followed its "chooses review" rules before reaching the
    sentence saying the `done` rows read neither file. The owed-review rule
    also asked for the "last line" of `Assessment`, which is blank once
    another section follows, where implement accepts the line anywhere in
    the section."""
    check = _input_check()

    assert "On the `N BLOCKER findings open` rows, compare the test plan's planned part" in check
    owed = check[check.index("a testing review is owed unless") :]
    assert "last line" not in owed[: owed.index(". ")]


def test_the_test_plan_exclusion_names_both_checks_that_catch_a_refinement() -> None:
    """Code review c1 on run 005. Once the planned part comparison applied
    only to the `N BLOCKER findings open` rows, the `test-plan.md`
    exclusion still named it as what catches a refined test plan, which is
    false on the `done` rows."""
    check = _input_check()
    item = check[check.index("4. `test-plan.md (planned part)`") : check.index("For each checked row")]

    assert "`Assessment` check" in item


def test_the_revise_row_is_named_rather_than_counted() -> None:
    """Code review c3 on run 003 (NIT). The table now has two `done` rows, and
    "Only the second row revises" opened the paragraph about them, so the
    reader had to count rows to find which one revises."""
    assert "Only the second row revises" not in _below_the_table()


def test_the_refinement_gets_the_ids_of_every_finding_to_fix() -> None:
    """C63. The refinement got the open BLOCKERs and "no other finding", so a
    MAJOR about the test plan reached the next reviewers undecided (#1190)."""
    item_6 = _flat("6. The test plan, `FEATURE_DIR/test-plan.md`", "7. The testing review's report")

    assert "Pass `/test-planning` the ID of each finding section 6's first step decided to fix that cites `test-plan.md`, BLOCKER or MAJOR" in item_6
    assert "Pass no IDs when only an input changed" in item_6
    assert "no other finding" not in item_6
    assert "don't refine it again" not in item_6 and "still matches the `test-plan.md (planned part)` row" not in item_6
    assert "counts only while that finding is still open in `testing-review.md`" in item_6
    assert "Findings that share a rule go in separate `/test-planning` runs, with the first fix recorded and the count run again in between" in item_6


def _settling() -> str:
    assert "### Settle the last report first" in _wrapper()
    return _flat("### Settle the last report first", "### The two reviewers")


def test_a_review_settles_the_last_report_before_its_reviewers_start() -> None:
    """C63. A review replaces the report, so a finding nobody decided was lost
    or raised again in the next round (#1190, comment 7744361727)."""
    step = _settling()
    section_6 = _wrapper()[_wrapper().index("## 6. Independence") :]

    assert section_6.index("### Settle the last report first") < section_6.index("1. Start the testing reviewer first")
    assert "Only the session that invoked this command runs this step, and never a reviewer" in step
    assert "before opening the method, whichever row of section 1 chose review" in step
    assert "Every open BLOCKER and undecided MAJOR in `plan-review.md` gets a disposition before the testing reviewer starts, whichever file it cites" in step
    assert "Section 3's reading, checking, approval, count, and disposition rules apply, and so does its list of what a run may write" in step
    assert "With auto-approve off, the reviewers wait until the user answers" in step
    assert "1. This report's round record gives it `applied` or `accepted`" in step
    assert "2. The handoff has a counting `deferred` or `rejected` line for it" in step
    assert "3. It waits on a person" in step and "Say who" in step
    assert "A BLOCKER with a `stands` entry isn't settled until a fix made after that ruling is recorded" in step
    assert "record that and don't fix it again" in step
    assert "MINOR findings get no disposition here" in step


def test_a_fix_outside_the_spec_folder_cites_its_commit() -> None:
    """C63. The recorder refuses an identity for a file outside the spec folder,
    so a BLOCKER fixed in a design record had no way to be recorded."""
    record = _flat("## Record each round's findings", "## 8. Hand back")

    assert "A fix in a repository file, such as a design record, cites the commit that made it" in record


def test_the_revise_mode_passes_the_finding_id_for_the_test_plan_half() -> None:
    """The revise mode runs `/test-planning` for a BLOCKER that cites both
    plans, and passed "the finding" with no ID. Once the skill fixes only
    named findings, that run would fix nothing (PR-001 on #1065)."""
    revise = _flat("## 3. The revise mode", "## 4.")
    assert "run `/test-planning` with that finding's ID for the test plan's half" in revise
    assert "run `/test-planning` with the finding for" not in revise


# #1039: plan review gives every open BLOCKER and undecided MAJOR a
# disposition before tasks. Each test reads the shipped command, skill, or
# rubric, since that prose is what the agent follows and nothing else reads it.

_RUBRIC = _SKILL_DIR / "references" / "review-rubric.md"
_TASKS_COMMAND = _AGENTS / "commands" / "speckit.tasks.md"


def _revise() -> str:
    return _flat("## 3. The revise mode", "## 4. What this pipeline names")


def _hand_back() -> str:
    return _flat("## 8. Hand back", "## What this command does not say")


def _section1() -> str:
    return _flat("## 1. Which run this is", "## 2. The method")


def _blocker_tests() -> str:
    text = " ".join(_RUBRIC.read_text().split())
    return text[text.index("### BLOCKER") : text.index("### MAJOR")]


def test_the_revise_steps_take_majors_through_the_shared_method() -> None:
    """C1 (O1). The revise steps took BLOCKERs alone, so a MAJOR nobody read
    and a MAJOR the agent chose not to fix looked the same in every report,
    finding 7 of the #1040 evaluation."""
    revise = _revise()
    step1 = revise[revise.index("1. Read `FEATURE_DIR/plan-review.md`") : revise.index("2. Check each")]

    assert "undecided MAJOR" in step1
    assert "`.agents/skills/resolving-engineering-findings/SKILL.md`" in revise
    assert "apply to BLOCKERs and MAJORs alike" in revise


def test_a_review_with_no_blocker_continues_into_revise_for_its_majors() -> None:
    """C2 (O2). With no BLOCKER open the pass reads `done`, and the pipeline
    sends the plan straight to tasks, so widening the revise row alone never
    reaches a MAJOR with no BLOCKER beside it (record
    `1039-plan-majors-resolved-in-review-run`)."""
    hand_back = _hand_back()

    assert "once the scan file section is written" in hand_back
    assert "no open BLOCKER and an undecided MAJOR is open" in hand_back
    assert "continue into section 3 for the undecided MAJORs in this session before handing back" in hand_back


def test_every_place_that_named_one_way_into_revise_names_the_continuation() -> None:
    """C34 (O2). Five sentences said the revise row was the only way into
    section 3. Left as they were, an agent following the continuation would
    read the command telling it not to revise."""
    text = _wrapper()
    head = " ".join(text.split("The method lives in")[0].split())
    description = _arch._frontmatter(text).get("description", "")
    revise = _revise()

    assert "continuation" in description
    assert "continuation" in head[head.index("2. A **revision**") : head.index("3. A **scan**")]
    assert "continuation" in _section1()
    assert "continuation" in revise[: revise.index("1. Read")]
    assert "in the revise mode or the continuation" in _hand_back()
    assert "Only the `revise` row revises" not in " ".join(text.split())
    assert "Reached only when section 1 chose it" not in " ".join(text.split())


def test_an_open_blocker_hands_back_and_revise_takes_both_priorities() -> None:
    """C3 (O3). A review that left a BLOCKER and a MAJOR open must not revise
    in the session that loaded the skill. It hands back, and the revise row
    resolves both together."""
    hand_back = _hand_back()

    assert "If the report has an open BLOCKER, hand back as usual" in hand_back
    assert "takes the BLOCKERs and the undecided MAJORs together" in hand_back


def test_a_fix_makes_the_pass_stale_and_a_deferral_leaves_the_plan() -> None:
    """C4 (O4). A fix counts toward the cap of 3, and a deferral or rejection
    must not, or every nonmaterial MAJOR would cost a review round."""
    revise = _revise()

    assert "A fix makes the pass read stale" in revise
    assert "counts toward the review cap of 3" in revise
    assert "only deferred or rejected MAJORs leaves `plan.md` unchanged" in revise
    assert "the pass reads `done`" in revise


def test_a_deferred_or_rejected_major_is_one_handoff_line() -> None:
    """C7 (O7, O16). A deferral with no issue loses the finding at the next
    session, a rejection with no check is the agent grading its own plan,
    and a security MAJOR set aside by the agent alone is what the shared
    method forbids."""
    revise = _revise()

    assert "`rejected: plan review <feature> <ID> \"<title>\" at plan.md <identity>: <the check and its result>`" in revise
    assert "`.agents/skills/writing-an-issue/SKILL.md`" in revise
    assert "the `rejected` line below, with the check that settled it" in revise
    assert "A security MAJOR is fixed in this round or put to the user" in revise
    assert "never defers or rejects one alone" in revise
    assert "A rejected MAJOR doesn't make the run stop" in revise


def test_a_deferred_line_names_its_issue_and_counts_at_any_identity() -> None:
    """C18 (O18). A `deferred` line that counted only at one identity would
    file the same follow-up again after every plan edit, and a `rejected`
    MAJOR that counted at any identity would survive an edit that makes it
    hold."""
    section1 = _section1()

    assert "`deferred: plan review <feature> <ID> \"<title>\" to #<n>`" in _revise()
    assert "A `deferred` entry counts at any identity" in section1
    assert "A `rejected` entry counts only at the `plan.md` identity it names, whether it is for a BLOCKER or a MAJOR" in section1


def test_revise_takes_blocker_and_major_only() -> None:
    """C24 (O24). The maintainer kept this branch to BLOCKER and MAJOR and
    moved MINOR dispositions to #1184, so a MINOR step here would add a
    review obligation nobody approved."""
    revise = _revise()

    assert "This mode takes BLOCKER and MAJOR findings only" in revise
    assert "this mode gives it no disposition" in revise
    assert "each undecided MINOR" not in revise


def test_only_undecided_majors_reach_revise_the_continuation_and_the_table() -> None:
    """C25 (O25). A deferred MAJOR stays `open` in every later report, since
    the reviewer doesn't read the handoff, so a step that read every open
    MAJOR would file its follow-up again on each run."""
    section1 = _section1()

    assert "An *undecided* MAJOR is a MAJOR finding whose status in the report is `open` and that has no counting `deferred` or `rejected` entry" in section1
    assert "The revise rows, the continuation in section 8, and the table in section 3 read only undecided MAJORs" in section1
    assert "undecided MAJOR" in _hand_back()


def test_the_stop_row_needs_no_undecided_major_and_revising_ends_one_of_two_ways() -> None:
    """C26 (O26). With every BLOCKER rejected and a MAJOR open, the stop row
    and the revise row both matched one report. The stop row now needs no
    undecided MAJOR, and the revise run then hands back or stops depending
    on whether the MAJOR dispositions edited the plan."""
    stop = [r for r in _mode_rows() if _outcome(r).startswith("none: name the rejected BLOCKERs")]
    revise = _revise()

    assert len(stop) == 1, stop
    assert "no undecided MAJOR is open" in stop[0]
    assert "If those dispositions edited `plan.md`, the run hands back" in revise
    assert "If they left `plan.md` unchanged, the run stops for the rejected BLOCKERs" in revise


def test_the_command_may_file_an_issue_and_every_skill_it_names_ships() -> None:
    """C27 (O27). A deferral the agent isn't granted to file is a permission
    prompt nobody answers under auto-approve, and a skill path that resolves
    nowhere is an instruction nobody can follow. `writing-an-issue` records a
    refused create with `report-block issue-create`, so without that grant an
    unattended run could neither file nor record the refusal, and retried
    until it stalled (#1194). Only the three tracker writes are granted, since
    round 3 took `report-block` out as a way to hold a decision."""
    text = _wrapper()
    allowed = _arch._frontmatter(text).get("allowed-tools", "")

    assert "Bash(wfctl issue create*)" in allowed
    assert "Bash(wfctl report-block issue-create*)" in allowed
    assert set(re.findall(r"report-block ([\w-]+)", allowed)) == {"issue-create", "issue-comment", "issue-edit"}
    names = set(re.findall(r"\.agents/skills/([a-z0-9-]+)/", text))
    assert {"writing-an-issue", "resolving-engineering-findings"} <= names
    missing = [n for n in sorted(names) if not (_AGENTS / "skills" / n / "SKILL.md").exists()]
    assert not missing, missing


def test_an_in_place_review_hands_back_its_majors_for_the_next_run() -> None:
    """C28 (O28). A session that ran the review itself loaded the skill, and
    revising there would put the reviewer and the fixer in one context,
    which `plan-review-boundaries` forbids."""
    independence = _flat("## 6. Independence", "## 7. Write the scan file")

    assert "continuation doesn't run after an in-place review" in independence
    assert "hands back with the undecided MAJORs listed" in independence
    assert "the next `/plan-review` resolves them" in independence
    assert "the review ran in a fresh context (section 6)" in _hand_back()


def test_a_test_plan_only_major_goes_to_test_planning() -> None:
    """C32 (O36). Revise edits only `plan.md`, so a MAJOR whose evidence is all
    in `test-plan.md` would be revised with nothing to change, as a BLOCKER
    was before #1174 routed it."""
    revise = _revise()

    assert "An undecided MAJOR that cites `test-plan.md` and not `plan.md` goes to `/test-planning` with that finding's ID" in revise
    assert "this run edits `plan.md` for none of it" in revise


def test_a_test_plan_only_major_still_puts_its_maintainer_decision_in_the_plan() -> None:
    """The C12 walkthrough's sixth run followed "edits `plan.md` for none of
    it" and left a decision reserved for the maintainer in `test-plan.md`
    alone. wfctl holds on the BLOCKER the reviewer grades from `plan.md`'s
    "Open for the maintainer" section, so nothing was sure to hold it."""
    revise = _revise()
    route = revise[revise.index("An undecided MAJOR that cites `test-plan.md` and not `plan.md`") :]
    route = route[: route.index("4. Do not run `setup-plan.sh`")]
    step = revise[revise.index("### A decision only the maintainer makes") :]

    assert "except its reassessment and its \"Open for the maintainer\" item" in route
    assert "`Decides` names the maintainer" in route
    assert "before running `/test-planning`" in route
    assert "even when the finding cites only `test-plan.md`" in step
    assert "points to the test plan's entry instead of repeating it" in step


def test_every_open_escalation_gets_an_item_whichever_run_wrote_it() -> None:
    """Code review c1, run 004. A BLOCKER citing only `test-plan.md` goes to
    review mode, where `/test-planning` escalates it and the testing reviewer
    accepts that, so the revise mode's rule never ran and nothing held the
    decision. Seven commands run `/test-planning`, so the rule reads the test
    plan's entries instead of following each route."""
    step = _revise()
    step = step[step.index("### A decision only the maintainer makes") :]
    names = _flat("## 4. What this pipeline names", "## 5. Where the review writes")

    assert "Read the test plan's `Escalations` after every `/test-planning` run this command makes, and in a review before the testing reviewer starts" in step
    assert "whose `Decides` names the maintainer, with no `answered:` line and no item, needs an item, whichever run wrote it" in step
    assert "update the `plan.md` row of the test plan's `Inputs` table" in step
    assert "add an item for each open maintainer escalation, as section 3's step on maintainer decisions says" in names


def _security_text() -> str:
    revise = _revise()
    return revise[revise.index("### What a security finding puts in the plan files") :]


def test_one_rule_says_what_a_security_finding_puts_in_the_plan_files() -> None:
    """Security review s1, runs 003 and 004, and code review c1, run 004.
    Three fixes each added an exception where a reviewer had found one, and
    the next review found another place. The rule lists every place once. The
    testing rubric accepts an escalation only when it says who decides and
    what holds until then, so the entry keeps both."""
    rule = _security_text()

    assert "`plan.md` and `test-plan.md` are both pushed" in rule
    assert "neither one describes a weakness that isn't fixed" in rule
    assert "The \"Open for the maintainer\" item names only the finding's ID" in rule
    assert "The `Escalations` entry gives the ID in place of the question, and keeps `Decides: maintainer` and a `Held` that doesn't describe the weakness" in rule
    assert "The reassessment holds only the finding IDs, the `- Round:` line, the choice, and a line saying the maintainer has the five answers" in rule
    assert "under the item or on the test plan's `answered:` line, says only that it was answered, by whom, and where, and that the maintainer has the outcome" in rule
    assert _revise().count("a `Held` that doesn't describe the weakness") == 1


def _trunk_read() -> str:
    """The one command in the security rule's fenced block."""
    section = _wrapper().split("### What a security finding puts in the plan files")[1]
    blocks = re.findall(r"```bash\n(.*?)```", section.split("\n## ")[0], re.DOTALL)
    assert len(blocks) == 1, f"expected one command in the security rule, found {blocks}"
    return blocks[0].strip()


def test_the_security_rule_is_off_only_where_the_command_says_so() -> None:
    """C50. The maintainer, 2026-12-15: a repository that files security findings
    on its tracker writes them in its plan files too. The rule had the agent
    read the trunk's file and judge it, which gave a different answer from
    `wfctl issue create --security` in some clones (#1190, gap 6)."""
    rule = _security_text()

    assert "This rule is off only when the command exits 0" in rule
    assert "It stays on for every other exit, and when the command can't run" in rule
    assert "git show" not in rule
    assert rule.index("This rule is off only") < rule.index("`plan.md` and `test-plan.md` are both pushed")


def test_the_security_rules_read_is_granted_where_the_rule_is_followed() -> None:
    """C20. `allowed-tools` is a ceiling on the turn, so a command with no
    grant stops at a prompt nobody answers in an unattended run.
    `/speckit.tasks` records answers under the same rule, so it needs it too."""
    assert _trunk_read() == "wfctl check security-findings"
    for command in (_WRAPPER, _TASKS_COMMAND):
        allowed = _arch._frontmatter(command.read_text()).get("allowed-tools", "")
        assert "Bash(wfctl check security-findings*)" in allowed, command.name
        assert "git show" not in allowed, command.name
    assert "`wfctl check security-findings`" in _TASKS_COMMAND.read_text()


@pytest.mark.parametrize(("trunk", "branch", "off"), [
    pytest.param({"file_security_findings": True}, {}, True, id="trunk-true"),
    pytest.param({}, {"file_security_findings": True}, False, id="only-the-branch-true"),
    pytest.param(None, {"file_security_findings": True}, False, id="no-file-on-the-trunk"),
])
def test_the_security_rules_read_answers_from_the_trunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    trunk: dict[str, bool] | None, branch: dict[str, bool], off: bool,
) -> None:
    """Runs the command the rule names in a clone whose branch and trunk
    disagree. A read that answered from the branch would let a branch turn the
    rule off for itself (`security-findings-filing-opt-in`, E1)."""
    repo = review_repo(tmp_path, monkeypatch)
    if trunk is not None:
        push_to_main(tmp_path, repo, "wfctl.json", json.dumps(trunk))
    commit(repo, "wfctl.json", json.dumps(branch))

    monkeypatch.chdir(repo)

    program, *args = shlex.split(_trunk_read())

    assert program == "wfctl"
    assert (CliRunner().invoke(app, args).exit_code == 0) is off


def test_an_escalation_with_no_finding_is_named_by_its_own_id() -> None:
    """C22. The rule gave the finding's ID in place of the question, and an
    escalation the test plan raised itself has no finding (#1190, gap 4)."""
    assert "An escalation with no finding behind it is named by its `E` ID" in _security_text()


def test_every_file_that_records_an_outcome_points_to_the_security_rule() -> None:
    """C21. A second copy of the rule would drift from the one it copies."""
    section = "What a security finding puts in the plan files"
    assert f"### {section}\n" in _wrapper()
    contract = _AGENTS / "skills" / "test-planning" / "references" / "plan-contract.md"
    rubric = _AGENTS / "skills" / "testing-review" / "references" / "pre-code-rubric.md"
    for path in (contract, rubric, _TASKS_COMMAND):
        text = " ".join(path.read_text().split())
        assert f'"{section}"' in text and "/plan-review" in text, path.name


def test_tasks_records_a_security_answer_by_the_same_rule() -> None:
    """The tasks step tells the session to record the maintainer's answer in
    `plan.md`, which is pushed. With no pointer to the rule, a repository that
    keeps findings private would push the answer in full (#1190, gap 3)."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    gate = tasks[tasks.index("## Resolve undecided MAJORs before generating tasks") : tasks.index("## Carry the test plan's obligations")]

    assert "An answer about a security finding follows \"What a security finding puts in the plan files\" in the `/plan-review` command" in gate


def test_tasks_records_an_answer_where_later_steps_look() -> None:
    """C29. `/speckit.tasks` told the agent to record the maintainer's answer
    but had no `Edit` grant, and named only `plan.md`. The later steps read the
    test plan, so they would ask the maintainer again (#1190, gap 5)."""
    allowed = _arch._frontmatter(_TASKS_COMMAND.read_text()).get("allowed-tools", "")
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    gate = tasks[tasks.index("## Resolve undecided MAJORs before generating tasks") : tasks.index("## Carry the test plan's obligations")]

    assert "Edit" in re.sub(r"\([^)]*\)", "", allowed).split()
    assert "record the answer in both files: under the item in `plan.md`, and as an `answered:` line under `Open clarifications` in `test-plan.md`" in gate
    assert "If an escalation has no item in `plan.md`, write only its `answered:` line" in gate


def test_tasks_shows_the_form_and_the_place_of_an_answer() -> None:
    """In both live runs of C47 the agent wrote the line under `Escalations`,
    where no later step reads it and the edit makes the testing review stale.
    One run named its source as "this session", which nobody can look up."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())

    assert "`- <id> answered: <person>: \"<their words>\" (<where, with the date>)`" in tasks
    assert "Never write it under `Escalations`" in tasks
    assert "never write \"this session\"" in tasks
    assert "It can't read a conversation, so it asks the maintainer to confirm an answer given only there" in tasks


def test_an_answer_closes_the_item_and_its_escalation() -> None:
    """Code review c1, run 005. An answer recorded only under the item left
    the escalation it points to open, and `opening-a-change` and the post-code
    testing review read only the test plan, so both would ask again."""
    revise = _revise()
    step = revise[revise.index("### A decision only the maintainer makes") :]

    assert "Add its `answered:` line under the test plan's `Open clarifications` too" in step
    assert "`/speckit.tasks` gives the line's form and says which place to name" in step
    assert "such as the conversation or an issue comment" not in step
    assert "If the item points to an `Escalations` entry, the line carries that entry's ID, and otherwise the finding's" in step
    assert "and the one `plan.md` row of the test plan's `Inputs` table that \"A decision only the maintainer makes\" names" in revise


def test_a_private_answer_keeps_its_outcome_out_of_every_row() -> None:
    """C72. The `answered:` line kept a private outcome back, and the
    contract then asked for an obligation stating that outcome in the same
    pushed file. The obligation stays, since the answer still needs a test."""
    rule = _security_text()

    assert "An obligation for that answer cites the `answered:` line as its `Source`, and its `Expected outcome` says only `the maintainer has the outcome`" in rule
    assert "It stays `planned`, so it still gets a case, a task, and a test" in rule
    assert "Every other row about it, in `Cases`, `Failure families`, `Assumptions`, or `Implementation`, gives only IDs and commits" in rule
    assert "in `tasks.md`, names only the IDs, whatever the setting" in rule


def test_the_contract_and_the_rubric_take_an_obligation_with_no_outcome() -> None:
    """C72. The contract asks every obligation for an outcome, and the rubric
    makes a missing one a BLOCKER, so either would push the agent to write the
    private one down."""
    contract = " ".join((_AGENTS / "skills" / "test-planning" / "references" / "plan-contract.md").read_text().split())
    rubric = " ".join((_AGENTS / "skills" / "testing-review" / "references" / "pre-code-rubric.md").read_text().split())

    assert "An obligation for a private answer says only `the maintainer has the outcome`" in contract
    assert "Where it's on, an obligation for that answer can say only `the maintainer has the outcome`. Don't raise the missing outcome" in rubric


def test_the_implementing_agent_asks_for_a_private_outcome() -> None:
    """C72. In the live run of C39, nothing told the implementer what the
    private answer's case has to show, so it would have to guess."""
    page = " ".join((_AGENTS / "skills" / "test-planning" / "references" / "implementing-the-plan.md").read_text().split())

    assert "If the outcome reads `the maintainer has the outcome`, ask the maintainer for it before writing the test, and never infer it" in page
    assert "Don't push the failing test before the fix" in page


def test_an_answered_outcome_gets_an_obligation_before_tasks() -> None:
    """C73. An answer to an escalation with no item in `plan.md` changes no
    input, so nothing sent it to `/test-planning`, and its outcome never got a
    test. A deferral adds no outcome, so it needs no second run."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    carry = tasks[tasks.index("## Carry the test plan's obligations") :]

    assert "Each `answered:` line that gives an outcome needs an obligation whose `Source` cites it, and so does one that says the maintainer has the outcome" in carry
    assert "If one has none, run `/test-planning` to add it and then `/plan-review`, and generate no tasks in this run" in carry
    assert "A line that defers the question, or settles something other than what the change must do, needs none" in carry
    assert carry.index("Each `answered:` line") < carry.index("Each test task names the obligation IDs")


def test_the_planner_and_the_reviewer_look_for_an_answer_with_no_obligation() -> None:
    """C73. The skill listed only the post-code review's answers as a reason to
    run, and the rubric traced only the spec's own lines."""
    skill = " ".join((_AGENTS / "skills" / "test-planning" / "SKILL.md").read_text().split())
    rubric = " ".join((_AGENTS / "skills" / "testing-review" / "references" / "pre-code-rubric.md").read_text().split())

    assert "`/speckit.tasks` runs it when an `answered:` line gives an outcome and no obligation cites the line" in skill
    assert "On both routes, each `answered:` line that gives an outcome is a source too" in rubric


def test_a_session_that_missed_a_security_answer_asks_for_it_again() -> None:
    """Security review s1, run 004. The recorded answer leaves out what was
    decided, so a session started after a restart could guess it."""
    rule = _security_text()

    assert "A session that finds such an answer and wasn't in that conversation asks the maintainer for it again, and never infers it" in rule


def test_tasks_stop_on_an_open_maintainer_escalation() -> None:
    """Code review c1, run 004. The tasks step runs `/test-planning` itself
    when an input changed, after the last plan review, so it checks the test
    plan's entries as well as `plan.md`."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    gate = tasks[tasks.index("## Resolve undecided MAJORs before generating tasks") : tasks.index("## Carry the test plan's obligations")]
    carry = tasks[tasks.index("## Carry the test plan's obligations") :]

    assert "An `Escalations` entry in `test-plan.md` whose `Decides` names the maintainer stops this step the same way while it has no `answered:` line and no answered item" in gate
    assert "A plan sign-off answers neither" in gate
    assert "After that run, check its `Escalations` again" in carry


def test_a_done_pass_with_an_undecided_major_revises_only_when_nothing_is_owed() -> None:
    """C35 (O38, TR-034). A `done` pass with an undecided MAJOR left by a run
    that stopped early must revise, and a `done` pass with a changed input or
    an owed testing review must still review. If the new row left out either
    condition, two rows would match one report."""
    done = [r for r in _mode_rows() if r.startswith("| `done` ")]
    none_row = [r for r in done if _outcome(r).startswith("none:")]
    revise_row = [r for r in done if _outcome(r) == "revise"]
    review_row = [r for r in done if _outcome(r).startswith("review of the same plan")]

    assert len(none_row) == len(revise_row) == len(review_row) == 1, done
    assert "no undecided MAJOR is open" in none_row[0]
    assert "every checked input row matches its file now" in revise_row[0]
    assert "no testing review is owed" in revise_row[0]
    assert "an undecided MAJOR is open" in revise_row[0]
    assert "does not match" in review_row[0] and "a testing review is owed" in review_row[0]
    assert "the three `done` rows" in _input_check()
    assert "the two `done` rows" not in _input_check()


def test_the_stop_row_matches_blockers_that_wait_on_the_maintainer() -> None:
    """C37 (O40). A BLOCKER for an unanswered maintainer item can't be fixed
    by a revise run, so without a stop the pipeline would repeat an empty
    revise until the stall count stopped it."""
    stop = [r for r in _mode_rows() if _outcome(r).startswith("none: name the rejected BLOCKERs")]

    assert len(stop) == 1, stop
    assert "every open BLOCKER either waits on a person or has a `rejected` entry at the current `plan.md` identity" in stop[0]
    assert "who each waiting one waits on" in _outcome(stop[0])


def test_a_waiting_blocker_stops_the_run_whichever_file_it_cites() -> None:
    """C24. A BLOCKER about the test plan that waited on the maintainer chose
    review, so an unattended run reviewed the same files until the cap."""
    stop = next(r for r in _mode_rows() if _outcome(r).startswith("none: name the rejected BLOCKERs"))
    revise = next(r for r in _mode_rows() if "BLOCKER findings open" in r and _outcome(r) == "revise")
    review = next(r for r in _mode_rows() if "and not `plan.md`" in r)

    assert "test-plan.md" not in stop
    assert "every open BLOCKER that cites `test-plan.md` also cites `plan.md`, waits on a person, or has a counting `rejected` entry" in revise
    assert "an open BLOCKER neither waits on a person nor has a `rejected` entry" in revise
    assert "that neither waits on a person nor has a counting `rejected` entry" in review and _outcome(review) == "review"
    assert "unless it waits on a person or has a counting `rejected` entry" in _input_check()
    below = _below_the_table()
    assert "A BLOCKER *waits on a person* when its finding in the report has a `- Waits on:` line" in below
    assert "A BLOCKER without the line waits on nobody" in below
    assert "An open BLOCKER that waits on a person is another finding this run can't fix" in _revise()


def test_an_answered_blocker_no_longer_waits() -> None:
    """C24. The reviewer drops the line only in the next review, and an answer
    on the test plan's `answered:` line changes no identity the input check
    reads. Without this, the run would stop on an answered question."""
    below = _below_the_table()

    assert "Once its answer is recorded, under the item in `plan.md` or on the test plan's `answered:` line, it waits on nobody and chooses review" in below


def test_an_answered_blocker_reaches_review_by_the_table_too() -> None:
    """Code review c1, run 001. The text below the table chose review, but the
    revise row also matched an answered BLOCKER that cites `plan.md`. That run
    could fix nothing, so it repeated until the stall count stopped it."""
    answered = [r for r in _mode_rows() if "an open BLOCKER whose `Waits on` line has its recorded answer" in r]
    revise = next(r for r in _mode_rows() if "BLOCKER findings open" in r and _outcome(r) == "revise")

    assert [_outcome(r) for r in answered] == ["review"]
    assert "no open BLOCKER without a counting `rejected` entry has a recorded answer to its `Waits on` line" in revise
    assert "unless it has a counting `rejected` entry" in _below_the_table()
    assert "recorded answer means review too, whichever file it cites, unless it has a counting `rejected` entry" in _input_check()
    assert "on every `N BLOCKER findings open` row and the three `done` rows" in _input_check()
    assert "it has a `Waits on` line with no recorded answer" in _settling()
    assert "A BLOCKER whose answer is recorded no longer waits, so apply the answer and record the fix" in _settling()


def test_waits_on_is_for_a_named_decision_maker() -> None:
    """C24 and C27. The skill works without this pipeline, so it names the
    decision-maker and not a section of the plan."""
    fields = _report_format()
    fields = fields[fields.index("## A finding") :]
    skill = " ".join((_SKILL_DIR / "SKILL.md").read_text().split())

    assert "`- Waits on: <decision-maker>`" in fields
    assert "a decision reserved for a named decision-maker" in fields and "a decision reserved for a named decision-maker" in skill
    assert "A finding without the line waits on nobody" in fields
    assert "Drop it once the answer is recorded" in skill
    assert "Open for the maintainer" not in fields + skill


@pytest.mark.parametrize("extra", ["", "- Waits on: the maintainer\n"])
def test_the_reader_is_unchanged_by_a_waits_on_line(extra: str, tmp_path: Path) -> None:
    """C25."""
    plain, report = tmp_path / "plain.md", tmp_path / REPORT_NAME
    plain.write_text(_example())
    report.write_text(_example().replace("- Repeats: PR-001", f"{extra}- Repeats: PR-001"))

    assert read_report(report) == read_report(plain)
    assert read_report(report).plan_identity and read_report(report).open_blockers is not None


def test_a_maintainer_decision_becomes_a_blocker_the_agent_never_clears() -> None:
    """C30 (O34). wfctl holds the pass only on an open BLOCKER. A decision the
    agent put to the maintainer, left in the conversation, ends with the
    session, and an agent that answered it or signed it off would make the
    decision the maintainer reserved."""
    revise = _revise()
    step = revise[revise.index("### A decision only the maintainer makes") :]

    assert "a reassessment chooses `escalate`" in step
    assert "\"Open for the maintainer\" section" in step
    assert 'A security finding follows "What a security finding puts in the plan files" instead' in step
    assert "the end of this section" not in step
    assert "`/speckit.tasks` accepts an answered item too" in step
    assert "Never answer an item, edit `plan.md` to make one moot, or run `wfctl step sign-off`" in step
    assert "with auto-approve on or off" in step
    assert "A revise run leaves such a BLOCKER, as step 5 says" in step
    assert "with who gave it and where" in step


def test_the_rubric_grades_security_and_reserved_decisions_as_blockers() -> None:
    """C31 (O35). The rubric's BLOCKER tests are what turn a security weakness
    and a maintainer decision into the BLOCKER wfctl holds on. The rubric
    stays pipeline-neutral (`plan-review-boundaries`), so the command names
    the section and the materiality test it means."""
    blockers = _blocker_tests()
    rubric = _RUBRIC.read_text()
    names = _flat("## 4. What this pipeline names", "## 5. Where the review writes")

    assert "a material security weakness the plan leaves unresolved" in blockers
    assert "A security finding that isn't material keeps the priority the other tests give it" in blockers
    assert "an item the plan reserves for a named decision-maker has no recorded answer naming who gave it and where" in blockers
    assert "An answer that doesn't name who gave it and where counts as no answer" in blockers
    assert "Open for the maintainer" not in rubric
    assert "resolving-engineering-findings" not in rubric
    assert "\"Open for the maintainer\" section" in names
    assert "step 2 of `.agents/skills/resolving-engineering-findings/SKILL.md`" in names


def test_the_tasks_command_sends_an_undecided_major_back_to_plan_review() -> None:
    """C36 (O39). A run that stopped between the scan file and the
    dispositions leaves a `done` pass with an undecided MAJOR, and nothing
    in wfctl reports it until #1159. The tasks command reads the report and
    the handoff from disk, so the check survives a restart and a
    compaction."""
    text = " ".join(_TASKS_COMMAND.read_text().split())
    allowed = _arch._frontmatter(_TASKS_COMMAND.read_text()).get("allowed-tools", "")
    step = text[text.index("## Resolve undecided MAJORs before generating tasks") : text.index("## Carry the test plan's obligations")]

    assert "Before generating tasks, read `FEATURE_DIR/plan-review.md`" in step
    assert "`## In Flight` lines" in step
    assert "counting `deferred` or `rejected` line" in step
    assert "run `/plan-review` first and generate no tasks" in step
    assert "Bash(wfctl state-dir*)" in allowed


def _approval() -> str:
    revise = _revise()
    return revise[revise.index("### Approving MAJOR dispositions") : revise.index("### A decision only the maintainer makes")]


def test_the_command_reads_auto_approve_and_treats_silence_as_off() -> None:
    """C5 (O5). An agent that read a missing key or a failed command as
    auto-approve on would set dispositions an attended user expected to
    approve, the way brainstorm guards against."""
    section1 = _section1()
    allowed = _arch._frontmatter(_wrapper()).get("allowed-tools", "")

    assert "read `auto_approve`" in section1
    assert "Anything other than `true`, including an absent key or a failed command, means auto-approve is off" in section1
    assert "Run `wfctl status --json`" in section1
    assert "Bash(wfctl status*)" in allowed


def test_with_auto_approve_off_the_agent_shows_the_table_and_waits() -> None:
    """C6 (O6, O32). The maintainer asked for this split on 2026-12-14: an
    attended run that set MAJOR dispositions itself would make decisions the
    user expects to make."""
    approval = _approval()

    assert "If auto-approve is off, show the user one table before acting" in approval
    assert "the finding, the proposed disposition, and the reason or check behind it" in approval
    assert "Act on no row until the user answers" in approval
    assert "BLOCKERs stay out of the table" in approval
    assert "Accept: act on the row as proposed" in approval
    assert "A different disposition: act on that one instead" in approval
    assert "\"Stands\": treat the finding as material, and fix it or ask how" in approval
    assert "follow the approval step below" in _revise()


def test_with_auto_approve_on_each_disposition_stays_traceable() -> None:
    """C21 (O22). An unattended run's dispositions end with the session unless
    each one sits in something that outlasts it, and the PR body can't carry
    them until #1159's finding record exists, so naming it would promise a
    channel nobody built."""
    approval = _approval()

    assert "If auto-approve is on, set each disposition without asking, except a decision only the maintainer makes" in approval
    assert "the finding stays in `plan-review.md` under its ID" in approval
    assert "a deferral is a filed issue" in approval
    assert "`## Reassessment` section of `plan.md`" in approval
    assert "The PR body doesn't list dispositions until #1159's finding record exists" in approval
    assert "the PR body lists" not in approval


def _report_format() -> str:
    return " ".join((_SKILL_DIR / "references" / "report-format.md").read_text().split())


def test_the_report_format_defines_repeats_and_its_family() -> None:
    """C8 (O8). Every reader of a `Repeats` link, the reviewer and the command,
    needs one place that says what it names and how its family counts. When
    five planning files each restated the rule, a fix to one left the other
    four describing a chain instead of a family (#1039 PR-021)."""
    text = _report_format()
    fields = text[text.index("## A finding") :]

    assert "`Corroborated by`, and the optional `Repeats`" in fields
    assert "`- Repeats: PR-NNN`" in fields
    assert "The family is every finding reachable through `Repeats` links in either direction" in fields
    assert "The family's count is the number of its findings whose status is `fixed`" in fields
    assert "A link to an ID that isn't in the report adds nothing to the count" in fields
    example = _example()
    pr002 = example[example.index("### PR-002") :]
    assert "- Repeats: PR-001" in pr002


def test_the_skill_marks_repeats_and_checks_for_a_reassessment() -> None:
    """C9 (O9). The planning agent writes `## Reassessment`, so a heading with
    nothing under it would satisfy a check that read the heading alone. The
    definition lives in `report-format.md` only, so a second copy can't
    drift from it."""
    skill = " ".join((_SKILL_DIR / "SKILL.md").read_text().split())
    step6 = skill[skill.index("### 6. Form findings") :]

    assert "10. `Repeats`" in step6
    assert "`references/report-format.md`" in step6[step6.index("10. `Repeats`") :]
    assert "Whenever findings from an earlier report are carried forward, in a re-review or a full review" in step6
    assert "A family with three `fixed` findings needs a `## Reassessment` subsection in `plan.md` headed `### <first ID in the family>`" in step6
    assert "or its heading has no answers and choice under it, file a MAJOR `Assumption Challenge` finding" in step6
    shipped = [p for p in _AGENTS.rglob("*.md") if "`Repeats` links in either direction" in " ".join(p.read_text().split())]
    assert shipped == [_SKILL_DIR / "references" / "report-format.md"], shipped


def test_the_command_writes_a_reassessment_before_the_third_fix() -> None:
    """C10 (O10, O21). #622 ran 12 reviews fixing one kind of defect. The
    count comes from wfctl, since a report drops the fix of a finding that
    reopened (#1190)."""
    revise = _revise()
    step = revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")]

    assert "either direction" not in step
    assert "When the count reaches two, write the reassessment before the third fix" in step
    assert "one `### <first ID in the family>` subsection" in step
    assert "`.agents/skills/resolving-engineering-findings/references/reassessment.md`" in step
    assert "the `Reviewed` lines of the earlier sections in `FEATURE_DIR/scans/plan-review.md`" in step
    assert "report's `## Reviewed inputs` rows" not in step
    assert "`.agents/skills/design-levels/SKILL.md`" in step
    for path in re.findall(r"`\.agents/skills/([^`]+)`", step):
        assert (_AGENTS / "skills" / path).exists(), path


def test_an_attended_run_puts_the_reassessment_choice_in_the_table() -> None:
    """C19 (O19). A redesign or an escalation changes more than one finding,
    so an attended run that acted on the choice alone would make the
    decision the table exists to show the user."""
    approval = _approval()

    assert "its row also carries the reassessment's choice" in approval
    assert "waits for the user's answer before acting on that choice" in approval


def test_lens_8_runs_on_every_review_and_files_unjustified_additions_as_major() -> None:
    """C11 (O11). Lens 8 ran only when a reviewer chose it, and filed what it
    found as an `Enhancement Suggestion`, so a plan could add an extension
    point with no caller and no review would grade it (#1040 finding 8). The
    rubric stays pipeline-neutral, so the command names the plan's table."""
    skill = " ".join((_SKILL_DIR / "SKILL.md").read_text().split())
    step5 = skill[skill.index("### 5. Review through independent lenses") : skill.index("### 6. Form findings")]
    rubric = " ".join(_RUBRIC.read_text().split())
    lens8 = rubric[rubric.index("## Lens 8: Scope and simplicity") : rubric.index("## Priority tests")]
    major = rubric[rubric.index("### MAJOR") : rubric.index("### MINOR")]

    assert "Every review uses at least these four" in step5
    assert "4. **Scope and simplicity.**" in step5
    assert "This lens runs on every review" in lens8
    assert "the simplest approach that meets the requirements" in lens8
    for justification in ("a requirement in the spec", "a future need the repository has written down", "a cost that grows"):
        assert justification in lens8, justification
    assert "Read the plan's own table of justified complexity first" in lens8
    assert "Complexity Tracking" not in rubric
    assert "is a MAJOR `Scope Expansion` finding" in lens8
    assert "`Enhancement Suggestion` only when it adds nothing to the plan" in lens8
    assert "cites no requirement, written future need, or growing cost" in major
    assert "`## Complexity Tracking`" in _flat("## 4. What this pipeline names", "## 5. Where the review writes")


def test_every_hand_back_lists_open_blockers_and_majors_with_dispositions() -> None:
    """C13 (O12). At the cap of 3 the user has to see why the review didn't
    converge, and wfctl turns auto-approve off there with no table of its
    own, so the third review's hand-back is the table. `report-block` left
    the design in round 3, since the agent can lift its own hold. The one
    grant left records a refused create for `writing-an-issue`, and the
    command's own steps name no `report-block` hold."""
    hand_back = _hand_back()
    text = _wrapper()

    assert "Every review-mode or revise-mode hand-back that leaves an open BLOCKER or MAJOR lists each one with its disposition" in hand_back
    assert "the third review's hand-back is the table the user reads at the cap" in hand_back
    assert "report-block" not in text[text.index("## User Input") :]


def test_the_source_notes_record_each_convergence_technique() -> None:
    """C17 (O15). The #1040 evaluation weighed eight techniques for findings
    7, 8, and 10, and the epic asks which ones the method adopts, adapts, or
    rejects and why. Without the notes, the next change to the method can't
    tell a deliberate adaptation from an omission."""
    notes = (_SKILL_DIR / "references" / "open-source-notes.md").read_text()
    assert "## Convergence (#1039)" in notes
    section = notes[notes.index("## Convergence (#1039)") :]
    for row in (16, 17, 19, 21, 22, 23, 25, 27):
        assert f"### Row {row}:" in section, row
        paragraph = section[section.index(f"### Row {row}:") :].split("\n### ")[0]
        assert re.search(r"^(Adopt|Adapt|Reject)\.", paragraph.split("\n", 2)[2], re.M), row


# The paper walkthrough of the installed command (C12) found these. Each
# would have let an agent following the text do the wrong thing.


def test_the_approval_step_reads_auto_approve_again_after_the_review() -> None:
    """The third plan review turns auto-approve off while the pass is
    outstanding, and section 1 read the mode before that review ran, so the
    agent would set dispositions at the cap without the user's table."""
    approval = _approval()

    assert "Read `auto_approve` from `wfctl status --json` again before this step" in approval


def test_an_attended_run_with_an_unanswered_table_waits_without_handing_back() -> None:
    """Section 8 hands back once the dispositions are done, and said nothing
    about a table the user hasn't answered, so an agent could invoke the
    orchestrator and move on past its own question."""
    approval = _approval()

    assert "end the turn with the table and don't hand back" in approval


def test_the_reassessment_comes_before_the_table_and_only_before_a_fix() -> None:
    """The walkthrough couldn't tell whether to write the reassessment before
    or after the table, or whether a deferral owes one. A redesign also said
    "before any edit to `plan.md`", which the reassessment itself is."""
    revise = _revise()
    step = revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")]

    assert "Write it before the approval table, so the table's row can carry its choice" in step
    assert "A finding that is deferred or rejected owes no reassessment" in step
    assert "before any other edit to `plan.md` for the finding" in step


def test_a_major_put_to_the_maintainer_is_no_longer_undecided() -> None:
    """A MAJOR put to the maintainer under auto-approve became an "Open for
    the maintainer" item and stayed undecided, so the next run chose revise
    for it again beside the item's BLOCKER, and could add a second item."""
    section1 = _section1()

    assert "and isn't named by an unanswered \"Open for the maintainer\" item in `plan.md`" in section1


def test_an_answered_maintainer_item_sends_its_major_back_to_revise() -> None:
    """Code review c1, run 001. An answered item still named the MAJOR, so
    `/plan-review` kept it decided and handed back while `/speckit.tasks`,
    which had no such exclusion, sent the run back to `/plan-review`. The two
    looped until the auto-continue hook gave up, and nothing applied the
    answer."""
    section1 = _section1()
    tasks = " ".join(_TASKS_COMMAND.read_text().split())

    assert "Once the maintainer answers the item, the MAJOR is undecided again, so a revise run applies the answer" in section1
    assert "A MAJOR whose item the maintainer has answered needs a line like any other" in tasks


def test_the_tasks_command_stops_on_an_unanswered_maintainer_item() -> None:
    """`/speckit.tasks` let a MAJOR through when an unanswered item named it,
    counting on the review to hold the pass. Run by hand, or after a review
    that missed the item, it generated tasks with the decision still open."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    step = tasks[tasks.index("## Resolve undecided MAJORs before generating tasks") : tasks.index("## Carry the test plan's obligations")]

    assert "If `plan.md` has an unanswered \"Open for the maintainer\" item, generate no tasks" in step
    assert "with auto-approve on or off" in step
    assert "doesn't name who gave it and where counts as no answer" in step
    assert "unless an unanswered" not in step
    assert "quote the maintainer's words, and say who gave the answer and where" in step
    assert step.index("unanswered \"Open for the maintainer\" item") < step.index("counting `deferred` or `rejected` line")


def test_a_recorded_answer_stays_valid_in_a_later_session() -> None:
    """C29. In the live run of C47 the answer was in both files with who gave it
    and where, and the next `/speckit.tasks` session asked for it again. It
    read "the `/speckit.tasks` session on 2026-12-16" as itself, and the text
    said only when an answer doesn't count (#1190)."""
    tasks = " ".join(_TASKS_COMMAND.read_text().split())
    step = tasks[tasks.index("## Resolve undecided MAJORs before generating tasks") : tasks.index("## Carry the test plan's obligations")]
    decision = _revise()[_revise().index("### A decision only the maintainer makes") :]

    assert "A recorded answer stays valid in every later session" in step
    assert "Its evidence is the answer itself, with who gave it and where" in step
    assert "Don't ask again because this session didn't hear it, even when it names a session of this command from today" in step
    assert "Ask again only when that evidence is missing, the two files disagree, the issue comment it names isn't there or isn't from the maintainer's own account, or the question has changed since" in step
    assert "An answer that says only that the maintainer has the outcome still follows the security rule below" in step
    assert "The answer stays valid in every later session, as `/speckit.tasks` says" in decision


def test_an_attended_reassessment_waits_for_the_users_answer_before_editing_the_plan() -> None:
    """Code review c1, run 001. The reassessment went into `plan.md` before
    the table, so an attended run edited the plan for a MAJOR before the user
    answered, which spec US2 scenario 1 and SC-004 rule out."""
    revise = _revise()
    step = " ".join(revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")].split())

    assert "write the five answers and the choice into the table's row instead" in step
    assert "add the section to `plan.md` once the user answers" in step


def test_a_blocker_familys_reassessment_goes_into_the_plan_in_either_mode() -> None:
    """Code review c1, run 002. Moving an attended reassessment into the
    table's row left a BLOCKER family with nowhere to write one, since
    BLOCKERs have no row, so the third fix went ahead with no reassessment
    and the next review spent a round filing the Assumption Challenge."""
    revise = _revise()
    step = " ".join(revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")].split())

    assert "If auto-approve is off and the finding is a MAJOR" in step
    assert "its reassessment goes into `plan.md` before the third fix in either mode" in step


def test_a_security_familys_reassessment_keeps_the_mechanism_out_of_the_plan() -> None:
    """Security review s1, run 003. The five answers describe how a defect
    works, and `plan.md` is pushed to `specs-trunk`, so a repeating security
    defect would be published before its fix. The reviewer has to accept the
    short form, or the next review files it as a missing reassessment."""
    revise = _revise()
    step = revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")]
    skill = " ".join((_SKILL_DIR / "SKILL.md").read_text().split())

    assert "A security family's subsection follows the rule under \"What a security finding puts in the plan files\"" in step
    assert "A security family's subsection needs only the finding IDs, the choice, and a line saying the maintainer has the answers" in skill


def test_a_deferral_has_every_tracker_verb_writing_an_issue_runs() -> None:
    """Code review c1, run 001. `writing-an-issue` searches before it files,
    comments on a match, and adds a label after the create, so a command
    granted only `issue create` prompted on every deferral, and nobody answers
    that prompt under auto-approve."""
    allowed = _arch._frontmatter(_wrapper()).get("allowed-tools", "")

    for verb in ("create", "search", "comment", "edit", "label"):
        assert f"Bash(wfctl issue {verb}*)" in allowed, verb


def test_the_tasks_command_doesnt_promise_which_row_resolves_the_major() -> None:
    """`/speckit.tasks` said `/plan-review` chooses a revise row, which is false
    when a testing review is owed or an input changed. Either route resolves
    the MAJOR, so the command names the outcome."""
    text = " ".join(_TASKS_COMMAND.read_text().split())

    assert "since that run chooses a `revise` row" not in text
    assert "run `/speckit.tasks` again once it hands back" in text


def test_end_session_keeps_a_deferred_major_while_its_finding_is_open() -> None:
    """end-session drops a filed finding, and a deferred MAJOR is filed, so a
    restart lost the line and the next run asked for the same ruling again
    (PR #1195)."""
    text = " ".join((_AGENTS / "skills" / "end-session" / "SKILL.md").read_text().split())

    assert "A `deferred: plan review` entry is an exception too" in text
    assert "carry it until a plan review marks that finding fixed" in text
    assert "Leave an entry out only once its finding is fixed, filed, or rejected" in text


def test_a_major_citing_both_plans_gets_its_test_plan_half_fixed() -> None:
    """Only a BLOCKER citing both plans reached `/test-planning`, so a MAJOR
    citing both had half its evidence left in `test-plan.md` (PR #1195)."""
    revise = _revise()

    assert "A BLOCKER, or a MAJOR this run fixes, that cites both `plan.md` and `test-plan.md`" in revise
    assert "An undecided MAJOR that cites `test-plan.md` and not `plan.md` goes to `/test-planning`" in revise


def _defect() -> str:
    revise = _revise()
    return revise[revise.index("### A defect that keeps coming back") : revise.index("### Approving MAJOR dispositions")]


def test_wfctl_gives_the_only_count_before_a_fix() -> None:
    """C51 and C15. The agent counted `fixed` findings in the report by hand, and
    a finding that reopened took its earlier fix out of that count (#1190)."""
    step = _defect()
    allowed = _arch._frontmatter(_wrapper()).get("allowed-tools", "")

    assert "Bash(wfctl corrections --plan*)" in allowed
    assert "Before each fix, run `wfctl corrections --plan <ID>`" in step
    assert "no other count decides this" in step
    assert "count the `fixed` findings" not in step and "add each finding of the family" not in step
    assert "When the count reaches two, write the reassessment before the third fix" in step
    assert "This count is the reviewer's check after the fixes" in _report_format()


def test_each_fix_is_recorded_before_the_next_count() -> None:
    """C15 and C64. Saving every fix at the end gives the second fix of a rule a
    count that leaves out the first."""
    step = _defect()
    record = _flat("## Record each round's findings", "## 8. Hand back")

    assert "Record each fix as soon as it's made, as *Record each round's findings* says, before counting the next finding" in step
    assert "Never fix two findings of one rule in one step" in step
    assert "Record at three points" in record
    assert "**As soon as each fix is made,** before counting the next finding" in record
    assert "The table holds only that fix" in record
    assert "Unrelated findings that one edit fixed go in one table" in record
    assert "If wfctl refuses to record a fix, correct the table and record it again, and never edit the report" in record
    assert "make no other fix of that rule, since the count would leave this one out, and ask the maintainer" in record


def test_a_report_with_no_saved_round_is_recorded_before_the_next_review() -> None:
    """A session that ended before it recorded the review leaves a report with no
    round. The next run skipped it, since it held no decision, and the reviewer
    overwrote the only copy."""
    record = _flat("## Record each round's findings", "## 8. Hand back")

    assert "If the review ran and its report has no saved round, record it even when nothing is decided, with the table `[]`" in record
    assert "one whose saved round already holds every decision" in record


def test_an_unknown_count_allows_no_fix() -> None:
    """C16 and C62. Reading it as zero would let a third fix through, and asking
    about the same loss before every fix would stop the run each time."""
    step = _defect()

    assert "Make no fix, and write no reassessment yet" in step
    assert "look for the maintainer's recorded answer, under the item in `plan.md` or on the test plan's `answered:` line" in step
    assert "If it covers every reason the command prints, apply it and don't ask again" in step
    assert "A new reason needs a new answer" in step
    assert '"at least 2" still means a reassessment before the next fix' in step


def test_the_reassessment_carries_the_line_wfctl_prints() -> None:
    """C44. Without the line the count never restarts, and the next fix asks for
    the same reassessment again. The sample is the form the parser reads."""
    step = _defect()

    assert "copy the `- Round:` line the command prints under its heading, exactly as printed, and add nothing to it" in step
    assert "Once the answer is recorded, write the reassessment with the `- Round:` line the command prints, and never before" in step
    samples = [_plan_corrections._ROUND.fullmatch(s) for s in re.findall(r"`(- Round: \d[^`]+)`", step)]
    assert all(samples), step
    assert {bool(s and s.group(2)) for s in samples} == {True, False}, "shows the line with and without `after`"


def test_a_miscopied_round_line_goes_back_to_the_one_first_printed() -> None:
    """C44. In the live run of C48 the agent added "after PR-002" to a line
    printed without it, since our only example had that part. The count then
    printed a new line for after the maintainer's answer, the agent took it as
    the correction, and a fix dropped out of every later count (#1190)."""
    step = _defect()

    assert "If a later count says that line names a finding with no correction in its round, it was copied wrong" in step
    assert "Put back the line the command printed before the reassessment, and count again" in step
    assert "Don't use the line it prints now, since that one leaves out the fixes made since" in step
    assert "If you can't tell what it first printed, ask the maintainer" in step


def test_a_lost_round_needs_no_line_in_the_plan() -> None:
    """C56. The agent had to write a line for each lost round, and one written
    slightly wrong left the count too low. The checksum list keeps that now."""
    step = _defect()

    assert "If a round file is damaged and can't be restored, ask the maintainer what to do with it" in step
    assert "Lost round" not in _wrapper()
    assert "Never edit, delete, or rebuild `plan-review.rounds.json`" in step
    assert "It lists the round's number even when it refuses, so run it before you move the file out" in step
    assert "If wfctl can read its file, it blocks no save, so leave it where it is" in step
    assert "put every decision already made on it in the table" in step
    assert "If you can't establish those, treat it as missing history and ask the maintainer" in step
    assert "a reassessment that comes due after the user answered the table gets its own row and answer before that fix" in step


def test_one_list_says_what_a_run_may_write() -> None:
    """C30, C31, and C66. The rules allowed an edit in one place and ruled it out
    in another, so a run could neither record the maintainer's answer nor
    write a reassessment for a test plan finding (#1190, gaps 8 and 12)."""
    revise = _revise()
    assert "3. This run may write these, and nothing else:" in revise
    allowed = revise[revise.index("3. This run may write these, and nothing else:") : revise.index("4. Do not run `setup-plan.sh`")]
    decision = revise[revise.index("### A decision only the maintainer makes") :]
    opening = " ".join(_wrapper().split("The method lives in")[0].split())

    assert "its `## Reassessment` section" in allowed
    assert "The test plan's `answered:` line" in allowed
    assert "The round records, through `wfctl review findings`" in allowed
    assert "For a finding that cites `test-plan.md` and not `plan.md`, the reassessment and the item are the only edits to `plan.md`, and both go in before `/test-planning` runs" in allowed
    assert "except its \"Open for the maintainer\" item" not in allowed
    assert "is the only other thing this run writes" not in revise
    assert "these items are the only edit to `plan.md`" not in decision
    assert "Before a review's reviewers start, the run edits `plan.md` only for these items, the reassessment, and the fixes section 6's first step makes" in decision
    assert "first settles what the last report left undecided, which can edit `plan.md`" in opening
    assert "Section 3 lists everything a run may write" in opening


def test_a_refused_tracker_write_can_be_reported() -> None:
    """C28. A deferral searches, then comments on or edits a matching issue, and
    each of those can be refused (#1190, gap 2)."""
    allowed = _arch._frontmatter(_wrapper()).get("allowed-tools", "")

    for verb in ("create", "comment", "edit"):
        assert f"Bash(wfctl report-block issue-{verb}*)" in allowed, verb


def test_a_full_review_keeps_earlier_findings_so_repeat_counts_survive() -> None:
    """#1190 item 1. A full review that dropped the earlier `fixed` findings
    left each `Repeats` link naming an absent ID, so a defect fixed twice
    counted zero and skipped its reassessment. The skill already carries the
    findings forward in a full review, and this keeps it doing so."""
    skill = " ".join((_SKILL_DIR / "SKILL.md").read_text().split())
    full = skill[skill.index("Run a full review of the whole of `spec.md` and `plan.md`") : skill.index("### 4. Run the deterministic checks first")]

    assert "When an earlier report exists, still carry its findings forward under their earlier IDs and titles" in full
    assert "mark each one `fixed` or `open`" in full


def _before_any_fix() -> str:
    revise = _revise()
    return revise[: revise.index("1. Read `FEATURE_DIR/plan-review.md`")]


def test_a_revise_run_reads_the_findings_skill_and_the_history_first() -> None:
    """Two agents on #1183 edited the plan without opening the findings skill or
    the scan file, so one corrected a plan whose third review was missing. The
    command named the skill and never said to read it."""
    opening = _before_any_fix()

    assert "Before you recommend or make any fix" in opening
    assert "`.agents/skills/resolving-engineering-findings/SKILL.md`" in opening
    assert "`FEATURE_DIR/scans/plan-review.md`" in opening
    assert "reading, checking, approval, count" in _settling()


def test_the_skill_a_revise_run_skips_is_named() -> None:
    """"Do not open the skill" and "a revise run never reads it" named no skill,
    so an agent could take them to cover the findings skill too."""
    text = " ".join(_WRAPPER.read_text().split())

    assert "Do not open the `plan-review` skill" in text
    assert "A revise run does not read the skill." not in text
    assert "That rule doesn't cover this skill" in _before_any_fix()


def test_the_delivery_count_stays_apart_from_the_count_for_one_rule() -> None:
    """#1190's command counts the fixes of one rule, and an unknown count there
    stops the fix and its reassessment. The delivery count covers every rule,
    and missing history there calls for a reassessment. Read as one count, the
    two give opposite instructions."""
    opening = _before_any_fix()

    assert "`references/delivery-convergence.md`" in opening
    assert "`wfctl corrections --plan` counts the fixes of one rule" in opening
    assert "doesn't hold back the delivery reassessment" in opening


def test_every_open_finding_is_assessed_for_materiality() -> None:
    """An agent on #1183 never said whether a MINOR mattered, because the revise
    mode asked nothing about one. It still gets no disposition (#1184)."""
    revise = _revise()
    step1 = revise[revise.index("1. Read `FEATURE_DIR/plan-review.md`") : revise.index("2. Check each")]

    assert "Assess every open finding for materiality, whatever its priority" in step1
    assert "Group the nonmaterial ones" in step1
    assert "this mode gives it no disposition" in step1
