"""Tests for `wfctl review` and `wfctl relay`: output lines and exit codes.

Every line asserted here is in contracts/cli.md, since the panel skill reads
this output to launch reviewers and a person reads the roster to decide.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import BRANCH_ID
from tests._cap_message import instructions, without_facts
from tests.test_review import commit, git, push_to_main, report, review_repo
from wfctl.cli import app
from wfctl.core import private_dir, resolve_agent_dir, resolve_round_dir
from wfctl.evidence import review_folders


pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.chdir(repo)
    return repo


def state_of(tmp_path: Path) -> Path:
    """The state dir of `637-x`, the branch `repo` checks out."""
    return resolve_agent_dir(tmp_path / "work", "637-x", create=False)


def run(*args: str, input: str | None = None) -> Result:
    return CliRunner().invoke(app, list(args), input=input)


def runs(tmp_path: Path, group: str = "security") -> Path:
    return state_of(tmp_path) / "reviews" / group / "runs"


def private_runs(repo: Path, group: str = "security") -> Path:
    """Where the run's reports go, which is outside the state dir."""
    return private_dir(repo, "637-x") / "reviews" / group / "runs"


# --- review start --------------------------------------------------------------


def test_start_prints_the_run_the_reports_path_and_one_line_per_reviewer(
    tmp_path: Path, repo: Path
) -> None:
    """The panel skill launches one reviewer per line and learns where reports
    go from the `reports:` line, so both have to be exactly this (FR-011)."""
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "a")
    head = commit(repo, "b")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security run 001 · round 1 of 4 · 2 commits since {base[:7]} · head {head[:7]}",
        f"run: {runs(tmp_path) / '001' / 'run.json'}",
        f"reports: {private_runs(repo) / '001'}/",
        "s1 claude",
        "s2 claude",
        "s3 claude",
    ]


def start_rounds(n: int, group: str = "security") -> None:
    """Start `n` runs of `group` that never complete, so each one is a round."""
    for _ in range(n):
        assert run("review", "start", group).exit_code == 0


def _ask(repo: Path) -> list[str]:
    """The lines under the cap refusal on a branch with one unreviewed commit,
    without the findings block."""
    return [
        *instructions(costed=False),
        "  Then ask whether they accept these commits without a review, and run "
        "`wfctl review sign-off` only once they authorize it:",
        f"    security, code: {git(repo, 'rev-parse', 'HEAD')[:7]}",
    ]


def sign_off(tmp_path: Path, sha: str) -> None:
    """Write the user's sign-off the way `review sign-off` does, without the
    terminal and typed sha the command asks a person for."""
    from wfctl import _review

    _review.sign_off(state_of(tmp_path), sha, BRANCH_ID)


def test_a_later_run_prints_its_round_of_the_cap(repo: Path) -> None:
    """The round is the runs started before this one, plus 1, so the agent sees
    how close it is to the cap from the line it already reads."""
    commit(repo, "a")
    start_rounds(1)

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert " run 002 · round 2 of 4 · " in result.output.splitlines()[0]


def test_start_at_the_cap_refuses_and_asks_the_user_to_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """Outcome 4. The second line tells the agent whose move it is, since the
    agent shouldn't start another round or sign off itself."""
    commit(repo, "a")
    start_rounds(4)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert without_facts(result.output.splitlines()) == [
        "✗ security has run 4 of 4 rounds on this branch, the most review.rounds allows",
        *_ask(repo),
    ]
    assert sorted(p.name for p in runs(tmp_path).iterdir()) == ["001", "002", "003", "004"]


def test_start_at_the_cap_says_why_it_cannot_list_the_commits(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The code review of #1181 found that a failed read left the user asked
    to accept commits the message didn't name, with no sign that wfctl had
    failed to list them."""
    from wfctl import _review

    commit(repo, "a")
    start_rounds(4)
    monkeypatch.setattr(_review, "pending_at_head", lambda *a, **k: _review.HeadCoverage(
        pending={}, since={}, capped=(), trunk_ref=None,
        error="git log timed out", remedy="  Run it again.",
    ))

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1:] == [
        "  wfctl can't list the unreviewed commits: git log timed out",
        "  Run it again.",
        *instructions(
            "That wfctl can't say which commits have no review, so accepting them could let "
            "through a change nobody has checked.",
            costed=False,
            first="  Before you mention this stop to the user, even beside another question, "
            "write your reply in this order, in plain words:",
        ),
        "  Open findings since the last sign-off: none recorded.",
        "  Then ask whether they accept the unreviewed commits, and run "
        "`wfctl review sign-off` only once they authorize it.",
    ]


def test_start_past_a_lowered_cap_says_more_than_the_cap_allows(
    tmp_path: Path, repo: Path,
) -> None:
    """The cap read from the trunk can be lower than a count the branch already
    reached. Read as 'run 5 of 4' it would look like a miscount."""
    commit(repo, "a")
    start_rounds(4)
    (runs(tmp_path) / "005").mkdir()
    (runs(tmp_path) / "005" / "run.json").write_text(
        json.dumps({"head": "x", "reviewers": [], "round": 5})
    )

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert without_facts(result.output.splitlines()) == [
        "✗ security has run 5 rounds on this branch, more than the 4 review.rounds allows",
        *_ask(repo),
    ]


def test_start_at_the_cap_with_a_sign_off_says_nothing_is_left_to_review(
    tmp_path: Path, repo: Path,
) -> None:
    """Outcome 3. It exits 0 and names the signed-off commit, not the head, so
    the agent goes on to the next group instead of stopping. The sign-off comes
    first, since one taken at the cap opens a window and the next start writes
    a run."""
    head = commit(repo, "a")
    sign_off(tmp_path, head)
    start_rounds(4)

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security has run 4 of 4 rounds since the sign-off at {head[:7]}; "
        f"the sign-off at {head[:7]} covers every commit left to review",
    ]
    assert sorted(p.name for p in runs(tmp_path).iterdir()) == ["001", "002", "003", "004"]


def test_start_past_a_lowered_cap_with_a_sign_off_says_so_in_the_same_words(
    tmp_path: Path, repo: Path,
) -> None:
    head = commit(repo, "a")
    sign_off(tmp_path, head)
    start_rounds(4)
    (runs(tmp_path) / "005").mkdir()
    (runs(tmp_path) / "005" / "run.json").write_text(json.dumps({"head": "x", "reviewers": []}))

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security has run 5 rounds since the sign-off at {head[:7]}, "
        "more than the 4 review.rounds allows; "
        f"the sign-off at {head[:7]} covers every commit left to review",
    ]


def test_start_at_the_cap_with_a_commit_after_the_sign_off_still_refuses(
    tmp_path: Path, repo: Path,
) -> None:
    signed = commit(repo, "a")
    sign_off(tmp_path, signed)
    start_rounds(4)
    commit(repo, "b")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ security has run 4 of 4 rounds since the sign-off at {signed[:7]}, "
        "the most review.rounds allows"
    )


def test_start_after_a_sign_off_at_the_cap_runs_and_names_the_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """The count drops from 4 to 0 at the sign-off, and the header says why, so
    "round 1 of 4" on a branch that already ran three doesn't read as a
    miscount."""
    commit(repo, "a")
    start_rounds(4)
    signed = commit(repo, "b")
    sign_off(tmp_path, signed)

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert (
        f" run 005 · round 1 of 4 since the sign-off at {signed[:7]} · "
        in result.output.splitlines()[0]
    )


def test_start_up_to_date_at_the_cap_is_not_refused(repo: Path) -> None:
    """The range is checked before the count, so a group that has finished its
    rounds and reviewed everything reads as up to date."""
    head = commit(repo, "a")
    start_rounds(2)
    third = run("review", "start", "security")
    reports = Path(third.output.splitlines()[2].removeprefix("reports: "))
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(head))
    assert run("review", "check", "security").exit_code == 0

    result = run("review", "start", "security")

    assert result.exit_code == 0
    assert result.output.splitlines() == [f"security is up to date at {head[:7]}"]


def test_start_says_one_commit_rather_than_one_commits(repo: Path) -> None:
    """A single fix commit is the commonest second run."""
    commit(repo, "a")
    result = run("review", "start", "code")
    assert " · 1 commit since " in result.output.splitlines()[0]


def test_start_prints_the_command_after_a_reviewer_on_another_model(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coordinator runs that command for the reviewer, and the line is where
    it learns which one."""
    _declare_both(tmp_path, repo, json.dumps({"review": {
        "commands": {"codex": "codex exec --sandbox read-only"},
        "groups": [{"group": "security", "reviewers": [
            {"name": "claude", "count": 2}, {"name": "codex", "count": 2}]}],
    }}))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[3:] == [
        "s1 claude",
        "s2 claude",
        "s3 codex  codex exec --sandbox read-only",
        "s4 codex  codex exec --sandbox read-only",
    ]


def test_start_with_nothing_new_says_the_group_is_up_to_date(repo: Path) -> None:
    """The coordinator reads this as "skip this group", which is right only
    when the last run covered the head."""
    head = commit(repo, "a")
    started = run("review", "start", "security")
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(head))
    assert run("review", "check", "security").exit_code == 0

    result = run("review", "start", "security")

    assert result.exit_code == 0
    assert result.output.splitlines() == [f"security is up to date at {head[:7]}"]


def test_start_with_no_trunk_branch_names_the_trunk_key(repo: Path) -> None:
    """There's no merge base to start from, and declaring the trunk is the fix."""
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "nope"}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ can't find the trunk branch; set trunk in wfctl.json",
    ]


def test_start_refuses_a_trunk_that_is_the_branch_under_review(repo: Path) -> None:
    """Every commit on the branch reads as already on the trunk, so the group
    was reported up to date with nothing reviewed."""
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "637-x"}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ the trunk branch is 637-x, the branch under review; check trunk in wfctl.json",
    ]


# --- the trunk and the cap reviews read ---------------------------------------


def declare_on_main(tmp_path: Path, repo: Path, text: str) -> None:
    from tests.test_review import push_to_main

    push_to_main(tmp_path, repo, "wfctl.json", text)


def _declare_both(tmp_path: Path, repo: Path, text: str) -> None:
    """Commit `text` as `wfctl.json` on `main` and write it in the branch's
    working tree, so the commands `review start` reads from the trunk match
    the groups the branch lists."""
    declare_on_main(tmp_path, repo, text)
    (repo / "wfctl.json").write_text(text)


def test_start_warns_when_the_branch_sets_a_different_cap(repo: Path) -> None:
    """The cap comes from the trunk, so a branch that raises it hears why the
    edit has no effect, and the header still counts against the trunk's cap."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"rounds": 5}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "⚠ this branch sets review.rounds to 5, but wfctl reads 4 from origin/main "
        "until the change merges"
    )
    assert " run 001 · round 1 of 4 · " in lines[1]


def test_start_reads_the_cap_the_trunk_sets(tmp_path: Path, repo: Path) -> None:
    declare_on_main(tmp_path, repo, json.dumps({"review": {"rounds": 5}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert " run 001 · round 1 of 5 · " in result.output.splitlines()[0]


def test_start_warns_before_an_up_to_date_line_too(repo: Path) -> None:
    """Each warning is about the configuration, not the run, so it prints
    whichever outcome follows."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"rounds": 5}}))

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1].startswith("security is up to date at ")
    assert result.output.startswith("⚠ this branch sets review.rounds to 5")


def test_start_does_not_warn_when_the_branch_sets_the_trunks_cap(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, json.dumps({"review": {"rounds": 5}}))
    (repo / "wfctl.json").write_text(json.dumps({"review": {"rounds": 5}}))
    commit(repo, "a")

    assert "⚠" not in run("review", "start", "security").output


