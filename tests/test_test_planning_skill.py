"""The parts of the `test-planning` skill that show in a file a test can read.

The skill writes a change's test plan before its code, and the pipeline steps
reach it through sections in their wrappers. How well a plan reads is checked
by walking the installed skill through three cases, as `AGENTS.md` asks for a
change under `wfctl/agents/`. What a test can check is the wiring: the skill
ships with what it names, it carries every failure family, its contract keeps
the plan's ten sections, and each step that should send an agent to it does.
"""
from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

import pytest

from wfctl.arch import _records as _arch

# Resolved through `files("wfctl")` rather than the working tree, as in
# `test_skill_cross_references`: conftest's autouse `bundle` fixture repoints
# the install bundle at a fake tree, and this file reads the real one.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_SKILL_DIR = _AGENTS / "skills" / "test-planning"
_SKILL = _SKILL_DIR / "SKILL.md"
_CONTRACT = _SKILL_DIR / "references" / "plan-contract.md"
_PLAN_REVIEW_SKILL = _SKILL_DIR.parent / "plan-review" / "SKILL.md"
_FAMILIES = _SKILL_DIR / "references" / "techniques-and-families.md"
_WRAPPER = _AGENTS / "commands" / "test-planning.md"

# The plan's sections, in the order the contract gives them (FR-003). Pinned
# here so the contract can't drop, rename, or reorder one without this failing.
_SECTIONS = (
    "Inputs",
    "Policy",
    "Obligations",
    "Cases",
    "Failure families",
    "Escalations",
    "Assumptions",
    "Completion criteria",
    "Assessment",
    "Open clarifications",
    "Implementation",
)

# A backticked path into the skill's own `references/` or `examples/` folder.
_OWN_PATH = re.compile(r"`((?:references|examples)/[\w./-]+\.md)`")


def test_the_skill_and_its_command_ship_with_their_frontmatter() -> None:
    """The skill is reached two ways: by its name, from the description an agent
    host lists, and by `/test-planning`, which the wrapper makes callable on
    every host. A skill missing its `name` or `description` is never matched,
    and a wrapper missing its `description` lists as a blank command."""
    skill = _arch._frontmatter(_SKILL.read_text())
    assert skill.get("name") == "test-planning"
    assert skill.get("description")
    wrapper = _WRAPPER.read_text()
    assert _arch._frontmatter(wrapper).get("description")
    assert "skills/test-planning/SKILL.md" in wrapper


def test_every_reference_and_example_the_skill_names_ships() -> None:
    """A read of a missing file stops nothing, so an agent told to read the
    contract or an example that never shipped plans without it and reports no
    error (#829). The cross-reference test covers `references/`; this one adds
    `examples/`, which only this skill has."""
    named = set(_OWN_PATH.findall(_SKILL.read_text()))
    assert {"references/plan-contract.md", "references/techniques-and-families.md"} <= named
    missing = sorted(name for name in named if not (_SKILL_DIR / name).is_file())
    assert not missing, f"named by SKILL.md but not shipped: {missing}"


def test_the_families_reference_defines_p1_to_p11() -> None:
    """The plan gives every family a row (FR-006). The skill ships to
    repositories that don't have wfctl's defect evaluation, so a family the
    reference leaves out is one no plan anywhere considers."""
    rows = re.findall(r"^\| (P\d+) \|", _FAMILIES.read_text(), re.MULTILINE)
    assert rows == [f"P{n}" for n in range(1, 12)]


# Every file that sends an agent to the skill, one per pipeline step that
# seeds, refines, reads, or assesses the plan, plus the no-spec route's step 4.
# The Spec Kit-derived specify, clarify, plan, tasks, analyze, and implement
# skills are absent on purpose: an edit there is reverted by the next upstream
# pull, so their wrappers carry it. `speckit-brainstorm` has no upstream, so it
# carries its own pointer.
_POINTERS = (
    "skills/speckit-brainstorm/SKILL.md",
    "commands/speckit.specify.md",
    "commands/speckit.clarify.md",
    "commands/speckit.plan.md",
    "commands/speckit.tasks.md",
    "commands/speckit.analyze.md",
    "commands/speckit.decompose.md",
    "commands/speckit.implement.md",
    "commands/plan-review.md",
    "skills/design-passes/SKILL.md",
)


@pytest.mark.parametrize("pointer", _POINTERS)
def test_each_step_that_uses_the_plan_names_the_skill(pointer: str) -> None:
    """A step that never names `/test-planning` never runs it, and the plan
    then stops at whichever step last did. Nothing downstream reports that,
    since a stale plan and a plan nobody refined read the same (P7)."""
    assert "/test-planning" in (_AGENTS / pointer).read_text()


def test_the_plan_review_method_stays_free_of_the_test_plan() -> None:
    """`plan-review-boundaries` keeps the review method free of anything
    specific to wfctl, and the method's boundaries make it read-only. The
    test plan reaches the review through the `/plan-review` command and the
    testing reviewer it starts, so a pointer that drifted into the skill
    would break both."""
    method = (_AGENTS / "skills" / "plan-review" / "SKILL.md").read_text()
    assert "test-plan" not in method
    assert "testing-review" not in method


# The brainstorm command names no plan step of its own, since its skill carries
# the pointer, but the skill it runs still recomputes the identities.
_GRANTING_WRAPPERS = [p for p in _POINTERS if p.startswith("commands/")] + [
    "commands/speckit.brainstorm.md",
]


@pytest.mark.parametrize("pointer", _GRANTING_WRAPPERS)
def test_each_wrapper_grants_what_the_identity_check_runs(pointer: str) -> None:
    """Each step recomputes the plan's input identities with `cat` piped into
    `git hash-object` and `wfctl issue content`. A wrapper whose `allowed-tools`
    lacks one stops an unattended run at the first recompute (P7). The `cat`
    grant carries a space before the `*`, since `Bash(cat*)` also matches any
    command whose name starts with `cat`, which the security review flagged."""
    grants = _arch._frontmatter((_AGENTS / pointer).read_text()).get("allowed-tools", "")
    for grant in ("Bash(cat *)", "Bash(git hash-object*)", "Bash(wfctl issue content*)"):
        assert grant in grants, f"{pointer}: {grant}"
    assert "Bash(cat*)" not in grants, pointer


@pytest.mark.parametrize("path", [_SKILL, _CONTRACT])
def test_the_issue_identity_hashes_the_title_and_body_alone(path: Path) -> None:
    """The issue row's identity was the hash of `wfctl issue view`, which prints
    the issue's links, labels, and comment count beside its text. #877's own
    plan went stale with its body untouched, and implement stops on a stale
    row, so a finished branch was sent back to `/test-planning`. The identity
    now hashes `wfctl issue content`, which prints the title and body alone."""
    text = path.read_text()
    assert "wfctl issue content <n> | git hash-object --stdin" in text
    assert "wfctl issue view <n> | git hash-object" not in " ".join(text.split())


@pytest.mark.parametrize("path", [_SKILL, _WRAPPER])
def test_the_skill_grants_no_git_show(path: Path) -> None:
    """The skill reads untrusted issue text, and it never runs `git show`. A
    `Bash(git show*)` grant also lets through `git show --output=<path>`, which
    writes any bytes to any path with no prompt, as the security review found."""
    grants = _arch._frontmatter(path.read_text()).get("allowed-tools", "")
    assert "Bash(git show" not in grants


def test_the_contract_lists_the_eleven_sections_in_order() -> None:
    """Every step reads the plan by its section names, such as `Inputs` for the
    identities and `Assessment` for the assessor's verdict. A contract that
    renamed or dropped one would leave a step reading a section no plan has.
    `Implementation` is last, so the ten sections before it keep their places
    (#872)."""
    headings = re.findall(r"^### (.+)$", _section(_CONTRACT.read_text(), "## Sections"), re.MULTILINE)
    assert tuple(headings) == _SECTIONS


_EXAMPLES = _SKILL_DIR / "examples"


def _header(text: str, field: str) -> str:
    """The value of a header line such as `Depth: light`."""
    match = re.search(rf"^{field}: (.+)$", text, re.MULTILINE)
    assert match, f"no {field} line"
    return match.group(1).strip()


