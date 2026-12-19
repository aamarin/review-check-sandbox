"""Tests for the pre-open step (`wfctl/evidence/_pre_open.py`).

The step runs the checks that need the final branch, records what they found
in `pre-open.json`, and reads that file back to decide whether the step is done
(`docs/architecture/pre-open-is-pipeline-step.md`).
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from tests import test_coverage, test_review_gate, test_scope
from tests.test_record_gate import governed_record, own_context_exception, record
from tests.test_review_gate import Guard, Repos, git
from tests.conftest import BRANCH_ID
from wfctl.cli import app
from wfctl.core import resolve_agent_dir
from wfctl.evidence._pre_open import _Git
from wfctl.evidence import CHECKS, Problem, assess, grant_auto_approve, load_result, write_result


PROBLEM = Problem("record-unaccepted", "person", "owns-a-thing", ("owns-a-thing (proposed)",))
RESULT = {
    "sha": "a" * 40,
    "dirty": False,
    "at": "2026-11-30T14:02:11Z",
    "checks": ["record-contradiction", "record-unaccepted"],
    "problems": [{**PROBLEM._asdict(), "lines": list(PROBLEM.lines)}],
}


# --- the result file ---------------------------------------------------------


def test_a_problem_carries_its_check_kind_subject_and_lines() -> None:
    """`check-body` looks for the subject in the PR body and the command prints
    the lines, so both have to travel with the problem rather than be rebuilt
    from the check's name."""
    assert Problem._fields == ("check", "kind", "subject", "lines")


@pytest.mark.parametrize("result", [
    RESULT,
    {**RESULT, "checks": [], "problems": [], "error": "git diff failed: bad revision"},
], ids=["problems", "error"])
def test_a_written_result_reads_back_unchanged(tmp_path: Path, result: dict) -> None:
    """A failed run writes its error into the same file, so a stale "done" from
    an earlier run at the same HEAD can't stand beside it."""
    write_result(tmp_path, result)

    assert load_result(tmp_path) == result


@pytest.mark.parametrize("text", [
    None,
    "{not json",
    "[]",
    *(json.dumps({k: v for k, v in RESULT.items() if k != missing})
      for missing in ("sha", "dirty", "at", "checks", "problems")),
], ids=["missing", "invalid", "not-a-dict", "no-sha", "no-dirty", "no-at", "no-checks", "no-problems"])
def test_a_result_that_cannot_be_read_reads_as_none(tmp_path: Path, text: str | None) -> None:
    """A result whose provenance can't be read is treated as no result, so the
    step asks for a run rather than trusting half a record."""
    if text is not None:
        (tmp_path / "pre-open.json").write_text(text)

    assert load_result(tmp_path) is None


def test_a_result_that_is_not_utf8_reads_as_none(tmp_path: Path) -> None:
    """Decoding raised `UnicodeDecodeError`, which the loader didn't catch, so
    a corrupt file took `wfctl status` and `check-body` down with a traceback
    instead of asking for a run (CodeRabbit on #908)."""
    (tmp_path / "pre-open.json").write_bytes(b'{"sha": "\xff\xfe"}')

    assert load_result(tmp_path) is None


@pytest.mark.parametrize("field, value", [
    ("sha", 7),
    ("dirty", "no"),
    ("checks", "record-unaccepted"),
    ("problems", "oops"),
    ("problems", ["oops"]),
    ("problems", [{"check": "x", "kind": "fix", "subject": "y"}]),
    ("problems", [{"check": "x", "kind": "maybe", "subject": "y", "lines": []}]),
    ("error", 3),
])
def test_a_result_with_a_field_of_the_wrong_type_reads_as_none(
    tmp_path: Path, field: str, value: object,
) -> None:
    """The agent can write the state dir by hand, and a hand-edited result
    crashed `assess()`, taking `wfctl status` and `check-body` down with it
    instead of asking for a run (security review, s2)."""
    (tmp_path / "pre-open.json").write_text(json.dumps({**RESULT, field: value}))

    assert load_result(tmp_path) is None


# --- assess(): the step's state from the result ------------------------------

SHA = "e4f5a6b" + "0" * 33
SHIPPED = ("record-contradiction", "record-unlogged-edit", "record-unaccepted")


def _result(*problems: Problem, **fields: object) -> dict:
    return {
        "sha": SHA, "dirty": False, "at": "2026-11-30T14:02:11Z", "checks": list(SHIPPED),
        "problems": [{**p._asdict(), "lines": list(p.lines)} for p in problems],
        **fields,
    }


FIX = Problem("record-contradiction", "fix", "owns-a-thing", ("…", "rm /x"))


def test_no_result_asks_for_a_run() -> None:
    assert assess(None, SHA, False, SHIPPED, False) == ("in_progress", None, "not run on e4f5a6b")


def test_a_clean_result_at_head_is_done() -> None:
    assert assess(_result(), SHA, False, SHIPPED, False) == ("done", None, None)


def test_a_problem_for_a_person_under_auto_approve_leaves_the_step_done() -> None:
    """An unattended run lists the problem in the PR body, where the user
    reviews it anyway, rather than stopping on a check that can't loop."""
    assert assess(_result(PROBLEM), SHA, False, SHIPPED, True) == (
        "done", None, "1 for the PR body",
    )


def test_a_run_that_could_not_finish_blocks_with_its_error() -> None:
    """A reason blocks the step, since re-running the checks won't fix a git
    failure, and an earlier clean result at the same HEAD can't stand."""
    result = _result(checks=[], error="git diff failed: bad revision")

    assert assess(result, SHA, False, SHIPPED, True) == (
        "in_progress", "the pre-open checks couldn't finish: git diff failed: bad revision", None,
    )


def test_a_problem_to_fix_keeps_the_step_automatic() -> None:
    """No reason, so an unattended run goes back to `/pre-open` and fixes it."""
    assert assess(_result(FIX), SHA, False, SHIPPED, True) == (
        "in_progress", None, "1 to fix: owns-a-thing",
    )


# --- `wfctl pre-open` on a real branch ---------------------------------------
#
# The repository `test_review_gate.py` builds: a bare `origin`, a `main`
# checkout, and a worktree on `604-x` one commit past `main`.

repos = test_review_gate.repos
guard = test_review_gate.guard
runner = CliRunner()


@pytest.fixture
def branch(repos: Repos, monkeypatch: pytest.MonkeyPatch) -> Repos:
    """The `604-x` worktree as the current directory, with one spec root every
    checkout reads, and colour off since the tests assert on output."""
    root = repos.tmp / "specs"
    root.mkdir()
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repos.feature)
    return repos


def _state(repos: Repos) -> Path:
    return resolve_agent_dir(repos.feature, "604-x")