def test_start_warns_when_the_trunks_cap_cannot_be_used(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, json.dumps({"review": {"rounds": -1}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == (
        "⚠ review.rounds on origin/main isn't a whole number of 0 or more; "
        "wfctl uses the default of 4"
    )
    assert " round 1 of 4 · " in result.output.splitlines()[1]


def test_start_refuses_when_the_trunks_file_cannot_be_read(tmp_path: Path, repo: Path) -> None:
    """The trunk's `wfctl.json` also lists the groups the branch must review,
    and CI can't read that list from a broken file either. A warning and a
    default cap here would start a run whose PR CI then refuses, so the
    refusal names the file to fix instead."""
    declare_on_main(tmp_path, repo, "{not json")
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert "✗ wfctl.json at origin/main: not valid JSON (" in result.output


def test_start_warns_when_the_branch_names_a_different_trunk(repo: Path) -> None:
    """The review goes on against the default branch's trunk, so the branch's
    edit changes nothing except this line."""
    git(repo, "branch", "loose", "main")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "loose"}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == (
        "⚠ this branch sets trunk to loose, but wfctl reads main from origin/main "
        "until the change merges"
    )
    assert " run 001 · round 1 of 4 · 1 commit since " in result.output.splitlines()[1]


def test_start_warns_when_the_default_branchs_trunk_is_not_a_name(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, json.dumps({"trunk": 5}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == (
        "⚠ trunk on origin/main isn't a branch name; wfctl reviews against main"
    )


def test_start_refuses_a_default_branch_trunk_the_clone_lacks(
    tmp_path: Path, repo: Path,
) -> None:
    declare_on_main(tmp_path, repo, json.dumps({"trunk": "develop"}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ can't find the trunk branch develop; check trunk in wfctl.json on origin/main, "
        "or run git fetch",
    ]


def test_start_refuses_an_origin_head_naming_a_ref_the_clone_lacks(repo: Path) -> None:
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ origin/HEAD names origin/main, which this clone doesn't have; "
        "run git remote set-head origin --auto",
    ]


def test_start_refuses_an_invalid_cap_in_the_working_tree(repo: Path) -> None:
    (repo / "wfctl.json").write_text(json.dumps({"review": {"rounds": -1}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ wfctl.json:",
        "  - review.rounds must be a whole number of 0 or more",
    ]


def test_start_refuses_the_branch_under_review_as_trunk_with_origin_head_set(
    repo: Path,
) -> None:
    """PR-023. With `origin/HEAD` set the branch no longer picks its trunk, but
    one that names itself would still hide every commit."""
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "637-x"}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ the trunk branch is 637-x, the branch under review; check trunk in wfctl.json",
    ]


def test_start_keeps_the_working_trees_roster_whatever_the_trunk_sets(
    tmp_path: Path, repo: Path,
) -> None:
    """FR-011. Only the trunk and the cap come from the default branch. The
    groups still come from the branch, which is where they are edited."""
    declare_on_main(tmp_path, repo, json.dumps({"review": {"groups": [
        {"group": "security", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-3:] == ["s1 claude", "s2 claude", "s3 claude"]


def test_sign_off_works_on_a_branch_that_names_a_different_trunk(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The sign-off lists commits counted against the default branch's trunk, so
    a branch can't move the trunk to shrink what the user reads."""
    git(repo, "branch", "loose", "main")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "loose"}))
    head = commit(repo, "a")

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert any(
        line.endswith(f"✓ signed off through {head[:7]}") for line in result.output.splitlines()
    )


def test_start_on_an_unknown_group_lists_the_groups_there_are(repo: Path) -> None:
    """A typo in a group name would otherwise start nothing and say nothing
    useful."""
    result = run("review", "start", "secruity")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ no review group named 'secruity'",
        "  security",
        "  code",
    ]


def test_start_on_an_invalid_review_key_prints_the_check_config_findings(
    repo: Path,
) -> None:
    """A run started from half a declaration would expect a roster the
    repository never wrote."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": {}}}))

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ wfctl.json:",
        "  - review.groups must be a list",
    ]


# --- review check --------------------------------------------------------------


def _started(repo: Path) -> tuple[Path, str]:
    head = commit(repo, "a")
    started = run("review", "start", "security")
    assert started.exit_code == 0, started.output
    return Path(started.output.splitlines()[2].removeprefix("reports: ")), head


def test_check_prints_the_roster_and_completes_when_every_report_counts(repo: Path) -> None:
    """The roster comes from wfctl's reading of the files, not from the
    coordinator's count, and `complete:` is the line that says the last
    reviewed commit moved."""
    reports, head = _started(repo)
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(head))

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security run 001 · head {head[:7]}",
        "s1 claude ✓",
        "s2 claude ✓",
        "s3 claude ✓",
        f"complete: security reviewed through {head[:7]}",
        "✓ sent review notes to origin",
    ]


def test_check_names_the_reason_each_report_did_not_count(repo: Path) -> None:
    """A ✗ with no reason leaves the coordinator guessing which reviewer to
    run again and what to tell it."""
    reports, head = _started(repo)
    (reports / "s1.md").write_text("Reviewed: 5c4b3a2\n\nVerdict: Approve\n")
    (reports / "s2.md").write_text("No findings.\n\nVerdict: Approve\n")
    (reports / "s3.md").write_text(f"Reviewed: {head[:7]}\n\nNo findings.\n")

    result = run("review", "check", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"security run 001 · head {head[:7]}",
        f"s1 claude ✗ names 5c4b3a2, not {head[:7]}",
        "s2 claude ✗ no Reviewed: line",
        "s3 claude ✗ no verdict at the end",
        "incomplete: 3 of 3 expected reports missing",
    ]


def test_check_with_a_report_missing_is_incomplete(repo: Path) -> None:
    """A reviewer that never wrote is the commonest gap, and it reads as
    `no report` rather than as nothing."""
    reports, head = _started(repo)
    for rid in ("s1", "s2"):
        (reports / f"{rid}.md").write_text(report(head))

    result = run("review", "check", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[-2:] == [
        "s3 claude ✗ no report",
        "incomplete: 1 of 3 expected reports missing",
    ]


def test_check_after_a_report_changed_on_a_complete_run_stays_complete_and_warns(
    repo: Path,
) -> None:
    """The run printed `incomplete` and exited 1 while its records still said
    complete, and the last reviewed commit had already moved."""
    reports, head = _started(repo)
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(head))
    assert run("review", "check", "security").exit_code == 0
    (reports / "s2.md").unlink()

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[2:4] == ["s2 claude ✗ no report", "s3 claude ✓"]
    assert lines[4] == f"complete: security reviewed through {head[:7]}"
    assert re.fullmatch(r"⚠ 1 report no longer counts since the run completed at \S+Z", lines[5])


def test_check_with_no_run_says_how_to_start_one(repo: Path) -> None:
    """Nothing has been reviewed, and the fix is one command away."""
    result = run("review", "check", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ security has no run; run wfctl review start security",
    ]


def test_check_refuses_a_group_name_that_could_leave_the_reviews_folder(repo: Path) -> None:
    """The name becomes a path under `reviews/`, and `../x` would read another
    folder's records as this group's."""
    result = run("review", "check", "../x")

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ no review group named '../x'"]


# --- relay ---------------------------------------------------------------------


def test_relay_saves_the_report_and_says_so(tmp_path: Path, repo: Path) -> None:
    """The line names the reason, which is what the roster will show too."""
    reports, head = _started(repo)
    source = tmp_path / "s2-report.md"
    source.write_text(report(head))

    result = run("relay", "s2", "--reason", "write denied", "--from", str(source))

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["✓ s2 relayed: write denied"]
    assert (reports / "s2.md").read_text().startswith("Relayed: write denied\n")


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_relay_without_a_reason_is_refused(
    tmp_path: Path, repo: Path, reason: str | None
) -> None:
    """A relay with no reason is a report the coordinator wrote for a reviewer,
    with nothing on the roster to show it."""
    reports, head = _started(repo)
    source = tmp_path / "r.md"
    source.write_text(report(head))
    args = ["relay", "s2", "--from", str(source)]
    if reason is not None:
        args += ["--reason", reason]

    result = run(*args)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ a relay needs --reason saying why the reviewer couldn't write",
    ]
    assert not (reports / "s2.md").exists()


def test_relay_without_from_is_refused_and_never_reads_stdin(repo: Path) -> None:
    """A report fed on stdin is usually a heredoc, which puts the report back
    in the command's text, where the guard matches every command a security
    report quotes (research.md R8)."""
    reports, head = _started(repo)

    result = run("relay", "s2", "--reason", "write denied", input=report(head))

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ a relay needs --from naming the file that holds the report",
    ]
    assert not (reports / "s2.md").exists()


def test_relay_reads_only_the_file_even_when_stdin_holds_a_report(
    tmp_path: Path, repo: Path
) -> None:
    """The file is the report. Text on stdin is ignored rather than appended,
    so what's saved is what the coordinator put in the file."""
    reports, head = _started(repo)
    source = tmp_path / "r.md"
    source.write_text(report(head))

    result = run("relay", "s2", "--reason", "write denied", "--from", str(source),
                 input="Reviewed: 5c4b3a2\n\nVerdict: Approve\n")

    assert result.exit_code == 0, result.output
    assert "5c4b3a2" not in (reports / "s2.md").read_text()


def test_relay_of_a_file_that_does_not_exist_names_it(tmp_path: Path, repo: Path) -> None:
    """The coordinator saved the reply somewhere, and the line has to say
    where wfctl looked."""
    _started(repo)
    missing = tmp_path / "nope.md"

    result = run("relay", "s2", "--reason", "write denied", "--from", str(missing))

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ can't read {missing}: No such file or directory",
    ]


def test_relay_of_a_file_that_cannot_be_read_names_it(tmp_path: Path, repo: Path) -> None:
    """A directory passed by mistake is the commonest unreadable `--from`."""
    _started(repo)
    folder = tmp_path / "a-folder"
    folder.mkdir()

    result = run("relay", "s2", "--reason", "write denied", "--from", str(folder))

    assert result.exit_code == 1
    assert result.output.splitlines()[0].startswith(f"✗ can't read {folder}: ")


def test_relay_of_an_empty_file_is_refused(tmp_path: Path, repo: Path) -> None:
    """An empty file is a save that didn't happen, not a report."""
    reports, _ = _started(repo)
    source = tmp_path / "r.md"
    source.write_text("\n\n")

    result = run("relay", "s2", "--reason", "write denied", "--from", str(source))

    assert result.exit_code == 1
    assert result.output.splitlines() == [f"✗ {source} is empty; nothing to relay for s2"]
    assert not (reports / "s2.md").exists()


def test_relay_for_an_id_not_in_the_latest_run_is_refused(
    tmp_path: Path, repo: Path
) -> None:
    """A report under an id nobody launched would count toward nothing, and
    one under another group's letter would land in the wrong run."""
    _, head = _started(repo)
    source = tmp_path / "r.md"
    source.write_text(report(head))

    result = run("relay", "s9", "--reason", "write denied", "--from", str(source))

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ s9 isn't a reviewer in security run 001"]


def test_relay_for_an_id_that_already_has_a_report_is_refused(
    tmp_path: Path, repo: Path
) -> None:
    """Overwriting a report the reviewer wrote would replace its findings with
    the coordinator's copy."""
    reports, head = _started(repo)
    (reports / "s2.md").write_text(report(head))
    source = tmp_path / "r.md"
    source.write_text(report(head))

    result = run("relay", "s2", "--reason", "write denied", "--from", str(source))

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ s2 already has a report in run 001"]


# --- the commands reviews run ----------------------------------------------------


def _with_codex(command: str) -> str:
    return json.dumps({"review": {
        "commands": {"codex": command},
        "groups": [{"group": "security", "reviewers": [
            {"name": "claude", "count": 2}, {"name": "codex", "count": 2}]}],
    }})


def test_start_runs_the_trunks_command_when_the_branch_sets_another(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review skill runs the command `review start` prints. A branch's own
    command ran in its own review before #711, so the agent writing the branch
    chose the shell command its review executed."""
    declare_on_main(tmp_path, repo, _with_codex("codex exec --sandbox read-only"))
    (repo / "wfctl.json").write_text(_with_codex("codex exec --sandbox none"))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "⚠ this branch sets review.commands.codex to `codex exec --sandbox none`, "
        "but wfctl runs `codex exec --sandbox read-only` from origin/main until "
        "the change merges"
    )
    assert lines[4:] == [
        "s1 claude",
        "s2 claude",
        "s3 codex  codex exec --sandbox read-only",
        "s4 codex  codex exec --sandbox read-only",
    ]
    record = json.loads((runs(tmp_path) / "001" / "run.json").read_text())
    assert {r.get("command") for r in record["reviewers"]} == {
        None, "codex exec --sandbox read-only",
    }


def test_start_prints_no_command_warning_when_the_branch_agrees_with_the_trunk(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warning on every start would teach the reader to skip the one that
    matters. A branch cut before the trunk added the command has no
    `wfctl.json` at all, and that isn't a difference the branch made either."""
    declare_on_main(tmp_path, repo, _with_codex("codex exec --sandbox read-only"))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    commit(repo, "a")
    assert not (repo / "wfctl.json").exists()

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert not any(line.startswith("⚠") for line in result.output.splitlines())

    (repo / "wfctl.json").write_text(_with_codex("codex exec --sandbox read-only"))
    commit(repo, "b")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert not any(line.startswith("⚠") for line in result.output.splitlines())


def test_start_leaves_out_a_model_the_trunk_has_no_command_for(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new model's command would otherwise come from the branch after all.
    The run goes ahead on the reviewers that can run, and the warning says the
    branch's command waits on the merge."""
    declare_on_main(tmp_path, repo, _with_codex("codex exec --sandbox read-only"))
    (repo / "wfctl.json").write_text(json.dumps({"review": {
        "commands": {"codex": "codex exec --sandbox read-only", "gemini": "gemini -p"},
        "groups": [{"group": "security", "reviewers": [
            {"name": "claude", "count": 1}, {"name": "gemini", "count": 1}]}],
    }}))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "⚠ this branch sets review.commands.gemini to `gemini -p`, but origin/main "
        "sets no command for gemini, so its reviewers are left out until the "
        "change merges"
    )
    assert lines[4:] == [
        "s1 claude",
        "s2 gemini ✗ unavailable",
        "⚠ gemini: no command in wfctl.json on origin/main; s2 left out of this run",
    ]


def test_start_runs_the_trunks_command_for_a_group_the_branch_removed(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A group the trunk lists still runs on a branch that removed it, with the
    trunk's reviewers. Removing the command too can't take the reviewer's
    command away, and the warning names the command that still runs."""
    declare_on_main(tmp_path, repo, json.dumps({"review": {
        "commands": {"codex": "codex exec --sandbox read-only"},
        "groups": [{"group": "money", "reviewers": [{"name": "codex", "count": 1}]}],
    }}))
    (repo / "wfctl.json").write_text(json.dumps({"review": {"commands": {}}}))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    commit(repo, "a")

    result = run("review", "start", "money")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "⚠ this branch sets no command for codex, but wfctl runs "
        "`codex exec --sandbox read-only` from origin/main until the change merges"
    )
    assert lines[4:] == ["m1 codex codex exec --sandbox read-only"]


@pytest.mark.parametrize(("commands", "problem"), [
    ({"codex": 3}, "review.commands must map each model to a command string"),
    ({"claude": "claude -p"}, "review.commands: claude runs inside the agent and takes no command"),
])
def test_start_refuses_a_trunk_whose_commands_are_not_valid(
    tmp_path: Path, repo: Path, commands: dict[str, object], problem: str
) -> None:
    """The trunk's file also lists the groups the branch must review, and CI
    can't read that list from it either, so `review start` refuses rather than
    falling back to Claude reviewers (`review-commands-from-trunk`)."""
    declare_on_main(tmp_path, repo, json.dumps({"review": {"commands": commands}}))
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert f"✗ wfctl.json at origin/main: {problem}" in result.output.splitlines()
    assert not runs(tmp_path).exists()


# --- models that can't run -----------------------------------------------------


_MIXED = {"review": {
    "commands": {"codex": "codex exec --sandbox read-only"},
    "groups": [{"group": "security", "reviewers": [
        {"name": "claude", "count": 2}, {"name": "codex", "count": 2}]}],
}}


def test_start_marks_a_missing_model_and_says_which_reviewers_it_left_out(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ⚠ line is how a person learns the run is smaller than the
    repository declared."""
    _declare_both(tmp_path, repo, json.dumps(_MIXED))
    monkeypatch.setattr("shutil.which", lambda name: None)
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[3:] == [
        "s1 claude",
        "s2 claude",
        "s3 codex  ✗ unavailable",
        "s4 codex  ✗ unavailable",
        "⚠ codex: `codex` not found on PATH; s3 and s4 left out of this run",
    ]


def test_start_where_no_reviewer_can_run_warns_and_still_exits_0(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run is written so the roster can show why it never completes, and
    start itself did what it was asked."""
    _declare_both(tmp_path, repo, json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "security", "reviewers": [{"name": "codex", "count": 1}]}],
    }}))
    monkeypatch.setattr("shutil.which", lambda name: None)
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == (
        "⚠ no reviewer in security can run; the run can't complete until one can, "
        "or a person signs off"
    )


def test_check_shows_the_unavailable_reason_and_completes_on_the_rest(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unavailable reviewer isn't a missing report, so it doesn't count
    against completion, and the roster still names it."""
    _declare_both(tmp_path, repo, json.dumps(_MIXED))
    monkeypatch.setattr("shutil.which", lambda name: None)
    reports, head = _started(repo)
    for rid in ("s1", "s2"):
        (reports / f"{rid}.md").write_text(report(head))

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[3:] == [
        "s3 codex  ✗ unavailable: `codex` not found on PATH",
        "s4 codex  ✗ unavailable: `codex` not found on PATH",
        f"complete: security reviewed through {head[:7]}",
        "✓ sent review notes to origin",
    ]


def test_check_where_no_reviewer_could_run_says_so(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`0 of 0 expected reports missing` would read as nothing left to do."""
    _declare_both(tmp_path, repo, json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "security", "reviewers": [{"name": "codex", "count": 1}]}],
    }}))
    monkeypatch.setattr("shutil.which", lambda name: None)
    _started(repo)

    result = run("review", "check", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[-1] == "incomplete: no reviewer in security could run"


def test_relay_refuses_dev_stdin(repo: Path) -> None:
    """`--from /dev/stdin` with a heredoc puts the report back in the command's
    text, which is the whole reason `relay` reads a file."""
    reports, head = _started(repo)

    result = run("relay", "s2", "--reason", "write denied", "--from", "/dev/stdin",
                 input=report(head))

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ can't read /dev/stdin: not a regular file"]
    assert not (reports / "s2.md").exists()


def test_start_pads_the_id_column_once_a_group_has_ten_reviewers(repo: Path) -> None:
    """The coordinator reads the model from the second column, and `s10`
    pushed it out of line with `s1` to `s9`."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "security", "reviewers": [{"name": "claude", "count": 10}]}]}}))
    commit(repo, "a")

    lines = run("review", "start", "security").output.splitlines()

    assert lines[3] == "s1  claude"
    assert lines[12] == "s10 claude"


# --- review sign-off -----------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for a person at a terminal. `CliRunner` swaps `sys.stdin` and
    `sys.stdout` for streams that are never a terminal, so the check is patched
    where the command reads it."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)


def test_sign_off_without_a_terminal_refuses(repo: Path) -> None:
    """FR-013. An agent's shell tool has no terminal, so a spelling the guard's
    pattern misses still fails here."""
    commit(repo, "a")

    result = run("review", "sign-off")

    assert result.exit_code == 1
    assert result.output == "✗ wfctl review sign-off needs a person at an interactive terminal\n"
    assert not (state_of(repo.parent) / "reviews" / "sign-off.json").exists()


def test_sign_off_lists_the_commits_then_asks_for_the_head_sha(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """Typing the sha makes the person read what they're signing off. A run is
    not required first, since a sign-off doesn't wait for three rounds."""
    first = commit(repo, "a")
    head = commit(repo, "b")

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security  {first[:7]} a",
        f"security  {head[:7]} b",
        f"code      {first[:7]} a",
        f"code      {head[:7]} b",
        f"Type {head[:7]} to sign off on these commits: ✓ signed off through {head[:7]}",
        "✓ sent review notes to origin",
    ]
    record = json.loads((state_of(tmp_path) / "reviews" / "sign-off.json").read_text())
    assert record["sha"] == head
    assert record["rounds"] == {}
    events = (state_of(tmp_path) / "events.jsonl").read_text()
    assert '"review-sign-off"' in events and head in events


def _event_branches(tmp_path: Path, name: str) -> list[object]:
    lines = (state_of(tmp_path) / "events.jsonl").read_text().splitlines()
    return [e.get("branch") for e in map(json.loads, lines) if e["event"] == name]


def test_a_started_run_and_a_sign_off_name_their_branch_in_the_log(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """`wfctl timings` groups events by the branch each one names, so an event
    with no branch counts for no branch (#1196)."""
    head = commit(repo, "a")
    assert run("review", "start", "security").exit_code == 0
    assert run("review", "sign-off", input=f"{head[:7]}\n").exit_code == 0

    assert _event_branches(tmp_path, "review-start") == ["637-x"]
    assert _event_branches(tmp_path, "review-sign-off") == ["637-x"]


def test_the_first_groups_sign_off_names_its_branch_in_the_log(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    head = commit(repo, "a")

    result = run("review", "sign-off", "--group", "rabbit", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert _event_branches(tmp_path, "review-first-sign-off") == ["637-x"]


def test_sign_off_records_each_groups_rounds_for_the_window_after_it(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The command counts the tally in the issue's round folder as well as the
    branch's runs. Without that, a branch whose rounds another branch on the
    issue started would get a window larger than the cap.

    The tally holds one round more than the branch's runs. With the two equal,
    the test passed with the round folder dropped from the command (code panel
    on #725)."""
    commit(repo, "a")
    start_rounds(2)
    head = commit(repo, "b")
    (resolve_round_dir(repo, "637-x") / "rounds" / "security" / "003").mkdir()

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    record = json.loads((state_of(tmp_path) / "reviews" / "sign-off.json").read_text())
    assert record["rounds"] == {"security": 3}


def test_sign_off_counts_before_it_asks_so_a_run_during_the_prompt_uses_the_window(
    tmp_path: Path, repo: Path, terminal: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run an agent starts while the person reads the prompt belongs to the
    new window. Counted after the prompt, that run would be folded into the
    recorded count, and the window would allow one round more than the cap."""
    from tests.test_review import SECURITY
    from wfctl import _review

    commit(repo, "a")
    start_rounds(2)
    head = commit(repo, "b")

    def typed(prompt: str = "") -> str:
        _review.start(repo, review_folders(repo, "637-x", state_of(tmp_path)), SECURITY, cap=9)
        return head[:7]

    monkeypatch.setattr("builtins.input", typed)

    result = run("review", "sign-off")

    assert result.exit_code == 0, result.output
    record = json.loads((state_of(tmp_path) / "reviews" / "sign-off.json").read_text())
    assert record["rounds"] == {"security": 2}
    assert _review.rounds_in_window(state_of(tmp_path), "security", BRANCH_ID) == 1


def test_sign_off_with_anything_else_typed_records_no_sign_off(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """An `y` or a stray Enter isn't a decision about these commits."""
    commit(repo, "a")

    result = run("review", "sign-off", input="y\n")

    assert result.exit_code == 1
    assert result.output.splitlines()[-1].endswith("✗ not signed off")
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()


def test_sign_off_with_nothing_unreviewed_needs_none(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """There is nothing to sign, so the command doesn't ask."""
    result = run("review", "sign-off")

    assert result.exit_code == 0
    assert result.output == "nothing unreviewed; no sign-off needed\n"
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()


def test_sign_off_that_cannot_say_what_ci_would_count_refuses(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A trunk the working tree declares and `origin` lacks hides its commits
    from the local list, and CI, which measures against `origin/main`, reads
    the sign-off note as covering them. So the sign-off stops before asking,
    rather than covering commits the person was never shown.

    The working tree's `trunk` decides only in a clone with no `origin/HEAD`,
    so this one has none. With it, the default branch's trunk applies and the
    hidden commit is listed."""
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    git(repo, "checkout", "-q", "-b", "x", "main")
    commit(repo, "hidden")
    git(repo, "checkout", "-q", "-B", "637-x", "x")
    commit(repo, "a")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "x"}))

    result = run("review", "sign-off")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        "✗ can't list the commits CI would count as signed off: origin/x doesn't exist",
        "  Check trunk in wfctl.json and git fetch, then sign off again.",
    ]
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()


def test_sign_off_lists_what_a_branch_declared_trunk_would_hide(
    repo: Path, terminal: None,
) -> None:
    """With `origin/HEAD` set, the trunk comes from the default branch, so a
    branch that names its own trunk can't drop a commit from the list the
    person signs off on."""
    git(repo, "checkout", "-q", "-b", "x", "main")
    hidden = commit(repo, "hidden")
    git(repo, "checkout", "-q", "-B", "637-x", "x")
    head = commit(repo, "a")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "x"}))

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert f"security  {hidden[:7]} hidden" in result.output.splitlines()


def test_sign_off_with_no_origin_refuses(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A sign-off made with no `origin` once listed only the local commits.
    An origin added later received its note from `wfctl store reviews`, and
    CI read it as covering a commit only the local `main` had, which nobody
    was shown."""
    git(repo, "remote", "remove", "origin")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "main"}))
    commit(repo, "a")

    result = run("review", "sign-off")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        "✗ can't list the commits CI would count as signed off: origin/main doesn't exist",
        "  Add an origin remote and push the trunk, then sign off again.",
    ]
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()


def test_sign_off_refusal_names_no_trunk_remedy_for_another_error(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The trunk hint once followed every error, so a damaged run record told
    the person to fix `trunk` and fetch, neither of which helps."""
    commit(repo, "a")
    run_dir = state_of(tmp_path) / "reviews" / "security" / "runs" / "001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text("[]")

    result = run("review", "sign-off")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        "✗ can't list the commits CI would count as signed off: "
        f"can't read {run_dir / 'run.json'}: not a JSON object",
    ]


def test_sign_off_after_a_rebase_dropped_the_last_signed_off_commit_still_works(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A sign-off can outlive a rebase and `git gc`, and asking git whether a
    commit it no longer has covers another is an error. Left unchecked, that
    error blocked every later sign-off with a commit only the local trunk
    has, and only a sign-off rewrites the record."""
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = commit(repo, "a")
    gone = "0" * 40
    (state_of(tmp_path) / "reviews").mkdir(parents=True, exist_ok=True)
    (state_of(tmp_path) / "reviews" / "sign-off.json").write_text(json.dumps({"sha": gone}))

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert f"security  {unpushed[:7]} unpushed" in result.output.splitlines()


# --- review groups -------------------------------------------------------------


def test_groups_lists_the_two_built_in_groups_with_no_review_key(repo: Path) -> None:
    """`opening-a-change` runs exactly these lines, in this order, so a
    repository that configures nothing still gets both groups (FR-022)."""
    result = run("review", "groups")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "security  reviewing-security  s1 s2 s3 claude",
        "code      code-review         c1 c2 c3 claude",
    ]


def test_groups_lists_a_custom_group_after_the_built_in_ones(repo: Path) -> None:
    """FR-019. The code group reviews the security group's fixes, and a custom
    group reviews the result of both, whatever order the list gives."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [
            {"group": "money-rules", "skill": "money-rules-review",
             "reviewers": [{"name": "claude", "count": 2}]},
            {"group": "security", "reviewers": [
                {"name": "claude", "count": 1}, {"name": "codex", "count": 1}]},
        ],
    }}))

    result = run("review", "groups")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "security     reviewing-security  s1 claude, s2 codex",
        "code         code-review         c1 c2 c3 claude",
        "money-rules  money-rules-review  m1 m2 claude",
    ]


def test_groups_with_an_invalid_review_key_prints_the_findings(repo: Path) -> None:
    """The skill reads this list to decide what runs, so a broken key stops it
    rather than running the defaults."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": "security"}}))

    result = run("review", "groups")

    assert result.exit_code == 1
    assert result.output.startswith("✗ wfctl.json:\n  - ")


# --- which groups the local commands use (FR-010, FR-010a) -----------------------


MONEY = {"group": "money-rules", "skill": "money-rules-review",
         "reviewers": [{"name": "claude", "count": 2}]}


def trunk_lists(tmp_path: Path, repo: Path, *groups: dict[str, object]) -> None:
    """Land a `wfctl.json` listing `groups` on `origin/main`. The branch never
    merges it, so its own committed file lists none of them."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"groups": list(groups)}}))


def test_start_runs_a_group_the_branch_removed_with_the_trunks_reviewers(
    tmp_path: Path, repo: Path,
) -> None:
    """CI still requires a group the branch dropped, so the branch has to be
    able to run it. Its skill and reviewers come from the trunk's file, the
    only one that still lists it."""
    trunk_lists(tmp_path, repo, MONEY)
    commit(repo, "a")

    result = run("review", "start", "money-rules")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[3:] == ["m1 claude", "m2 claude"]


def test_groups_lists_a_group_the_branch_removed(tmp_path: Path, repo: Path) -> None:
    trunk_lists(tmp_path, repo, MONEY)

    result = run("review", "groups")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == "money-rules  money-rules-review  m1 m2 claude"


def test_start_runs_a_group_only_the_working_tree_lists(repo: Path) -> None:
    """A user tries a new group before committing it. Nothing requires it
    yet, but `review start` takes its reviewers from the working tree."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "audit", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))
    commit(repo, "a")

    result = run("review", "start", "audit")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[3:] == ["a1 claude"]


def test_start_on_a_group_no_list_names_is_refused(tmp_path: Path, repo: Path) -> None:
    trunk_lists(tmp_path, repo, MONEY)

    result = run("review", "start", "nope")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ no review group named 'nope'", "  security", "  code", "  money-rules",
    ]


def test_sign_off_lists_a_group_the_branch_removed(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A sign-off that skipped the trunk's group would write a sign-off the
    guard accepts and CI rejects for the same commits."""
    trunk_lists(tmp_path, repo, MONEY)
    head = commit(repo, "a")

    result = run("review", "sign-off", input="no\n")

    assert f"money-rules  {head[:7]} a" in result.output.splitlines()


def test_relay_refuses_an_id_two_groups_share_and_names_the_one_to_rename(
    tmp_path: Path, repo: Path,
) -> None:
    """A group renamed on the branch leaves the trunk's old name required, so
    both use `m1`, `m2`, and a relay can't tell which run the report belongs
    to. The trunk still needs its group, so the branch's is the one to rename
    (FR-010a)."""
    trunk_lists(tmp_path, repo, MONEY)
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "money", "reviewers": [{"name": "claude", "count": 2}]},
    ]}}))
    source = tmp_path / "r.md"
    source.write_text(report(commit(repo, "a")))

    result = run("relay", "m2", "--reason", "write denied", "--from", str(source))

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ reviewer m2 matches two groups, money-rules and money.",
        "  main still requires money-rules, so rename money in wfctl.json to start with a "
        "different letter.",
    ]


# --- review notes (US2) ----------------------------------------------------------


def note_on(repo: Path, sha: str) -> str | None:
    """The commit's review note, or None when it has none."""
    import subprocess

    shown = subprocess.run(
        ["git", "-C", str(repo), "notes", "--ref=wfctl-review", "show", sha],
        capture_output=True, text=True,
    )
    return shown.stdout.strip() if shown.returncode == 0 else None


def complete_security(repo: Path) -> str:
    reports, head = _started(repo)
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(head))
    return head


def lock_notes(repo: Path) -> Path:
    """Hold the lock on the notes ref, as another worktree's write would."""
    lock = repo / ".git" / "refs" / "notes" / "wfctl-review.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    return lock


def test_check_records_a_completed_run_on_its_head_and_sends_it(
    tmp_path: Path, repo: Path,
) -> None:
    """CI reads the notes on `origin`, so a run that completes only in the
    state directory leaves the PR failing (FR-001, FR-005)."""
    head = complete_security(repo)

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-2:] == [
        f"complete: security reviewed through {head[:7]}",
        "✓ sent review notes to origin",
    ]
    assert note_on(repo, head) == "reviewed by security"
    assert note_on(tmp_path / "origin.git", head) == "reviewed by security"
    reviewed = state_of(tmp_path) / "reviews" / "security" / "last-reviewed.json"
    assert json.loads(reviewed.read_text())["sha"] == head


def test_check_on_an_incomplete_run_records_nothing(repo: Path) -> None:
    _, head = _started(repo)

    assert run("review", "check", "security").exit_code == 1
    assert note_on(repo, head) is None


def test_check_whose_push_fails_warns_and_exits_0(tmp_path: Path, repo: Path) -> None:
    """The run is complete and the note is saved here, so the review itself
    succeeded. `store reviews` is how the note reaches `origin` later."""
    head = complete_security(repo)
    git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2].startswith("⚠ couldn't send review notes: ")
    assert lines[-1] == "  The note is saved here. Run `wfctl store reviews` to send it."
    assert note_on(repo, head) == "reviewed by security"


def test_check_whose_note_write_fails_warns_and_records_it_next_time(repo: Path) -> None:
    """Another worktree can hold the lock on the notes ref. The run is still
    complete in the state directory, and the next check records the note,
    since recording skips a line that's already there (R6)."""
    head = complete_security(repo)
    lock = lock_notes(repo)

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2].startswith("⚠ couldn't write the review note: ")
    assert lines[-1] == "  Run `wfctl review check security` again to record it."
    assert note_on(repo, head) is None

    lock.unlink()
    assert run("review", "check", "security").exit_code == 0
    assert note_on(repo, head) == "reviewed by security"


def test_check_records_the_note_whatever_the_trunks_config_says(
    tmp_path: Path, repo: Path,
) -> None:
    """A broken `review` key on the trunk fails every PR, and the fix is a PR
    whose own reviews must still be recorded (PR-024). `review check` reads
    no group list, so the run's own record is all it needs."""
    head = complete_security(repo)
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": []}))

    assert run("review", "check", "security").exit_code == 0
    assert note_on(repo, head) == "reviewed by security"


def test_check_with_no_trunk_to_find_completes_and_writes_no_note(repo: Path) -> None:
    """CI's range can't be recomputed without the trunk on `origin`, and a
    note written anyway covers whatever commits CI finds under it. The run is
    still complete, since its reviewers all reported."""
    head = complete_security(repo)
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "nope"}))

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-3] == f"complete: security reviewed through {head[:7]}"
    assert lines[-2].startswith("⚠ didn't write the review note: ")
    assert lines[-1] == "  Fix that and run `wfctl review check security` again to record it."
    assert note_on(repo, head) is None


def test_check_writes_no_note_over_a_commit_only_the_local_trunk_has(
    tmp_path: Path, repo: Path,
) -> None:
    """A run leaves out commits on the local `main`, and CI, which sees only
    `origin/main`, reads the note on the head as covering them. A branch cut
    from a `main` with an unpushed commit would pass CI with that commit
    unreviewed."""
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = complete_security(repo)

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2] == (
        f"⚠ didn't write the review note: CI would count 1 commit no security run "
        f"reviewed: {unpushed[:7]}"
    )
    assert lines[-1] == (
        "  It isn't on origin/main. If origin/main is out of date, run git fetch and "
        "`wfctl review check security` again. Otherwise a person has to sign off on it "
        "with `wfctl review sign-off`."
    )
    assert note_on(repo, head) is None


