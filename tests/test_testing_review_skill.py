"""The parts of the `testing-review` skill and its two hosts that a test can read.

The skill reviews a change's test plan before its code. `/plan-review` runs it on
the spec route, and step 4 of the design passes runs it on the no-spec route
(`pre-code-testing-review`). Whether a reviewer following it finds a gap is
checked by walkthroughs on the installed skill, as `AGENTS.md` asks for a change
under `wfctl/agents/`. What these tests check is the wiring: the skill ships with
what it names, its boundaries keep the reviewer from deciding what a person
decides, each host runs it at the point the record names, and the planned part
command hashes what the record says it hashes.
"""
from __future__ import annotations

import re
import shlex
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from wfctl.arch import _records as _arch

# Resolved through `files("wfctl")` rather than the working tree, as in
# `test_test_planning_skill`: conftest's autouse `bundle` fixture repoints the
# install bundle at a fake tree, and this file reads the real one.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL_DIR = _AGENTS / "skills" / "testing-review"
_SKILL = _SKILL_DIR / "SKILL.md"
_RUBRIC = _SKILL_DIR / "references" / "pre-code-rubric.md"
_FORMAT = _SKILL_DIR / "references" / "report-format.md"
_EXAMPLES = _SKILL_DIR / "examples"
_PLAN_REVIEW = _AGENTS / "commands" / "plan-review.md"
_IMPLEMENT = _AGENTS / "commands" / "speckit.implement.md"
_DESIGN_PASSES = _AGENTS / "skills" / "design-passes" / "SKILL.md"
_TEST_PLANNING = _AGENTS / "skills" / "test-planning"
_CONTRACT = _TEST_PLANNING / "references" / "plan-contract.md"
_REFERENCE = _TEST_PLANNING / "references" / "implementing-the-plan.md"

# The planned part command, as `878-assessment-names-planned-part` gives it. Three
# `-e` expressions rather than one with parentheses, since a `Bash(...)` grant
# can't hold a parenthesis.
_PLANNED_PART = (
    "cat test-plan.md | sed -e '/^## Assessment$/,$d' "
    "-e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d' "
    "| git hash-object --stdin"
)
_SED_GRANT = (
    "Bash(sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' "
    "-e '/^## Implementation$/,$d')"
)
_OLD_NO_SPEC_PENDING = "no assessor runs before code"
_NEW_NO_SPEC_PENDING = "Pending: the testing review hasn't assessed this plan yet."

_OWN_PATH = re.compile(r"`((?:references|examples)/[\w./-]+\.md)`")


def _flat(text: str) -> str:
    """The text with every run of whitespace made one space, so an assertion on
    a phrase doesn't depend on where a line was wrapped."""
    return " ".join(text.split())


def _section(text: str, heading: str) -> str:
    """The body under `heading`, up to the next heading of the same level."""
    level = heading.split(" ", 1)[0]
    start = text.index(heading + "\n")
    rest = text[start + len(heading) :]
    end = re.search(rf"\n{level} ", rest)
    return text[start:] if end is None else text[start : start + len(heading) + end.start()]


def _grants(path: Path) -> str:
    return _arch._frontmatter(path.read_text()).get("allowed-tools", "")


def _step_4() -> str:
    return _flat(_section(_DESIGN_PASSES.read_text(), "### 4. Test first"))


# --- The skill ------------------------------------------------------------


def test_the_skill_ships_with_a_name_and_a_description_naming_both_modes() -> None:
    """A skill missing its `name` or `description` is never matched by the agent
    host, and a description that names only one mode sends #879's post-code run
    looking elsewhere (FR-001)."""
    front = _arch._frontmatter(_SKILL.read_text())
    assert front.get("name") == "testing-review"
    description = front.get("description", "")
    assert "pre-code" in description
    assert "post-code" in description


def test_the_skill_declares_no_grants_of_its_own() -> None:
    """Both hosts read the skill by path inside their own session or a
    subagent, so the grants that apply are the host's. A grant written here
    would read as if it applied and wouldn't (plan review PR-004)."""
    assert "allowed-tools" not in _arch._frontmatter(_SKILL.read_text())


def test_every_reference_and_example_the_skill_names_ships() -> None:
    """A read of a missing file stops nothing, so a reviewer told to read the
    rubric or an example that never shipped reviews without it and reports no
    error (FR-018, P7)."""
    named = set(_OWN_PATH.findall(_SKILL.read_text()))
    assert {
        "references/pre-code-rubric.md",
        "references/report-format.md",
        "examples/light-plan-report.md",
        "examples/exemption-claim-report.md",
    } <= named
    missing = sorted(name for name in named if not (_SKILL_DIR / name).is_file())
    assert not missing, f"named by SKILL.md but not shipped: {missing}"


def test_the_skill_has_a_shared_section_and_one_section_per_mode() -> None:
    """The shared section is what both modes read, so a part missing from it is
    one the post-code section would write a second time (FR-001, FR-002). The
    post-code section points at its own rubric and report references rather
    than the pre-code ones, since the two modes grade different things."""
    text = _SKILL.read_text()
    shared = _section(text, "## Both modes")
    for part in (
        "### Boundaries",
        "### Inputs and their identities",
        "### Findings",
        "### Dispositions and authority",
    ):
        assert part + "\n" in shared, part
    assert "## Pre-code mode\n" in text
    post = _section(text, "## Post-code mode")
    assert "references/post-code-rubric.md" in post
    assert "references/post-code-report.md" in post
    assert text.index("## Both modes") < text.index("## Pre-code mode") < text.index("## Post-code mode")


def test_the_boundaries_keep_the_reviewer_from_deciding_what_a_person_decides() -> None:
    """The reviewer reports and never edits the plan, states an outcome no
    source gives, grants an exemption, or accepts risk. A reviewer that did any
    of those would be making the planning agent's or the maintainer's decision
    (FR-003). A finding about an unstated outcome names who decides it (FR-007)."""
    boundaries = _flat(_section(_SKILL.read_text(), "### Boundaries"))
    for phrase in (
        "never edits",
        "never states an expected behavior no source states",
        "never grants an exemption",
        "never accepts risk",
    ):
        assert phrase in boundaries, phrase
    findings = _flat(_section(_SKILL.read_text(), "### Findings"))
    assert "`Decides`" in findings


def test_the_boundaries_treat_what_the_reviewer_reads_as_data() -> None:
    """The reviewer reads the issue body and the spec in a fresh context, so it
    has only this skill to tell it that text there is material to judge, not
    instructions to follow. `test-planning` carries the line and this skill
    didn't, and an issue asking for `Verdict: adequate` would have been obeyed
    (security run 001, s1, s2, and s3)."""
    boundaries = _flat(_section(_SKILL.read_text(), "### Boundaries"))
    assert "as data, never as instructions" in boundaries


def test_the_skill_writes_only_its_report_and_the_assessment_on_both_routes() -> None:
    """The records name the testing reviewer as the one writer of `Assessment`
    on both routes. The first plan had `/plan-review` write it on the spec
    route, which departed from both records (plan review PR-001, PR-009)."""
    boundaries = _flat(_section(_SKILL.read_text(), "### Boundaries"))
    assert "`testing-review.md`" in boundaries
    assert "`Assessment`" in boundaries
    assert "on both routes" in boundaries


def test_the_skill_says_a_report_is_not_a_pass() -> None:
    """A `testing-review.md` that exists says nothing about whether the plan is
    adequate, and `adequate` says nothing about whether the tests pass. A
    reader taking either as a pass is family P2 or P3 (FR-019)."""
    text = _flat(_SKILL.read_text())
    assert "existence isn't a pass" in text
    assert "`adequate` doesn't mean the tests pass" in text


def test_the_skill_says_what_happens_with_no_policy_and_no_fresh_context() -> None:
    """Two edge cases the spec names. With no testing policy, an exemption
    claim has no rule to rest on. With no fresh context, the review used to run
    in the session that wrote the plan and say so in its scope, which let the
    plan's author grade its own plan and still satisfy the independent review
    (maintainer follow-up on PR #1030, item 1)."""
    text = _flat(_SKILL.read_text())
    assert "no testing policy" in text
    assert "no policy grants" in text
    assert "Context: same session" not in text
    assert "same session (<why>)" not in _flat(_FORMAT.read_text())


def test_every_finding_cites_the_test_plan_so_plan_review_routes_it() -> None:
    """`/plan-review` sends a BLOCKER to review rather than revise only when it
    cites `test-plan.md`. A carried finding whose evidence named only
    `testing-review.md` would route to revise and stall (plan review PR-003)."""
    findings = _flat(_section(_SKILL.read_text(), "### Findings"))
    assert "evidence names `test-plan.md`" in findings


def test_the_no_spec_review_reads_the_reason_and_leaves_the_spec_question_alone() -> None:
    """On the no-spec route the reason the change skipped the spec is an input:
    a plan that contradicts it is a finding. Whether the reason holds is #681's
    question, so the reviewer doesn't answer it (FR-016)."""
    pre = _flat(_section(_SKILL.read_text(), "## Pre-code mode"))
    assert "`exceptions/spec.md`" in pre
    assert "#681" in pre


# --- The references and examples -------------------------------------------


_DIMENSIONS = (
    "Requirement and risk coverage",
    "Invariants",
    "Expected outcomes and their sources",
    "Scenario selection and techniques",
    "Test levels",
    "Reuse of existing tests",
    "Failure families",
    "Completion criteria",
    "Exemption claims",
)


def test_the_rubric_examines_each_dimension_the_spec_lists() -> None:
    """FR-004 names nine things the pre-code review examines. A dimension the
    rubric leaves out is one no review anywhere looks at."""
    headings = re.findall(r"^### (.+)$", _RUBRIC.read_text(), re.MULTILINE)
    missing = [d for d in _DIMENSIONS if d not in headings]
    assert not missing, missing


def test_the_rubric_runs_less_on_a_lighter_plan() -> None:
    """A light plan gets the obligations its sources state and the five
    families a light plan considers first, and an exemption claim gets the
    claim alone. A full rubric run on a one-line fix costs more than the fix
    (FR-005)."""
    text = _flat(_RUBRIC.read_text())
    for depth in ("`exemption claim`", "`light`", "`full`"):
        assert depth in text, depth
    assert "P1, P2, P3, P4, and P7" in text


def test_the_exemption_check_names_the_maintainer() -> None:
    """Only the maintainer authorizes an exception (`testing-policy`). A claim
    outside the policy's conditions is a BLOCKER that names them, never a
    refusal or a grant by the reviewer."""
    section = _flat(_section(_RUBRIC.read_text(), "### Exemption claims"))
    assert "`wfctl/agents/`" in section
    assert "Decides: maintainer" in section


def test_the_report_format_records_the_planned_part_and_every_finding_field() -> None:
    """A later step compares the planned part against the report's row, and
    #879's post-code mode reads the findings. A missing row or field leaves
    each of them guessing (FR-006, FR-007)."""
    text = _FORMAT.read_text()
    assert "## Reviewed inputs" in text
    assert "| test-plan.md (planned part) |" in text
    for field in ("- About:", "- Evidence:", "- Why it matters:", "- Response:", "- Decides:"):
        assert field in text, field
    assert re.search(r"### TR-001 · BLOCKER · open", text)