def _head(repos: Repos) -> str:
    return git(repos.feature, "rev-parse", "HEAD")


def _pre_open() -> tuple[int, str]:
    result = runner.invoke(app, ["pre-open"])
    return result.exit_code, result.output


def test_a_proposed_record_under_auto_approve_goes_in_the_pr_body(branch: Repos) -> None:
    """User Story 1. An unattended run can't settle a record nobody accepted,
    so the step lists it for the PR body and finishes instead of stopping."""
    record(branch.feature, "owns-a-thing", "proposed")
    grant_auto_approve(_state(branch), True, BRANCH_ID)

    code, out = _pre_open()

    assert code == 0, out
    assert out == (
        "⚠ needs a person\n"
        "  owns-a-thing (proposed)\n"
        "  auto-approve is on, so this goes in the PR body\n"
        f"1 problem at {_head(branch)[:7]}, recorded\n"
    )
    result = load_result(_state(branch))
    assert result is not None
    assert result["checks"] == [
        "record-contradiction", "record-unlogged-edit", "record-unaccepted",
        "import-rules", "import-approval", "agreed-scope", "acceptance-coverage",
        "stale-walkthrough",
    ]
    assert result["sha"] == _head(branch)
    assert [p["subject"] for p in result["problems"]] == ["owns-a-thing"]


def test_an_unlogged_edit_is_recorded_as_the_guard_prints_it(branch: Repos) -> None:
    """C14, SC-003. The step and the guard run the same check, so a branch the
    guard refuses for an unlogged edit records the same problem, under its own
    name, with the record's slug as the subject `check-body` looks for."""
    from tests.test_record_gate import edited, on_branch, on_trunk
    from wfctl import _record_gate, _review_gate

    on_trunk(branch)
    on_branch(branch, edited())

    code, out = _pre_open()

    assert code == 1, out
    result = load_result(_state(branch))
    assert result is not None
    assert [(p["check"], p["kind"], p["subject"]) for p in result["problems"]] == [
        ("record-unlogged-edit", "fix", "install-modes"),
    ]
    session = _review_gate._Session.open(str(branch.feature))
    refusal = _record_gate.refusal(
        session, "604-x", _head(branch), "refs/remotes/origin/main",
    )
    assert refusal is not None
    assert refusal.splitlines()[0] == "✗ " + result["problems"][0]["lines"][0]


def test_a_clean_branch_records_that_nothing_was_found(branch: Repos) -> None:
    code, out = _pre_open()

    assert (code, out) == (0, f"✓ pre-open: nothing found at {_head(branch)[:7]}, recorded\n")


def test_a_run_on_a_dirty_tree_says_it_reads_stale_and_exits_1(branch: Repos) -> None:
    """A green line on a dirty tree sent an agent that reported it straight
    back to `/pre-open`, since the step reads that result as stale (code
    review, c1 and c2)."""
    (branch.feature / "scratch.txt").write_text("not committed\n")

    code, out = _pre_open()

    assert code == 1
    assert out == (
        f"⚠ pre-open: nothing found at {_head(branch)[:7]}, but the tree has uncommitted "
        "changes, so the step reads this result as stale; commit and run it again\n"
    )


def test_a_dirty_tree_with_a_problem_for_a_person_exits_1_under_auto_approve(
    branch: Repos,
) -> None:
    """A problem for a person exits 0 under auto-approve, so without the dirty
    check the run reported success on a result the step reads as stale. No test
    failed when that check was removed (code review round 2, c2)."""
    record(branch.feature, "owns-a-thing", "proposed")
    grant_auto_approve(_state(branch), True, BRANCH_ID)
    (branch.feature / "scratch.txt").write_text("not committed\n")

    code, out = _pre_open()

    assert code == 1
    assert out == (
        "⚠ needs a person\n"
        "  owns-a-thing (proposed)\n"
        "  auto-approve is on, so this goes in the PR body\n"
        f"1 problem at {_head(branch)[:7]}, recorded\n"
        "⚠ the tree has uncommitted changes, so the step reads this result as stale; "
        "commit and run it again\n"
    )