def test_sign_off_lists_a_commit_only_the_local_trunk_has_and_unblocks_the_note(
    repo: Path, terminal: None,
) -> None:
    """`review check` points at a sign-off for a commit no run listed, and the
    local check finds nothing pending on a complete run. So the sign-off
    lists the commit itself. Otherwise the person signs off on commits they
    were never shown, or finds nothing to sign and the PR stays failing."""
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = complete_security(repo)
    assert run("review", "check", "security").exit_code == 0

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert f"security  {unpushed[:7]} unpushed" in result.output.splitlines()
    assert note_on(repo, head) == "signed off by a person"
    assert run("review", "check", "security").exit_code == 0
    assert note_on(repo, head) == "signed off by a person\nreviewed by security"


def test_check_counts_commits_an_earlier_run_reviewed_whose_note_was_not_written(
    repo: Path,
) -> None:
    """With no note on the first run's head, CI counts the second run's note
    from the merge base, so the first run's commits are in the range it
    reads. They were reviewed, and refusing them would leave a sign-off as
    the only way back."""
    first = complete_security(repo)
    lock = lock_notes(repo)
    assert run("review", "check", "security").exit_code == 0
    lock.unlink()
    assert note_on(repo, first) is None

    second = commit(repo, "b")
    started = run("review", "start", "security")
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(report(second))

    assert run("review", "check", "security").exit_code == 0
    assert note_on(repo, second) == "reviewed by security"