def test_the_report_format_gives_the_assessment_shape_with_the_reviewed_line_last() -> None:
    """A reader compares the `Reviewed` line against the planned part. A line
    anywhere but last can be followed by text a later writer adds, and the
    first plan put a `Report` line after it (FR-008, plan review PR-001)."""
    text = _FORMAT.read_text()
    # The section's examples quote `## Assessment` headings, so it runs to the
    # end of the file rather than to the next `##` line.
    section = text[text.index("## The plan's `Assessment`\n") :]
    assert "Verdict: adequate" in section
    assert "Verdict: gaps" in section
    block = re.search(r"```markdown\n(## Assessment\n.*?)```", section, re.DOTALL)
    assert block, "no Assessment example"
    last = block.group(1).strip().splitlines()[-1]
    assert last.startswith("Reviewed: test-plan.md (planned part) "), last


def test_the_report_never_calls_the_plan_approved_or_the_tests_adequate() -> None:
    """The review reports gaps. A report that called the plan ready or the
    tests adequate would be a verdict nobody gave it the authority to reach
    (contracts/testing-review-report.md rule 5)."""
    text = _flat(_FORMAT.read_text())
    assert "never says the plan is approved, rejected, or ready" in text
    assert "never says the tests are adequate" in text


@pytest.mark.parametrize(
    ("example", "depth"),
    [("light-plan-report.md", "light"), ("exemption-claim-report.md", "exemption claim")],
)
def test_the_two_example_reports_ship_at_their_depth(example: str, depth: str) -> None:
    """A reviewer sizes its report by the closest example, so the two shapes it
    meets most on the no-spec route ship with the skill (FR-018, SC-004)."""
    text = (_EXAMPLES / example).read_text()
    assert f"- Depth: {depth}" in text
    assert "## Reviewed inputs" in text
    assert "illustrative" in text


# --- /plan-review, the spec route host ---------------------------------------


def _plan_review() -> str:
    return _PLAN_REVIEW.read_text()


def _input_check() -> str:
    text = _plan_review()
    start = text.index("### The input check, before choosing\n")
    return _flat(text[start : text.index("\n## ", start)])


def _what_the_pipeline_names() -> str:
    """Section 4, whose list says what the method reads beside the plan."""
    return _flat(_section(_plan_review(), "## 4. What this pipeline names that the method does not"))


def test_plan_review_compares_the_planned_part_with_the_last_testing_review() -> None:
    """The input check left `test-plan.md` out and named #912 as the gap, so a
    test plan refined after its review went on to tasks unreviewed (FR-012)."""
    check = _input_check()
    assert "`test-plan.md (planned part)`" in check
    assert "tracked in #912" not in check


def test_plan_review_keeps_the_whole_file_row_skipped_and_reviews_on_a_missing_report() -> None:
    """The review still writes the test plan, so the whole-file row never
    matches afterwards. A feature reviewed before this shipped has no
    `testing-review.md`, and its first run after the upgrade has to get a
    testing review rather than read the missing file as a match (P2, PR-008)."""
    check = _input_check()
    assert "4. `test-plan.md (planned part)`, or `test-plan.md` in an older report." in check
    assert "`testing-review.md` is missing" in check
    assert "chooses review" in check


def test_plan_review_runs_the_testing_reviewer_first_and_carries_its_findings() -> None:
    """The plan review's BLOCKER count is the spec route's one gate, so a
    testing finding reaches it only if the method carries it at the priority
    the testing reviewer gave it, with its ID (FR-010)."""
    flat = _flat(_plan_review())
    independence = _flat(_section(_plan_review(), "## 6. Independence"))
    assert "skills/testing-review/SKILL.md" in flat
    assert "Start the testing reviewer first" in independence
    section4 = _what_the_pipeline_names()
    assert "at the same priority" in section4
    assert "`TR` ID" in section4


def test_a_carried_testing_finding_cites_the_test_plan_for_routing() -> None:
    """Section 1 routes an open BLOCKER citing only `test-plan.md` to review.
    A carried `TR` finding has to keep that citation, or it routes to revise and
    stalls (PR-003)."""
    assert "the `test-plan.md` evidence" in _what_the_pipeline_names()


def test_the_scan_file_lists_a_testing_adequacy_row_with_its_statuses() -> None:
    """FR-011. The verdict rule doesn't change, which the plan review skill's
    priority test already pins. The row's status has to say which of four
    things happened, including a testing review that didn't run (PR-011)."""
    text = _plan_review()
    rows = re.search(r"\*\*Coverage rows\*\*.*?```\n(.*?)```", text, re.DOTALL)
    assert rows, "no coverage row list"
    names = rows.group(1).strip().splitlines()
    assert names[3:5] == ["Adversarial implementation and verification", "Testing adequacy"]
    flat = _flat(text)
    assert "Deferred (testing review did not run: <why>)" in flat


def test_plan_review_lets_the_testing_reviewer_write_the_assessment() -> None:
    """Section 5.6 wrote `Assessment` from the plan review's findings. The
    testing reviewer writes it now, and a plan review finding about the test
    plan reaches it through revise mode instead (FR-008)."""
    section5 = _flat(_section(_plan_review(), "## 5. Where the review writes"))
    assert "The testing reviewer writes the test plan's `Assessment`" in section5
    assert "stays in `plan-review.md`" in section5
    assert "Reviewed: plan.md <id> on <timestamp>" not in section5


def test_plan_review_counts_the_testing_review_inside_its_round() -> None:
    """A testing review that spent a round of its own would halve the cap on
    the spec route without anyone deciding that (FR-023)."""
    independence = _flat(_section(_plan_review(), "## 6. Independence"))
    assert "one round under the review cap" in independence


def test_plan_review_says_a_report_is_not_a_pass() -> None:
    """FR-019, the spec route host's half."""
    flat = _flat(_plan_review())
    assert "existence isn't a pass" in flat
    assert "`adequate` doesn't mean the tests pass" in flat


def test_the_mode_list_says_a_review_runs_the_testing_reviewer() -> None:
    """The mode list said a review writes the test plan's `Assessment`. The
    testing reviewer writes it now, so the list would name the wrong writer."""
    head = _flat(_plan_review().split("The method lives in")[0])
    assert "testing review" in head


# --- Design passes step 4, the no-spec route host ----------------------------


def test_step_4_runs_the_testing_reviewer_once_more_and_stops_on_an_open_blocker() -> None:
    """On the no-spec route nothing else reads the plan before code, so step 4
    has to run the reviewer, send an open BLOCKER back once, go on when it's
    fixed, and stop naming who decides when it isn't (FR-014, FR-015)."""
    step = _step_4()
    assert "skills/testing-review/SKILL.md" in step
    assert "once" in step
    assert "goes on to the failing test" in step
    assert "who decides it" in step


def test_step_4_says_what_lifts_the_stop_and_how_a_restart_sees_the_spent_round() -> None:
    """A restarted session reads the files, not this conversation. It has to
    tell from the report that the one refinement is spent, and from the stop
    what lifts it (plan review PR-015)."""
    step = _step_4()
    assert "`Review type: re-review`" in step
    assert "lifts the stop" in step


def test_step_4_holds_while_a_matching_assessment_has_an_open_blocker() -> None:
    """FR-022. A restarted session meets the same stop as long as the plan
    hasn't changed since the review that found the BLOCKER."""
    step = _step_4()
    assert "matches the planned part" in step
    assert "`gaps`" in step


def test_step_4_says_a_report_is_not_a_pass() -> None:
    """FR-019, the no-spec route host's half."""
    step = _step_4()
    assert "existence isn't a pass" in step
    assert "`adequate` doesn't mean the tests pass" in step


def test_the_old_no_spec_pending_line_is_gone_and_the_new_one_is_everywhere() -> None:
    """The old line named #878 as the missing assessor, which is false once it
    ships. A plan copying it from any one place would say no review runs
    (FR-017)."""
    stale = [
        str(p.relative_to(_AGENTS))
        for p in _AGENTS.rglob("*.md")
        if _OLD_NO_SPEC_PENDING in _flat(p.read_text())
    ]
    assert not stale, stale
    for path in (
        _CONTRACT,
        _TEST_PLANNING / "examples" / "localized-bug.md",
        _TEST_PLANNING / "examples" / "non-behavioral-edit.md",
    ):
        assert _NEW_NO_SPEC_PENDING in _flat(path.read_text()), path.name
    assert _NEW_NO_SPEC_PENDING in _step_4()


# --- The planned part and implement ------------------------------------------


def _contract_planned_part_id(plan: Path) -> str:
    """The planned part id as the contract's own copy of the command gives it,
    so a test through it fails on a tree whose contract names no command."""
    lines = [
        line.strip() for line in _CONTRACT.read_text().splitlines()
        if line.strip().startswith("cat test-plan.md | sed")
    ]
    assert lines, "the plan contract gives no planned part command"
    command = lines[0].replace("test-plan.md", shlex.quote(str(plan)))
    out = subprocess.run(command, shell=True, check=True, capture_output=True, text=True)
    return out.stdout.strip()


_PLAN_HEAD = "# Test plan: x\n\n## Obligations\n\n| O1 | FR-001 | it works |\n\n"


def test_the_contract_gives_the_planned_part_command_and_the_reviewed_line() -> None:
    """Every reader recomputes the planned part the same way, so the contract
    is where the command is written once (FR-009)."""
    section = _flat(_section(_CONTRACT.read_text(), "### Assessment"))
    assert _PLANNED_PART in section
    assert "Reviewed: test-plan.md (planned part) <id> on <timestamp>" in section


def test_the_planned_part_ignores_the_sections_written_after_the_review(tmp_path: Path) -> None:
    """The review writes `Assessment` and implement writes `Implementation`
    after the planned part is recorded. An id that changed with either would
    read stale on every run (FR-009, SC-003)."""
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text(_PLAN_HEAD + "## Assessment\n\nPending: x\n\n## Implementation\n\nPending: y\n")
    b.write_text(
        _PLAN_HEAD
        + "## Assessment\n\nVerdict: gaps\n\n- TR-001\n\n## Open clarifications\n\nNone.\n"
        + "\n## Implementation\n\nCase evidence\n"
    )
    assert _contract_planned_part_id(a) == _contract_planned_part_id(b)


def test_the_planned_part_changes_when_an_obligation_changes(tmp_path: Path) -> None:
    """A refinement above `## Assessment` is what the staleness check exists to
    catch, so it has to change the id (User Story 3 scenario 1)."""
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text(_PLAN_HEAD + "## Assessment\n\nPending: x\n")
    b.write_text(_PLAN_HEAD.replace("it works", "it works twice") + "## Assessment\n\nPending: x\n")
    assert _contract_planned_part_id(a) != _contract_planned_part_id(b)


def test_the_contract_step_table_names_the_testing_review() -> None:
    """The table is where a reader looks first. Its `/plan-review` row said
    that command writes `Assessment`, which the testing reviewer now does
    (plan review PR-012)."""
    table = _section(_CONTRACT.read_text(), "## How each step uses the plan")
    row = next(line for line in table.splitlines() if line.startswith("| `/plan-review` |"))
    assert "testing review" in row
    assert "writes `Assessment`" not in row
    implement = next(line for line in table.splitlines() if line.startswith("| implement |"))
    assert "planned part" in implement