def _obligation_sources(text: str) -> list[str]:
    """The `Source` cell of each row in the plan's `Obligations` table."""
    return re.findall(r"^\| O\d+ \| ([^|]+) \|", _section(text, "## Obligations"), re.MULTILINE)


def test_the_three_examples_differ_in_depth_as_their_risk_calls_for() -> None:
    """An agent sizes a new plan by the example closest to its change (SC-001).
    An exemption claim that carried obligations, a light plan grown past three,
    or a full plan that skipped a requirement would teach the wrong size, and
    nothing else reads the examples' contents."""
    exempt = (_EXAMPLES / "non-behavioral-edit.md").read_text()
    assert _header(exempt, "Depth") == "exemption claim"
    assert _section(exempt, "## Obligations").split("\n", 1)[1].strip() == "None."

    light = (_EXAMPLES / "localized-bug.md").read_text()
    assert _header(light, "Depth") == "light"
    assert 1 <= len(_obligation_sources(light)) <= 3

    full = (_EXAMPLES / "cross-boundary-feature.md").read_text()
    assert _header(full, "Depth") == "full"
    # The example is #877's own plan, whose spec states FR-001 to FR-020. The
    # count is pinned because a range up to the highest one traced would miss a
    # plan that dropped the last requirement.
    traced = {int(n) for src in _obligation_sources(full) for n in re.findall(r"FR-(\d+)", src)}
    assert traced == set(range(1, 21)), "a requirement has no obligation"


@pytest.mark.parametrize("example", ["non-behavioral-edit.md", "localized-bug.md"])
def test_a_no_spec_example_leaves_its_assessment_pending(example: str) -> None:
    """No assessor runs before code on the no-spec route, so its plan's
    `Assessment` stays pending (User Story 2, scenario 5). A no-spec example
    with a verdict there would teach the planning agent to grade its own plan,
    which the contract forbids."""
    text = (_EXAMPLES / example).read_text()
    assert _header(text, "Route") == "no-spec"
    body = _section(text, "## Assessment").split("\n", 1)[1].strip()
    assert body.startswith("Pending:"), body


def _section(text: str, heading: str) -> str:
    """The body of a `##` section, up to the next `##` heading."""
    start = text.index(heading + "\n")
    end = text.find("\n## ", start + len(heading))
    return text[start:] if end == -1 else text[start:end]


def _subsection(text: str, heading: str) -> str:
    """The body under `heading`, up to the next heading of any level."""
    start = text.index(heading + "\n")
    end = text.find("\n#", start + len(heading))
    return text[start:] if end == -1 else text[start:end]