def test_check_records_a_group_no_list_names_any_more(repo: Path) -> None:
    """A run started before its group was removed is still a review someone
    ran, and its note is harmless: CI ignores a line for a group it doesn't
    require."""
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "audit", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))
    head = commit(repo, "a")
    started = run("review", "start", "audit")
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    (reports / "a1.md").write_text(report(head))
    (repo / "wfctl.json").unlink()

    assert run("review", "check", "audit").exit_code == 0
    assert note_on(repo, head) == "reviewed by audit"


def test_sign_off_records_and_sends_a_note_on_the_head(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    head = commit(repo, "a")

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == "✓ sent review notes to origin"
    assert note_on(repo, head) == "signed off by a person"
    assert note_on(tmp_path / "origin.git", head) == "signed off by a person"


def test_sign_off_whose_push_fails_names_store_reviews(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    head = commit(repo, "a")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == (
        "  The note is saved here. Run `wfctl store reviews` to send it."
    )


def test_sign_off_whose_note_write_fails_says_to_sign_off_again(
    repo: Path, terminal: None,
) -> None:
    """The sign-off is in the state directory, so the guard allows the PR,
    but CI reads only the note. Signing off again is how it gets written."""
    head = commit(repo, "a")
    lock_notes(repo)

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2].startswith("⚠ couldn't write the review note: ")
    assert lines[-1] == "  Run `wfctl review sign-off` again to record it."


def test_signing_off_again_records_a_note_the_first_sign_off_missed(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """With the head signed off, nothing is unreviewed, and the old command
    stopped there. A note whose write failed would then never be written
    (PR-009)."""
    head = commit(repo, "a")
    lock = lock_notes(repo)
    run("review", "sign-off", input=f"{head[:7]}\n")
    lock.unlink()

    result = run("review", "sign-off")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"✓ recorded the sign-off through {head[:7]} as a review note",
        "✓ sent review notes to origin",
    ]
    assert note_on(tmp_path / "origin.git", head) == "signed off by a person"


def test_signing_off_again_with_the_note_written_needs_nothing(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    head = commit(repo, "a")
    run("review", "sign-off", input=f"{head[:7]}\n")

    result = run("review", "sign-off")

    assert result.output == "nothing unreviewed; no sign-off needed\n"


# --- check reviews (US1) ---------------------------------------------------------


PASS = "✓ Every commit on this PR has been reviewed."
CLOSING = "  Run the review panel. If you already did, run `wfctl store reviews`."


def noted(repo: Path, sha: str, *lines: str) -> None:
    for line in lines:
        git(repo, "notes", "--ref=wfctl-review", "append", "--no-separator", "-m", line, sha)


def test_check_reviews_passes_when_both_groups_noted_the_head(repo: Path) -> None:
    commit(repo, "a")
    head = commit(repo, "b")
    noted(repo, head, "reviewed by security", "reviewed by code")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [PASS]


def test_check_reviews_lists_one_unreviewed_commit_with_its_groups(repo: Path) -> None:
    head = commit(repo, "fix: drop the stale ref")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ 1 commit hasn't been reviewed:",
        f"    {head[:7]} fix: drop the stale ref   (security, code)",
        CLOSING,
    ]


def test_check_reviews_lists_a_commit_only_an_agent_note_covers(repo: Path) -> None:
    """C7 (`maintainer-signs-unreviewed-commits` E3). An older wfctl's recount
    counted this note after the cap's four rounds, so the `review` check passed a
    commit nobody approved. Only the maintainer's sign-off covers it now."""
    for n in range(4):
        noted(repo, commit(repo, f"round {n}"), "reviewed by security", "reviewed by code")
    head = commit(repo, "fix: drop the stale ref")
    noted(repo, head, "signed off by auto-approve")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        "✗ 1 commit hasn't been reviewed:",
        f"    {head[:7]} fix: drop the stale ref   (security, code)",
        CLOSING,
    ]
    assert "auto-approve" not in result.output


