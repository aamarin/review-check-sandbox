"""Every skill that has to notice a changed issue runs `wfctl scope check`.

`tests/test_scope.py` covers the command. What these tests check is that each
caller names it, points to the one page that says how to settle a change, and
may run the commands that page uses (#1183). Whether an agent then stops and
asks is checked by walkthroughs on the installed skills.
"""
from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest

from wfctl.arch import _records as _arch

# Resolved through `files("wfctl")`, since conftest's autouse `bundle` fixture
# repoints the install bundle at a fake tree and this file reads the real one.
_AGENTS = Path(str(files("wfctl"))) / "agents"
_CORE_DIR = _AGENTS / "skills" / "resolving-engineering-findings"
_SETTLING = "references/agreed-scope.md"
_SETTLING_PATH = f".agents/skills/resolving-engineering-findings/{_SETTLING}"
_GRANTS = (
    "Bash(wfctl scope check*)",
    "Bash(wfctl scope save*)",
    "Bash(wfctl scope record*)",
    "Bash(wfctl ask*)",
    # The settling page has the agent read the whole issue before it saves one.
    "Bash(wfctl issue view*)",
    "Bash(wfctl issue content*)",
)

_CORE = "skills/resolving-engineering-findings/SKILL.md"
_ORCHESTRATE = "skills/speckit-orchestrate/SKILL.md"
_TEST_PLANNING = "skills/test-planning/SKILL.md"
_CONTRACT = "skills/test-planning/references/plan-contract.md"
_CLARIFY = "commands/speckit.clarify.md"
_ASKING_PATH = ".agents/skills/start-session/references/asking-the-user.md"

_CALLERS = [
    _CORE,
    _TEST_PLANNING,
    "commands/speckit.analyze.md",
    "commands/speckit.implement.md",
    "skills/design-passes/SKILL.md",
]


def _text(name: str) -> str:
    return (_AGENTS / name).read_text()


def _prose(text: str) -> str:
    """Whitespace collapsed, so a rewrap can't fail an unchanged instruction."""
    return " ".join(text.split())


@pytest.mark.parametrize("caller", _CALLERS)
def test_each_caller_runs_the_check_and_points_to_how_to_settle(caller: str) -> None:
    """On #1039, a new criterion sat unnoticed for 22 minutes because no step
    compared the issue with what the branch had agreed to."""
    text = _prose(_text(caller))
    assert "`wfctl scope check`" in text
    assert (_SETTLING if caller == _CORE else _SETTLING_PATH) in text


def test_orchestrate_settles_a_scope_line_before_the_next_step() -> None:
    """`wfctl resume` prints the change between steps, which is what covers the
    steps that run no check of their own, such as `/plan-review`. Running
    `resume` again to confirm would count toward a stall, so the step confirms
    with the check instead."""
    text = _text(_ORCHESTRATE)
    step_3 = _prose(text[text.index("3. Run `wfctl resume`"):text.index("4. Run `wfctl status --json`")])
    assert "`scope:` line" in step_3
    assert _SETTLING_PATH in step_3
    assert "`wfctl scope check`" in step_3
    assert "Don't run `wfctl resume` again" in step_3


def test_clarify_records_an_answer_that_changes_a_requirement() -> None:
    """A clarify answer can add a requirement the issue doesn't have. Written
    only in the spec, it would never reach the scope the branch agreed to, and
    `amended` refuses while the issue still matches that scope."""
    text = _prose(_text(_CLARIFY))
    assert (
        "If the maintainer's answer adds or changes a requirement in the issue, record it "
        "as a scope amendment (using `wfctl scope record amended`)."
    ) in text
    assert "The issue has to hold the change first" in text
    # An amendment takes in the whole issue, so the page's checks come first.
    assert "Before you record it, follow `" + _SETTLING_PATH in text


def test_design_passes_settles_a_branch_with_no_saved_scope() -> None:
    """It left the save to step 4, which skips `/test-planning` when the plan is
    already reviewed, so the branch reached its code with nothing saved."""
    text = _prose(_text("skills/design-passes/SKILL.md"))
    assert "when no scope is recorded" in text
    assert "which saves it" not in text


def test_a_revise_run_may_write_the_scope_files() -> None:
    """The findings skill it reads can save or record a scope, and the list of
    what the run may write forbade it."""
    text = _prose(_text("commands/plan-review.md"))
    allowed = text.split("This run may write these, and nothing else:")[1].split("Reading an input")[0]
    assert "`wfctl scope`" in allowed


def test_the_page_ties_a_save_to_the_text_that_was_read() -> None:
    """The id has to come before the read. Taken after it, the id could belong to
    a text nobody looked at."""
    page = _text(f"skills/resolving-engineering-findings/{_SETTLING}")
    section = _prose(page.split("## Before you save the issue's text")[1].split("\n## ")[0])
    assert "run `wfctl scope check` first" in section
    assert "`wfctl scope save --issue-text <id>`" in section