def test_a_check_that_cannot_finish_records_its_error(
    branch: Repos, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The error goes in the result too, so an earlier clean result at the same
    HEAD can't leave the step done (PR-004)."""
    from wfctl.evidence import _pre_open as module

    def broken(*_: object) -> list[Problem]:
        raise RuntimeError("git diff failed: bad revision")

    monkeypatch.setattr(module, "CHECKS", (("record-contradiction", broken),), raising=False)

    code, out = _pre_open()

    assert (code, out) == (1, "✗ the pre-open checks couldn't finish: git diff failed: bad revision\n")
    result = load_result(_state(branch))
    assert result is not None
    assert result["error"] == "git diff failed: bad revision"
    assert result["checks"] == [] and result["problems"] == []


# --- `wfctl check-body` reads the pre-open result ----------------------------


def _check_body(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "body.md"
    path.write_text(body)
    result = runner.invoke(app, ["check-body", str(path)])
    return [line for line in result.output.splitlines() if "pre-open" in line]


def test_check_body_asks_for_a_record_that_needs_a_person(branch: Repos) -> None:
    """FR-012. Under auto-approve the PR body is where the user meets the
    record, so a body that leaves it out loses the only place it's shown."""
    record(branch.feature, "owns-a-thing", "proposed")
    grant_auto_approve(_state(branch), True, BRANCH_ID)
    _pre_open()

    assert _check_body(branch.tmp, "## Summary\n\nA change.\n") == [
        "⚠ pre-open: the body doesn't mention owns-a-thing, which needs a person",
    ]
    assert _check_body(branch.tmp, "## Summary\n\nowns-a-thing waits on you.\n") == []


def test_check_body_asks_for_a_run_when_there_is_no_result(branch: Repos) -> None:
    assert _check_body(branch.tmp, "## Summary\n") == [
        f"⚠ pre-open: not run on {_head(branch)[:7]} — run `wfctl pre-open`",
    ]


def test_check_body_reads_a_result_at_an_older_commit_as_stale(branch: Repos) -> None:
    """FR-013. A commit after the run is code the checks never read."""
    checked = _head(branch)
    _pre_open()
    test_review_gate.commit(branch.feature, "later.txt")

    assert _check_body(branch.tmp, "## Summary\n") == [
        f"⚠ pre-open: stale — checked at {checked[:7]}, HEAD is {_head(branch)[:7]} "
        "— run `wfctl pre-open`",
    ]


def test_check_body_asks_for_a_fix_before_a_run_when_a_problem_is_to_fix(branch: Repos) -> None:
    """A run with nothing fixed finds the same problem again, so `check-body`
    said "run `wfctl pre-open`" to an author whose next run would change
    nothing (code review, c2)."""
    own_context_exception(branch.tmp / "specs", "604-x", "session-continuity")
    governed_record(branch.feature, "owns-a-thing", "session-continuity")
    _pre_open()

    assert _check_body(branch.tmp, "## Summary\n") == [
        "⚠ pre-open: 1 to fix: owns-a-thing — do what `wfctl pre-open` printed for each, "
        "then run it again",
    ]


def test_check_body_reports_a_check_that_could_not_finish_without_asking_for_a_run(
    branch: Repos, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error at HEAD is the one result the step blocks on with a reason,
    since running again rarely clears it, so `check-body` passes the reason on
    rather than send the author back to the same failure (code review, c1)."""
    from wfctl.evidence import _pre_open as module

    def broken(*_: object) -> list[Problem]:
        raise RuntimeError("git diff failed: bad revision")

    shipped = module.CHECKS
    monkeypatch.setattr(module, "CHECKS", (("record-contradiction", broken),), raising=False)
    _pre_open()
    monkeypatch.setattr(module, "CHECKS", shipped)

    assert _check_body(branch.tmp, "## Summary\n") == [
        "⚠ pre-open: the pre-open checks couldn't finish: git diff failed: bad revision",
    ]


# --- User Story 2: every problem is listed together --------------------------


def test_one_run_lists_a_contradiction_and_an_unaccepted_record(branch: Repos) -> None:
    """User Story 2. The guard stopped at the first problem, so an agent that
    fixed the contradiction met the proposed record on its next try. One run
    names both, the one the agent fixes first."""
    exception = own_context_exception(branch.tmp / "specs", "604-x", "session-continuity")
    governed_record(branch.feature, "owns-a-thing", "session-continuity")
    governed_record(branch.feature, "owns-another", "attention", status="proposed")

    code, out = _pre_open()

    assert code == 1
    assert out == (
        "✗ to fix\n"
        "  604-x touches docs/architecture/owns-a-thing.md, which governs "
        "session-continuity, but its spec folder says session-continuity needs no new "
        "boundary.\n"
        "  The record answers that context, so delete the exception:\n"
        f"  rm {shlex.quote(str(exception))}\n"
        "⚠ needs a person\n"
        "  owns-another (proposed)\n"
        "  ask the user about each one\n"
        "  ask the user before opening the PR\n"
        f"2 problems at {_head(branch)[:7]}, recorded\n"
    )

    exception.unlink()
    code, out = _pre_open()

    assert code == 1
    assert "✗ to fix" not in out
    assert "  owns-another (proposed)\n" in out


# --- User Story 3: an attended run stops for the user ------------------------

NO_SPEC = "No behavior change: copy only. No significant design decision. No ownership change."


def _reviewed(repos: Repos) -> None:
    """A no-spec branch whose review groups all reviewed HEAD, so `status`
    reaches the pre-open row with no spec artifacts to stage."""
    assert runner.invoke(app, ["spec", "none", "--reason", NO_SPEC]).exit_code == 0
    repos.complete(repos.feature, "604-x")


def _row() -> dict:
    result = runner.invoke(app, ["status", "--json"])
    assert result.exit_code == 0, result.output
    return next(s for s in json.loads(result.output)["steps"] if s["name"] == "pre-open")


def test_attended_a_problem_for_a_person_blocks_with_a_reason() -> None:
    """A reason blocks the step, so an attended run stops for the user instead
    of opening a PR around a record nobody ruled on."""
    assert assess(_result(PROBLEM), SHA, False, SHIPPED, False) == (
        "in_progress", "waiting on you: owns-a-thing", None,
    )


def test_attended_the_command_exits_1_and_asks_the_user(branch: Repos) -> None:
    record(branch.feature, "owns-a-thing", "proposed")

    code, out = _pre_open()

    assert code == 1
    assert out.splitlines()[-2] == "  ask the user before opening the PR"


def test_attended_the_mode_is_read_when_the_step_is_read(branch: Repos) -> None:
    """The result doesn't store the mode's answer, so turning auto-approve off
    after the run makes the step stop again with nothing to re-run."""
    record(branch.feature, "owns-a-thing", "proposed")
    _reviewed(branch)
    _pre_open()
    state = _state(branch)

    grant_auto_approve(state, False, None)
    blocked = _row()
    grant_auto_approve(state, True, BRANCH_ID)
    done = _row()
    grant_auto_approve(state, False, None)
    again = _row()

    assert (blocked["state"], blocked["reason"]) == ("in_progress", "waiting on you: owns-a-thing")
    assert (done["state"], done["reason"]) == ("done", None)
    assert again == blocked


# --- User Story 4: a later commit makes the step stale -----------------------


def test_stale_a_result_at_another_commit() -> None:
    other = "a1b2c3d" + "0" * 33

    assert assess(_result(sha=other), SHA, False, SHIPPED, True) == (
        "in_progress", None, "stale — checked at a1b2c3d, HEAD is e4f5a6b",
    )


@pytest.mark.parametrize("recorded", [True, False], ids=["result-too", "tree-only"])
def test_stale_a_dirty_tree(recorded: bool) -> None:
    """A dirty tree holds code the checks may not have read, and the remedy is
    to commit first, since a run on a dirty tree reads stale too (PR-008)."""
    assert assess(_result(dirty=recorded), SHA, True, SHIPPED, True) == (
        "in_progress", None, "stale — checked at e4f5a6b, tree has uncommitted changes; commit first",
    )


def test_stale_a_result_from_a_dirty_tree_since_cleaned_asks_for_a_run() -> None:
    """Once the tree is clean, "commit first" names a change that no longer
    exists, and a re-run is the whole remedy (code review, c1)."""
    assert assess(_result(dirty=True), SHA, False, SHIPPED, True) == (
        "in_progress", None, "stale — checked at e4f5a6b on a tree with uncommitted changes",
    )


def test_stale_a_check_that_shipped_after_the_run() -> None:
    """A result written before a check shipped never ran it, so it can't
    stand for the branch the new check would read."""
    result = _result(checks=["record-contradiction", "record-unlogged-edit"])

    assert assess(result, SHA, False, SHIPPED, True) == (
        "in_progress", None, "stale — record-unaccepted didn't run",
    )


def test_stale_an_error_at_an_older_commit_reads_stale_not_the_error() -> None:
    """The error belongs to a commit the branch has moved off, so a re-run is
    the fix, and the step stays automatic."""
    result = _result(sha="a1b2c3d" + "0" * 33, checks=[], error="git diff failed")

    assert assess(result, SHA, False, SHIPPED, True) == (
        "in_progress", None, "stale — checked at a1b2c3d, HEAD is e4f5a6b",
    )


@pytest.mark.parametrize("name", ["test-plan.md", "agreed-scope.md", "scope-changes.md"])
def test_stale_a_spec_file_edited_after_the_run(branch: Repos, name: str) -> None:
    """A spec folder outside the checkout changes neither HEAD nor the tree, so
    the old pass hid a criterion removed from the plan after the run."""
    from wfctl import core

    _reviewed(branch)
    _pre_open()
    before = _row()
    folder = core.feature_dir(git(branch.feature, "branch", "--show-current"), branch.feature)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("edited\n")

    after = _row()

    assert before["state"] == "done"
    assert after["state"] == "in_progress"
    assert "spec files changed" in str(after)


def test_stale_a_commit_after_the_run_reads_stale_in_status(branch: Repos) -> None:
    """A fix after the run moves HEAD, and the order after it is the review
    groups and then the step, so the row reads stale once the review is done."""
    _reviewed(branch)
    checked = _head(branch)
    _pre_open()
    test_review_gate.commit(branch.feature, "later.txt")
    git(branch.feature, "push", "-q", "origin", "604-x")
    branch.complete(branch.feature, "604-x")

    row = _row()

    assert row["state"] == "in_progress"
    assert row["annotation"] == f"stale — checked at {checked[:7]}, HEAD is {_head(branch)[:7]}"


# --- User Story 5: a later issue adds a check in one place -------------------


def test_stub_a_check_added_to_the_tuple_runs_and_is_recorded(
    branch: Repos, guard: Guard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User Story 5. A new check is one function and one tuple entry. The
    guard calls the record checks itself, so its refusal doesn't change."""
    from wfctl.evidence import _pre_open as module

    record(branch.feature, "owns-a-thing", "proposed")
    branch.complete(branch.feature, "604-x")
    before = guard("gh pr create --fill", branch.feature)

    def stub(*_: object) -> list[Problem]:
        return [Problem("stub", "fix", "the-stub", ("the stub found this",))]

    monkeypatch.setattr(module, "CHECKS", (*module.CHECKS, ("stub", stub)))

    code, out = _pre_open()

    assert code == 1
    assert out.startswith("✗ to fix\n  the stub found this\n")
    result = load_result(_state(branch))
    assert result is not None
    assert result["checks"][-1] == "stub"
    assert assess(_result(), SHA, False, (*SHIPPED, "stub"), True) == (
        "in_progress", None, "stale — stub didn't run",
    )
    assert guard("gh pr create --fill", branch.feature) == before


# --- #810: the trunk's import check ------------------------------------------
#
# `trunk_check` puts this repository's own `check_imports.py`, domain page, an
# empty baseline, and a `review.yml` on `main`, the way `imports_repo` in
# `test_review_notes.py` does, and rebases `604-x` onto it. `stub_check` puts a
# script of the test's own on `main` instead, for the outcomes the real script
# can't be made to produce.

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ".github/scripts/check_imports.py"
_PAGE = "docs/architecture/domain/wfctl.md"
_BASELINE = ".github/scripts/check_imports.baseline"
_IMPORT_CHECKS = ("import-rules", "import-approval")
_TO_KEEP = "To keep it, the user runs `wfctl arch approve-imports` in their own terminal."
_TO_DROP = "To drop it, revert it and make the change another way."


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


def _on_trunk(repos: Repos, files: dict[str, str]) -> None:
    for rel, text in files.items():
        _write(repos.main, rel, text)
    git(repos.main, "add", "-A")
    git(repos.main, "commit", "-q", "-m", "the import check")
    git(repos.main, "push", "-q", "origin", "main")
    git(repos.feature, "rebase", "-q", "main")
    # The rebase rewrote a pushed branch, and helpers such as `record` push it.
    git(repos.feature, "push", "-q", "-f", "origin", "HEAD")


def _commit(repos: Repos, files: dict[str, str], message: str = "a review fix") -> None:
    for rel, text in files.items():
        _write(repos.feature, rel, text)
    git(repos.feature, "add", "-A")
    git(repos.feature, "commit", "-q", "-m", message)


@pytest.fixture
def trunk_check(branch: Repos) -> Repos:
    _on_trunk(branch, {
        _SCRIPT: (ROOT / _SCRIPT).read_text(),
        _PAGE: (ROOT / _PAGE).read_text(),
        _BASELINE: "",
        ".github/workflows/review.yml": "name: Review\n",
    })
    return branch


def stub_check(repos: Repos, source: str) -> None:
    """A trunk script that runs `source` with `argv` bound to its arguments."""
    _on_trunk(repos, {_SCRIPT: "import json, sys, time\nargv = sys.argv[1:]\n" + source})


# A `--json` pass that lists `ADDITIONS`, and a plain approval run that exits 1
# with the real script's unapproved line on stdout.
_UNAPPROVED = "✗ This branch adds 1 line the check reads, and nobody has approved it:"
_LISTS = (
    "if '--json' in argv:\n"
    "    print(json.dumps({'merge_base': 'b' * 40, 'additions': ADDITIONS, 'digest': 'd' * 64}))\n"
    "    sys.exit(0)\n"
    "if '--approvals' in argv:\n"
    f"    print({_UNAPPROVED!r})\n"
    "sys.exit(1 if '--approvals' in argv else 0)\n"
)


def _trunk_output(repos: Repos, *args: str) -> list[str]:
    """What the trunk's script prints on the branch's tree, run the way CI runs it."""
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, "-I", str(repos.main / _SCRIPT), *args],
        cwd=repos.feature, capture_output=True, text=True,
    )
    return done.stdout.rstrip("\n").splitlines()


def _new_module(repos: Repos) -> None:
    """A flat module and the baseline line that places it, which the rule check
    accepts and the approval check lists as a widening (PR-002)."""
    _commit(repos, {"wfctl/_new.py": "", _BASELINE: "_new.py evidence\n"})


def _widening_block(trailer: list[str]) -> str:
    return "".join(f"{line}\n" for line in [
        "⚠ needs a person",
        "  approve-imports: this branch adds 1 line the import check reads, "
        "and nobody has approved it",
        "    _new.py evidence",
        f"  {_TO_KEEP}",
        f"  {_TO_DROP}",
        *trailer,
    ])


def test_the_import_check_path_is_named_in_one_place() -> None:
    """FR-009. `wfctl arch approve-imports` and pre-open both read the trunk's
    copy, so a path spelled twice could drift and leave one of them reading a
    file that isn't there, which reads as a trunk with no script."""
    from wfctl import _review_notes

    assert not hasattr(_review_notes, "_CHECK")
    naming = [p for p in (ROOT / "wfctl").rglob("*.py") if _SCRIPT in p.read_text()]
    assert [p.relative_to(ROOT).as_posix() for p in naming] == ["wfctl/evidence/_import_check.py"]


def test_import_rules_lists_an_import_through_a_module_to_fix(trunk_check: Repos) -> None:
    """Issue #810's Done when. A review fix that imports through another
    context's module is found before the PR opens, with the text the trunk's
    script printed, and fixing it clears it."""
    bad = {"wfctl/evidence/_bad.py": "from wfctl.session import _restart\n"}
    _commit(trunk_check, {
        "wfctl/__init__.py": "", "wfctl/evidence/__init__.py": "",
        "wfctl/session/__init__.py": "", "wfctl/session/_restart.py": "", **bad,
    })
    printed = _trunk_output(trunk_check)

    code, out = _pre_open()

    assert code == 1, out
    assert out.startswith("".join(f"{line}\n" for line in [
        "✗ to fix",
        "  import check: an import breaks the Context Map",
        *(f"    {line}" if line else "  " for line in printed),
    ])), out
    result = load_result(_state(trunk_check))
    assert result is not None
    [problem] = result["problems"]
    assert (problem["check"], problem["kind"], problem["subject"]) == (
        "import-rules", "fix", "import-rules",
    )

    git(trunk_check.feature, "rm", "-q", "wfctl/evidence/_bad.py")
    git(trunk_check.feature, "commit", "-q", "-m", "drop it")
    assert _pre_open() == (0, f"✓ pre-open: nothing found at {_head(trunk_check)[:7]}, recorded\n")


def test_a_branch_that_edits_its_own_import_check_is_still_judged_by_the_trunks(
    trunk_check: Repos,
) -> None:
    """FR-002, the record's first driver. An agent that edits the script on its
    branch to let an import through still gets the import reported, and the
    edit itself listed for a person, since pre-open runs the trunk's copy."""
    script = (ROOT / _SCRIPT).read_text().replace(
        "    failures += [f for f in broken if f.pair not in excused]\n", "",
    )
    _commit(trunk_check, {
        _SCRIPT: script,
        "wfctl/__init__.py": "", "wfctl/evidence/__init__.py": "",
        "wfctl/session/__init__.py": "", "wfctl/session/_restart.py": "",
        "wfctl/evidence/_bad.py": "from wfctl.session import _restart\n",
    })

    code, out = _pre_open()

    assert code == 1, out
    result = load_result(_state(trunk_check))
    assert result is not None
    assert [p["check"] for p in result["problems"]] == ["import-rules", "import-approval"]
    assert f"    changed {_SCRIPT} " in out


def test_an_unapproved_widening_needs_a_person(trunk_check: Repos) -> None:
    """User Story 2. Nothing local found a widening before, so an unattended
    run opened a PR whose `review` check failed with no earlier warning."""
    _new_module(trunk_check)
    sha = _head(trunk_check)[:7]

    code, out = _pre_open()

    assert (code, out) == (1, _widening_block([
        "  ask the user about each one", "  ask the user before opening the PR",
    ]) + f"1 problem at {sha}, recorded\n")
    result = load_result(_state(trunk_check))
    assert result is not None
    [problem] = result["problems"]
    assert (problem["check"], problem["kind"], problem["subject"]) == (
        "import-approval", "person", "approve-imports",
    )

    grant_auto_approve(_state(trunk_check), True, BRANCH_ID)
    code, out = _pre_open()

    assert (code, out) == (0, _widening_block([
        "  auto-approve is on, so this goes in the PR body",
    ]) + f"1 problem at {sha}, recorded\n")
    assert assess(load_result(_state(trunk_check)), _head(trunk_check), False,
                  (*SHIPPED, *_IMPORT_CHECKS), True) == ("done", None, "1 for the PR body")


def test_a_widening_a_person_approved_at_head_is_not_reported(trunk_check: Repos) -> None:
    """User Story 2. Once the user runs `approve-imports`, the trunk's script
    reads the note and pre-open stops asking."""
    from wfctl import _review_notes

    _new_module(trunk_check)
    listed = json.loads("\n".join(_trunk_output(
        trunk_check, "--approvals", "--base", "origin/main", "--json",
    )))
    _review_notes.record(
        trunk_check.feature, _head(trunk_check),
        f"{_review_notes.IMPORTS_APPROVED_PREFIX}{listed['digest']}",
    )

    assert _pre_open() == (0, f"✓ pre-open: nothing found at {_head(trunk_check)[:7]}, recorded\n")


def test_check_body_asks_the_pr_body_to_name_approve_imports(trunk_check: Repos) -> None:
    """User Story 2. Under auto-approve the PR body is where the user meets the
    widening, and `check-body` reads the subject the problem carries."""
    _new_module(trunk_check)
    grant_auto_approve(_state(trunk_check), True, BRANCH_ID)
    _pre_open()

    assert _check_body(trunk_check.tmp, "## Summary\n\nA change.\n") == [
        "⚠ pre-open: the body doesn't mention approve-imports, which needs a person",
    ]
    assert _check_body(trunk_check.tmp, "## Summary\n\nRun approve-imports.\n") == []


def test_two_additions_are_counted_in_the_plural(branch: Repos) -> None:
    stub_check(branch, "ADDITIONS = ['_a.py evidence', '_b.py evidence']\n" + _LISTS)

    _, out = _pre_open()

    assert (
        "  approve-imports: this branch adds 2 lines the import check reads, "
        "and nobody has approved them\n"
        "    _a.py evidence\n"
        "    _b.py evidence\n"
        "  To keep them, the user runs `wfctl arch approve-imports` in their own terminal.\n"
        "  To drop them, revert them and make the change another way.\n"
    ) in out


def test_an_addition_prints_its_control_characters_as_escapes(branch: Repos) -> None:
    """FR-013. The branch writes the names an addition carries, and an escape
    code printed raw could redraw the lines around it in the user's terminal,
    which is why the script and `approve-imports` escape them too."""
    stub_check(branch, "ADDITIONS = ['_a\\x1b[2J.py evidence']\n" + _LISTS)

    _, out = _pre_open()

    assert "    _a\\x1b[2J.py evidence\n" in out
    assert "\x1b" not in out


def test_a_json_pass_that_fails_is_an_error_not_a_request_to_approve(branch: Repos) -> None:
    """User Story 3. The approval check exits 1 both for a git failure and for
    a widening, so the `--json` pass is what tells them apart
    (`810-import-check-existing-flags.md`)."""
    stub_check(branch, "print('✗ boom')\nsys.exit(1 if '--json' in argv else 0)\n")

    code, out = _pre_open()

    assert (code, out) == (1, "✗ the pre-open checks couldn't finish: import-approval: ✗ boom\n")
    result = load_result(_state(branch))
    assert result is not None
    assert result["problems"] == []


@pytest.mark.parametrize(("source", "check"), [
    ("sys.exit(0 if '--approvals' in argv else 2)\n", "import-rules"),
    ("if '--approvals' not in argv:\n    raise FileNotFoundError('x')\nsys.exit(0)\n",
     "import-rules"),
    ("ADDITIONS = ['_a.py evidence']\n" + _LISTS.replace("1 if", "2 if"), "import-approval"),
    ("ADDITIONS = ['_a.py evidence']\n" + _LISTS.replace(
        f"print({_UNAPPROVED!r})", "raise RuntimeError('x')",
    ), "import-approval"),
    ("print('not json')\nsys.exit(0)\n", "import-approval"),
    ("ADDITIONS = 'not a list'\n" + _LISTS, "import-approval"),
], ids=["rules-exit-2", "rules-crash", "approval-exit-2", "approval-crash", "json-unreadable", "additions-not-a-list"])
def test_an_outcome_the_check_cant_read_is_an_error(
    branch: Repos, source: str, check: str,
) -> None:
    """FR-007. Only 0 and 1 are the script's answers, and reading anything else
    as one of them would turn a broken run into nothing found or a problem.
    A crash exits 1 too, but prints nothing on stdout, and a rule failure
    always says what broke there."""
    stub_check(branch, source)

    code, out = _pre_open()

    assert code == 1
    assert out.startswith(f"✗ the pre-open checks couldn't finish: {check}: "), out


def test_the_trunk_script_runs_in_utf8_mode(branch: Repos) -> None:
    """The script prints `✓` and `✗`. Under a locale that isn't UTF-8, such as
    latin-1, the child's print would raise and the check would fail before it
    reported anything, and `-I` ignores `PYTHONUTF8`, so the flag goes on the
    command line."""
    stub_check(branch, (
        "if '--approvals' in argv:\n"
        "    print(json.dumps({'merge_base': 'b' * 40, 'additions': [], 'digest': 'd' * 64}))\n"
        "    sys.exit(0)\n"
        "print('utf8 mode', sys.flags.utf8_mode)\n"
        "sys.exit(1)\n"
    ))

    _pre_open()

    result = load_result(_state(branch))
    assert result is not None
    [problem] = result["problems"]
    assert "  utf8 mode 1" in problem["lines"]


def test_a_run_past_the_timeout_is_an_error(
    branch: Repos, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clarification 2026-12-04. A hung script would hang `wfctl pre-open`
    with no message."""
    from wfctl.evidence import _import_check

    monkeypatch.setattr(_import_check, "SCRIPT_TIMEOUT", 1)
    stub_check(branch, "time.sleep(5)\n")

    code, out = _pre_open()

    assert code == 1
    assert out.startswith("✗ the pre-open checks couldn't finish: import-rules: "), out
    assert "timed out after 1s" in out


def test_a_trunk_with_no_import_check_finds_nothing_and_records_both_checks(
    branch: Repos,
) -> None:
    """User Story 4. Every repository but this one lacks the script, and
    pre-open there prints what it printed before."""
    assert _pre_open() == (0, f"✓ pre-open: nothing found at {_head(branch)[:7]}, recorded\n")
    result = load_result(_state(branch))
    assert result is not None
    assert [c for c in result["checks"] if c in _IMPORT_CHECKS] == list(_IMPORT_CHECKS)


def test_a_record_and_a_widening_share_one_trailer(trunk_check: Repos) -> None:
    """A record and an import widening both need a person, and the trailer has
    to read true for both, so it can't say "accept or reject"."""
    record(trunk_check.feature, "owns-a-thing", "proposed")
    _new_module(trunk_check)

    _, out = _pre_open()

    assert out.count("⚠ needs a person\n") == 1
    assert out.count("  ask the user about each one\n") == 1
    assert "  owns-a-thing (proposed)\n" in out
    assert "    _new.py evidence\n" in out


# --- the checks read the recorded commit, and only its answer asks a person ---

_CONTEXTS = {
    "wfctl/__init__.py": "", "wfctl/evidence/__init__.py": "",
    "wfctl/session/__init__.py": "", "wfctl/session/_restart.py": "",
}
_BAD = "wfctl/evidence/_bad.py"
_BAD_IMPORT = "from wfctl.session import _restart\n"


def _rule_problems(repos: Repos) -> list[Problem]:
    """The rule check on the branch at HEAD, called directly, since a dirty tree
    makes `wfctl pre-open` print its stale line over what the check found."""
    from wfctl.evidence import _import_check
    from wfctl.evidence._pre_open import _Git

    return _import_check.import_rules(
        _Git(repos.feature, 30), "604-x", _head(repos), "origin/main",
    )


def test_import_rules_reads_the_recorded_commit_not_the_worktree(trunk_check: Repos) -> None:
    """#973. The result says commit X was checked, so the check has to read
    commit X. When it read the worktree, an editor that removed a forbidden
    import while the run was going left a result that passed a commit CI's
    `lint` job fails."""
    _commit(trunk_check, {**_CONTEXTS, _BAD: _BAD_IMPORT})
    (trunk_check.feature / _BAD).write_text("")

    _pre_open()

    result = load_result(_state(trunk_check))
    assert result is not None
    assert result["sha"] == _head(trunk_check)
    assert [p["check"] for p in result["problems"]] == ["import-rules"]


def test_import_rules_leaves_out_a_module_only_the_worktree_has(trunk_check: Repos) -> None:
    """#973, the other direction. A file the commit doesn't hold isn't part of
    what the result claims passed or failed."""
    _commit(trunk_check, _CONTEXTS)
    (trunk_check.feature / _BAD).write_text(_BAD_IMPORT)

    assert _rule_problems(trunk_check) == []


def test_a_branch_cant_hide_a_module_from_import_rules_with_export_ignore(
    trunk_check: Repos,
) -> None:
    """`git archive` leaves out every path the archived tree's `.gitattributes`
    marks `export-ignore`, so an export built with it would let the branch
    choose which of its files the trunk's check reads. CI checks out every
    file, and so does pre-open."""
    _commit(trunk_check, {
        **_CONTEXTS, _BAD: _BAD_IMPORT, ".gitattributes": f"{_BAD} export-ignore\n",
    })

    [problem] = _rule_problems(trunk_check)

    assert problem.check == "import-rules"


def test_an_approval_run_whose_notes_read_fails_is_an_error(trunk_check: Repos) -> None:
    """#974. The real script prints its `merge base` line before it reads the
    approval notes, so a git failure there exits 1 with output. Reading that
    as unapproved asked the user to approve additions a person may already
    have approved, and hid the git error."""
    _new_module(trunk_check)
    # A notes ref naming a blob: `for-each-ref` lists it, and `git log
    # --notes` dies reading it, after the script printed `merge base`.
    blob = git(trunk_check.feature, "rev-parse", f"HEAD:{_BASELINE}")
    git(trunk_check.feature, "update-ref", "refs/notes/wfctl-review", blob)

    code, out = _pre_open()

    assert code == 1
    assert out.startswith("✗ the pre-open checks couldn't finish: import-approval: merge base "), out
    assert "needs a person" not in out
    result = load_result(_state(trunk_check))
    assert result is not None
    assert result["problems"] == []


def test_an_unapproved_line_with_a_traceback_is_an_error(branch: Repos) -> None:
    """#974. A crash after the unapproved line exits 1 too, and the traceback
    on stderr says the answer above it can't be trusted."""
    stub_check(branch, "ADDITIONS = ['_a.py evidence']\n" + _LISTS.replace(
        f"    print({_UNAPPROVED!r})\n",
        f"    print({_UNAPPROVED!r})\n    raise RuntimeError('after the line')\n",
    ))

    code, out = _pre_open()

    assert code == 1
    assert out.startswith("✗ the pre-open checks couldn't finish: import-approval: "), out
    assert "needs a person" not in out
    # The error used to show stdout or stderr, never both, so the traceback
    # under the unapproved line was the half it dropped.
    assert _UNAPPROVED in out, out
    assert "after the line" in out, out


def test_an_unapproved_line_with_only_whitespace_on_stderr_is_an_error(branch: Repos) -> None:
    """#974. The answer counts as unapproved only when the script prints
    nothing on stderr. Stripping stderr first would read a run that wrote a
    blank line there as a person's question rather than a failure."""
    stub_check(branch, "ADDITIONS = ['_a.py evidence']\n" + _LISTS.replace(
        f"    print({_UNAPPROVED!r})\n",
        f"    print({_UNAPPROVED!r})\n    sys.stderr.write('\\n')\n",
    ))

    code, out = _pre_open()

    assert code == 1
    assert out.startswith("✗ the pre-open checks couldn't finish: import-approval: "), out
    assert "needs a person" not in out


# --- the agreed scope ---

scoped = test_scope.branch


def scope_problems(branch: test_scope.Branch) -> list[Problem]:
    check = dict(CHECKS)["agreed-scope"]
    return check(SimpleNamespace(root=branch.root), "42-keep-commits", "HEAD", "main")


def scope_problem(branch: test_scope.Branch) -> Problem:
    problems = scope_problems(branch)
    assert len(problems) == 1
    return problems[0]


def agree(branch: test_scope.Branch) -> None:
    branch.recorded()
    branch.rows(("2026-12-14", test_scope.ISSUE, "agreed"))


def test_a_change_nobody_settled_is_a_problem_to_fix(scoped: test_scope.Branch) -> None:
    """C10. A PR opened on an older scope closes the issue with a criterion
    nobody built."""
    agree(scoped)
    assert scope_problems(scoped) == []
    scoped.issue(test_scope.LIVE)
    problem = scope_problem(scoped)
    assert problem[:3] == ("agreed-scope", "fix", "agreed scope changed")
    assert any("wfctl scope check" in line for line in problem.lines)


def test_the_recorded_scope_problem_holds_no_text_from_the_issue(
    scoped: test_scope.Branch,
) -> None:
    """`pre-open.json` is in the state folder, which `wfctl store state` pushes.
    The changed lines can hold a credential that nobody has looked at yet."""
    agree(scoped)
    scoped.issue(test_scope.LIVE)
    scoped.run("record", "declined", "--issue-text", test_scope.blob(test_scope.LIVE),
               *test_scope.DECISION)
    scoped.issue(test_scope.LIVE + "token: hunter2\n")
    written = "\n".join(scope_problem(scoped).lines)
    assert "hunter2" not in written
    assert "encrypted" not in written


def test_a_scope_that_was_not_compared_waits_for_a_person(
    scoped: test_scope.Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C11, C36. The PR body has to name each one, so each has a subject of its
    own that a passing mention of the agreed scope doesn't match."""
    problem = scope_problem(scoped)
    assert problem[1:3] == ("person", "agreed scope not recorded")

    agree(scoped)
    scoped.unread("timeout", monkeypatch)
    problem = scope_problem(scoped)
    assert problem[1:3] == ("person", "agreed scope not checked")
    assert "(timeout)" in problem.lines[0]

    scoped.tracker()
    (scoped.folder / "agreed-scope.md").write_text("by hand\n")
    problem = scope_problem(scoped)
    assert problem[1:3] == ("person", "agreed scope not checked")
    assert "doesn't match its record" in problem.lines[0]

    for name in ("agreed-scope.md", "scope-changes.md"):
        agree(scoped)
        (scoped.folder / name).unlink()
        problem = scope_problem(scoped)
        assert problem[1:3] == ("person", "agreed scope not checked")
        assert f"{name} is missing" in problem.lines[0]


def test_a_branch_with_no_issue_or_tracker_has_no_scope_problem(
    scoped: test_scope.Branch,
) -> None:
    """C11. Nothing can be compared there, and asking a person about it would
    stop every such branch for good."""
    assert scope_problems(scoped), "a branch with an issue and a tracker does have one"
    check = dict(CHECKS)["agreed-scope"]
    assert check(SimpleNamespace(root=scoped.root), "tidy-readme", "HEAD", "main") == []
    scoped.no_tracker()
    assert scope_problems(scoped) == []


def test_pre_open_neither_prints_nor_saves_the_issue_text(
    scoped: test_scope.Branch, tmp_path: Path,
) -> None:
    """C21. `wfctl scope check` prints the changed lines, and nothing saves what
    it prints. `pre-open` saves its result, so it only names that command."""
    agree(scoped)
    scoped.issue(test_scope.ISSUE + "hunter2 \x1b[2J\n")
    result = runner.invoke(app, ["pre-open"])
    assert "see what changed: wfctl scope check" in result.output
    assert "hunter2" not in result.output
    assert "\x1b" not in result.output
    saved = list((tmp_path / "state").rglob("pre-open.json"))
    assert len(saved) == 1
    assert "hunter2" not in saved[0].read_text()


def test_loading_pre_open_loads_no_tracker_and_no_difflib() -> None:
    """C35. The worktree guard loads this module before every shell command an
    agent runs, so each import here is paid on all of them."""
    code = (
        "import sys, wfctl.evidence._pre_open as p; "
        "assert 'agreed-scope' in dict(p.CHECKS); "
        "print([m for m in ('wfctl.tracker', 'difflib') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# --- acceptance coverage ---


def coverage_problems_of(branch: test_scope.Branch) -> list[Problem]:
    check = dict(CHECKS).get("acceptance-coverage")
    if check is None:
        return []
    return check(SimpleNamespace(root=branch.root), "42-keep-commits", "HEAD", "main")


@pytest.mark.parametrize("rows, inputs, expected", [
    (test_coverage.covering(1, 3, 4, 5, 6), None, [("fix", "AC2 has no obligation")]),
    (
        [*test_coverage.covering(1, 2, 3, 4, 5, 6), test_coverage.row(9, "AC9")], None,
        [("fix", "O9 names AC9")],
    ),
    (
        test_coverage.covering(1), "| agreed-scope.md | " + "0" * 40 + " |",
        [("fix", "test plan predates the agreed scope")],
    ),
    (None, None, [("fix", "no test plan")]),
    (
        [*test_coverage.covering(1, 2, 3, 5, 6), test_coverage.row(7, "AC4", "escalated")],
        None, [("person", "AC4 waits on the maintainer")],
    ),
    (test_coverage.covering(1, 2, 3, 4, 5, 6), None, []),
], ids=["uncovered", "unknown-number", "earlier-scope", "no-plan", "escalated", "covered"])
def test_pre_open_reports_what_scope_check_prints(
    scoped: test_scope.Branch, rows: list[str] | None, inputs: str | None,
    expected: list[tuple[str, str]],
) -> None:
    """C10. The two views compute one fact, so each problem's lines are lines
    the scope check prints."""
    test_coverage.agree_to(scoped)
    if rows is not None:
        test_coverage.write_plan(scoped, rows, inputs=inputs)
    assert "acceptance-coverage" in dict(CHECKS)

    problems = coverage_problems_of(scoped)

    assert [(p.kind, p.subject) for p in problems] == expected
    printed = test_coverage.coverage(scoped)[1]
    # A criterion's own line is replaced, since the saved result can be pushed.
    for problem in problems:
        assert all(
            line in printed for line in problem.lines if "shown by" not in line
        ), (problem, printed)


def test_pre_open_has_no_coverage_problem_without_a_saved_scope(
    scoped: test_scope.Branch,
) -> None:
    """C27. The agreed-scope check already reports the missing scope."""
    assert "acceptance-coverage" in dict(CHECKS)
    assert coverage_problems_of(scoped) == []


def test_check_body_asks_the_pr_body_to_name_a_waiting_criterion(
    branch: Repos,
) -> None:
    """C24. Under auto-approve the PR body is where the maintainer learns that a
    criterion waits on them."""
    (branch.feature / ".wf-skills-manifest.json").write_text('{"tracker": "github"}')
    with (branch.main / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write(".wf-skills-manifest.json\n")
    folder = branch.tmp / "specs" / "604-x"
    folder.mkdir(parents=True, exist_ok=True)
    text = test_coverage.SCOPE
    (folder / "agreed-scope.md").write_text(text)
    (folder / "test-plan.md").write_text(
        "## Inputs\n\n| Input | Identity |\n| --- | --- |\n"
        f"| agreed-scope.md | {test_scope.blob(text)} |\n\n## Obligations\n\n"
        "| ID | Source | Expected outcome | Level | Disposition | Cases |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        + "\n".join([*test_coverage.covering(1, 2, 3, 5, 6),
                     test_coverage.row(7, "AC4", "escalated")]) + "\n"
    )
    grant_auto_approve(_state(branch), True, BRANCH_ID)
    _pre_open()
    subject = "AC4 waits on the maintainer"

    missing = f"⚠ pre-open: the body doesn't mention {subject}, which needs a person"
    assert missing in _check_body(branch.tmp, "## Summary\n\nA change.\n")
    assert missing not in _check_body(branch.tmp, f"## Summary\n\n{subject}.\n")


def test_importing_the_pre_open_module_loads_no_check_module() -> None:
    """C28. The worktree guard imports it before every shell command."""
    code = (
        "import sys, wfctl.evidence._pre_open\n"
        "print(sorted(m for m in ('wfctl.evidence._coverage', 'wfctl.evidence._walkthrough', "
        "'wfctl.evidence._scope', 'typer', 'rich') if m in sys.modules))"
    )

    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert ran.stdout.strip() == "[]"


def test_a_covered_plan_with_a_current_walkthrough_reports_neither_problem(
    scoped: test_scope.Branch,
) -> None:
    """A clean pass for both checks."""
    test_coverage.agree_to(scoped)
    test_coverage.write_plan(scoped, test_coverage.covering(1, 2, 3, 4, 5, 6))
    head = git(scoped.root, "rev-parse", "HEAD")
    with (scoped.folder / "test-plan.md").open("a") as plan:
        plan.write(
            "\n## Implementation\n\n### Case evidence\n\n| Case | Test | Evidence |\n"
            f"| --- | --- | --- |\n| C1 | walkthrough | ran at {head} |\n"
        )
    checks = dict(CHECKS)
    assert "stale-walkthrough" in checks
    session = _Git(scoped.root, 30)

    for name in ("acceptance-coverage", "stale-walkthrough"):
        assert checks[name](session, "42-keep-commits", head, "main") == []


def test_the_recorded_coverage_problem_holds_no_criterion_text(
    scoped: test_scope.Branch,
) -> None:
    """`pre-open.json` is in the state folder, which can be pushed, and nobody
    has checked the issue's lines for private data."""
    test_coverage.agree_to(scoped, test_coverage.scope_text("token hunter2", "Other"))
    test_coverage.write_plan(
        scoped, [test_coverage.row(2, "AC2", "escalated")],
        agreed=test_coverage.scope_text("token hunter2", "Other"),
    )

    problems = coverage_problems_of(scoped)

    written = "\n".join(line for p in problems for line in p.lines)
    assert [p.subject for p in problems] == [
        "AC1 has no obligation", "AC2 waits on the maintainer",
    ]
    assert "hunter2" not in written and "Other" not in written


def test_a_coverage_problem_prints_its_check_and_subject(
    scoped: test_scope.Branch,
) -> None:
    """Pre-open prints only a problem's own lines, and `check-body` asks for the
    subject, so the first line has to carry both."""
    test_coverage.agree_to(scoped)
    test_coverage.write_plan(
        scoped, [*test_coverage.covering(1, 3, 5, 6),
                 test_coverage.row(7, "AC4", "escalated")],
    )

    for problem in coverage_problems_of(scoped):
        assert "acceptance-coverage" in problem.lines[0]
        assert problem.subject in problem.lines[0]