def test_check_reviews_lists_each_commit_once_oldest_first(repo: Path) -> None:
    """A commit two groups owe is one line naming both, so the count matches
    what a person has to review, not the number of group and commit pairs."""
    first = commit(repo, "test: cover an empty note")
    noted(repo, first, "reviewed by code")
    second = commit(repo, "fix: drop the stale ref")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ 2 commits haven't been reviewed:",
        f"    {first[:7]} test: cover an empty note   (security)",
        f"    {second[:7]} fix: drop the stale ref     (security, code)",
        CLOSING,
    ]


def test_check_reviews_ignores_an_uncommitted_config_edit(repo: Path) -> None:
    """CI reads the committed files, so a local run that read the working
    tree could pass here and fail there (FR-015)."""
    head = commit(repo, "a")
    noted(repo, head, "reviewed by security", "reviewed by code")
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "audit", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))

    assert run("check", "reviews", "--base", "main").output.splitlines() == [PASS]


def test_a_clean_merge_of_main_on_a_reviewed_branch_needs_no_review(
    tmp_path: Path, repo: Path,
) -> None:
    """GitHub's "Update branch" makes a merge no local machine made. It
    changes nothing the branch wrote, so it mustn't fail the check (SC-003)."""
    head = commit(repo, "a")
    noted(repo, head, "reviewed by security", "reviewed by code")
    push_to_main(tmp_path, repo, "m")
    git(repo, "merge", "-q", "--no-edit", "origin/main")

    assert run("check", "reviews", "--base", "main").output.splitlines() == [PASS]


def test_check_reviews_ignores_a_trunk_key_naming_the_branch_itself(repo: Path) -> None:
    """A PR that names its own branch as trunk would read every commit as
    already on the trunk. CI passes the PR's real base, and that wins
    (FR-015a)."""
    git(repo, "push", "-q", "origin", "637-x")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "637-x"}))
    git(repo, "add", "wfctl.json")
    git(repo, "commit", "-q", "-m", "trunk")
    head = git(repo, "rev-parse", "HEAD")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 1
    assert f"    {head[:7]} trunk   (security, code)" in result.output.splitlines()


def test_check_reviews_requires_a_group_the_pr_adds_and_one_it_removes(
    tmp_path: Path, repo: Path,
) -> None:
    """A group the PR adds runs on that PR, and a group it drops still owes
    its review there, or a PR could skip a review by removing its group
    (R13)."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"groups": [MONEY]}}))
    first = commit(repo, "a")
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "audit", "reviewers": [{"name": "claude", "count": 1}]},
    ]}}))
    git(repo, "add", "wfctl.json")
    git(repo, "commit", "-q", "-m", "add audit")
    head = git(repo, "rev-parse", "HEAD")
    noted(repo, head, "reviewed by security", "reviewed by code")

    result = run("check", "reviews", "--base", "main")

    assert result.exit_code == 1
    assert result.output.splitlines()[1:3] == [
        f"    {first[:7]} a           (money-rules, audit)",
        f"    {head[:7]} add audit   (money-rules, audit)",
    ]


def cause(result: Result) -> str:
    assert result.exit_code == 1, result.output
    (line,) = result.output.splitlines()
    assert line.startswith("✗ can't check reviews: "), line
    return line.removeprefix("✗ can't check reviews: ")


def test_check_reviews_names_a_shallow_clone(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", "--no-single-branch",
         f"file://{tmp_path / 'origin.git'}", str(shallow)],
        check=True,
    )
    git(shallow, "checkout", "-q", "637-x")
    monkeypatch.chdir(shallow)

    assert "shallow" in cause(run("check", "reviews", "--base", "main"))


def test_check_reviews_names_a_missing_trunk(repo: Path) -> None:
    """Without `--base`, the check finds the trunk the way the guard does."""
    commit(repo, "a")
    (repo / "wfctl.json").write_text(json.dumps({"trunk": "nope"}))

    assert cause(run("check", "reviews")) == (
        "can't find the trunk branch; set trunk in wfctl.json"
    )


def test_check_reviews_names_a_base_branch_origin_lacks(repo: Path) -> None:
    commit(repo, "a")

    assert cause(run("check", "reviews", "--base", "develop")) == "origin/develop doesn't exist"


def test_check_reviews_refuses_a_base_that_is_the_branch_under_review(repo: Path) -> None:
    commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")

    assert cause(run("check", "reviews", "--base", "637-x")) == (
        "the trunk branch is 637-x, the branch under review"
    )


def test_check_reviews_names_the_commit_whose_note_it_cannot_read(repo: Path) -> None:
    head = commit(repo, "a")
    noted(repo, head, "reviewed by security")
    blob = git(repo, "notes", "--ref=wfctl-review", "list", head)
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    assert cause(run("check", "reviews", "--base", "main")).startswith(
        f"can't read the note on {head[:7]}: "
    )


def test_check_reviews_names_a_broken_review_key_and_its_side(
    tmp_path: Path, repo: Path,
) -> None:
    """A broken trunk config fails every PR. Falling back to the defaults
    would drop a custom group's requirement with nobody noticing (R13)."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": []}))
    commit(repo, "a")

    assert cause(run("check", "reviews", "--base", "main")) == (
        "wfctl.json at origin/main: review must be an object"
    )


# --- check reviews: rules freshness -----------------------------------------------


def check_with_rules(rules: str, default: str = "main", base: str = "main") -> Result:
    return run(
        "check", "reviews", "--base", base,
        "--rules-commit", rules, "--default-branch", default,
    )


def judged_by(sha: str) -> str:
    return f"  Judged by the review rules at main {sha[:7]}."


def rules_older(contains: str, rules: str) -> str:
    return (
        f"this PR contains main {contains[:7]}, but the review rules come from main "
        f"{rules[:7]}, which doesn't include it. Update the branch to run the check "
        "again under the current rules."
    )


def update_from_main(repo: Path) -> str:
    """Merge `origin/main` the way GitHub's "Update branch" does, and return the head."""
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
    return git(repo, "rev-parse", "HEAD")


def reviewed(repo: Path, head: str) -> None:
    noted(repo, head, "reviewed by security", "reviewed by code")