def test_decompose_assigns_only_the_planned_obligations() -> None:
    """Decompose stops on an obligation no sub-feature delivers. A `reused`,
    `withdrawn`, `escalated`, or `accepted risk` obligation has no task to
    deliver it by design, so a section that assigned every obligation stopped
    decompose on all of them, as the second code review found."""
    wrapper = (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    section = _section(wrapper, "## Assign the test plan's obligations")
    assert "`planned`" in section
    assert "assigns every obligation" not in section


def test_design_passes_lets_a_change_with_nothing_to_run_move_on() -> None:
    """An exemption claim needs a testing policy rule to name. A repository
    with no accepted policy can't claim one, so a step 4 whose only way out was
    the exemption asked a copy edit there for a failing test it can't have."""
    skill = (_AGENTS / "skills" / "design-passes" / "SKILL.md").read_text()
    step = _subsection(skill, "### 4. Test first")
    assert "nothing to run, say so" in step


def test_the_contract_resolves_an_input_path_in_the_spec_folder_first() -> None:
    """A plan derived from `contracts/x.md` in the spec folder writes that path
    in its `Inputs` row. Read against the repository root alone, the row never
    resolves, and every step sends the agent back to `/test-planning`.
    `/plan-review` already tries the spec folder first."""
    inputs = _subsection(_CONTRACT.read_text(), "### Inputs")
    assert "spec folder first" in inputs


def test_the_contract_resolves_a_bare_name_at_the_repo_root_too() -> None:
    """A plan can record a repository-root file such as `README.md` as a bare
    name. A contract that kept bare names in the spec folder hashed a
    missing file there, got the empty blob's id, and sent every step back to
    `/test-planning` on a plan nobody needed to change."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "A bare file name, such as `spec.md`, is in the spec folder." not in inputs
    assert "Every file row" in inputs


def test_the_contract_says_how_to_tell_a_missing_file() -> None:
    """`cat <path> | git hash-object --stdin` prints a hash even when `cat`
    finds no file, since the pipe's exit code is `git`'s. An agent that reads
    only the hash never sees the file is missing and never looks at the
    repository root, so the contract has to point it at `cat`'s error."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "`cat`'s error" in inputs


_PLAN_REVIEW_FILES = (
    _AGENTS / "commands" / "plan-review.md",
    _AGENTS / "skills" / "plan-review" / "SKILL.md",
    _AGENTS / "skills" / "plan-review" / "references" / "report-format.md",
)


@pytest.mark.parametrize("path", _PLAN_REVIEW_FILES, ids=lambda p: p.name)
def test_plan_review_hashes_through_stdin(path: Path) -> None:
    """The spec folder can be another worktree, and the worktree guard refuses
    `git hash-object <path>` on a file there. Piping the bytes through `cat`
    into `git hash-object --stdin` passes the guard and prints the same id,
    since `--stdin` applies no filter either. Whitespace is collapsed first,
    so a command wrapped across two lines still counts."""
    text = " ".join(path.read_text().split())
    instructions = text.replace("prints the same id as `git hash-object --no-filters <path>`", "")
    assert "git hash-object --no-filters" not in instructions
    assert "| git hash-object --stdin" in text


def test_decompose_resolves_the_spec_folder_before_reading_the_plan() -> None:
    """The delivery-plan skill decompose follows never runs `wfctl
    feature-paths`, so `FEATURE_DIR` has no value when the wrapper reads
    `FEATURE_DIR/test-plan.md`. Where the spec root sits outside the working
    tree, as it does in this repository, the agent then looks in the wrong
    folder or skips the assignment, as Codex found on PR #924."""
    wrapper = (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    section = _section(wrapper, "## Check the test plan first")
    assert "wfctl feature-paths" in section


@pytest.mark.parametrize("artifact", ["research.md", "data-model.md", "quickstart.md", "contracts/"])
def test_the_skill_reads_what_the_plan_step_refines_it_against(artifact: str) -> None:
    """`/speckit.plan` runs `/test-planning` once Phase 1's artifacts exist, so
    the plan can be refined against them. A skill whose inputs stop at
    `plan.md` never reads or hashes them, and a later edit to a contract can't
    make the plan stale, as Codex found on PR #924."""
    step = " ".join(_subsection(_SKILL.read_text(), "## Steps").split())
    assert artifact in step


def test_implement_checks_the_plan_again_before_its_completion_record() -> None:
    """Implement checks the plan's inputs before the first task. An input that
    changes partway through the run went unnoticed until the next invocation,
    while the completion record closed the step against the old plan, as
    CodeRabbit found on PR #924. One more check before `wfctl step complete
    implement` stops the step closing on a stale plan."""
    wrapper = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    section = " ".join(_section(wrapper, "## Check the test plan before the first task").split())
    assert "wfctl step complete implement" in section


def test_the_skill_reads_the_review_findings_it_is_sent_to_fix() -> None:
    """`/plan-review` runs `/test-planning` before re-reviewing an open
    BLOCKER that cites the test plan. A skill that never read
    `plan-review.md` refined nothing, since its input hashes still matched."""
    step = " ".join(_subsection(_SKILL.read_text(), "## Steps").split())
    assert "plan-review.md" in step


def test_implement_gives_an_obligation_added_partway_a_task() -> None:
    """A refinement inside implement can add a `planned` obligation that no
    task carries. Implement writes cases only for the IDs its tasks carry, so
    the step closed with that obligation untested after analyze had already
    run, as both code reviewers found."""
    wrapper = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    section = " ".join(_section(wrapper, "## Check the test plan before the first task").split())
    assert "no task carries" in section


def test_the_contract_says_how_to_tell_a_failed_issue_lookup() -> None:
    """When `wfctl issue content` fails, the pipe still prints the empty blob's
    id and exits 0. A checking step then reads a false mismatch, and a
    refining run records that id as the issue's identity. A tracker without
    the verb prints a notice and exits 0 too, and its hash would then match on
    every run while tracking nothing. The contract also says what leaves the id
    alone, so a step doesn't send the agent back over a new label."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "`wfctl issue content`'s output" in inputs
    assert "doesn't support `content`" in inputs
    assert "A new comment, a label" in inputs


def test_tasks_reads_the_plan_from_the_spec_folder() -> None:
    """A bare `test-plan.md` reads against the working tree, and this
    repository's spec folder sits outside it. Every other step names
    `FEATURE_DIR/test-plan.md`."""
    wrapper = (_AGENTS / "commands" / "speckit.tasks.md").read_text()
    assert "FEATURE_DIR/test-plan.md" in _section(wrapper, "## Carry the test plan's obligations")


def test_implement_gives_a_case_added_after_its_task_was_ticked_a_task() -> None:
    """A refinement can add a case to an obligation whose test task is already
    ticked. The obligation's ID still sits in a task tag, so a check on IDs
    alone added nothing, and the step closed without the new case written or
    run, as CodeRabbit found on PR #924."""
    wrapper = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    section = " ".join(_section(wrapper, "## Check the test plan before the first task").split())
    assert "after its task was ticked" in section


def test_a_failed_issue_lookup_stops_the_step() -> None:
    """The contract said a failed lookup isn't a changed issue, and no more. A
    step that read that as "not a mismatch" went on against a plan the issue
    may have changed, as CodeRabbit found on PR #924."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "A failed lookup stops the step" in inputs


_INPUT_CHECKS = (
    ("speckit.tasks.md", "## Carry the test plan's obligations"),
    ("speckit.analyze.md", "## The test plan's two findings"),
    ("speckit.decompose.md", "## Check the test plan first"),
    ("speckit.implement.md", "## Check the test plan before the first task"),
    # plan-review grades the plan, so a review right after a revise graded
    # it against a plan.md the revise had already changed (code panel, #877).
    ("plan-review.md", "## 4. What this pipeline names that the method does not"),
)


@pytest.mark.parametrize(("wrapper", "heading"), _INPUT_CHECKS)
def test_each_input_check_sends_an_input_with_no_row_to_refinement(
    wrapper: str, heading: str
) -> None:
    """A planning file added after the plan was written, such as
    `contracts/new.md`, has no `Inputs` row. Recomputing the rows that exist
    found nothing changed, so no step noticed the new file, as CodeRabbit
    found on PR #924."""
    text = (_AGENTS / "commands" / wrapper).read_text()
    section = " ".join(_section(text, heading).split())
    assert "has no row" in section


def test_the_contract_counts_only_a_planning_file_with_no_row_as_changed() -> None:
    """The first version of the rule took its set from everything the skill
    reads, which takes in the issue and the records that apply. A sub-feature
    branch then found its own issue missing from its parent's plan on every
    step, and listing the records needs a judgment the input-identity record
    rejected, as the code panel found on #877. The set is now the planning
    files in the spec folder, which any step can list."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "A planning file in the spec folder with no row counts as changed" in inputs
    assert "only through the rows the plan already has" in inputs


def test_the_full_example_lists_every_planning_file_it_was_written_from() -> None:
    """The full example is #877's own plan, written after the plan step, and
    it had no rows for `research.md`, `data-model.md`, `quickstart.md`, or its
    contract. An agent copying its shape would write a plan that every step
    then sends back for refinement."""
    example = (_EXAMPLES / "cross-boundary-feature.md").read_text()
    inputs = _section(example, "## Inputs")
    for name in ("research.md", "data-model.md", "quickstart.md", "contracts/test-plan-contract.md"):
        assert f"| {name} |" in inputs, name


def test_implement_handles_a_missing_row_before_its_completion_record() -> None:
    """The check before `wfctl step complete implement` said to handle "a
    mismatch the same way", so a planning file added partway through the run
    went unnoticed there."""
    wrapper = (_AGENTS / "commands" / "speckit.implement.md").read_text()
    section = " ".join(_section(wrapper, "## Check the test plan before the first task").split())
    assert "handle a mismatch or a missing row the same way" in section


def test_the_contract_table_names_a_missing_row_for_analyze_and_implement() -> None:
    """The table of what each step does is where a reader looks first, and it
    still said analyze and implement act only on an id that doesn't match."""
    table = _section(_CONTRACT.read_text(), "## How each step uses the plan")
    for step in ("| analyze |", "| implement |"):
        row = next(line for line in table.splitlines() if line.startswith(step))
        assert "no row" in row, row


def test_the_skill_names_a_missing_row_as_a_reason_to_run() -> None:
    """The contract and the steps that check the plan send a planning file
    with no row here, and the skill's own list of when it runs named only a
    row that doesn't match."""
    when = " ".join(_section(_SKILL.read_text(), "## When to run it").split())
    assert "has no row" in when


def test_the_full_example_allows_comment_edits_to_python() -> None:
    """C8 required an empty diff on `wfctl/*.py`, and #877 itself edits
    comments in two Python files, so the example's own completion criterion
    failed on the branch it describes. The branch later added the `content`
    tracker verb, which is one allowlist entry in `_tracker.py`, so C8 names
    that entry too."""
    example = (_EXAMPLES / "cross-boundary-feature.md").read_text()
    row = next(line for line in example.splitlines() if line.startswith("| C8 |"))
    assert "is empty" not in row
    assert "comments, docstrings, help text" in row
    assert "the `content` entry" in row


def test_the_skill_adds_a_row_for_an_input_with_none() -> None:
    """A refinement sent to fix a missing row has to write it. Updating only
    the rows that changed left the new file unrecorded, so the next step found
    it missing again and sent the agent back on every run."""
    steps = " ".join(_section(_SKILL.read_text(), "## Steps").split())
    assert "add a row for each input that has none" in steps


def test_plan_review_says_how_to_tell_a_missing_input() -> None:
    """The method's own identity step piped `cat` into `git hash-object
    --stdin` without saying the pipe prints the empty blob's id when `cat`
    finds no file. A reviewer following it recorded `e69de29b…` for the
    constitution this repo lacks, and the wrapper's input check then read the
    file as gone on every run and spent a round of the cap (code panel, #877)."""
    step = " ".join(
        _subsection(_PLAN_REVIEW_SKILL.read_text(), "### 2. Bind the review to the exact inputs").split()
    )
    assert "`cat`'s error" in step
    assert "`absent`" in step


def test_plan_review_rechecks_a_row_that_does_not_match() -> None:
    """Run 007 found plan-review graded the test plan against a `plan.md` a
    revise had already changed. The no-row test above pins only half of the
    sentence that fixed it, so an edit could drop the mismatch clause and keep
    the suite green."""
    text = (_AGENTS / "commands" / "plan-review.md").read_text()
    section = " ".join(_section(text, "## 4. What this pipeline names that the method does not").split())
    assert "a row of its `Inputs` table doesn't match" in section


def test_the_contract_table_says_plan_review_recomputes_before_grading() -> None:
    """The table is where a reader looks first, and its `/plan-review` row
    still said the review only reads the plan, after plan-review began
    refining it on a mismatch or a missing row."""
    table = _section(_CONTRACT.read_text(), "## How each step uses the plan")
    row = next(line for line in table.splitlines() if line.startswith("| `/plan-review` |"))
    assert "no row" in row, row


def test_the_contract_gives_the_pending_line_for_each_route() -> None:
    """The contract said a new plan starts with "the pending line" on both
    routes, but gave only the no-spec route's, which says no assessor runs.
    A spec-route plan copying it would deny the review that is coming."""
    section = " ".join(_subsection(_CONTRACT.read_text(), "### Assessment").split())
    assert "Pending: plan review hasn't assessed this plan yet." in section


def test_decompose_may_edit_the_plan_it_adds_an_escalation_to() -> None:
    """Decompose lists an obligation no sub-feature delivers under the plan's
    `Escalations`, which edits a file that exists. With only `Write` granted,
    an unattended run rewrites the whole plan or stops at the prompt."""
    grants = _arch._frontmatter(
        (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    ).get("allowed-tools", "")
    assert "Edit" in grants.split()


def test_decompose_assigns_obligations_before_it_creates_issues() -> None:
    """The wrapper sent the agent through the whole delivery-plan workflow and
    back, so the issues already existed when the rule to list obligation IDs in
    their bodies arrived, and the wrapper grants no `wfctl issue edit`. A stop
    on an undelivered obligation came after `delivery.md` was keyed, which
    reads as decompose done (code panel run 009)."""
    text = (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    section = " ".join(_section(text, "## Assign the test plan's obligations").split())
    assert "don't create the issues" in section


def test_decompose_anchors_the_obligations_to_the_skills_own_steps() -> None:
    """The wrapper said the map came from Step 5 and the issues from Step 6. In
    the skill, Step 4 draws the map, Step 5 writes `delivery.md`, and Step 7
    creates the issues, so a walkthrough assigned obligations after the plan was
    written and patched them in. The numbers are read from the skill, so a
    renumbering upstream fails here rather than in a walkthrough."""
    skill = (_AGENTS / "skills" / "speckit-delivery-plan" / "SKILL.md").read_text()
    steps = {
        int(m.group(1)): m.group(2)
        for m in re.finditer(
            r"\*\*Step (\d+) — (.*?)(?=\n\*\*Step \d+ — |\n---)", skill, re.S
        )
    }
    map_step = next(n for n, body in steps.items() if "task→issue map" in body)
    write_step = next(n for n, body in steps.items() if "write `delivery.md`" in body)
    text = (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    section = " ".join(_section(text, "## Assign the test plan's obligations").split())
    assert f"after the workflow's Step {map_step}" in section
    assert f"before its Step {write_step} writes `delivery.md`" in section


def test_decompose_checks_the_test_plan_before_the_workflow_starts() -> None:
    """The recompute sat in the obligations section, after the map was drawn, so
    a mismatch sent the agent to `/test-planning`, whose refinement could change
    the obligations the map was already grouped around."""
    text = (_AGENTS / "commands" / "speckit.decompose.md").read_text()
    recompute = text.index("recompute each row of its `Inputs` table")
    workflow = text.index("for the complete decompose workflow")
    assert recompute < workflow


def test_plan_review_keeps_the_assessment_write_outside_the_method() -> None:
    """Section 6 told the fresh reviewer to write the test plan's `Assessment`
    while the method it runs says it writes only the report and the plan copy.
    A reviewer obeying the method left the section pending (code panel run 009)."""
    text = (_AGENTS / "commands" / "plan-review.md").read_text()
    section = " ".join(_section(text, "## 6. Independence").split())
    assert "not the method's" in section


def test_the_contract_gives_no_row_to_a_file_the_change_edits() -> None:
    """Two examples hashed the files their change edits. On the spec route,
    implement recomputes the rows before its completion record, so such a row
    always mismatches and sends a finished change back to `/test-planning`
    (code panel run 009, c1 and c2)."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "A file the change will edit gets no row" in inputs


@pytest.mark.parametrize(
    ("example", "edited"),
    [("localized-bug.md", "wfctl/_session_report.py"), ("non-behavioral-edit.md", "README.md")],
)
def test_an_example_records_no_file_its_change_edits(example: str, edited: str) -> None:
    """An agent sizes its plan by the closest example, so an example that
    hashes its own edited file teaches the mismatch the contract rules out."""
    inputs = _section((_EXAMPLES / example).read_text(), "## Inputs")
    assert f"| {edited} |" not in inputs


def test_the_contract_gives_no_row_to_the_review_report() -> None:
    """The skill reads `plan-review.md` when plan-review sends it findings, and
    the report is replaced on every review. A row for it would mismatch after
    each review and send the agent back for nothing (code panel run 009)."""
    inputs = " ".join(_subsection(_CONTRACT.read_text(), "### Inputs").split())
    assert "`plan-review.md`" in inputs


def test_the_contract_table_says_tasks_and_decompose_recompute() -> None:
    """The wrappers for tasks and decompose recompute the identities first, and
    the table a reader looks at first said only what each step writes."""
    table = _section(_CONTRACT.read_text(), "## How each step uses the plan")
    for step in ("| tasks |", "| decompose |"):
        row = next(line for line in table.splitlines() if line.startswith(step))
        assert "Recomputes the identities" in row, row


@pytest.mark.parametrize("example", ["localized-bug.md", "cross-boundary-feature.md"])
def test_a_new_case_says_what_it_does_rather_than_naming_a_test(example: str) -> None:
    """The contract writes a new case as `new: <what it does>` and keeps
    `path::name` for an existing test. A `new:` cell holding a path taught both
    forms at once (code panel run 009)."""
    cases = _section((_EXAMPLES / example).read_text(), "## Cases")
    tests = re.findall(r"^\| C\d+ \| new: ([^|]+) \|", cases, re.MULTILINE)
    assert tests
    assert not [t for t in tests if "::" in t]


def test_tasks_says_only_an_incomplete_retagged_task_reopens_implement() -> None:
    """wfctl compares only incomplete tasks against the completion record's
    copy, so retagging a ticked task changes nothing. The wrapper said any
    retag reopens the step (code panel run 009)."""
    text = " ".join((_AGENTS / "commands" / "speckit.tasks.md").read_text().split())
    assert "retagging a task that's still incomplete" in text


# The reference implement and the design passes send the agent to, for turning
# the plan's cases into tests (#872). It lives beside the contract because it
# changes when the contract does (`872-test-guidance-split-by-reason-to-change`).
_REFERENCE = _SKILL_DIR / "references" / "implementing-the-plan.md"
_IMPLEMENT = _AGENTS / "commands" / "speckit.implement.md"
_DESIGN_PASSES = _AGENTS / "skills" / "design-passes" / "SKILL.md"
_ASSESSMENT_WRITER = _AGENTS / "skills" / "testing-review" / "references" / "report-format.md"


def _flat(path: Path) -> str:
    """The file's text with every run of whitespace made one space, so an
    assertion on a phrase doesn't depend on where a line was wrapped."""
    return " ".join(path.read_text().split())


def _contract_implementation() -> str:
    text = _CONTRACT.read_text()
    assert "### Implementation\n" in text, "the contract has no Implementation section"
    return " ".join(_subsection(text, "### Implementation").split())


def _example_implementation(example: str) -> str:
    text = (_EXAMPLES / example).read_text()
    assert "## Implementation\n" in text, f"{example} has no Implementation section"
    return _section(text, "## Implementation")


def test_the_contract_says_what_each_implementation_row_records() -> None:
    """The post-code reviewer (#879) checks a case by rerunning its test at the
    commits the row names. A row with no failing commit, no last-passed commit,
    or no word on a changed reused test leaves the reviewer redoing the work
    from the branch history, which is the gap #947's review hit."""
    section = _contract_implementation()
    for phrase in ("`Case evidence`", "`Gaps`", "failed at", "passes at", "changed for"):
        assert phrase in section, phrase


def test_the_contract_keeps_the_evidence_true_through_a_rewrite_and_a_split() -> None:
    """A recorded commit id names nothing once the branch is rebased, and a
    squash merge removes the branch's commits from the trunk. Two sub-features
    in one wave write the same parent plan. Each case left the evidence
    pointing at commits nobody can check out, or rows one session overwrote."""
    section = _contract_implementation()
    assert "rebase" in section
    assert "refs/pull/" in section
    assert "only the rows for the cases it delivers" in section


@pytest.mark.parametrize("path", [_CONTRACT, _REFERENCE])
def test_the_implementing_agent_never_grades_its_own_tests(path: Path) -> None:
    """The implementing agent reports evidence and the testing reviewer and
    the maintainer judge it (`implementation-evidence-in-test-plan`). An agent
    that wrote `accepted risk` or called its tests adequate would be grading
    its own work, and an outcome no source states has to go to a person."""
    text = _flat(path)
    assert "never writes `accepted risk`" in text
    assert "adequate" in text
    assert "`Escalations`" in text


def test_the_reference_ships_and_both_routes_point_at_it() -> None:
    """A reference no route names is never read, and the agent goes back to
    writing whatever test is easiest (P7). The spec route reaches it through
    the implement wrapper, and the no-spec route through the design passes."""
    assert "references/implementing-the-plan.md" in _SKILL.read_text()
    assert len(_REFERENCE.read_text().splitlines()) > 20, "the reference is still a stub"
    assert "implementing-the-plan.md" in _IMPLEMENT.read_text()
    assert "implementing-the-plan.md" in _subsection(_DESIGN_PASSES.read_text(), "### 4. Test first")


def test_the_reference_asks_for_a_failure_about_the_behavior() -> None:
    """In #947 a test and its code shared one commit, and splitting it would
    only have shown the test failing on a missing module, which proves nothing
    about the behavior. A test of behavior the change keeps can't fail first,
    and saying so is truer than a contrived failure."""
    text = _flat(_REFERENCE)
    assert "before the code that makes it pass" in text
    assert "a missing import, an undefined name, a missing file, or a broken fixture" in text
    assert "stub" in text
    assert "can't fail before" in text


def test_the_reference_analyzes_gaps_without_a_percentage() -> None:
    """A coverage percentage measures which lines ran, not what the tests
    prove, and `testing-policy.md` sets none. The analysis reads the changed
    lines, so an agent doesn't add tests to unrelated code to move a number."""
    text = _flat(_REFERENCE)
    assert not re.search(r"\d+ ?%", text), "the reference names a percentage"
    assert "changed lines" in text
    assert "branch coverage" in text
    assert "repository's own instructions" in text


def test_a_rerun_of_test_planning_keeps_the_implementation_section() -> None:
    """The planning agent reruns after an input changes, sometimes after
    implement has started. A rerun that rewrote the section would erase the
    failing commits the implementing agent recorded."""
    assert "never writes or removes `Implementation`" in _flat(_SKILL)


def test_both_routes_finish_the_section_before_they_hand_on() -> None:
    """The completion record closes `implement` against the tree as it is, and
    the no-spec route has no completion record at all. A section finished
    after either point reaches the reviewer incomplete."""
    assert "finish the plan's `Implementation` section before running `wfctl step complete implement`" in _flat(_IMPLEMENT)
    step = " ".join(_subsection(_DESIGN_PASSES.read_text(), "### 5. Refactor").split())
    assert "`Implementation`" in step
    assert "before step 6" in step


@pytest.mark.parametrize("path", [_CONTRACT, _SKILL, _IMPLEMENT])
def test_fails_before_means_expected_to_fail_before_the_change(path: Path) -> None:
    """`Fails before` meant a regression only, while the testing policy asks
    every behavior change for a failing test first. The planner and the
    implementer then read different rules about which cases need evidence (P4).
    """
    text = _flat(path)
    assert "expected to fail on the code before the change" in text
    assert "`yes` for a regression case" not in text


_ILLUSTRATIVE = ("localized-bug.md", "cross-boundary-feature.md")


@pytest.mark.parametrize("example", _ILLUSTRATIVE)
def test_an_example_marks_its_evidence_as_illustrative(example: str) -> None:
    """Both examples record real wfctl changes whose history can't supply this
    evidence. Real-looking commit ids under a real change's name would read as
    a record, and a reader who checked one would find nothing there."""
    section = _example_implementation(example)
    assert "illustrative" in section
    assert "<commit-" in section
    assert not re.search(r"\b[0-9a-f]{7,40}\b", section), "a real-looking commit id"


def test_the_examples_show_every_kind_of_evidence_between_them() -> None:
    """The examples are how an agent learns the section's shape. Between them
    they show each case and gap kind the contract names, so no kind is first
    met in a real change."""
    text = " ".join(_example_implementation(e) for e in _ILLUSTRATIVE)
    for kind in ("failed at", "reused, unchanged", "changed for", "supplemental case", "no test:", "escalated as"):
        assert kind in text, kind


def test_the_testing_review_adds_a_missing_assessment_before_open_clarifications() -> None:
    """`/plan-review` appended a missing `Assessment` at the end of the plan,
    which now puts it after `Implementation` and out of the contract's order.
    The testing reviewer writes the section since #878, so its report format
    carries the placement."""
    text = _flat(_ASSESSMENT_WRITER)
    assert "add it at the end when the heading is missing" not in text
    assert "before `## Open clarifications`" in text


@pytest.mark.parametrize("example", ["non-behavioral-edit.md", *_ILLUSTRATIVE])
def test_every_example_keeps_all_eleven_headings(example: str) -> None:
    """The contract has a plan keep every heading, and the exemption-claim
    example shipped with ten after `Implementation` was added, because no
    step wrote the new section's pending line."""
    headings = re.findall(r"^## (.+)$", (_EXAMPLES / example).read_text(), re.MULTILINE)
    assert tuple(h for h in headings if h in _SECTIONS) == _SECTIONS


def test_a_new_plan_gets_the_implementation_pending_line() -> None:
    """Nothing wrote the new section's pending line, so new plans had ten
    headings. The planning agent writes it once, as it does for
    `Assessment`."""
    step = " ".join(_SKILL.read_text().split("9. **Write the rest.**", 1)[1].split("## Rules", 1)[0].split())
    assert "`Implementation`" in step
    assert "pending" in step


@pytest.mark.parametrize("path", [_CONTRACT, _REFERENCE])
def test_a_supplemental_case_says_it_cant_fail_before(path: Path) -> None:
    """The gap analysis runs after the code is committed, so a case it adds
    can't have a failing commit first. An example once showed one failing
    before the fix it was added after."""
    paragraphs = [" ".join(p.split()) for p in path.read_text().split("\n\n")]
    assert any("upplemental case" in p and "can't fail before" in p for p in paragraphs)


def test_the_contract_says_how_a_walkthrough_row_records_evidence() -> None:
    """A walkthrough has no test to pass, and the full example wrote `ran at`
    rows the contract never defined."""
    section = _contract_implementation()
    assert "`ran at`" in section
    assert "`read at`" in section


def test_the_testing_review_places_assessment_when_open_clarifications_is_missing_too() -> None:
    """Without this, a plan missing both headings gets `Assessment` wherever
    the reviewer guesses, which can be after `Implementation`."""
    assert "before `## Implementation`" in _flat(_ASSESSMENT_WRITER)


@pytest.mark.parametrize(
    ("path", "refactor"),
    [(_IMPLEMENT, "behaviour-preserving pass"), (_DESIGN_PASSES, "behavior-preserving pass")],
)
def test_the_gap_analysis_runs_after_the_refactor_pass(path: Path, refactor: str) -> None:
    """A refactor can add or move a decision in the changed lines. Both files
    ran the gap analysis before the refactor pass, so the evidence described a
    tree the reviewer never saw (CodeRabbit on PR #969)."""
    text = _flat(path)
    assert text.index(refactor) < text.index("run the gap analysis in `implementing-the-plan.md`")


def test_design_passes_asks_for_a_failing_commit_only_where_a_case_expects_one() -> None:
    """Step 4 lets an exempt change or one with nothing to run go on without
    a failing test, and the checklist still asked every change for a failing
    commit, so those changes could never pass it (CodeRabbit on PR #969)."""
    checklist = _flat(_DESIGN_PASSES).split("## Verification", 1)[1]
    assert "The failing test was committed before the fix." not in checklist
    assert "names the failing commit and" not in checklist


def test_cases_that_share_code_commit_their_failing_tests_first() -> None:
    """When two `yes` cases share the code that makes them pass, writing the
    first case's code turns the second test green before it ever fails, and
    the reference gave that second case no path (CodeRabbit on PR #969)."""
    section = _flat(_REFERENCE).split("## Write each failing test before its code", 1)[1].split("## ", 1)[0]
    assert "share" in section
    assert "before that code" in section


def test_the_gap_analysis_covers_an_untaken_branch_of_a_reached_decision() -> None:
    """A permission check tested only on its allowed path was reached, so the
    reference asked for no disposition on its denied path, which branch
    coverage reports (CodeRabbit on PR #969)."""
    section = _flat(_REFERENCE).split("## Find what the changed code leaves untested", 1)[1].split("## ", 1)[0]
    assert "no test reached" not in section
    assert "branch no test took" in section


def test_the_localized_example_reports_no_gap_for_a_fix_with_no_decision() -> None:
    """The #699 fix changed one f-string and no decision, so coverage had no
    gap to report. The example showed a whitespace branch that doesn't exist,
    traced to an obligation that never states it (CodeRabbit on PR #969)."""
    text = (_EXAMPLES / "localized-bug.md").read_text()
    assert "| C3 |" not in text
    assert "found no uncovered decision in the changed lines" in _example_implementation("localized-bug.md")


def test_the_skill_says_which_example_carries_the_supplemental_case() -> None:
    """The supplemental case moved from the localized example to the
    cross-boundary one, and the skill's list of examples still put it in the
    localized one (code panel run 003)."""
    text = _SKILL.read_text()
    examples = text.split("`examples/localized-bug.md`", 1)[1].split("`examples/cross-boundary-feature.md`", 1)
    assert "gap analysis" not in " ".join(examples[0].split())
    assert "supplemental case" in " ".join(examples[1].split("\n## ", 1)[0].split())


def test_the_cross_boundary_gap_names_a_decision_with_a_branch() -> None:
    """The example's supplemental gap named the `content` verb's `--jq`
    filter, a plain concatenation with no branch, which is the defect the
    localized example's C3 was removed for (code panel run 003)."""
    gaps = _subsection((_EXAMPLES / "cross-boundary-feature.md").read_text(), "### Gaps")
    assert "--jq" not in gaps
    assert "supplemental case" in gaps


_LATER_FIX = "rerun the gap analysis over the lines the fix changed"


def test_a_later_fix_reruns_the_gap_analysis_over_what_it_changed() -> None:
    """The section was finished before the completion record, and a fix after a
    failed verification or for a review finding reran only the refactor pass,
    so the evidence could describe code the reviewer no longer saw (#977, and
    an external review of PR #969)."""
    reference = _flat(_REFERENCE)
    assert _LATER_FIX in reference
    assert "update the rows it affects" in reference
    assert _LATER_FIX in _flat(_IMPLEMENT)
    assert "later fix to production code" in _flat(_CONTRACT)
    checklist = _flat(_DESIGN_PASSES).split("## Verification", 1)[1]
    assert "updated after each later fix to production code" in checklist


def test_the_implement_wrapper_no_longer_says_later_evidence_is_incomplete() -> None:
    """The wrapper gave the completion record as the reason no evidence could
    be written after it, which contradicts updating the section after a step
    9c fix (#977)."""
    assert "evidence written after it reaches the reviewer incomplete" not in _flat(_IMPLEMENT)


def test_a_separate_failing_commit_is_the_repository_policy_not_the_method() -> None:
    """The reference ships to every repository, and it said "the testing
    policy requires" a failing test in its own commit, which is wfctl's policy.
    A repository with no testing policy got wfctl's rule (external review of
    PR #969). Seeing the test fail first stays the method everywhere."""
    reference = _flat(_REFERENCE)
    assert "The testing policy requires this order for every change" not in reference
    assert "when the plan's `Policy` section names a testing policy that requires it" in reference
    assert "Write the test and see it fail before the code on every repository" in reference
    assert "`failed before <commit>`" in reference
    assert "`failed before <commit>`" in _flat(_CONTRACT)


def test_the_routes_ask_for_the_separate_commit_only_under_a_policy() -> None:
    """Both routes told the agent to commit the failing test before the code
    with no condition, so the reference's policy split never reached them
    (external review of PR #969)."""
    implement = _flat(_IMPLEMENT)
    assert "Commit its test failing on an assertion before the code that makes it pass, and" not in implement
    assert "where the plan's `Policy` section asks for it" in implement
    design = _flat(_DESIGN_PASSES)
    assert "and commit a failing test before the code that fixes it" not in design
    assert "where the plan's `Policy` section asks for it" in design
    checklist = design.split("## Verification", 1)[1]
    assert "committed before the fix" not in checklist


def test_no_summary_of_the_reference_drops_the_policy_condition() -> None:
    """The skill's summary of the reference still said to commit every case
    expected to fail before its code, and the reference's evidence paragraph
    and the design passes named only the commit a test "failed at", after the
    fix made the separate commit depend on the policy (code panel run 006)."""
    assert "commit a case expected to fail on the code before the change before the code" not in _flat(_SKILL)
    assert "where the repository's testing policy asks for it" in _flat(_SKILL)
    evidence = _section(_REFERENCE.read_text(), "## Record the evidence as you go")
    assert "`failed before <commit>`" in " ".join(evidence.split())
    design = _flat(_DESIGN_PASSES)
    assert "`failed at <commit>` or `failed before <commit>`" in design


_REPLAY = "replay runs at the commit's parent with the test restored from the commit"


def test_a_shared_commit_failure_is_replayed_with_the_test_restored() -> None:
    """A test that shares a commit with its code doesn't exist at that
    commit's parent, so "runs it against that commit's parent" couldn't be
    done as written, and the contract's example showed no such row (code panel
    run 006)."""
    assert _REPLAY in _flat(_REFERENCE)
    assert _REPLAY in _flat(_CONTRACT)
    assert "runs it against that commit's parent" not in _flat(_CONTRACT)
    assert "failed before 4e5f6a7" in _CONTRACT.read_text()


_LATE_CASE = "a case a refinement adds after its code is committed"


def test_a_yes_case_added_after_its_code_has_a_row_form() -> None:
    """A refinement partway through implement can add a `yes` case whose code
    is already committed. "Can't fail before" covers only kept behavior and
    supplemental cases, and `failed before <commit>` assumed the test shared
    the commit with its code, so the agent had no honest way to fill the row
    (CodeRabbit on PR #969, third pass)."""
    assert _LATE_CASE in _flat(_REFERENCE)
    assert _LATE_CASE in _flat(_CONTRACT)
    # "The commit that holds the code" named no commit when the code spans
    # several, and the first commit of that code replaced it (#988).
    assert "naming the commit that holds the code" not in _flat(_REFERENCE)
    assert "`failed before <commit>`" in _flat(_IMPLEMENT)


# The three files an implementing agent may read for a late case. The contract
# and the wrapper summarize the reference, and #988 found the policy sentence
# in the reference alone, so each rule is checked in all three.
_LATE_CASE_FILES = (_REFERENCE, _CONTRACT, _IMPLEMENT)
_MISSING_NAME_ESCALATES = {
    _REFERENCE: "escalate the case to the maintainer in its row, saying it has no failure to show",
    _CONTRACT: "A late case goes to the maintainer in two situations",
    _IMPLEMENT: "Two situations also send the case to the maintainer",
}
_OPENING = _AGENTS / "skills" / "opening-a-change" / "SKILL.md"


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_case_the_policy_cant_take_reaches_the_maintainer(path: Path) -> None:
    """A policy that asks for a separate failing commit grants no exemption
    for a case that arrives after its code. The row recorded the miss, but
    nothing put it in front of the maintainer or in the PR body, so the
    maintainer could merge without seeing it (#988, gap 1)."""
    text = _flat(path)
    assert "separate failing commit" in text
    assert "`escalated: <why>. Decides: maintainer`" in text
    assert "the case in the PR body" in text


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_replay_that_fails_on_a_missing_name_is_escalated(path: Path) -> None:
    """Replaying a late case at the commit before its code can fail on a
    missing import or fixture, which the reference already says isn't
    evidence. The agent had no row form for it, so it would either record the
    error as a failure or leave the row empty (#988, gap 2)."""
    text = _flat(path)
    assert "no failure about the behavior before <commit>" in text
    # The row form alone passed with the escalation sentence deleted (code
    # panel run 001), so each file's own escalation wording is checked too.
    assert _MISSING_NAME_ESCALATES[path] in text


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_case_names_the_first_commit_of_its_code(path: Path) -> None:
    """When the code behind a late case spans several commits, "the commit
    that holds the code" names none of them in particular. Only the first
    commit's parent has none of the code, so it is the one replay that can
    show the failure (#988, gap 3)."""
    assert "the first commit of that code" in _flat(path)


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_case_in_both_situations_gets_one_escalation(path: Path) -> None:
    """A late case can fail its replay on a missing name under a policy that
    also asks for a separate failing commit. Without a rule, an agent could
    write two escalations for one case, and the maintainer would answer the
    same case twice (walkthrough of #988's installed skill)."""
    assert "one escalation that says both" in _flat(path)


def test_the_wrapper_says_the_missing_name_row_replaces_failed_before() -> None:
    """The wrapper first says a late case records `failed before <commit>`,
    then gives the missing-name row form. Read in that order, an agent could
    record both (walkthrough of #988's installed skill)."""
    assert "`no failure about the behavior before <commit>: <error>` instead" in _flat(_IMPLEMENT)


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_case_row_carries_its_escalation_before_passes_at(path: Path) -> None:
    """The contract said the row "ends with" its escalation while its own
    example put `passes at` last, which every test row needs, and the wrapper
    never named the marker at all (code panel run 001)."""
    assert "`escalated: <why>. Decides: maintainer`, before `passes at`" in _flat(path)


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_case_adds_no_escalations_entry(path: Path) -> None:
    """#988 sent a late case's question to the plan's `Escalations`, which sits
    above `## Assessment`. The question comes after the code, so the entry
    changed the planned part, and implement's next check sent finished code
    back to `/plan-review`, the loop `implementation-evidence-below-planned-part`
    closed for the gap analysis's rows (merge of #988 into #878)."""
    text = _flat(path)
    assert "`Escalations` entry for the maintainer" not in text
    assert "`escalated as <E id>`, before `passes at`" not in text


@pytest.mark.parametrize("path", [_CONTRACT, _IMPLEMENT], ids=lambda p: p.name)
def test_a_summary_lists_every_replay_error_that_isnt_evidence(path: Path) -> None:
    """The wrapper said only "a missing name", while the reference lists an
    import, a name, a file, and a fixture. An agent reading the wrapper alone
    would record a missing fixture as a failure (code panel run 001)."""
    assert "a missing import, name, file, or fixture" in _flat(path)


def test_the_contract_sends_a_late_case_away_from_escalations() -> None:
    """The planning and implementing agents both read the contract's
    `Escalations` definition, so it says where a late case's question goes
    instead. Without the line, an agent that finds no rule for it there
    writes an entry above `## Assessment` (code panel run 001; merge of #988
    into #878)."""
    section = " ".join(_subsection(_CONTRACT.read_text(), "### Escalations").split())
    assert "late case" in section
    assert "doesn't get an entry here" in section


def test_opening_a_change_names_a_late_case_escalation_in_the_body() -> None:
    """The implement step said to name a late case's escalation in the PR
    body, but `opening-a-change` writes the body, often in a later session,
    and it never mentioned test-plan escalations (code panel run 001)."""
    assert "Name each open question the test plan and its testing review leave" in _flat(_OPENING)


def test_opening_a_change_says_where_the_test_plan_is() -> None:
    """The bullet said to read the plan's `Implementation` section without
    saying where the plan is. This repo keeps its spec folder outside the
    working tree, so an agent looking under `specs/` finds nothing, and
    nothing checks the body for the entry (code panel run 002)."""
    text = _flat(_OPENING)
    assert "Name each open question the test plan and its testing review leave" in text
    bullet = text.split("Name each open question the test plan and its testing review leave", 1)[1]
    bullet = bullet.split("- **", 1)[0]
    assert "`wfctl feature-paths`" in bullet
    assert "`Case evidence`" in bullet


def test_opening_a_change_names_every_open_question_the_plan_holds_after_code() -> None:
    """After #878 moved the gap analysis's questions out of `Escalations`, the
    plan contract sent gap questions, unwritten cases, and skipped
    walkthroughs to the PR body's `Test Details`, but `opening-a-change` read
    only a late case's `escalated:` row. A body written in a later session
    then left those questions out (code panel run 004 on #878)."""
    text = _flat(_OPENING)
    assert "Name each open question the test plan and its testing review leave" in text
    bullet = text.split("Name each open question the test plan and its testing review leave", 1)[1]
    bullet = bullet.split("- **", 1)[0]
    for form in ("`Gaps` row that says `escalated:`", "`not written:`", "walkthrough or review that wasn't run", "`escalated as <E id>`", "Validation", "Test Details"):
        assert form in bullet, form


def test_opening_a_change_names_unanswered_planning_questions() -> None:
    """An `Escalations` entry written at planning time has no case, so no
    `Case evidence` row points at it, and `Open clarifications` wasn't listed
    either, so an unanswered planning question never reached the PR body
    (code run 011, c1)."""
    marker = "Name each open question the test plan and its testing review leave"
    bullet = _flat(_OPENING).split(marker, 1)[1].split("- **", 1)[0]
    assert "An `Escalations` entry nobody has answered" in bullet
    assert "each item under `Open clarifications`" in bullet


def test_opening_a_change_names_open_testing_review_findings() -> None:
    """Design-passes says the PR body names any MAJOR or MINOR testing-review
    finding left open, but `opening-a-change` writes the body and never read
    `testing-review.md`, so the promise had no writer (code panel run 006 on
    #878)."""
    marker = "Name each open question the test plan and its testing review leave"
    text = _flat(_OPENING)
    assert marker in text
    bullet = text.split(marker, 1)[1].split("- **", 1)[0]
    assert "`testing-review.md`" in bullet
    assert "unless a person has already answered it" not in bullet
    # Most findings carry no `Decides` field (report-format.md rule 3).
    assert "where its `Decides` field names one" in bullet


def test_the_contract_lets_an_unstated_outcome_go_above_the_cut() -> None:
    """The contract's rule kept every row below `## Assessment`, while the
    reference, the implement wrapper, and the design passes send a case that
    needs an outcome no source states to `Escalations`, which counts as a
    refinement. An agent following the contract carried on where one
    following the reference went back to the testing review (code panel run
    005 on #878)."""
    contract = _flat(_CONTRACT)
    assert "an `Escalations` entry for an outcome no source states, and a change to an obligation's `Level`" in contract


@pytest.mark.parametrize("path", [_CONTRACT, _REFERENCE], ids=lambda p: p.name)
def test_a_refinement_before_code_names_both_routes(path: Path) -> None:
    """Both files serve the spec and no-spec routes, and they sent a
    refinement found before code back to `/plan-review`, which the no-spec
    route doesn't have. There, step 5 of the design passes has the testing
    reviewer reassess (code panel run 006 on #878)."""
    assert "on the no-spec route the testing reviewer reassesses it" in _flat(path)


def test_a_level_change_edits_the_obligation_and_explains_in_case_evidence() -> None:
    """The reference said to give the reason for a level change "in its row"
    without naming the row, and the first fix pointed at a `Level` cell
    `Cases` doesn't have. `Level` is the obligation's, so the change is made
    in `Obligations`, above the cut, and the reason goes in the case's
    `Case evidence` row (code panel runs 005 and 006 on #878)."""
    text = _flat(_REFERENCE)
    # `Level` is a column of `Obligations`, not `Cases` (code panel run 006).
    assert "change its obligation's `Level` in `Obligations`" in text
    assert "change its `Level` in `Cases`" not in text


def test_the_wrapper_names_which_entry_goes_above_the_cut() -> None:
    """The wrapper said "an escalation ... is written above the cut" eight
    lines after saying a late case's escalation never becomes an
    `Escalations` entry, so the sentence read as covering both (code panel
    run 004 on #878)."""
    assert "An `Escalations` entry for an outcome no source states, or a level change" in _flat(_IMPLEMENT)


def test_design_passes_names_the_level_edit_above_the_cut() -> None:
    """Step 5 still called "the reason a case moved level" an edit above
    `Assessment` after the reference moved that reason into `Case evidence`,
    below the cut. The edit above it is the obligation's `Level` (code panel
    run 007 on #878)."""
    step = " ".join(_subsection(_DESIGN_PASSES.read_text(), "### 5. Refactor").split())
    assert "a change to an obligation's `Level`" in step
    assert "the reason a case moved level" not in step


def test_the_contract_allows_the_level_edit_for_a_late_case_too() -> None:
    """The contract allowed the two edits above the cut only "before its
    code", while the reference applies the level rule to every case. A late
    case whose obligation's level couldn't show the behavior had no allowed
    move (code panel run 007 on #878)."""
    contract = _flat(_CONTRACT)
    assert "two edits made while writing a case:" in contract
    assert "two edits made while writing a case before its code" not in contract


def test_a_case_evidence_row_can_carry_the_level_reason() -> None:
    """The post-code reviewer reads the contract's `Case evidence` rules, which
    never said a row can hold the reason its obligation's `Level` changed, so
    it wouldn't look for one (code panel run 007 on #878)."""
    assert "gives the reason its obligation's `Level` changed" in _flat(_CONTRACT)


def test_the_reference_says_what_to_do_with_a_case_the_new_level_cant_show() -> None:
    """The reference told the agent to check that every case under the
    obligation can be written at the new level, and stopped there (code panel
    run 007 on #878)."""
    assert "give it its own obligation at the level it needs" in _flat(_REFERENCE)


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_both_late_case_situations_reach_the_pr_body(path: Path) -> None:
    """Only the policy situation named its escalation in the PR body, while
    `opening-a-change` names every late case's escalation, so the two
    disagreed about a replay that failed on a missing name (code panel run
    002)."""
    text = _flat(path)
    assert "In either situation" in text
    assert "the case in the PR body" in text


@pytest.mark.parametrize(
    ("path", "phrase"),
    [
        (_SKILL, "except a file the change will edit, `plan-review.md`, and `testing-review.md`"),
        (_CONTRACT, "`plan-review.md` and `testing-review.md` get no row either"),
    ],
    ids=["skill", "contract"],
)
def test_testing_review_md_gets_no_inputs_row(path: Path, phrase: str) -> None:
    """The planner reads `testing-review.md` on a refinement, and the reviewer
    rewrites it on every run, so a row for it mismatched after the next review
    and sent a finished change back to `/test-planning` (CodeRabbit on PR
    #1030)."""
    assert phrase in _flat(path)


def test_the_full_example_names_who_decides_a_walkthrough_that_did_not_run() -> None:
    """The contract asks a walkthrough that wasn't run to say who decides, and
    the full example's C15 row named no one, so an agent copying it left the
    question with no owner (code run 008, c3)."""
    example = (_EXAMPLES / "cross-boundary-feature.md").read_text()
    row = next(line for line in example.splitlines() if line.startswith("| C15 |") and "not run" in line)
    assert "Decides:" in row


def test_a_later_gap_analysis_keeps_the_open_gap_rows() -> None:
    """A later fix reruns the analysis over its own lines, and the contract
    said to replace the `Gaps` table when that run found none, which dropped
    an earlier open question (CodeRabbit on PR #1030)."""
    assert "A later analysis, such as one after a fix or in a later wave, keeps every row already there" in _flat(_CONTRACT)


@pytest.mark.parametrize("example", ["localized-bug.md", "cross-boundary-feature.md"])
def test_an_examples_completion_criteria_let_only_the_maintainer_defer_a_question(example: str) -> None:
    """Every escalation in these examples reads `Decides: maintainer`, but
    their completion criteria let any person defer one to an issue. An agent
    copying the example would close a question on a deferral from someone
    the plan never named (CodeRabbit on PR #1030)."""
    criteria = " ".join(_section((_EXAMPLES / example).read_text(), "## Completion criteria").split())
    assert "or a person defers" not in criteria
    assert "or the maintainer, who decides" in criteria


# --- A refinement fixes only the findings its caller names (#1065 item 3) ----


def _step_2() -> str:
    return " ".join(_subsection(_SKILL.read_text(), "## Steps").split())


def test_a_refinement_fixes_only_the_findings_named_by_id() -> None:
    """Plan review passed `/test-planning` its open BLOCKERs, and step 2 read
    every open finding that cited the test plan, MAJOR and MINOR included, so
    the next review had to assess changes nobody asked for (#1065 item 3).
    The step finds the report from the ID's prefix rather than from a list of
    callers, so no caller's rule is written twice."""
    step = _step_2()
    assert "When a step runs this skill to fix review findings, it names them by ID" in step
    assert (
        "A `PR` ID is a finding in `FEATURE_DIR/plan-review.md`, and a `TR` ID is "
        "a finding in `FEATURE_DIR/testing-review.md`" in step
    )
    assert "don't change the plan for a finding the step didn't name, whatever its priority" in step
    assert "read each open finding in `FEATURE_DIR/plan-review.md`" not in step
    assert "read each open finding in `FEATURE_DIR/testing-review.md`" not in step


def test_the_when_to_run_list_says_step_5_names_its_blockers() -> None:
    """Item 2 of the list said step 5 runs the skill "with the testing review's
    findings", which reads as every finding, while step 2 now fixes only the
    named ones (TR-006 on #1065)."""
    when = " ".join(_section(_SKILL.read_text(), "## When to run it").split())
    assert "with the testing review's findings" not in when
    assert "with the IDs of the open BLOCKERs" in when


def test_a_refinement_with_nothing_named_fixes_nothing() -> None:
    """A changed input with no BLOCKER open sends `/test-planning` no finding.
    Read as "fix everything", that silence brings back the defect the change
    removes (FR-003)."""
    assert "When the step names no finding, fix none, and still refine the plan for any input that changed" in _step_2()


def test_a_named_fix_may_change_text_another_finding_cites() -> None:
    """A BLOCKER fix can need the same line a MAJOR cites. Without this
    sentence an agent could leave the BLOCKER half-fixed to keep the MAJOR's
    text unchanged (FR-004)."""
    assert "A fix may change text that an unnamed finding also cites, as far as the named finding needs" in _step_2()


def test_a_named_id_that_is_not_open_fixes_nothing_in_its_place() -> None:
    """A step can name a finding a later review already marked fixed. Falling
    back to every open finding would reopen the defect by a longer route
    (FR-010)."""
    assert "When a named ID isn't open in the report, say so in your output and fix nothing in its place" in _step_2()


def test_the_escalated_post_code_run_keeps_its_one_obligation_scope() -> None:
    """The escalated post-code run was already scoped to one obligation. The
    rewrite of step 2 sits beside it and mustn't widen it (FR-009)."""
    assert "set the named obligation's disposition to `escalated`" in _step_2()
    assert "and change nothing else" in _step_2()


def test_the_contract_says_findings_reach_the_plan_only_when_named() -> None:
    """The contract said the open findings reach the plan when a review step
    runs the skill, which reads as all of them (FR-008)."""
    contract = _flat(_CONTRACT)
    assert "The findings they hold reach the plan only when a step that runs this skill names them by ID, and the skill fixes only those" in contract
    assert "reach the plan when `/plan-review` or step 4 or step 5" not in contract


@pytest.mark.parametrize("heading", ["### Escalations", "### Open clarifications"])
def test_the_contract_points_to_the_security_rule(heading: str) -> None:
    """C21. The test plan is pushed, and the rule for a security finding is in
    `/plan-review`. An agent that reads only the contract would write the
    weakness into an entry or an answer. The section has to exist under that
    name, since a renamed one leaves the pointer naming nothing (#1190)."""
    rule = "What a security finding puts in the plan files"
    section = " ".join(_subsection(_CONTRACT.read_text(), heading).split())
    command = (_AGENTS / "commands" / "plan-review.md").read_text()

    assert f'"{rule}" in the `/plan-review` command' in section
    assert f"### {rule}\n" in command


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_a_late_replay_tries_a_fault_run_before_it_escalates(path: Path) -> None:
    """On #1183, an agent whose replay stopped on a missing import escalated at
    once, though the repository had a fault command that would have shown the
    failure. Each file said to escalate before any of them named the command."""
    text = _flat(path)
    start = text.index("If the replay fails on a missing import")
    fault = text.find("`wfctl fault run`", start)
    assert 0 <= fault < text.index("no failure about the behavior before <commit>", start)
    assert "why neither way worked" in text[fault:]


@pytest.mark.parametrize("path", _LATE_CASE_FILES, ids=lambda p: p.name)
def test_showing_a_late_failure_does_not_grant_the_test_order_exception(path: Path) -> None:
    """A fault run shows that the test can fail. It doesn't make the test come
    first, so a policy that asks for a failing commit still needs the
    maintainer's exception."""
    assert "even after `wfctl fault run` shows the failure" in _flat(path)