def test_asking_about_a_scope_change_uses_the_shared_rules() -> None:
    """The page says when a scope change goes to the maintainer, and #1181's
    rules say how to ask. Without the link, an agent asks without them."""
    page = _text(f"skills/resolving-engineering-findings/{_SETTLING}")
    section = page.split("## Ask about anything else")[1].split("\n## ")[0]
    assert _ASKING_PATH in section


@pytest.mark.parametrize(
    "path",
    [
        *_CALLERS,
        _ORCHESTRATE,
        "commands/plan-review.md",
        "commands/pre-open.md",
        "commands/speckit.orchestrate.md",
        "commands/test-planning.md",
        _CLARIFY,
    ],
)
def test_each_caller_may_run_what_settling_a_change_needs(path: str) -> None:
    """Any of them can meet a branch with nothing saved, or an edit to record. An
    unattended run stops at the first command its caller doesn't grant (P7)."""
    grants = _arch._frontmatter(_text(path)).get("allowed-tools", "")
    for grant in _GRANTS:
        assert grant in grants, f"{path}: {grant}"


def test_test_planning_saves_the_scope_and_lists_it_as_the_input() -> None:
    """With the live issue as the input, a typo fix makes a reviewed plan stale.
    The saved scope changes only when the maintainer amends it."""
    assert "`wfctl scope save`" in _prose(_text(_TEST_PLANNING))
    contract = _text(_CONTRACT)
    example = contract[contract.index("### Inputs"):contract.index("### Policy")].split("```")[1]
    assert "| agreed-scope.md |" in example
    assert "issue #" not in example


def test_the_contract_still_reads_a_plan_that_lists_the_issue() -> None:
    """Plans written before `wfctl scope` list the issue. Dropping how to hash
    that row would send every one of them back to review after an upgrade."""
    contract = _prose(_text(_CONTRACT))
    assert "`issue #<n>`" in contract
    assert "`wfctl issue content <n> | git hash-object --stdin`" in contract


def test_the_settling_page_says_the_saved_issue_text_is_pushed() -> None:
    """`wfctl store specs` pushes the saved copy. An issue can describe an unfixed
    weakness in a tracker fewer people can read than the spec store, and nothing
    told the agent to look before saving it."""
    page = _text(f"skills/resolving-engineering-findings/{_SETTLING}")
    heading = "## Before you save the issue's text"
    assert heading in page
    section = _prose(page.split(heading)[1].split("\n## ")[0])
    assert "`wfctl store specs` pushes" in section
    assert "security weakness that isn't fixed yet" in section
    assert "`file_security_findings`" in section
    assert "ask the maintainer before you save it" in section
    # An editorial record keeps the old agreed copy, so it would keep the secret.
    assert "never as editorial" in section


def test_recording_a_decision_looks_at_the_issue_first_too() -> None:
    """`wfctl scope record` copies the issue into `judged-scope.md` for every
    outcome. The page warned only about `scope save`, so a token pasted into the
    issue later was still pushed."""
    page = _text(f"skills/resolving-engineering-findings/{_SETTLING}")
    section = _prose(page.split("## Before you save the issue's text")[1].split("\n## ")[0])
    assert "`wfctl scope record`" in section
    assert "`judged-scope.md`" in section
    changed = next(line for line in page.splitlines() if line.startswith("| The issue changed |"))
    assert "\"Before you save the issue's text\"" in changed


@pytest.mark.parametrize("text", ["settling page", "docs/reference.md"])
def test_private_data_is_removed_from_the_file_that_holds_it(text: str) -> None:
    """Choosing by the issue's state failed twice. `record amended` refuses once
    the issue matches again, and after a decline it takes the declined
    requirement into the scope. `tests/test_scope.py` runs these steps."""
    if text == "settling page":
        prose = _prose(_text(f"skills/resolving-engineering-findings/{_SETTLING}"))
    else:
        prose = _prose((Path(__file__).parent.parent / text).read_text())
    assert "Delete `judged-scope.md`" in prose
    assert "Only if `agreed-scope.md` also holds" in prose
    assert prose.index("Delete `judged-scope.md`") < prose.index("Only if `agreed-scope.md`")


def test_the_page_says_every_decided_text_stays_with_the_maintainer() -> None:
    """`scope record editorial` refuses a text the maintainer amended or agreed
    to as well as one they declined, and the page named only the last."""
    page = _prose(_text(f"skills/resolving-engineering-findings/{_SETTLING}"))
    assert "An editorial edit can't replace a text the maintainer already decided" in page


@pytest.mark.parametrize("path", [_TEST_PLANNING, "skills/pre-open/SKILL.md"])
def test_each_step_that_saves_the_scope_looks_at_the_issue_first(path: str) -> None:
    """The settling page opens only for a change, so a step that saves has to
    name the section itself."""
    text = _prose(_text(path))
    heading = '"Before you save the issue\'s text"'
    assert heading in text
    assert text.index(heading) < text.index("run `wfctl scope save`")


def test_step_six_covers_the_saved_issue_text() -> None:
    """Step 6 names the only files that may hold an unfixed security case. Saving
    an issue writes one without going through that step."""
    step = _prose(_text(_CORE).split("\n## 6. ")[1].split("\n## ")[0])
    assert "`agreed-scope.md`" in step