def test_check_reviews_fails_when_the_rules_are_older_than_the_heads_main(
    tmp_path: Path, repo: Path,
) -> None:
    """The rules commit is an ancestor of the head, so a check that only asked
    whether the head contains it would pass a run judged by old rules (#1318)."""
    old = push_to_main(tmp_path, repo, "m1")
    newest = push_to_main(tmp_path, repo, "m2")
    commit(repo, "a")
    reviewed(repo, update_from_main(repo))

    assert cause(check_with_rules(old)) == rules_older(newest, old)


def test_check_reviews_names_the_rules_commit_on_a_pass(
    tmp_path: Path, repo: Path,
) -> None:
    newest = push_to_main(tmp_path, repo, "m1")
    commit(repo, "a")
    reviewed(repo, update_from_main(repo))

    result = check_with_rules(newest)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [PASS, judged_by(newest)]


def test_check_reviews_names_the_rules_commit_above_the_closing_advice(
    tmp_path: Path, repo: Path,
) -> None:
    """Rules newer than the head's `main` still give a verdict, since GitHub's
    up-to-date rule is what blocks that merge."""
    push_to_main(tmp_path, repo, "m1")
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    head = commit(repo, "fix: drop the stale ref")
    rules = push_to_main(tmp_path, repo, "m2")

    result = check_with_rules(rules)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ 1 commit hasn't been reviewed:",
        f"    {head[:7]} fix: drop the stale ref   (security, code)",
        judged_by(rules),
        CLOSING,
    ]


def stacked_on_parent(tmp_path: Path, repo: Path) -> str:
    """Stack `637-x` on a pushed `637-parent`, merge a `main` newer than the
    parent's into it, review the head, and return the parent's tip."""
    git(repo, "checkout", "-q", "-b", "637-parent", "main")
    parent = commit(repo, "p")
    git(repo, "push", "-q", "origin", "637-parent")
    git(repo, "checkout", "-q", "637-x")
    git(repo, "merge", "-q", "--ff-only", "637-parent")
    commit(repo, "a")
    push_to_main(tmp_path, repo, "m1")
    reviewed(repo, update_from_main(repo))
    return parent


STACKED = [
    "✗ This PR targets 637-parent, so its review check fails until it targets main.",
    "  Once 637-parent merges, change this PR's base to main, which runs the check "
    "again. GitHub changes it for you only when 637-parent's branch is deleted after "
    "the merge. A re-run of this check fails the same way, since it keeps the old base.",
]


def test_check_reviews_fails_a_stacked_pr_until_it_targets_main(
    tmp_path: Path, repo: Path,
) -> None:
    """A stacked PR's run keeps its base on every re-run, so a pass while it
    targets its parent could be re-run after a retarget by hand and stand
    under the parent's rules. Every review is in, and the check still fails,
    but it reports the review state so the stack can be reviewed (#1318)."""
    parent = stacked_on_parent(tmp_path, repo)

    result = check_with_rules(parent, base="637-parent")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        *STACKED, "  So far, every commit on this PR has been reviewed.",
    ]


def test_check_reviews_lists_a_stacked_prs_unreviewed_commits_under_the_reason(
    tmp_path: Path, repo: Path,
) -> None:
    """The review list still works on a stack, under the reason, so the stack's
    reviews can be finished while its parent is open."""
    parent = stacked_on_parent(tmp_path, repo)
    head = commit(repo, "fix: drop the stale ref")

    result = check_with_rules(parent, base="637-parent")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        *STACKED,
        "  So far, 1 commit hasn't been reviewed:",
        f"    {head[:7]} fix: drop the stale ref   (security, code)",
        CLOSING,
    ]


def test_check_reviews_judges_the_same_head_once_its_base_is_main(
    tmp_path: Path, repo: Path,
) -> None:
    """The retarget starts a run whose base is `main`, and that run judges the
    unchanged head under `main`'s current rules."""
    stacked_on_parent(tmp_path, repo)
    rules = git(repo, "rev-parse", "origin/main")

    result = check_with_rules(rules)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [PASS, judged_by(rules)]


def test_check_reviews_fails_a_bad_rules_value_on_a_stacked_pr(
    tmp_path: Path, repo: Path,
) -> None:
    """The values are read before the base is, so a broken workflow fails with
    its own cause rather than the stacked PR's."""
    stacked_on_parent(tmp_path, repo)

    assert cause(check_with_rules("0" * 40, base="637-parent")) == NOT_HERE.format("0" * 40)


def test_check_reviews_without_ci_options_still_checks_a_stacked_branch(
    tmp_path: Path, repo: Path,
) -> None:
    """Only the CI gate refuses a stacked PR. Locally the branch is checked
    against its parent, so a stack can be developed and reviewed."""
    stacked_on_parent(tmp_path, repo)

    result = run("check", "reviews", "--base", "637-parent")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [PASS]


def test_check_reviews_ignores_the_heads_trunk_key_for_freshness(
    tmp_path: Path, repo: Path,
) -> None:
    """The PR can set `trunk`, so measuring against it would let the PR pick
    a branch its old rules are current with."""
    old = push_to_main(tmp_path, repo, "m1")
    git(repo, "push", "-q", "origin", f"{old}:refs/heads/release")
    newest = push_to_main(tmp_path, repo, "m2")
    commit(repo, "wfctl.json", json.dumps({"trunk": "release"}))
    reviewed(repo, update_from_main(repo))

    assert cause(check_with_rules(old)) == rules_older(newest, old)


NOT_HERE = "the review rules commit {} isn't in this checkout"


@pytest.mark.parametrize(
    ("rules", "default", "why"),
    [
        ("0" * 40, "main", NOT_HERE.format("0" * 40)),
        ("nope", "main", NOT_HERE.format("nope")),
        ("HEAD", "develop", "origin/develop doesn't exist"),
        ("", "main", NOT_HERE.format("")),
        ("HEAD", "", "origin/ doesn't exist"),
        ("", "", NOT_HERE.format("")),
    ],
    ids=["missing", "not-a-commit", "no-branch", "empty-rules", "empty-default", "both-empty"],
)
def test_check_reviews_gives_no_verdict_on_a_value_it_cannot_read(
    repo: Path, rules: str, default: str, why: str,
) -> None:
    """The head is fully reviewed, so a check that skipped freshness would pass."""
    reviewed(repo, commit(repo, "a"))

    assert cause(check_with_rules(rules, default)) == why


@pytest.mark.parametrize(
    "option", [("--rules-commit", "HEAD"), ("--default-branch", "main")],
)
def test_check_reviews_refuses_one_freshness_option_alone(
    repo: Path, option: tuple[str, str],
) -> None:
    reviewed(repo, commit(repo, "a"))

    assert cause(run("check", "reviews", "--base", "main", *option)) == (
        "--rules-commit and --default-branch go together"
    )


def test_check_reviews_needs_every_merge_base_under_the_rules_commit(
    tmp_path: Path, repo: Path,
) -> None:
    """A head carrying a branch `main` later merged has two merge bases, and a
    check of the one plain `git merge-base` prints would miss the other."""
    git(repo, "checkout", "-q", "-b", "side", "main")
    side = commit(repo, "s")
    git(repo, "push", "-q", "origin", "side")
    git(repo, "checkout", "-q", "637-x")
    first = push_to_main(tmp_path, repo, "m1")
    commit(repo, "a")
    update_from_main(repo)
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "origin/side")
    head = git(repo, "rev-parse", "HEAD")
    reviewed(repo, head)
    other = tmp_path / "merger"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    git(other, "config", "user.email", "test@test.com")
    git(other, "config", "user.name", "Test")
    git(other, "merge", "-q", "--no-ff", "--no-edit", "origin/side")
    git(other, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    printed = git(repo, "merge-base", head, "origin/main")
    assert printed in (first, side)
    missed = side if printed == first else first

    assert cause(check_with_rules(printed)) == rules_older(missed, printed)


def test_check_reviews_gives_no_verdict_on_a_head_unrelated_to_main(repo: Path) -> None:
    """With no merge base there is nothing for the rules commit to contain,
    and an empty list must not read as every commit being contained."""
    git(repo, "checkout", "-q", "--orphan", "unrelated")
    commit(repo, "a")

    assert cause(check_with_rules("origin/main")) == (
        "this PR shares no commit with origin/main"
    )


def test_check_reviews_passes_a_signed_off_branch_after_an_update(
    tmp_path: Path, repo: Path,
) -> None:
    """A person's sign-off has to survive "Update branch", or every update
    would ask the person again (#1318)."""
    head = commit(repo, "a")
    noted(repo, head, "signed off by a person")
    push_to_main(tmp_path, repo, "m1")
    update_from_main(repo)

    assert run("check", "reviews", "--base", "main").output.splitlines() == [PASS]


# --- store reviews (US4) ---------------------------------------------------------


def recorded(repo: Path) -> str:
    """A commit with a review note on it that hasn't been sent."""
    head = commit(repo, "a")
    noted(repo, head, "reviewed by security")
    return head


def test_store_reviews_sends_the_notes(tmp_path: Path, repo: Path) -> None:
    head = recorded(repo)

    result = run("store", "reviews")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["✓ sent review notes to origin"]
    assert note_on(tmp_path / "origin.git", head) == "reviewed by security"


def test_store_reviews_joins_origins_notes_after_a_rejected_push(
    tmp_path: Path, repo: Path,
) -> None:
    head = recorded(repo)
    git(repo, "push", "-q", "origin", "637-x")
    other = tmp_path / "second"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    git(other, "fetch", "-q", "origin", "637-x")
    noted(other, head, "reviewed by code")
    git(other, "push", "-q", "origin", "refs/notes/wfctl-review")

    result = run("store", "reviews")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "✓ joined origin's review notes with this machine's and sent them",
    ]
    assert note_on(tmp_path / "origin.git", head) == "reviewed by code\nreviewed by security"


@pytest.mark.parametrize("sent", [True, False])
def test_store_reviews_with_nothing_new_says_so(repo: Path, sent: bool) -> None:
    """Once the push worked there's nothing left to send, and saying so is
    the whole answer when no PR has a failed check to rerun."""
    if sent:
        recorded(repo)
        assert run("store", "reviews").exit_code == 0

    result = run("store", "reviews")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["✓ nothing to send; origin has every review note"]