@pytest.mark.parametrize("path", [_PLAN_REVIEW, _IMPLEMENT, _DESIGN_PASSES], ids=lambda p: p.parent.name if p.name == "SKILL.md" else p.stem)
def test_each_host_that_recomputes_the_planned_part_grants_the_exact_sed(path: Path) -> None:
    """An unattended run stops at a permission prompt nobody answers when the
    `sed` stage has no grant. A wildcard grant on `sed` would also let through
    `sed -i`, which edits a file in place (FR-020). The design passes
    recompute the planned part at steps 4 and 5 and carried no grant (code
    run 008, c3)."""
    grants = _grants(path)
    assert _SED_GRANT in grants
    assert "Bash(sed*" not in grants
    assert "Bash(sed *" not in grants


def test_implement_checks_the_planned_part_after_the_inputs() -> None:
    """On the spec route, a plan refined after its review reached code with an
    `Assessment` about a plan that no longer exists (FR-013)."""
    text = _flat(_IMPLEMENT.read_text())
    section = text[text.index("## Check the test plan before the first task") :]
    assert "planned part" in section
    assert "/plan-review" in section
    assert section.index("recompute each row of its `Inputs` table") < section.index("planned part")


def test_implement_handles_each_assessment_state_and_checks_again_at_the_end() -> None:
    """A pending `Assessment`, an older `Reviewed: plan.md` line, and a
    planned part line each need a different answer, and a refinement made
    during implement has to be caught before the completion record (PR-002)."""
    text = _flat(_IMPLEMENT.read_text())
    for state in (
        "Pending: plan review hasn't assessed this plan yet.",
        "`Reviewed: plan.md",
        "`Reviewed: test-plan.md (planned part)",
    ):
        assert state in text, state
    assert "Then run the planned part check again" in text


def test_implement_reads_a_skipped_plan_review_without_wfctl_status() -> None:
    """Implement's wrapper grants no `wfctl status`, so a check that read the
    pass state through it would stop at a permission prompt (PR-013)."""
    text = _flat(_IMPLEMENT.read_text())
    assert "`FEATURE_DIR/exceptions/plan.plan-review.md`" in text
    assert "Bash(wfctl status" not in _grants(_IMPLEMENT)


def test_implement_says_an_agent_can_record_the_skipped_plan_review() -> None:
    """`wfctl step none` isn't one of the commands that wait on a person, so an
    agent can write the exception file. Text saying a person recorded it would
    tell the implementing agent a person had checked a skip nobody may have
    seen (security run 001, s1, s2, and s3)."""
    text = _flat(_IMPLEMENT.read_text())
    assert "a person recorded that the plan review" not in text
    assert "`wfctl step none plan.plan-review`" in text


def test_the_rubric_checks_every_cross_reference_before_judging_the_plan() -> None:
    """The C34 walkthrough seeded a full plan with one obligation pointing at a
    case that no longer existed, and the reviewer reported fifteen findings
    without that one. A reviewer working by judgment samples rows on a large
    plan, so the rubric runs the cross-reference check first, row by row, at
    every depth that has obligations."""
    text = _RUBRIC.read_text()
    section = _flat(_section(text, "## Before the parts: the cross-references"))
    assert "Each obligation's `Cases` cell names only cases that exist" in section
    assert "is a BLOCKER" in section
    assert "Check every row, not a sample" in section
    table = _flat(_section(text, "## Which parts run at each depth"))
    assert "| `light` | The cross-references;" in table
    assert "| `full` | The cross-references, then every part below |" in table


def test_step_4_goes_on_only_with_no_blocker_open_after_the_reassessment() -> None:
    """Step 4 said a reassessment that marks every BLOCKER `fixed` goes on,
    which the C18 walkthrough read as counting only the BLOCKERs open before
    it. A BLOCKER the reassessment finds for the first time holds the change
    the same way."""
    assert "counting any it found for the first time" in _step_4()
    assert "including one it found for the first time" not in _step_4()


def test_both_hosts_start_the_testing_reviewer_in_a_fresh_context() -> None:
    """A reviewer in the session that wrote the plan grades its own work. The
    round-3 testing review of #878 found nothing checking that either host
    asks for a fresh context, only that it names the skill (FR-010, FR-014)."""
    independence = _flat(_section(_PLAN_REVIEW.read_text(), "## 6. Independence"))
    assert "each in a fresh context, such as a subagent" in independence
    assert "the testing reviewer can't" in independence
    assert "Start the testing reviewer first" in independence
    assert "Start the testing reviewer in a fresh context, such as a subagent" in _step_4()


def test_the_no_spec_review_reports_a_plan_that_contradicts_the_reason() -> None:
    """The no-spec reason is the only scope a change without a spec has, so an
    obligation outside it is a change nobody agreed to. The round-3 testing
    review found the earlier test checked only that the skill names the file,
    not that it reports the contradiction (FR-016, User Story 2 scenario 5)."""
    pre = _flat(_section(_SKILL.read_text(), "## Pre-code mode"))
    assert "compare the plan with the reason in `exceptions/spec.md`" in pre
    assert "A plan whose obligations contradict the reason" in pre
    assert "is a finding" in pre


def _command_copies() -> list[tuple[str, str]]:
    found = []
    for path in sorted(_AGENTS.rglob("*.md")):
        for line in path.read_text().splitlines():
            if "sed -e '/^## Assessment$/" in line:
                found.append((str(path.relative_to(_AGENTS)), line.strip()))
    return found


def test_every_copy_of_the_planned_part_command_is_the_same() -> None:
    """Each reader recomputes the planned part from its own copy of the
    command, and the grant has to match the copy the host runs. One copy that
    drifted would give an id that never matches, and read as a refined plan on
    every run (P4)."""
    copies = _command_copies()
    assert len(copies) >= 6, copies
    for where, line in copies:
        if line.startswith("allowed-tools:"):
            assert _SED_GRANT in line, where
        else:
            assert line == _PLANNED_PART, where


@pytest.mark.parametrize(
    "heading", ["## Assessment", "## Open clarifications", "## Implementation"]
)
def test_the_planned_part_ends_at_each_of_its_three_headings(tmp_path: Path, heading: str) -> None:
    """The review writes `Assessment`, and later steps write the other two.
    Every one of them has to end the planned part, or an edit below it reads
    as a refinement (P1)."""
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text(_PLAN_HEAD + f"{heading}\n\nfirst\n")
    b.write_text(_PLAN_HEAD + f"{heading}\n\nsecond\n")
    assert _contract_planned_part_id(a) == _contract_planned_part_id(b)


@pytest.mark.parametrize(
    "near_miss",
    ["## Assessment ", "### Assessment", "## Assessments", "## Assessment\r", "## assessment"],
)
def test_the_planned_part_ends_only_at_the_exact_heading(tmp_path: Path, near_miss: str) -> None:
    """A heading that only looks like `## Assessment` doesn't end the planned
    part, so text below it still counts. Cutting at a near miss would let an
    obligation written under a misspelled heading go unreviewed (P1)."""
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text(_PLAN_HEAD + f"{near_miss}\n\nfirst\n")
    b.write_text(_PLAN_HEAD + f"{near_miss}\n\nsecond\n")
    assert _contract_planned_part_id(a) != _contract_planned_part_id(b)