def test_store_reviews_with_nothing_to_send_still_reruns_the_failed_check(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CI failure says to run `store reviews`. When the notes reached
    `origin` while that check was running, there's nothing to send, and the
    check stays failing until something reruns it."""
    from wfctl import _review_notes

    monkeypatch.setattr(
        _review_notes, "rerun", lambda root, branch: _review_notes.Rerun(651, True, None),
    )
    recorded(repo)
    assert run("store", "reviews").exit_code == 0

    result = run("store", "reviews")

    assert result.output.splitlines() == [
        "✓ nothing to send; origin has every review note",
        "↻ reran the failed review check on PR #651",
    ]


def test_store_reviews_with_no_origin_names_it(repo: Path) -> None:
    recorded(repo)
    git(repo, "remote", "remove", "origin")

    result = run("store", "reviews")

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ no origin remote to send review notes to"]


def test_store_reviews_refused_twice_exits_1_with_gits_message(
    tmp_path: Path, repo: Path,
) -> None:
    hook = tmp_path / "origin.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'notes are frozen' >&2\nexit 1\n")
    hook.chmod(0o755)
    recorded(repo)

    result = run("store", "reviews")

    assert result.exit_code == 1
    assert result.output.startswith("✗ couldn't send review notes: ")
    assert "notes are frozen" in result.output


def test_store_reviews_reruns_the_failed_check_after_sending(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`rerun` is tested against a stubbed `gh` in test_review_notes.py. Here
    the line it adds is the point."""
    from wfctl import _review_notes

    monkeypatch.setattr(
        _review_notes, "rerun", lambda root, branch: _review_notes.Rerun(651, True, None),
    )
    recorded(repo)

    result = run("store", "reviews")

    assert result.output.splitlines() == [
        "✓ sent review notes to origin",
        "↻ reran the failed review check on PR #651",
    ]


# --- sign-off behind Claude Code's prompt (#833) -----------------------------------


def test_sign_off_with_no_terminal_under_claude_code_signs_off_without_asking(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code showed the user the command and waited for a yes, and an
    agent's shell has nowhere to type the sha. Reading stdin there would hang
    or fail, so the command must not call `input()` at all."""
    monkeypatch.setenv("CLAUDECODE", "1")

    def no_input(prompt: str = "") -> str:
        raise AssertionError("sign-off asked for the sha under Claude Code")

    monkeypatch.setattr("builtins.input", no_input)
    first = commit(repo, "a")
    head = commit(repo, "b")

    result = run("review", "sign-off", "--head", head[:7])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"security  {first[:7]} a",
        f"security  {head[:7]} b",
        f"code      {first[:7]} a",
        f"code      {head[:7]} b",
        f"✓ signed off through {head[:7]}",
        "✓ sent review notes to origin",
    ]
    record = json.loads((state_of(tmp_path) / "reviews" / "sign-off.json").read_text())
    assert record["sha"] == head


def test_sign_off_with_no_terminal_and_only_wfctl_agent_set_refuses(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user's profile sets `WFCTL_AGENT` in every shell, so it says
    nothing about whether a prompt appeared before the command ran."""
    monkeypatch.setenv("WFCTL_AGENT", "claude")
    commit(repo, "a")

    result = run("review", "sign-off")

    assert result.exit_code == 1
    assert result.output == "✗ wfctl review sign-off needs a person at an interactive terminal\n"
    assert not (state_of(repo.parent) / "reviews" / "sign-off.json").exists()


def test_sign_off_at_a_terminal_still_asks_with_claudecode_set(
    repo: Path, terminal: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At a terminal nobody saw a prompt, so typing the sha is still what
    makes the person read what they're signing off."""
    monkeypatch.setenv("CLAUDECODE", "1")
    commit(repo, "a")

    result = run("review", "sign-off", input="y\n")

    assert result.exit_code == 1
    assert result.output.splitlines()[-1].endswith("✗ not signed off")


def test_sign_off_under_claude_code_without_head_refuses_and_names_the_sha(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code's prompt shows only the command, and the commits print
    after the user approves it. Without a sha in the command, the user approves
    a sign-off without seeing which commit it covers, so a commit the agent
    adds just before would be signed off unseen."""
    monkeypatch.setenv("CLAUDECODE", "1")
    head = commit(repo, "a")

    result = run("review", "sign-off")

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ name the commit Claude Code's prompt approves: run "
        f"`wfctl review sign-off --head {head[:7]}`."
    )
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()
    assert note_on(repo, head) is None


def test_sign_off_under_claude_code_with_an_older_head_refuses(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user approved the sha in the prompt. A commit added after it is
    one they never saw, so the sign-off refuses rather than covering it."""
    monkeypatch.setenv("CLAUDECODE", "1")
    approved = commit(repo, "a")
    head = commit(repo, "b")

    result = run("review", "sign-off", "--head", approved[:7])

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ --head {approved[:7]} isn't the commit being approved, which is "
        f"{head[:7]}. Nothing written."
    )
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()


@pytest.mark.parametrize("named", ["HEAD", "637-x", "abc12"])
def test_sign_off_head_must_be_a_literal_sha(
    repo: Path, monkeypatch: pytest.MonkeyPatch, named: str,
) -> None:
    """`HEAD` or a branch name follows whatever commit lands next, so it shows
    the user nothing fixed. A sha shorter than seven characters is easy to
    misread in the prompt."""
    monkeypatch.setenv("CLAUDECODE", "1")
    commit(repo, "a")

    result = run("review", "sign-off", "--head", named)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ --head takes a commit sha of 7 to 40 hex characters, not {named.lower()!r}."
    )


def test_sign_off_at_a_terminal_checks_a_head_it_is_given(
    repo: Path, terminal: None,
) -> None:
    """At a terminal `--head` is optional, but one that names the wrong
    commit is still a mistake worth stopping before the typed sha."""
    approved = commit(repo, "a")
    commit(repo, "b")

    result = run("review", "sign-off", "--head", approved[:7], input="whatever\n")

    assert result.exit_code == 1
    assert "isn't the commit being approved" in result.output


def test_a_wrong_head_refuses_before_repairing_a_missing_note(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """With the head signed off and its note missing, the sign-off wrote the
    note before it read `--head`, so naming another commit still published a
    note for the head. Found by CodeRabbit on #846."""
    approved = commit(repo, "a")
    head = commit(repo, "b")
    lock = lock_notes(repo)
    run("review", "sign-off", input=f"{head[:7]}\n")
    lock.unlink()

    result = run("review", "sign-off", "--head", approved[:7])

    assert result.exit_code == 1
    assert "isn't the commit being approved" in result.output
    assert note_on(repo, head) is None
    assert note_on(tmp_path / "origin.git", head) is None


# --- sign-off on another branch (#845) -------------------------------------------


def test_sign_off_with_branch_signs_off_that_branch_and_leaves_main_checked_out(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The release script ends on `main`, and the sign-off it printed used to
    start with `git switch`. Switching to the release branch and back left the
    `main` checkout on the release branch after both 0.31.0 cuts, so the next
    `git pull` updated the wrong branch."""
    head = commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    git(repo, "checkout", "-q", "main")

    result = run("review", "sign-off", "--branch", "637-x", input=f"{head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert f"✓ signed off through {head[:7]}" in result.output
    assert git(repo, "symbolic-ref", "--short", "HEAD") == "main"
    assert note_on(repo, head) == "signed off by a person"
    assert note_on(tmp_path / "origin.git", head) == "signed off by a person"


def test_sign_off_with_branch_ahead_of_origin_refuses_and_writes_nothing(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """CI reads the sign-off from a note on the commit the PR's head names. A
    note on a local commit origin doesn't have would leave the check red with
    nothing on screen saying why."""
    pushed = commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    local = commit(repo, "b")
    git(repo, "checkout", "-q", "main")

    result = run("review", "sign-off", "--branch", "637-x", input=f"{local[:7]}\n")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ 637-x is at {local[:7]} and origin/637-x is at {pushed[:7]}. "
        "Push or pull until they match, so the sign-off lands on the commit CI checks.",
    ]
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()
    assert note_on(repo, local) is None


def test_sign_off_with_a_branch_that_does_not_exist_refuses(
    repo: Path, terminal: None,
) -> None:
    """A typo in the release branch's name must not fall back to the
    checked-out branch, which would sign off on something else."""
    result = run("review", "sign-off", "--branch", "release/v9.9.9")

    assert result.exit_code == 1
    assert result.output.splitlines() == ["✗ there's no local branch named release/v9.9.9"]


# --- the first group (#945) ----------------------------------------------------


RABBIT_FIRST = json.dumps({"review": {"groups": [
    {"group": "rabbit", "when": "first", "reviewers": [{"name": "claude", "count": 1}]},
]}})


def _first_panel_reviewed(repo: Path) -> tuple[str, str]:
    """`rabbit` reviews commit a, then `security` and `code` review fix commit
    b, recorded both in the state directory and as notes, the way a run that
    completed here and was pushed leaves them."""
    from tests.test_review import CODE, RABBIT, SECURITY, complete, head_state

    a = commit(repo, "a")
    complete(repo, head_state(repo), RABBIT)
    noted(repo, a, "reviewed by rabbit")
    b = commit(repo, "b")
    complete(repo, head_state(repo), SECURITY)
    complete(repo, head_state(repo), CODE)
    noted(repo, b, "reviewed by security", "reviewed by code")
    return a, b


def test_the_guard_and_ci_agree_the_first_group_owes_nothing_after_its_review(
    tmp_path: Path, repo: Path,
) -> None:
    """SC-004. The guard and `wfctl status` read the state directory, and CI
    reads the notes. Both ask the same check, so both let the PR through, and
    both list a later fix under security and code only (Scenarios 2 and 3)."""
    from wfctl import _review

    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    _first_panel_reviewed(repo)

    assert _review.pending_at_head(repo, "637-x").pending == {}
    assert run("check", "reviews", "--base", "main").exit_code == 0

    c = commit(repo, "c")

    assert _review.pending_at_head(repo, "637-x").pending == {
        "security": (c,), "code": (c,),
    }
    result = run("check", "reviews", "--base", "main")
    assert result.exit_code == 1
    assert f"    {c[:7]} c   (security, code)" in result.output.splitlines()


def test_sign_off_after_the_first_groups_review_lists_nothing_under_it(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """R-007. Sign-off also lists the commits CI would count as reviewed that
    no run listed, and for the first group that is every commit after its one
    review. Without the skip, sign-off would ask for rabbit while the guard
    doesn't."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    _first_panel_reviewed(repo)

    result = run("review", "sign-off")

    assert result.output == "nothing unreviewed; no sign-off needed\n"


def test_check_on_the_first_group_names_its_own_sign_off_for_a_commit_only_the_local_trunk_has(
    tmp_path: Path, repo: Path,
) -> None:
    """The ordinary sign-off also waives security and code, and an agent
    passes on whichever sign-off it reads last. The first group's own
    sign-off is enough for its run, since it needs one review or one sign-off
    on the branch (c1 and c2 on #956)."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = commit(repo, "a")
    started = run("review", "start", "rabbit")
    assert started.exit_code == 0, started.output
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    (reports / "r1.md").write_text(report(head))

    result = run("review", "check", "rabbit")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2] == (
        f"⚠ didn't write the review note: CI would count 1 commit no rabbit run "
        f"reviewed: {unpushed[:7]}"
    )
    assert lines[-1] == (
        "  It isn't on origin/main. If origin/main is out of date, run git fetch and "
        "`wfctl review check rabbit` again. Otherwise ask the user to sign off on rabbit "
        "alone: wfctl review sign-off --group rabbit --head <sha>"
    )
    assert note_on(repo, head) is None


def test_start_before_the_first_group_prints_the_refusal_and_the_sign_off_route(
    tmp_path: Path, repo: Path,
) -> None:
    """The contract's three lines. The third tells the agent what to ask the
    user for when the first group can't run, so it doesn't ask for an
    ordinary sign-off that also skips security and code (PR-015)."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    commit(repo, "a")

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ rabbit runs first, and it hasn't reviewed this branch yet",
        "  Run wfctl review start rabbit, commit fixes for what it finds, then start security.",
        "  If rabbit can't run, ask the user to sign off on rabbit alone: "
        "wfctl review sign-off --group rabbit --head <sha>",
    ]
    assert not runs(tmp_path).exists()


def test_start_ignores_a_first_group_only_the_working_tree_or_branch_marks(
    tmp_path: Path, repo: Path,
) -> None:
    """R-002 and US3 Scenario 2. The trunk alone marks a group first, so a
    `when` the working tree or the branch adds doesn't hold back the others."""
    commit(repo, "a")
    (repo / "wfctl.json").write_text(RABBIT_FIRST)

    assert run("review", "start", "code").exit_code == 0

    commit(repo, "wfctl.json", RABBIT_FIRST)

    assert run("review", "start", "security").exit_code == 0


def _first_sign_off_path(tmp_path: Path) -> Path:
    return state_of(tmp_path) / "reviews" / "first-sign-off.json"


def test_group_sign_off_signs_off_the_first_group_alone(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """FR-006a and Scenario 5. It lists only the first group's commits, writes
    a sign-off covering only that group, and the panel can then start."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    a = commit(repo, "a")
    b = commit(repo, "b")

    result = run("review", "sign-off", "--group", "rabbit", input=f"{b[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"rabbit  {a[:7]} a",
        f"rabbit  {b[:7]} b",
        f"Type {b[:7]} to sign off on these commits: "
        f"✓ signed off rabbit at {b[:7]}; security and code still review every commit",
        "✓ sent review notes to origin",
    ]
    assert json.loads(_first_sign_off_path(tmp_path).read_text())["group"] == "rabbit"
    assert not (state_of(tmp_path) / "reviews" / "sign-off.json").exists()
    assert "signed off for rabbit by a person" in git(
        repo, "notes", "--ref=wfctl-review", "show", b,
    )
    assert run("review", "start", "security").exit_code == 0


def test_group_sign_off_lists_a_commit_only_the_local_trunk_has(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """CI measures the branch against `origin/main`, so a commit only the local
    `main` has is a branch commit there, and the note on the head covers it
    for the first group. The ordinary sign-off lists such a commit. Without
    the same listing here, the person signs the first group off for a commit
    they were never shown."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    a = commit(repo, "a")

    result = run("review", "sign-off", "--group", "rabbit", input=f"{a[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[:2] == [
        f"rabbit  {unpushed[:7]} unpushed",
        f"rabbit  {a[:7]} a",
    ]


def test_group_sign_off_lists_local_trunk_commits_on_a_branch_with_none_of_its_own(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A branch with no commits of its own past the local `main` has nothing
    the first group owes locally, but CI measures against `origin/main` and
    counts every commit only the local `main` has. The sign-off once said "no
    sign-off needed" there, and CI then failed the first group on commits
    nobody was shown."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")

    result = run("review", "sign-off", "--group", "rabbit", input=f"{unpushed[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == f"rabbit  {unpushed[:7]} unpushed"
    assert json.loads(_first_sign_off_path(tmp_path).read_text())["group"] == "rabbit"
    assert "signed off for rabbit by a person" in git(
        repo, "notes", "--ref=wfctl-review", "show", unpushed,
    )


def test_group_sign_off_on_a_branch_with_none_of_its_own_needs_no_second_one(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The branch has no commits of its own, so the first group's sign-off
    never lands on one, and the local check never sees the group as reviewed.
    The sign-off then listed the same local `main` commit on every run and
    asked for the sha again, though the guard and CI were both satisfied, and
    the retry that rewrites a failed note could never be reached."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    first = run("review", "sign-off", "--group", "rabbit", input=f"{unpushed[:7]}\n")
    assert first.exit_code == 0, first.output

    again = run("review", "sign-off", "--group", "rabbit", input="\n")

    assert again.exit_code == 0, again.output
    assert again.output.splitlines()[0] == "rabbit has nothing unreviewed; no sign-off needed"


def test_group_sign_off_writes_a_missing_note_again_on_a_branch_with_none_of_its_own(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """On a branch with no commits of its own, the first group's sign-off sits
    on a commit only the local `main` has. Running `--group` again has to
    reach the retry that rewrites a failed note there too, rather than list
    the commit and ask for the sha again."""
    from wfctl import _review

    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    _review.first_sign_off(state_of(tmp_path), unpushed, "rabbit")

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.output.splitlines()[0] == (
        f"✓ recorded the rabbit sign-off through {unpushed[:7]} as a review note"
    )


def test_sign_off_leaves_out_what_the_first_groups_own_sign_off_covers(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The `--group` form leaves out a commit under the first group's own
    sign-off, and the ordinary sign-off didn't. After a first-group sign-off
    on a commit only the local `main` has, the ordinary sign-off listed that
    commit under the first group again, beside security and code."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    run("review", "sign-off", "--group", "rabbit", input=f"{unpushed[:7]}\n")

    result = run("review", "sign-off", input=f"{unpushed[:7]}\n")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[:2] == [
        f"security  {unpushed[:7]} unpushed",
        f"code      {unpushed[:7]} unpushed",
    ]


def test_sign_off_lists_the_first_groups_local_trunk_commits_on_a_branch_with_none_of_its_own(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The ordinary sign-off skipped the first group whenever the local check
    owed it nothing, reading that as the group having reviewed. On a branch
    with no commits of its own, nothing is owed locally while CI counts the
    commit only the local `main` has for every group, the first included. So
    the person saw it under security and code but not under the first group
    the note also covers."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")

    result = run("review", "sign-off", input=f"{unpushed[:7]}\n")

    assert result.exit_code == 0, result.output
    assert ["rabbit", unpushed[:7], "unpushed"] in [
        line.split() for line in result.output.splitlines()
    ]


def test_group_sign_off_refuses_when_it_cant_list_what_ci_would_count(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The note covers what CI counts, so a sign-off that can't list those
    commits stops before asking, as the ordinary sign-off does. The first group
    gets its own test because it reaches the shared check by its own path, and
    only while it still owes a review."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    commit(repo, "a")
    run_dir = state_of(tmp_path) / "reviews" / "rabbit" / "runs" / "001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text("[]")

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        "✗ can't list the commits CI would count as signed off: "
        f"can't read {run_dir / 'run.json'}: not a JSON object",
    ]
    assert not _first_sign_off_path(tmp_path).exists()


def test_group_sign_off_refuses_a_group_that_is_not_first(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """Scenario 6, "Must keep catching" 8. A sign-off for security alone would
    let a person skip security, which the record decided against."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    commit(repo, "a")

    result = run("review", "sign-off", "--group", "security")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ only the first group can be signed off alone, and that's rabbit",
        "  To sign off every group, run wfctl review sign-off without --group.",
    ]
    assert not (state_of(tmp_path) / "reviews").exists()


def test_group_sign_off_with_no_first_group_refuses(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    commit(repo, "a")

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.exit_code == 1
    assert result.output == (
        "✗ this repository has no first review group, so --group has nothing to sign off\n"
    )
    assert not (state_of(tmp_path) / "reviews").exists()


def test_group_sign_off_refuses_a_head_that_is_not_the_branchs(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """R-009. `--group` keeps `--head`, since the sha in the command is how the
    user sees at the prompt which commit they approve."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    head = commit(repo, "a")

    result = run("review", "sign-off", "--group", "rabbit", "--head", "0000000")

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ --head 0000000 isn't the commit being approved, which is {head[:7]}. "
        "Nothing written."
    )
    assert not _first_sign_off_path(tmp_path).exists()


def test_group_sign_off_with_nothing_owed_writes_nothing(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    b = commit(repo, "a")
    run("review", "sign-off", "--group", "rabbit", input=f"{b[:7]}\n")
    before = _first_sign_off_path(tmp_path).read_text()

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.output == "rabbit has nothing unreviewed; no sign-off needed\n"
    assert _first_sign_off_path(tmp_path).read_text() == before


def test_group_sign_off_writes_a_missing_note_again(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """A failed note write leaves the guard passing and CI failing. Running
    `--group` again is the way back, rather than an ordinary sign-off that
    also skips security and code (PR-014)."""
    from wfctl import _review

    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    head = commit(repo, "a")
    _review.first_sign_off(state_of(tmp_path), head, "rabbit")

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.output.splitlines()[0] == (
        f"✓ recorded the rabbit sign-off through {head[:7]} as a review note"
    )
    assert "signed off for rabbit by a person" in git(
        repo, "notes", "--ref=wfctl-review", "show", head,
    )


def test_group_sign_off_writes_a_missing_note_after_a_later_commit(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The first group's sign-off covers the whole branch, so a commit made
    before the retry leaves nothing owed. The retry has to write the note on
    the commit the user approved, or CI never gets it (CodeRabbit on #956)."""
    from wfctl import _review

    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    approved = commit(repo, "a")
    _review.first_sign_off(state_of(tmp_path), approved, "rabbit")
    later = commit(repo, "b")

    result = run("review", "sign-off", "--group", "rabbit")

    assert result.output.splitlines()[0] == (
        f"✓ recorded the rabbit sign-off through {approved[:7]} as a review note"
    )
    assert "signed off for rabbit by a person" in git(
        repo, "notes", "--ref=wfctl-review", "show", approved,
    )
    assert later not in git(repo, "notes", "--ref=wfctl-review", "list")


def test_prompted_group_sign_off_repairs_the_note_on_the_approved_head(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behind Claude Code's prompt `--head` is required, and the retry names
    the commit the user approved, not the later HEAD. Checking it against HEAD
    refused the repair (CodeRabbit on #956)."""
    from wfctl import _review

    monkeypatch.setenv("CLAUDECODE", "1")
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    approved = commit(repo, "a")
    _review.first_sign_off(state_of(tmp_path), approved, "rabbit")
    commit(repo, "b")

    result = run("review", "sign-off", "--group", "rabbit", "--head", approved[:7])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == (
        f"✓ recorded the rabbit sign-off through {approved[:7]} as a review note"
    )
    assert "signed off for rabbit by a person" in git(
        repo, "notes", "--ref=wfctl-review", "show", approved,
    )


def test_start_with_the_first_group_at_the_cap_asks_for_its_own_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """A first group whose CLI keeps failing reaches the cap without a review.
    An ordinary sign-off would also waive security and code, so the hint names
    the sign-off that skips the first group alone (CodeRabbit on #956)."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    commit(repo, "a")
    start_rounds(4, "rabbit")

    result = run("review", "start", "rabbit")

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ rabbit has run 4 of 4 rounds on this branch, the most review.rounds allows",
        "  If rabbit can't run, ask the user to sign off on rabbit alone: "
        "wfctl review sign-off --group rabbit --head <sha>",
    ]


def test_group_sign_off_offers_the_commit_only_the_local_trunk_has_after_a_refused_note(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """`review check rabbit` refuses the note when CI would count a commit
    only the local `main` has, and names `sign-off --group rabbit` as the way
    out. That sign-off then found nothing owed, since rabbit's run had
    completed, and CI never got a rabbit note (CodeRabbit on #956)."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = commit(repo, "a")
    started = run("review", "start", "rabbit")
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    (reports / "r1.md").write_text(report(head))
    run("review", "check", "rabbit")
    assert note_on(repo, head) is None

    result = run("review", "sign-off", "--group", "rabbit", input=f"{head[:7]}\n")

    assert f"{unpushed[:7]}" in result.output
    assert "signed off for rabbit by a person" in (note_on(repo, head) or "")


def test_sign_off_lists_the_commit_only_the_local_trunk_has_under_the_first_group_after_a_refused_note(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """The ordinary sign-off covers every group, the first included. When
    `review check rabbit` refused the note, the completed run made sign-off
    skip rabbit's commits, so it wrote a note covering a commit the user was
    never shown under rabbit (CodeRabbit on #956)."""
    declare_on_main(tmp_path, repo, RABBIT_FIRST)
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "unpushed")
    git(repo, "checkout", "-q", "-B", "637-x")
    head = commit(repo, "a")
    started = run("review", "start", "rabbit")
    reports = Path(started.output.splitlines()[2].removeprefix("reports: "))
    (reports / "r1.md").write_text(report(head))
    run("review", "check", "rabbit")
    assert note_on(repo, head) is None

    result = run("review", "sign-off", input=f"{head[:7]}\n")

    assert f"rabbit    {unpushed[:7]} unpushed" in result.output.splitlines()


# --- the earlier line (#696) ----------------------------------------------------


def test_only_a_later_run_prints_the_earlier_line(tmp_path: Path, repo: Path) -> None:
    """The coordinator learns from this line that the reports folder holds a
    brief, so a first run, an up-to-date group, and a capped group covered by a
    sign-off print none (FR-001, FR-012)."""
    commit(repo, "a")
    first = run("review", "start", "security")
    second = run("review", "start", "security")

    assert first.exit_code == 0 and second.exit_code == 0, second.output
    assert not any(line.startswith("earlier:") for line in first.output.splitlines())
    lines = second.output.splitlines()
    assert lines[2] == f"reports: {private_runs(repo) / '002'}/"
    assert lines[3] == "earlier: run 001 · none completed · findings unrecorded · brief.md"