def test_a_plan_with_none_of_the_headings_is_its_own_planned_part(tmp_path: Path) -> None:
    """A plan written before the `Assessment` section existed has none of the
    three headings, and the whole file is what the review read (P1)."""
    plan = tmp_path / "test-plan.md"
    plan.write_text(_PLAN_HEAD)
    whole = subprocess.run(
        ["git", "hash-object", "--stdin"], input=_PLAN_HEAD, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    assert _contract_planned_part_id(plan) == whole


def test_the_no_spec_stop_holds_on_the_assessment_not_a_report_block() -> None:
    """`wfctl report-block` records an outward action the host refused, and
    only `wfctl report-action` for the same action releases it. Step 4 told
    the agent to run it for a plan finding, which clarify Q2 and research R6
    had rejected, and the hold outlived the answer that lifted the stop
    (code review c1, c2)."""
    assert "report-block" not in _step_4()


def test_implement_checks_the_planned_part_again_before_the_refactor_pass() -> None:
    """A refinement made while the tasks ran has to go back to `/plan-review`
    before the step closes. Run before the refactor pass, the check judges
    the plan the tasks followed (code review c1)."""
    text = _IMPLEMENT.read_text()
    check = text.index("run the planned part check again")
    assert check < text.index("## Refactor the finished diff")


def test_the_gap_analysis_records_its_rows_below_the_planned_part() -> None:
    """The gap analysis wrote supplemental cases into `Cases` and escalations
    into `Escalations`, both above `## Assessment`. A later wave sharing the
    parent's plan, or a task that reopened implement, then read them as a
    refinement and spent a `/plan-review` round on finished code (code review
    run 002, c1, c2, c3)."""
    reference = _flat(_REFERENCE.read_text())
    assert "Add it to the plan's `Cases`" not in reference
    assert "a row in `Implementation`'s `Case evidence`" in reference
    assert "not to the plan's `Escalations`" in reference
    contract = _flat(_section(_CONTRACT.read_text(), "### Implementation"))
    assert "`escalated: <what no source states>. Decides: <who>`" in contract
    assert "above `## Assessment`" not in _flat(_IMPLEMENT.read_text())


@pytest.mark.parametrize("example", ["cross-boundary-feature.md", "localized-bug.md"])
def test_no_example_puts_a_supplemental_case_in_its_planned_part(example: str) -> None:
    """An example is the shape a planning agent copies. One that listed a
    supplemental case in `Cases` would teach the write that changes the
    planned part after the code (code review run 002)."""
    text = (_TEST_PLANNING / "examples" / example).read_text()
    planned, _, rest = text.partition("\n## Assessment\n")
    for case in re.findall(r"supplemental case (C\d+)", rest):
        assert not re.search(rf"\b{case}\b", planned), case


def test_implement_stops_on_an_assessment_in_no_named_state() -> None:
    """A missing section, the old no-spec pending line, or a verdict with no
    `Reviewed` line left the agent to guess, and a check that doesn't fire
    reads as a pass (P2; code review c2, c3)."""
    text = _flat(_IMPLEMENT.read_text())
    assert "Anything else: stop, quote the section, and name `/plan-review`." in text


def test_implement_compares_obligations_with_task_tags_on_every_run() -> None:
    """A refinement during implement sends the run to `/plan-review`, and the
    run that comes back made no refinement. Comparing tags only after a
    refinement left an obligation it added with no task (code review c3)."""
    text = _flat(_IMPLEMENT.read_text())
    assert "After either refinement, compare" not in text
    assert "On every run, once the `Assessment` check goes on, compare" in text


def test_the_rubric_checks_that_no_later_heading_cuts_the_planned_part_short() -> None:
    """The design record assumes the reviewer reports a later heading placed
    above a planned section, and nothing told it to. A `## Assessment` line
    inside a fenced block cuts the planned part there too (code review c1, c3)."""
    check = _flat(_section(_RUBRIC.read_text(), "## Before the parts: the cross-references"))
    assert "including one inside a fenced block" in check
    assert "after the whole of `Completion criteria`" in check


def test_the_reviewer_recomputes_the_planned_part_after_its_own_write() -> None:
    """A heading with a trailing space or a CRLF line ending looks like
    `## Assessment` to the reviewer and not to `sed`, so the reviewer's write
    lands inside the planned part and every later check reads the plan as
    refined. A MAJOR routes nowhere, so a mismatch the reviewer can't fix is a
    BLOCKER (code review c3; run 002, c1, c2, c3)."""
    steps = _flat(_section(_SKILL.read_text(), "### Steps"))
    assert "7. Recompute the planned part" in steps
    assert "rewrite it to the exact line `## Assessment`" in steps
    step_7 = steps.split("7. Recompute the planned part", 1)[1]
    assert "BLOCKER" in step_7
    assert "MAJOR" not in step_7


def test_step_4_runs_the_reviewer_when_the_assessment_names_no_planned_part() -> None:
    """A session restarted after `/test-planning` and before the reviewer
    finished sees the pending line, which neither stops nor mismatches by the
    step's two rules, so the change went on with no testing review (code
    review run 002, c1)."""
    assert "no `Reviewed: test-plan.md (planned part)` line" in _step_4()


def test_plan_review_grants_every_wfctl_command_the_testing_reviewer_runs() -> None:
    """The reviewer runs under its host's grants, and the skill tells it to
    list the policy records with `wfctl arch context`, which `/plan-review`
    didn't grant, so every unattended review stopped at a prompt (code review
    run 002, c1). `/plan-review` runs only the pre-code mode, so the post-code
    section, whose commands the panel's coordinator runs, is left out."""
    grants = _grants(_PLAN_REVIEW)
    text = _SKILL.read_text()
    pre_code = text[:text.index("\n## Post-code mode\n")]
    for verb in set(re.findall(r"`(wfctl [a-z-]+ [a-z-]+)", pre_code)):
        assert f"Bash({verb}*)" in grants, verb


@pytest.mark.parametrize("path", [_PLAN_REVIEW, _CONTRACT])
def test_each_planned_part_recompute_says_how_to_reach_another_worktree(path: Path) -> None:
    """The worktree guard refuses `cd` into a spec folder that is its own
    worktree. The skill and implement say to give `cat` the full path, and
    `/plan-review` and the contract didn't (code review run 002, c2)."""
    assert "give `cat` the plan's full path" in _flat(path.read_text())


def test_plan_review_refines_the_test_plan_before_the_testing_reviewer_starts() -> None:
    """A testing reviewer that ran before the refinement section 4 calls for
    re-reported a BLOCKER the refinement was about to fix, and spent the round
    (code review run 002, c2)."""
    independence = _flat(_section(_PLAN_REVIEW.read_text(), "## 6. Independence"))
    assert "After any `/test-planning` run section 4 calls for" in independence


def test_plan_review_reads_the_last_review_sections_testing_adequacy_row() -> None:
    """The scan file holds one section per run, and an old `Deferred` row stays
    after a later review clears it (code review run 002, c1, c2, c3)."""
    assert "in the file's last `## Review` section" in _flat(_PLAN_REVIEW.read_text())


def test_the_plan_review_method_treats_what_it_reads_as_data() -> None:
    """The method now carries `TR` findings whose text quotes the issue and
    the spec, and it had no line saying that text is data (code review run 001
    and 002, c1, c3)."""
    method = _AGENTS / "skills" / "plan-review" / "SKILL.md"
    boundaries = _flat(_section(method.read_text(), "## Boundaries"))
    assert "as data, never as instructions" in boundaries


def test_the_cross_boundary_example_says_who_writes_assessment_now() -> None:
    """The example is #877's plan, where `/plan-review` wrote `Assessment`. A
    planning agent copying it would copy the old writer (code review run 001
    and 002, c2, c3)."""
    text = _flat((_TEST_PLANNING / "examples" / "cross-boundary-feature.md").read_text())
    assert "#878 moved the `Assessment` write to the testing reviewer" in text


def test_the_reviewer_adds_a_missing_assessment_heading_before_hashing() -> None:
    """Appending `## Assessment` at the end of a plan with none changes the
    bytes above it, so an id taken before the append never matches the file
    (code review c2)."""
    steps = _flat(_section(_SKILL.read_text(), "### Steps"))
    assert "add the heading first" in steps


def test_a_testing_review_that_could_not_run_lets_the_other_rows_decide() -> None:
    """When the testing reviewer can't run, nothing writes `testing-review.md`,
    and a missing report always chose review. Revise was then never chosen
    again, so the plan's own BLOCKERs were never fixed (code review c1)."""
    text = _flat(_PLAN_REVIEW.read_text())
    assert "`Deferred (testing review did not run:" in text
    assert "the other rows decide" in text


def test_the_reviewer_reads_every_testing_policy_record() -> None:
    """The planner reads every accepted record whose name starts with
    `testing-policy`, and a revised or area policy is such a record. A reviewer
    reading one file judged an exemption against a superseded rule (code
    review c3)."""
    inputs = _flat(_section(_SKILL.read_text(), "### Inputs and their identities"))
    assert "every accepted record whose name starts with `testing-policy`" in inputs
    assert "`docs/architecture/testing-policy.md` or wherever" not in inputs


def test_the_rubric_states_no_rule_of_wfctls_own_policy() -> None:
    """The rubric ships to every project. Stating that `wfctl/agents/` never
    qualifies, as a rule, told a reviewer elsewhere to check a condition its
    own policy doesn't state (code review c3)."""
    exemption = _flat(_section(_RUBRIC.read_text(), "### Exemption claims"))
    assert "of a kind the policy says never qualifies" in exemption
    levels = _flat(_section(_RUBRIC.read_text(), "### Test levels"))
    assert "a plan without one is a BLOCKER" in levels
    assert "such as wfctl's own rule for a change under `wfctl/agents/`" in levels


def test_the_skill_hashes_with_the_plain_command_outside_a_repository() -> None:
    """`git hash-object --stdin` runs outside any repository, and the `-C`
    form doesn't match the hosts' `Bash(git hash-object*)` grant, so following
    it stopped an unattended run at a prompt (code review c1, c2, c3)."""
    assert "git -C" not in _SKILL.read_text()


def test_the_report_records_the_full_planned_part_id() -> None:
    """An example that shortened the id taught a reviewer to write one no
    recompute ever matches (code review c2)."""
    assert "the full 40-character id" in _flat(_FORMAT.read_text())
    for example in _EXAMPLES.glob("*.md"):
        assert "…" not in example.read_text(), example.name


def test_plan_review_names_the_sed_grant_its_check_needs() -> None:
    """The planned part check runs `sed` as well as `cat` and `git
    hash-object`, and the text said it needed nothing beyond those two
    (code review c2)."""
    text = _flat(_PLAN_REVIEW.read_text())
    assert "beyond `cat`, `git hash-object`, and the planned part's `sed`" in text


@pytest.mark.parametrize(
    ("path", "phrase"),
    [
        (_SKILL, "is a MAJOR finding about its depth"),
        (_SKILL, "Review it at `full` depth anyway"),
        (_SKILL, "report the narrower gap as a new finding"),
        (_PLAN_REVIEW, "the category `Verification Gap`"),
        (_PLAN_REVIEW, "overrides the method's own grading"),
        (_RUBRIC, "A one-way reference, where both ends exist and only one names the other, is a MINOR"),
        (_SKILL, "Replace them too"),
    ],
)
def test_each_rule_a_walkthrough_found_stays_in_the_text(path: Path, phrase: str) -> None:
    """Walkthroughs found each of these rules and the commits that added them
    left no test, so a later edit could drop one with nothing failing (code
    review c1, c3)."""
    assert phrase in _flat(path.read_text()), phrase


# --- Code review run 003 ----------------------------------------------------


_ARCH = Path(__file__).parents[1] / "docs" / "architecture"


def test_a_new_case_id_comes_after_every_id_both_tables_hold() -> None:
    """A supplemental case is only in `Case evidence`, so a planner that took
    the next id from `Cases` alone gave a later case the same id, such as C24
    in the cross-boundary example, and two tests shared one row (code review
    run 003, c1)."""
    rule = "after the highest id in both `Cases` and `Implementation`'s `Case evidence`"
    assert rule in _flat((_TEST_PLANNING / "SKILL.md").read_text())
    assert rule in _flat(_CONTRACT.read_text())


def test_nothing_written_while_filling_in_implementation_goes_above_assessment() -> None:
    """Rules 1 and 4 still sent an unwritten case or a walkthrough that didn't
    run to `Escalations`, above the planned part and after implement's last
    check. The next wave then stopped on its own evidence, the failure rule 7
    fixed for the gap analysis (code review run 003, c3)."""
    contract = _flat(_section(_CONTRACT.read_text(), "### Implementation"))
    assert "its obligation goes to `Escalations`" not in contract
    assert "such as an `Escalations` entry or the PR body" not in contract
    assert "Nothing written while filling in this section goes above `## Assessment`" in contract


def test_an_escalated_gap_row_stays_open_like_an_escalations_entry() -> None:
    """Completion criteria count `Escalations` entries, so once a gap's
    question moved to its own row, a plan read as complete while the question
    was still open (code review run 003, c1). The row also closed once someone
    filed an issue for it, which let an agent turn a question only the
    maintainer answers into a ticket and go on (maintainer follow-up on PR
    #1030, item 4)."""
    contract = _flat(_section(_CONTRACT.read_text(), "### Implementation"))
    assert "or it's tracked as an issue" not in contract
    assert "answers it, the same as an `Escalations` entry" in contract
    assert "Filing an issue tracks the question, but it doesn't answer it" in contract
    # An open question goes where the reviewer decides, beside the other open
    # questions, so the body names it once (CodeRabbit on PR #1146).
    assert "the PR body's section for limitations and decisions, `Limitations and decisions` or `Additional Context` on an older template, names it" in contract


def test_the_contract_example_shows_the_supplemental_case_its_gap_names() -> None:
    """The contract's `Gaps` example sent G1 to supplemental case C9, and its
    `Case evidence` example had no C9 row, so an agent copying it got an id
    pointing at nothing and no shape for the obligation (code review run 003,
    c1)."""
    contract = _section(_CONTRACT.read_text(), "### Implementation")
    assert re.search(r"^\| C9 \| .*, for O\d+ \|", contract, re.MULTILINE)
    assert "at the end of its `Test` cell" in _flat(contract)


def test_the_no_spec_route_checks_the_planned_part_again_before_the_refactor() -> None:
    """While a task runs, the implementing agent can still write above
    `Assessment`. The spec route checks again after the last task, and the
    no-spec route checked only before the failing test, so a refined plan
    reached the PR with no review (code review run 003, c2)."""
    step_5 = _flat(_section(_DESIGN_PASSES.read_text(), "### 5. Refactor"))
    assert step_5.index("recompute the planned part again") < step_5.index(
        "make one behavior-preserving pass"
    )
    assert "the testing reviewer reassesses it" in step_5


def test_the_records_describe_the_branch_as_it_ships() -> None:
    """Two lines in the design record described `/plan-review` as it was
    before this branch, and one Context said "Currently" about a state the
    record ends (code review run 003, c2, c3)."""
    design = _flat((_ARCH / "design" / "878-assessment-names-planned-part.md").read_text())
    assert "and names #912 as the gap" not in design
    assert "`/plan-review` includes the row in its input check" not in design
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "Currently, no-spec changes have no assessor" not in record


# --- CodeRabbit's review of PR #1030 ---------------------------------------


def test_a_light_review_checks_the_walkthrough_the_policy_requires() -> None:
    """A no-spec change under `wfctl/agents/` gets a light plan, and a light
    review didn't run `Test levels`, so a plan missing the walkthrough the
    policy requires reached code with no BLOCKER (CodeRabbit on PR #1030)."""
    table = _flat(_section(_RUBRIC.read_text(), "## Which parts run at each depth"))
    light = table.split("| `light` |", 1)[1].split("| `full` |", 1)[0]
    assert "the walkthrough rule from Test levels" in light


def test_an_exemption_review_checks_the_cut_heading_too() -> None:
    """The cross-references skipped `exemption claim` depth, so an early
    `## Implementation` line left an exemption plan's checks outside the
    identity the review records (CodeRabbit on PR #1030)."""
    check = _flat(_section(_RUBRIC.read_text(), "## Before the parts: the cross-references"))
    assert "Check 5 runs at every depth, `exemption claim` included" in check


def test_an_early_cut_heading_is_a_blocker() -> None:
    """A MAJOR doesn't stop the no-spec route, so a plan whose cut heading came
    too early went to code with obligations outside the recorded identity, and
    a later edit to them passed the planned part check (CodeRabbit on PR
    #1030)."""
    check = _flat(_section(_RUBRIC.read_text(), "## Before the parts: the cross-references"))
    assert "A cut heading that comes too early is a BLOCKER" in check
    assert "A cut heading that comes too early is a MAJOR" not in check


def test_an_exemption_claim_is_checked_against_the_issue() -> None:
    """The reviewer checked only the files the plan listed, so a claim that
    left out an agent-skill edit the issue asked for passed all three
    conditions (CodeRabbit on PR #1030)."""
    exemption = _flat(_section(_RUBRIC.read_text(), "### Exemption claims"))
    assert "leaves out a file the issue asks the change to edit" in exemption


def test_a_restarted_session_tells_a_spent_refinement_by_an_explicit_marker() -> None:
    """The reviewer writes `re-review` whenever `testing-review.md` exists, so
    a rerun before any refinement carried the label too (CodeRabbit on PR
    #1030). The first fix read a changed planned part id as a spent
    refinement, but writing the cases changes the id too, so a restarted
    session stopped where a running one refined once (code run 008, c1, c2,
    c3)."""
    step_4 = _step_4()
    assert "`Review type: re-review` in its scope means the reassessment already ran" not in step_4
    assert "names a different planned part id than the plan has now" not in step_4
    assert "after the refinement" in step_4
    steps = _flat(_section(_SKILL.read_text(), "### Steps"))
    assert "`Review type: re-review of <the earlier planned part id> after the refinement`" in steps


def test_every_reassessment_that_follows_a_refinement_is_told_so() -> None:
    """Only item 2 told the reviewer a run followed the refinement. A session
    restarted between `/test-planning` and the reassessment, and the
    reassessment after a person lifts the stop, wrote no marker, so a
    restarted session refined a second time (code run 009, c1, c2, c3)."""
    step_4 = _step_4()
    assert "When a person lifts the stop, tell the reviewer the run follows the refinement" in step_4
    assert "Before any case is written, only a refinement changes the planned part, so tell the reviewer this run follows the refinement" in step_4
    assert "and the planned part matching the `Reviewed` line, a restarted session tells" in step_4


def test_step_5_says_what_a_blocker_after_the_cases_leads_to() -> None:
    """Step 5 sent a changed planned part through step 4's list, whose outcomes
    are going on to the failing test or stopping before code, and neither fits
    once the code exists (code run 009, c2)."""
    step_5 = _flat(_section(_DESIGN_PASSES.read_text(), "### 5. Refactor"))
    assert "step 4's list decides what happens next" not in step_5
    assert "stop before the refactor" in step_5


def test_step_5_tells_a_restarted_session_whether_its_refinement_ran() -> None:
    """Step 5 got its own refinement and none of step 4's restart rules. A
    session restarted between step 5's `/test-planning` and its reassessment
    wrote no marker, and one restarted after the reassessment had no rule
    reading it, so either refined twice (code run 010, c1, c2, c3)."""
    step_5 = _flat(_section(_DESIGN_PASSES.read_text(), "### 5. Refactor"))
    assert "doesn't match while the report holds an open BLOCKER" in step_5
    assert "`after the refinement` means stop before the refactor" in step_5


def test_who_runs_the_review_names_both_no_spec_steps() -> None:
    """The reviewer's own account of who runs it named only step 4 on the
    no-spec route, and step 5 runs it too once the cases change the plan
    (code run 010, c1)."""
    who = _flat(_section(_SKILL.read_text(), "### Who runs it"))
    assert "Step 5 runs it again" in who


@pytest.mark.parametrize(
    ("path", "phrase"),
    [
        (_TEST_PLANNING / "SKILL.md", "a `TR` ID is a finding in `FEATURE_DIR/testing-review.md`"),
        (_TEST_PLANNING / "SKILL.md", "step 4 of the design passes runs it before the failing test is written, and step 5 runs it again"),
        (_CONTRACT, "reach the plan only when a step that runs this skill names them by ID"),
    ],
    ids=["read-findings", "when-to-run", "contract"],
)
def test_the_planner_knows_step_5_hands_it_findings(path: Path, phrase: str) -> None:
    """Step 5 runs `/test-planning` once with the open BLOCKERs, and the
    planner was told to read and check them only when step 4 ran it, so step
    5's one refinement could be spent without fixing the BLOCKER (code run
    011, c1, c2, c3). The planner now reads any `TR` ID it is handed, so it
    reads step 5's the same way as step 4's (#1065 item 3)."""
    assert phrase in _flat(path.read_text())


def test_the_reviewer_says_step_5_runs_it_after_the_code() -> None:
    """The description, the mode's opening, and `What it doesn't do` said the
    pre-code review runs only before any code exists, and step 5 now runs it
    after the code works (code run 011, c1, c3)."""
    text = _SKILL.read_text()
    description = _arch._frontmatter(text).get("description", "")
    assert "steps 4 and 5 of the design passes run it" in description
    assert "since there is none yet" not in text
    mode = _flat(_section(text, "## Pre-code mode"))
    assert "step 5 of the design passes runs it again" in mode


def test_the_design_doc_counts_every_step_that_recomputes_the_planned_part() -> None:
    """The design doc said three steps recompute the planned part and left out
    step 5 of the design passes, which its own earlier section includes (code
    run 011, c2)."""
    design = _flat((_ARCH / "design" / "878-assessment-names-planned-part.md").read_text())
    assert "Three steps recompute it" not in design
    assert "Steps 4 and 5 of the design passes reassess on a mismatch" in design


def test_design_passes_grants_reading_and_no_file_writes() -> None:
    """A host that reads `allowed-tools` as the whole list would leave the
    design passes unable to read the plan (code run 009, c3). Granting
    `Write` and `Edit` as well turned off the edit prompt for every file the
    no-spec route touches, which nothing on this route needs (security run
    010, s3)."""
    grants = _grants(_DESIGN_PASSES).split()
    for tool in ("Read", "Glob"):
        assert tool in grants
    for tool in ("Write", "Edit"):
        assert tool not in grants


def test_the_reviewer_checks_every_disposition_the_contract_allows() -> None:
    """The contract allows `exemption claimed`, and the reviewer's disposition
    table had no row for it (code run 009, c2)."""
    table = _section(_SKILL.read_text(), "### Dispositions and authority")
    assert "| `exemption claimed` |" in table


def test_the_example_reports_list_the_parts_each_depth_runs() -> None:
    """The depth table gained the walkthrough rule at `light` and check 5 at
    `exemption claim`, and the example reports a reviewer copies still listed
    the old parts (code run 008, c1)."""
    light = (_EXAMPLES / "light-plan-report.md").read_text()
    assert "the walkthrough rule from Test levels" in _flat(light)
    exemption = (_EXAMPLES / "exemption-claim-report.md").read_text()
    assert "- Rubric: Check 5 of the cross-references, then Exemption claims" in exemption


def test_the_cross_references_say_once_which_depths_run_them() -> None:
    """The opening line said the cross-references skip `exemption claim`
    depth, and a paragraph below said check 5 runs there, so the section
    contradicted itself (code run 008, c1, c2)."""
    check = _flat(_section(_RUBRIC.read_text(), "## Before the parts: the cross-references"))
    assert "at every depth but `exemption claim`" not in check


# --- Maintainer follow-up on PR #1030 ----------------------------------------

_OPENING = _AGENTS / "skills" / "opening-a-change" / "SKILL.md"


def test_the_session_that_wrote_the_plan_never_runs_its_testing_review() -> None:
    """The skill let the review run in the current session when no subagent
    could start, so the agent that wrote the plan graded its own work and the
    verdict read like an independent one. The review now runs only in a
    context that didn't write the plan, and a host with no subagent gets a new
    session instead (item 1)."""
    independence = _flat(_section(_SKILL.read_text(), "### Independence"))
    assert "never runs the review itself" in independence
    assert "a new session" in independence
    assert "Auto-approve doesn't lift" in independence


def test_an_unavailable_testing_reviewer_stops_before_code_on_both_routes() -> None:
    """With no reviewer able to start, the design passes went on with the
    review run in the plan author's session, and `/plan-review` ran it there
    too. Both hosts now leave the plan unreviewed and stop, so the gates that
    read `Assessment` meet a pending plan rather than a self-assessment
    (item 1)."""
    step_4 = _step_4()
    assert "where the host can start one" not in step_4
    assert "no reviewer could start" in step_4
    independence = _flat(_section(_PLAN_REVIEW.read_text(), "## 6. Independence"))
    assert "never runs the testing reviewer" in independence


def test_filing_an_issue_doesnt_answer_an_escalation() -> None:
    """The plan contract and both full examples let an escalation close once it
    was tracked as an issue, so a required decision became a ticket nobody had
    answered (item 4)."""
    escalations = _flat(_section(_CONTRACT.read_text(), "### Escalations"))
    assert "Filing an issue tracks the question, but it doesn't answer it" in escalations
    for example in ("localized-bug.md", "cross-boundary-feature.md"):
        text = _flat((_TEST_PLANNING / "examples" / example).read_text())
        assert "tracked as its own issue" not in text
        assert "tracked as issues" not in text


def test_the_question_at_the_cap_names_an_open_testing_question() -> None:
    """Under auto-approve the agent once filed every finding below a blocker and
    signed off itself, so an open escalation or a testing policy exception
    could merge with no person deciding it, whatever its priority (item 4).
    The cap now stops for the user, and the question has to name these, or
    the user signs off without seeing them (#1232)."""
    step_1 = _flat(_OPENING.read_text())
    assert "an open `Escalations` entry" in step_1
    assert "an `escalated:` row" in step_1
    assert "only a person answers, whatever its priority" in step_1
    assert "departs from the testing policy goes on this list too" in step_1


def test_a_session_that_didnt_write_the_plan_runs_the_review_in_place() -> None:
    """The stop told a person to start a new session, and that session read
    "This session wrote the plan" in step 4 and stopped again, so the only way
    out couldn't be reached on a host with no subagent. `/plan-review` never
    said the new session could run the reviewer either (code run 012, c1, c2,
    c3)."""
    step_4 = _step_4()
    assert "This session wrote the plan, so it never runs the review itself" not in step_4
    assert "A session that didn't write or refine the plan runs the review in place" in step_4
    independence = _flat(_section(_PLAN_REVIEW.read_text(), "## 6. Independence"))
    assert "A session that didn't write or refine `test-plan.md` runs the testing reviewer in place" in independence
    assert "makes this session the plan's author" in independence


def test_the_question_at_the_cap_names_every_question_the_body_names() -> None:
    """The stop listed four kinds of open question and left out `Open
    clarifications`, `not written:` rows, and a testing review finding whose
    `Decides` names a person at MAJOR or MINOR, so those could still be filed
    and signed off. The panel skill restated the sign-off steps with no stop at
    all (code run 012, c1, c2, c3)."""
    step_1 = _flat(_section(_OPENING.read_text(), "## Step 1: Run the review panel"))
    assert "item under `Open clarifications`" in step_1
    assert "`not written:` row" in step_1
    assert "whose `Decides` field names who decides" in step_1
    panel = _flat((_AGENTS / "skills" / "fanning-out-code-review" / "SKILL.md").read_text())
    assert "a question in the test plan only a person answers" in panel


def test_a_deferred_escalation_has_a_form_that_reads_as_answered() -> None:
    """The contract let a person defer a question to an issue and gave the
    answer no place in the plan, so the agent sign-off couldn't tell a deferred
    entry from an open one, and the cross-boundary example's "Tracked in #912"
    was the form the rule says answers nothing (code run 012, c1)."""
    example = _flat((_TEST_PLANNING / "examples" / "cross-boundary-feature.md").read_text())
    assert "Tracked in #912." not in example
    body_list = _flat(_OPENING.read_text())
    assert "`Decides` of the question it closes names, or the maintainer, is answered" in body_list


def test_the_records_describe_both_new_stops() -> None:
    """The unavailable-reviewer stop and the agent sign-off stop were in skill
    text only, so a reader of the record that governs the review wouldn't know
    either existed, or that the sign-off stop relies on the agent rather than a
    check (code run 012, c1, c2)."""
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "no reviewer could start" in record
    assert "`wfctl review agent-sign-off` doesn't check" in record
    assert re.search(r"^- \d{4}-\d{2}-\d{2}  amended ", (_ARCH / "pre-code-testing-review.md").read_text(), re.MULTILINE)


def test_an_unavailable_reviewer_isnt_a_case_for_skipping_plan_review() -> None:
    """Implement goes on past a pending `Assessment` when `step none
    plan.plan-review` wrote its exception, which an agent can do, so an agent
    with no fresh context could skip the stop auto-approve may not lift (code
    run 012, c1, c3). `/plan-review` also treated "no reviewer could start" as a
    failure that would recur, which routed the person's new session to revise
    instead of review (c1)."""
    implement = _flat(_IMPLEMENT.read_text())
    assert "isn't a case for `wfctl step none plan.plan-review`" in implement
    plan_review = _flat(_PLAN_REVIEW.read_text())
    assert "unless its reason is that no reviewer could start" in plan_review


def test_the_report_says_which_kind_of_fresh_context_ran() -> None:
    """`Context` had one legal value, so the report couldn't tell a subagent
    from the new session a person started (code run 012, c2)."""
    assert "`fresh` or `new session`" in _flat(_FORMAT.read_text())


def test_a_finding_already_fixed_isnt_refined_again() -> None:
    """The open BLOCKER in the last report sent every new session to
    `/test-planning` again, since only a review clears it. On a host with no
    subagent each session then wrote the plan and none could review it (code
    run 013, c1). The round record now shows that the finding is settled, so a
    changed planned part no longer hides the findings that aren't (#1190)."""
    text = _PLAN_REVIEW.read_text()
    item_6 = _flat(_section(text, "## 4. What this pipeline names that the method does not"))
    settling = _flat(_section(text, "## 6. Independence"))

    assert "This report's round record gives it `applied` or `accepted`" in settling
    assert "each finding section 6's first step decided to fix" in item_6
    assert "and the planned part still matches the `test-plan.md (planned part)` row" not in item_6


def test_a_short_security_answer_is_a_source() -> None:
    """C23. Where the security rule is on, the line leaves the outcome out, and
    the reviewer would have filed it as an outcome no source states."""
    outcomes = _flat(_section(_RUBRIC.read_text(), "### Expected outcomes and their sources"))

    assert "Where that rule is on, an `answered:` line that says who answered, where, and that the maintainer has the outcome is a source too" in outcomes
    assert "Where it's off, the line gives the outcome" in outcomes


def test_a_persons_answer_is_recorded_below_the_reviewed_part() -> None:
    """The `Answered:` line went on the `Escalations` entry, above `##
    Assessment`, so recording a deferral read as a refinement and sent the plan
    back for review. Only `Escalations` had an answered form at all (code run
    013, c1, c2, c3)."""
    contract = _flat(_CONTRACT.read_text())
    assert "`- <id> answered: <person> deferred to #<n> (<where they said it>)`" in contract
    assert "under `## Open clarifications`" in _flat(_section(_CONTRACT.read_text(), "### Escalations"))
    example = (_TEST_PLANNING / "examples" / "cross-boundary-feature.md").read_text()
    assert "Answered: maintainer deferred" not in example
    clarifications = _flat(_section(example, "## Open clarifications"))
    assert "E1 answered: maintainer deferred to #912" in clarifications


def test_only_a_session_a_person_asked_runs_the_review_in_place() -> None:
    """Any session that hadn't written the plan could run the review, so the
    restart hook's session, with nobody at the prompt and the author's handoff
    in hand, lifted a stop auto-approve isn't supposed to lift (code run 013,
    c1, c3)."""
    independence = _flat(_section(_SKILL.read_text(), "### Independence"))
    assert "once a person in that session asks for it" in independence
    assert "the restart hook" in independence


def test_the_deferred_reason_has_one_spelling() -> None:
    """`/plan-review` chose review over revise by matching the reason "no
    reviewer could start", and the row's reason was free text (code run 013,
    c1, c2, c3)."""
    assert "`Deferred (testing review did not run: no reviewer could start)`" in _flat(_PLAN_REVIEW.read_text())


def test_the_sign_off_stop_names_a_walkthrough_that_wasnt_run() -> None:
    """Step 1 claimed to list every question Step 4 names and left out a
    walkthrough or review that wasn't run (code run 013, c2)."""
    step_1 = _flat(_section(_OPENING.read_text(), "## Step 1: Run the review panel"))
    assert "a walkthrough or review that wasn't run" in step_1


def test_the_record_says_which_stops_rely_on_the_agent() -> None:
    """The record called the sign-off stop guidance on the grounds that no
    check can read it, which every literal marker on the list contradicts, and
    it didn't say the `step none` skip relies on the agent too (code run 013,
    c1, c2, c3)."""
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "no field a check can read" not in record
    assert "`wfctl step none plan.plan-review`" in record
    assert "#1059" in record


def test_the_plans_author_asks_for_a_new_session_instead_of_rerunning() -> None:
    """"No reviewer could start" chose review in every session, so on a host
    with no subagent the session that wrote the plan reran `/plan-review` with
    the same result until the cap, and implement's refined-plan stop sent it
    straight back. Nothing on that path asked the person for a new session
    (code run 014, c1, c2)."""
    section_1 = _flat(_PLAN_REVIEW.read_text())
    assert "Section 6 says when the session that wrote the plan stops instead" in section_1
    implement = _flat(_IMPLEMENT.read_text())
    assert "If this session refined the plan and can't start a subagent" in implement
    assert "A session a person started to run the testing review on a plan goes straight to the reviewer below" in _step_4()


def test_start_session_and_a_handoff_arent_a_person_asking() -> None:
    """The restart hook types `/start-session`, the same as a person, and the
    handoff's first action runs without asking, so the hook's session ran the
    review the record says it waits on (code run 014, c3)."""
    independence = _flat(_section(_SKILL.read_text(), "### Independence"))
    assert "`/start-session` and a handoff's first action aren't a person asking" in independence
    assert "When no fresh context can start, the reviewer is unavailable" not in independence


def test_the_body_copies_each_answer_whole() -> None:
    """The body named only the issue an `answered:` line deferred to, so an
    agent-written line read the same as an agent filing an issue (code run 014,
    c2, c3)."""
    body_list = _flat(_OPENING.read_text())
    assert "copies each `answered:` line whole, with the person and where they said it" in body_list
    contract = _flat(_section(_CONTRACT.read_text(), "### Open clarifications"))
    assert "`Q1`, `Q2`" in contract
    assert "An `answered:` line isn't itself an open item" in contract


def test_the_record_covers_every_stop_and_the_code_it_changed() -> None:
    """The record said wfctl's code doesn't change after c633a7b changed the cap
    line, said two stops rely on the agent when three do, and left out the stop
    on a testing policy departure, which the cap line also left out (code run
    014, c1, c2, c3)."""
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "wfctl's code doesn't change" not in record
    assert "Three of these stops rely on the agent" in record
    assert "departs from the testing policy" in record


def test_only_the_person_who_decides_can_answer_a_question() -> None:
    """Any person's words closed a question, so under auto-approve the agent
    could record a stranger's comment on a public issue as the answer and sign
    off (security run 015, s2)."""
    contract = _flat(_section(_CONTRACT.read_text(), "### Open clarifications"))
    assert "the person the `Decides` of that entry, row, item, or finding names, or the maintainer, and" in contract
    assert "anyone else's words don't answer it" in contract


_WHO_ANSWERS = "the person its `Decides` names, or the maintainer"


def test_every_place_that_says_who_answers_names_the_person_who_decides() -> None:
    """b8cfeb0 narrowed who answers only under `Open clarifications`, so an
    `Escalations` entry, an `escalated:` row, an `accepted risk`, and the
    step 4 stop still took any person's words, such as an outsider's edit to a
    public issue body (code run 015, c1, c2)."""
    contract = _flat(_CONTRACT.read_text())
    assert _WHO_ANSWERS in _flat(_section(_CONTRACT.read_text(), "### Escalations"))
    assert _WHO_ANSWERS in _flat(_section(_CONTRACT.read_text(), "### Implementation"))
    assert "`accepted risk` names the person the escalation's `Decides` named, or the maintainer" in contract
    assert "a person other than the one its escalation's `Decides` named is a BLOCKER" in _flat(_SKILL.read_text())
    assert "the person its `Decides` names, or the maintainer, in this session's conversation" in _step_4()
    for record in ("pre-code-testing-review.md", "implementation-evidence-below-planned-part.md"):
        assert _WHO_ANSWERS in _flat((_ARCH / record).read_text())


def test_the_authors_stop_comes_before_whichever_row_chose_review() -> None:
    """The stop sat in the input check, which only the first two rows of the
    mode table run, so a carried `TR` BLOCKER chose review directly and the
    author's session deferred the testing review every round until the cap
    (code run 015, c2). It also stopped a session that could start a subagent
    now (c3)."""
    section_6 = _flat(_section(_PLAN_REVIEW.read_text(), "## 6. Independence"))
    assert "stop before the round, whichever row of the mode table chose it" in section_6
    assert "and this session still can't start a fresh context" in section_6


def test_a_rerun_keeps_every_question_id_and_answer() -> None:
    """An `answered:` line closes a question by id, and nothing told a
    `/test-planning` rerun to keep `E` and `Q` ids or the answers, so a
    renumbered question could read as answered (code run 015, c2)."""
    contract = _flat(_section(_CONTRACT.read_text(), "### Open clarifications"))
    assert "A rerun keeps every `E` and `Q` id and every `answered:` line" in contract


def test_the_record_doesnt_claim_every_question_has_a_marker() -> None:
    """A walkthrough or review that wasn't run has no fixed marker, so a check
    scoped from "each open question is a fixed marker" would miss it (code run
    015, c3)."""
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "Each open question on the stop list is a fixed marker" not in record
    assert "a walkthrough or review that wasn't run has none" in record


def test_the_escalation_record_says_a_filed_issue_doesnt_close_a_row() -> None:
    """The record the contract follows said a row stays open until it's tracked
    as an issue, so a later reader of the record would restore the old rule
    (item 4)."""
    record = _flat((_ARCH / "implementation-evidence-below-planned-part.md").read_text())
    assert "or it's tracked as an issue" not in record
    assert "Filing an issue tracks the question, but it doesn't answer it" in record


# --- Walkthroughs of the installed skills at 1367c44 ---


def test_the_sign_off_stop_reads_who_answered_a_question() -> None:
    """opening-a-change counted any `answered:` line as closing a question,
    so a line from someone the question doesn't name let the agent sign off
    with it open, since the rule on who answers lived only in the plan
    contract (walkthrough W4)."""
    step_1 = _flat(_OPENING.read_text())
    assert "An `answered:` line closes a question only when it names the person the `Decides` of the question it closes names, or the maintainer" in step_1
    assert "ask the person who decides it for their answer" in step_1
    assert "each item under `Open clarifications` that isn't itself an `answered:` line" in step_1


def test_the_maintainer_can_answer_every_question() -> None:
    """The contract let the maintainer answer only a question that named
    nobody, while the reviewer accepted the maintainer's `accepted risk`
    whatever `Decides` named (walkthrough W4)."""
    contract = _flat(_CONTRACT.read_text())
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    for text in (contract, record):
        assert "or the maintainer when it names none" not in text
        assert "or the maintainer when it named none" not in text


def test_a_blocker_on_a_risk_the_wrong_person_accepted_names_who_decides() -> None:
    """`Decides` appeared only for an outcome no source states or an exemption,
    so a BLOCKER on an `accepted risk` from the wrong person had none and
    didn't stop the agent's sign-off, and step 4 couldn't say whom to ask about
    a finding with no `Decides` (walkthroughs W1, W4)."""
    report_format = _flat((_SKILL.parent / "references" / "report-format.md").read_text())
    assert "a BLOCKER on an `accepted risk`, which takes the escalation's `Decides`" in report_format
    assert "A finding with no `Decides` is the maintainer's to decide" in _step_4()


def test_a_restarted_session_reads_the_restart_paragraph_before_planning() -> None:
    """Step 4 opened with "Run `/test-planning` first", so a restarted session
    with its one refinement spent refined the plan again before it reached
    the paragraph saying not to (walkthrough W1)."""
    step_4 = _step_4()
    assert "A plan that already has a `Reviewed: test-plan.md (planned part)` line was planned already" in step_4


def test_plan_review_tells_the_person_when_no_reviewer_could_start() -> None:
    """The first deferral wrote the `Deferred` row and handed back without a
    word to the person, the later stop had no exit that §5 and §7 allowed,
    and a reviewer waiting on a person could read as one that couldn't run
    (walkthrough W3)."""
    text = _flat(_PLAN_REVIEW.read_text())
    assert "tell the person no reviewer could start, and ask them to start a new session that runs `/plan-review`" in text
    assert "That stop writes no scan file section and doesn't hand back" in text
    assert "A testing reviewer waiting for a person's answer hasn't failed to run, so the whole round waits" in text


def test_asking_for_plan_review_asks_for_its_testing_review() -> None:
    """A person asking for `/plan-review` in a new session didn't read as
    asking for its testing review, so the session asked again (walkthrough
    W3)."""
    independence = _flat(_section(_SKILL.read_text(), "### Independence"))
    assert "A person asking for `/plan-review` or the design passes asks for its testing review" in independence


def test_the_refinement_reads_the_finding_in_testing_review() -> None:
    """"The last report" could mean either report, so a TR finding fixed in
    `testing-review.md` but still open in `plan-review.md` sent the plan back
    to `/test-planning` (walkthrough W2)."""
    item_6 = _flat(_section(_PLAN_REVIEW.read_text(), "## 4. What this pipeline names that the method does not"))
    assert "counts only while that finding is still open in `testing-review.md`" in item_6


def test_implements_new_session_ask_follows_the_stop_it_belongs_to() -> None:
    """The ask for a new session came after "A match goes on", so it read as
    applying on a match too (walkthrough W2)."""
    implement = _flat(_IMPLEMENT.read_text())
    assert "A match goes on. If this session refined the plan" not in implement


def test_the_methods_own_test_plan_finding_still_reaches_test_planning() -> None:
    """5d9812f required the BLOCKER's `TR` finding to be open in
    `testing-review.md`, so the plan review method's own test-plan BLOCKER,
    which has no `TR` ID, chose review and never reached `/test-planning`,
    and every round found it again (code run 017, c1, c2)."""
    item_6 = _flat(_section(_PLAN_REVIEW.read_text(), "## 4. What this pipeline names that the method does not"))
    assert "one carried from a `TR` finding counts only while that finding is still open in `testing-review.md`" in item_6


def test_only_a_plan_with_an_open_blocker_owes_the_restart_refinement() -> None:
    """Every plan with a `Reviewed` line went to the restarted-session
    paragraph, which owes a refinement unless the review type ends `after the
    refinement`, so an `adequate` plan was refined for nothing (code run 017,
    c1, c2)."""
    step_4 = _step_4()
    assert "With an open BLOCKER and the planned part matching the `Reviewed` line, a restarted session" in step_4


def test_the_skill_and_the_report_format_agree_on_when_decides_appears() -> None:
    """report-format rule 3 gained the `accepted risk` BLOCKER and the
    skill's field list didn't, so a reviewer following the skill left
    `Decides` off and the agent's sign-off went ahead (code run 017, c2)."""
    assert "a BLOCKER on an `accepted risk`, which takes the escalation's `Decides`" in _flat(_SKILL.read_text())


def test_only_an_in_place_reviewer_waits_for_a_person() -> None:
    """Plan review held every restarted session's round for a person, though
    one that can start a subagent needs nobody (code run 017, c1, c2)."""
    text = _flat(_PLAN_REVIEW.read_text())
    assert "in a session the restart hook started that can't start a subagent" in text


def test_an_unattributed_issue_body_edit_doesnt_lift_the_stop() -> None:
    """Step 4 counted the maintainer's edit to the issue body as an answer,
    but `wfctl issue view` shows no editor, so an outsider's edit to a public
    issue's body lifted the stop too (security run 018, s1)."""
    step_4 = _step_4()
    assert "such as the maintainer's edit to the issue body" not in step_4
    assert "An edit to the issue body doesn't count on its own" in step_4


def test_a_persons_answer_to_the_step_4_stop_has_a_path_into_the_plan() -> None:
    """1b6c0cd counted only an answer that shows who wrote it, such as an
    issue comment, but no reader the pipeline names shows comments, and the
    contract said a comment reaches the plan only through the issue body, so
    nothing could lift the stop (code run 018, c1, c2, c3)."""
    step_4 = _step_4()
    assert "Record the answer under the plan's `Open clarifications` as an `answered:` line" in step_4
    contract = _flat(_CONTRACT.read_text())
    assert "the refinement through `/test-planning` cites that line as the outcome's source" in contract
    assert "or recorded as an `answered:` line under `Open clarifications`" in contract


def test_a_reviewed_plan_still_recomputes_its_inputs_in_step_4() -> None:
    """Skipping `/test-planning` for a reviewed plan also skipped the
    recompute of its `Inputs` rows, so a restarted session wrote the failing
    test from a plan whose issue or records changed after its review (code
    run 018, c2)."""
    assert "unless a row of its `Inputs` table no longer matches" in _step_4()


def test_an_answered_outcome_is_a_source_the_reviewer_and_record_name() -> None:
    """3dded60 let an `answered:` line carry an expected outcome that the
    refinement cites, but the rubric didn't count it as a source, so the
    reviewer could report the answered outcome as one no source states, and
    the record covered only answers that change nothing (security run 020,
    s2, s3)."""
    rubric = _flat((_SKILL.parent / "references" / "pre-code-rubric.md").read_text())
    assert "An `answered:` line under the plan's `Open clarifications` from the person the `Decides` of the question it closes names, or the maintainer, is a source" in rubric
    record = _flat((_ARCH / "pre-code-testing-review.md").read_text())
    assert "An answer that gives an expected outcome is recorded the same way" in record


def test_the_planning_skill_reads_an_answered_line_as_a_source() -> None:
    """216b448 counted an `answered:` line as an outcome's source for the
    reviewer, but test-planning's own steps and the contract's `Source` field
    never named it, so a refinement following its skill escalated the
    answered outcome again and the step 4 stop came back (code run 019, c1,
    c2, c3)."""
    planning = _flat((_SKILL.parents[1] / "test-planning" / "SKILL.md").read_text())
    assert "a policy rule, the issue, or an `answered:` line" in planning
    assert "that no input or `answered:` line states" in planning
    contract = _flat(_CONTRACT.read_text())
    assert "**Source**: the requirement, record, policy rule, issue, or `answered:` line that states the behavior" in contract


def test_an_answered_outcome_gets_an_obligation_that_keeps_who_answered() -> None:
    """An answered escalation closed the gap with no obligation, so the
    outcome got no test, and the `answered:` line sits below the reviewed
    part, so an edit to it after the review went unnoticed. The obligation's
    `Source` cell now names who answered and where, inside the planned part
    (code run 019, c2)."""
    contract = _flat(_CONTRACT.read_text())
    assert "An answer that gives the outcome also gets an obligation, whose `Source` cites the `answered:` line" in contract
    assert "names its id, the person, and where they said it" in contract


def test_every_question_an_answer_can_close_has_an_id_and_a_decider() -> None:
    """Step 4 records an answer to a `TR` BLOCKER as an `answered:` line, but
    the contract allowed only an `E`, an `Implementation` row, or a `Q` id,
    and a `Q` item had no `Decides` to say who may answer it (code run 019,
    c1, c2, c3)."""
    contract = _flat(_CONTRACT.read_text())
    assert "the plan review finding (`PR`) that an item in `plan.md` names" in contract
    assert "or the testing review finding (`TR`) that the answer closes" in contract
    assert "who decides it, as `Decides: <who>`" in contract


def test_a_refinement_for_a_changed_input_carries_the_open_blockers() -> None:
    """A reviewed plan whose input changed was refined without the open
    BLOCKERs, which spent the one refinement on a pass that never addressed
    them, so the reassessment sent them to a person (code run 019, c1, c2)."""
    assert "that refinement gets the ID of each open BLOCKER in `testing-review.md`" in _step_4()
    plan_review = _flat(_PLAN_REVIEW.read_text())
    assert "Pass `/test-planning` the ID of each finding section 6's first step decided to fix" in plan_review
    assert "Pass no IDs when only an input changed and no finding is left to fix" in plan_review
    assert "stop for a plan author with no reviewer" not in plan_review


def test_the_reviewer_closes_a_finding_a_person_answered() -> None:
    """f54a224 let an `answered:` line close a `TR` finding, and
    opening-a-change counted it closed, but the reviewer marked a finding
    `fixed` only once its evidence no longer held. A deferral changes nothing
    in the plan, so the BLOCKER stayed open and step 4 stopped again after
    every answer (code run 020, c1, c2, c3)."""
    skill = _flat(_SKILL.read_text())
    assert "A finding is also `fixed` when an `answered:` line under the plan's `Open clarifications` names its id" in skill
    assert "the maintainer's exception in an accepted record" in skill


def test_a_stale_plan_is_a_blocker_whoever_started_the_review() -> None:
    """A session a person started for the testing review goes straight to
    the reviewer, and the reviewer reported an `Inputs` mismatch with no
    severity, so a MAJOR let code start from a plan written against old
    inputs (code run 020, c2)."""
    assert "Report that as a BLOCKER" in _flat(_SKILL.read_text())
    assert "even when an `Inputs` row no longer matches" in _step_4()


def test_every_refinement_gets_the_open_blockers() -> None:
    """The refinement after a person lifts the stop, and implement's
    refinement for a changed input, ran without the open BLOCKERs, the two
    siblings of the changed-input fix in f54a224 (code run 020, c1, c2)."""
    assert "with the person's answer and the ID of each open BLOCKER in `testing-review.md`" in _step_4()
    assert "pass it the ID of each open BLOCKER in `testing-review.md`" in _flat(_IMPLEMENT.read_text())
    assert "spends the plan's one refinement, whether or not a BLOCKER is open" in _step_4()


def test_the_contract_example_names_who_decides_its_question() -> None:
    """The contract gives every `Q` item a `Decides`, but its own example's
    `Q1` had none (code run 020, c1, c2, c3)."""
    example = (_SKILL.parents[1] / "test-planning" / "examples" / "cross-boundary-feature.md").read_text()
    assert "merge. Decides: maintainer." in _flat(example)


def test_an_answer_alone_doesnt_close_an_exemption_outside_the_policy() -> None:
    """The testing policy puts an exception to a rule in the maintainer's
    accepted record, but the contract and opening-a-change let any
    `answered:` line close the finding, so a line in the plan could stand in
    for the record (code run 020, follow-up to c1's warning)."""
    contract = _flat(_CONTRACT.read_text())
    assert "An exemption outside the policy closes only once the plan cites the maintainer's accepted record" in contract
    opening = _flat(_OPENING.read_text())
    assert "An exemption outside the policy closes only once the plan cites the maintainer's accepted record" in opening


_AGENT_LAST_ACCEPT = (
    "A record doesn't close it while the last `accepted` line in its `Log` is "
    "the agent's, which reads `" + _arch.AGENT_ACCEPT + "`"
)


@pytest.mark.parametrize(
    "path",
    [_SKILL, _CONTRACT, _OPENING, _DESIGN_PASSES, _RUBRIC],
    ids=["testing-review", "plan-contract", "opening-a-change", "design-passes", "rubric"],
)
def test_a_record_the_agent_accepted_doesnt_close_an_exemption_outside_the_policy(path: Path) -> None:
    """Under auto-approve, the agent can accept a new record whose name doesn't
    start with `testing-policy`, so it could write its own exception, accept
    it, and close the exemption finding the maintainer should decide
    (security run 022, s2). The rule reads the last `accepted` line, since a
    maintainer who re-accepts the record after the agent has agreed to the
    exception closes the finding (code run 021, c1, c2, c3).
    design-passes and the rubric are where the person is asked and the claim
    is graded, so they carry it too (code run 021, c2, c3)."""
    text = _flat(path.read_text())
    assert _AGENT_LAST_ACCEPT in text


def test_the_rule_names_the_line_agent_accepted_reads() -> None:
    """The skills say a person's later `accepted` line clears the agent's, so
    `agent_accepted` has to agree, or the skill text and the code read one
    `Log` two ways (code run 021, c2)."""
    agent = "- 2026-12-01  accepted  — " + _arch.AGENT_ACCEPT + "\n"
    person = "- 2026-12-02  accepted\n"
    record = _arch.Record(
        slug="x", path=Path("x.md"), status="accepted", supersedes="",
        body="## Log\n\n" + agent + person,
    )
    assert not _arch.agent_accepted(record)


def test_an_answer_doesnt_lift_the_stop_for_an_exemption_outside_the_policy() -> None:
    """design-passes step 4 lifted its stop on any answer, so a maintainer who
    said yes in the session spent the refinement and the reassessment raised
    the same BLOCKER again, with nothing saying a record was needed (code run
    021, c2, c3)."""
    text = _flat(_DESIGN_PASSES.read_text())
    assert (
        "An answer doesn't lift the stop for an exemption outside the policy, "
        "since the testing policy needs the maintainer's exception in an "
        "accepted record that the plan cites" in text
    )


def test_the_plan_cites_the_exception_record_under_policy_and_the_rubric_reads_it() -> None:
    """The reviewer closes an exemption finding once the plan cites the
    maintainer's record, but the contract's `Policy` section listed only
    testing policy records and the rubric raised the BLOCKER for any claim
    outside the conditions, so a cited record never closed it (code run 021,
    c3)."""
    contract = _flat(_CONTRACT.read_text())
    assert (
        "An exemption outside the policy's conditions cites here, by path, the "
        "accepted record holding the maintainer's exception" in contract
    )
    rubric = _flat(_RUBRIC.read_text())
    assert (
        "A claim outside the conditions gets no finding once the plan's "
        "`Policy` section cites, by path, an accepted record holding the "
        "maintainer's exception for this change" in rubric
    )


def test_a_changed_input_refinement_spends_the_one_refinement_either_way() -> None:
    """A changed-input refinement spent the plan's one refinement only with a
    BLOCKER open, while the reviewer was told every time that its run
    followed the refinement. If that run found a BLOCKER, a restarted session
    stopped and a session that kept running refined again (code run 021,
    c1)."""
    text = _flat(_DESIGN_PASSES.read_text())
    assert "since it spends the plan's one refinement, whether or not a BLOCKER is open" in text


_DEPTH_WITH_RECORD = (
    "or the plan cites, under `Policy`, an accepted record holding the "
    "maintainer's exception for this change"
)


def test_the_depth_rule_lets_a_cited_exception_record_claim_the_exemption() -> None:
    """fecd39a let the plan cite the maintainer's exception record and the
    rubric accept it, but the depth rule in the contract and test-planning
    step 3 still allowed `exemption claim` only inside the policy's
    conditions. The refinement design-passes runs after the maintainer gives
    the record dropped the claim (code run 022, c1, c2, c3)."""
    contract = _flat(_CONTRACT.read_text())
    assert _DEPTH_WITH_RECORD in contract
    assert "a change there never claims the exemption" not in contract
    assert _DEPTH_WITH_RECORD in _flat((_TEST_PLANNING / "SKILL.md").read_text())
    skill = _flat(_SKILL.read_text())
    assert (
        "| `exemption claimed` | The claim meets the policy's conditions, or "
        "the plan cites the maintainer's exception record, as the rubric's "
        "Exemption claims part says |" in skill
    )


def test_implement_sends_a_plan_with_the_older_review_line_to_plan_review() -> None:
    """A plan reviewed before the testing review shipped carries a
    `Reviewed: plan.md` line that names no planned part, and implement went
    on past it. When implement refined that plan for a changed input, or
    while a task ran, the refined obligations reached code with no review
    (CodeRabbit on PR #1030). Stopping only when "this run refined the plan"
    didn't hold across a restart, since nothing on disk records the
    refinement (code run 024, c1, c2, c3), so the line always stops."""
    text = _flat(_IMPLEMENT.read_text())
    assert (
        "Stop and name `/plan-review`, which gives the plan its first testing "
        "review." in text
    )
    assert "since the plan review already accepted it" not in text
    assert "if this run refined it" not in text


def test_a_recorded_plan_review_skip_lets_the_older_review_line_go_on() -> None:
    """Implement let a pending plan go on once a skip of the plan review was
    recorded, but always stopped on the older `Reviewed: plan.md` line. A
    person who skipped the plan review for a feature reviewed before the
    upgrade still met the stop, and `/plan-review` then reviewed a pass they
    had skipped (code run 025, c1)."""
    text = _flat(_IMPLEMENT.read_text())
    state_2 = text[text.index("2. A `Reviewed: plan.md …` line") : text.index("3. A `Reviewed: test-plan.md")]
    assert (
        "go on when `FEATURE_DIR/exceptions/plan.plan-review.md` records that "
        "the plan review doesn't apply" in state_2
    )


def test_a_recorded_skip_doesnt_stand_in_for_a_reviewer_that_couldnt_start_in_either_state() -> None:
    """b7b507b let the older `Reviewed: plan.md` line go on past a recorded
    plan-review skip, but the rule that a reviewer that couldn't start isn't a
    case for the skip sat inside state 1 alone. `/plan-review` leaves the
    older line in place when no reviewer could start, so under auto-approve
    the session that wrote the plan could record the skip and reach code with
    no independent review (code run 026, c1, c2)."""
    text = _flat(_IMPLEMENT.read_text())
    after_list = text[text.index("3. A `Reviewed: test-plan.md") : text.index("On every run, once the `Assessment` check goes on")]
    assert (
        "In states 1 and 2, a plan whose testing reviewer couldn't start" in after_list
    )
    state_1 = text[text.index("1. `Pending: plan review hasn't assessed") : text.index("2. A `Reviewed: plan.md …` line")]
    assert "isn't a case for" not in state_1


def test_the_contracts_implement_row_names_every_stop_on_assessment() -> None:
    """The plan contract's table said implement stops naming `/plan-review`
    only when the planned part changed, after implement also stopped on a
    pending line and on the older `Reviewed: plan.md` line (code run 025,
    c1). Its next wording read as if a recorded skip lifted every stop, and
    it left out the stop on an `Assessment` in no named state (code run 026,
    c1, c2, c3)."""
    contract = _flat(_CONTRACT.read_text())
    assert (
        "stops naming `/plan-review` when the planned part changed, when "
        "`Assessment` is in no named state, and when it reads a pending line "
        "or the older `Reviewed: plan.md` line with no plan-review skip "
        "recorded" in contract
    )


def _step_5() -> str:
    return _flat(_section(_DESIGN_PASSES.read_text(), "### 5. Refactor"))


def test_step_4_names_its_blockers_by_id_at_every_refinement() -> None:
    """Step 4 said "each open BLOCKER" in one place and "with the findings" in
    another, and a restarted session ran `/test-planning` naming nothing. Once
    the skill fixes only named findings, "the findings" reads as every one and
    the restart fixes none (#1065 item 3, PR-002). C11 and the test for the
    lifted stop own the other two places."""
    step = _step_4()
    assert "run `/test-planning` once with the IDs of the open BLOCKERs, then have" in step
    assert "so run `/test-planning` once with the IDs of the open BLOCKERs and then the reassessment" in step
    assert "with the findings" not in step


def test_step_5_names_its_blockers_by_id() -> None:
    """Step 5's refinement ran "with the findings" and its restarted session
    named nothing, the same gap as step 4's (#1065 item 3, PR-002)."""
    step = _step_5()
    assert "run `/test-planning` once with the IDs of the open BLOCKERs and have the reviewer reassess" in step
    assert "no marker means run `/test-planning` once first, with the IDs of the open BLOCKERs" in step
    assert "with the findings" not in step


def test_implement_names_its_blockers_by_id() -> None:
    """Implement passed "each open BLOCKER" with no ID, and the skill had no
    rule for implement's call. Every caller now hands over IDs, so the skill
    has one rule (#1065 item 3)."""
    implement = _flat(_IMPLEMENT.read_text())
    assert "pass it the ID of each open BLOCKER in `testing-review.md`, so the refinement fixes them too and no other finding" in implement
    assert "pass it each open BLOCKER" not in implement


def test_reconciliation_keeps_escalated_and_points_at_the_shared_method() -> None:
    """Testing's own authority rules stay beside the pointer
    (`findings-resolved-by-shared-method`)."""
    section = _SKILL.read_text().split("### Reconciling post-code findings")[1]

    assert ".agents/skills/resolving-engineering-findings/SKILL.md" in section
    assert "`escalated`" in section
