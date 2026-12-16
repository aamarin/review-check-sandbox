"""A group's review rounds belong to the issue a branch names, not to the branch name.

Before this, `wfctl review start` counted run folders under a state folder named
after the full branch. Renaming the branch with `git branch -m` gave an agent at
the cap an empty folder and three more rounds, and nothing recorded that the cap
was passed (#666). These tests rename a real branch, since a test that never
renames can't see the failure.

`WFCTL_STATE_DIR` stays unset here, so these tests cover the default location.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import BRANCH_ID, give_id
from tests.test_key_pattern import _configure_key_pattern
from tests.test_review import commit, git, push_to_main, review_repo
from tests.test_review_agent_sign_off import fix, rounds, sign
from wfctl import _review, evidence
from wfctl.core import _paths
from wfctl.cli import app


pytestmark = pytest.mark.usefixtures("ask_rules_installed")

OLD = "626-review-round-cap"
NEW = "983-new-name"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    git(repo, "branch", "-m", "626-review-round-cap")
    # After the rename, since an ID from before one doesn't count.
    give_id(repo, "626-review-round-cap")
    commit(repo, "a")
    return repo


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def start_rounds(n: int) -> None:
    for _ in range(n):
        assert run("review", "start", "security").exit_code == 0


def test_a_rename_keeps_the_round_count(repo: Path) -> None:
    """The reproduction from #666: security is at 4 of 4, then the branch is renamed."""
    start_rounds(4)
    git(repo, "branch", "-m", "626-round-cap")

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert (
        "security has used 4 of 4 rounds in delivery 1 of #626, and 4 of them ran on this branch"
    ) in result.output


def test_a_rename_keeps_the_count_of_runs_recorded_before_the_tally(repo: Path) -> None:
    """A branch with three runs on disk and no tally starts a fourth. The tally
    has to reach 4, not 1, or a rename lowers the count by the runs it never saw."""
    start_rounds(3)
    shutil.rmtree(_paths.resolve_round_dir(repo, "626-review-round-cap") / "rounds")
    for p in state(repo, "626-review-round-cap").rglob("delivery.json"):
        p.unlink()
    start_rounds(1)
    git(repo, "branch", "-m", "626-round-cap")

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert (
        "security has used 4 of 4 rounds in delivery 1 of #626, and at most 4 of them ran on "
        "this branch, since 3 don't record which branch ran them"
    ) in result.output


def test_a_second_branch_on_the_same_issue_shares_the_count(repo: Path) -> None:
    """A stacked PR for issue 626 with another slug is not a way past the cap.
    The cost is that it starts with the rounds the first branch used."""
    start_rounds(4)
    git(repo, "checkout", "-q", "-b", "626-hotfix-typo")
    commit(repo, "b")

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert "and 0 of them ran on this branch" in result.output


def test_another_issue_starts_its_own_count(repo: Path) -> None:
    start_rounds(4)
    git(repo, "checkout", "-q", "-b", "627-unrelated")
    commit(repo, "b")

    result = run("review", "start", "security")

    assert result.exit_code == 0, result.output
    assert "run 001 · delivery 1 · round 1 of 4" in result.output


def test_a_rename_drops_the_branchs_sign_off_and_the_cap_still_holds(repo: Path) -> None:
    """A sign-off says which commits one branch had reviewed, and CI reads that
    from notes on the branch, so it stays in the branch's folder. A rename then
    loses it, which costs the user a second sign-off and opens no way past the cap."""
    start_rounds(4)
    head = git(repo, "rev-parse", "HEAD")
    _review.sign_off(_paths.resolve_agent_dir(repo, "626-review-round-cap"), head, BRANCH_ID)
    git(repo, "branch", "-m", "626-round-cap")

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert (
        "security has used 4 of 4 rounds in delivery 1 of #626, and 4 of them ran on this branch"
    ) in result.output


def test_a_review_finished_on_a_stacked_branch_does_not_cover_its_parent(repo: Path) -> None:
    """Two branches on issue 626, the second stacked on the first. CI counts the
    parent's reviewed commits from notes reachable from the parent, which cannot
    see a note on the child. If the child's completed run moved a last reviewed
    commit that the parent also reads, past the parent's head, the guard would
    pass the parent locally and CI would reject it (the Codex finding on #673).
    So the child's coverage has to land in the child's own folder."""
    parent = "626-review-round-cap"
    git(repo, "checkout", "-q", "-b", "626-hotfix-typo")
    head = commit(repo, "b")
    started = run("review", "start", "security")
    reports = Path(started.output.splitlines()[1].removeprefix("reports: "))
    for rid in ("s1", "s2", "s3"):
        (reports / f"{rid}.md").write_text(
            f"Reviewed: {head[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
        )
    assert run("review", "check", "security").exit_code == 0

    child_dir = _paths.resolve_agent_dir(repo, "626-hotfix-typo")
    assert _review.last_reviewed(child_dir, "security") == head
    assert _review.last_reviewed(_paths.resolve_agent_dir(repo, parent), "security") is None
    assert _review.last_reviewed(_paths.resolve_round_dir(repo, parent), "security") is None
    assert _review.rounds_tallied(_paths.resolve_round_dir(repo, parent), "security") == 1


def test_a_branch_naming_no_issue_keeps_its_own_state(repo: Path) -> None:
    """`main` and similar branches carry no key to share, so they stay keyed by name."""
    assert _paths.resolve_round_dir(repo, "scratch") == _paths.resolve_agent_dir(repo, "scratch")


def test_the_issue_folder_cannot_collide_with_a_branch_folder(repo: Path) -> None:
    """Branch folders sit beside the issue folder under the project. git refuses a
    ref name that starts with a dot, so no branch can take the issue folder's name."""
    shared = _paths.resolve_round_dir(repo, "626-review-round-cap", create=False)
    holder = shared.parent

    assert holder.name.startswith(".")
    assert holder.parent == _paths.project_state_dir(repo)
    refused = subprocess.run(
        ["git", "check-ref-format", f"refs/heads/{holder.name}"], cwd=repo,
    )
    assert refused.returncode != 0


def linked_worktree(repo: Path, branch: str, *, tracker: bool = True) -> Path:
    """A linked worktree on `branch`, as `workmux add` leaves one. The manifest is
    what tells wfctl the repository has a tracker, so the refusal applies."""
    wt = repo.parent / "wt"
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    if tracker:
        (wt / ".wf-skills-manifest.json").write_text('{"tracker": "github"}')
    return wt


def test_a_worktree_branch_naming_no_issue_cannot_start_a_round(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bypass the issue-keyed folder leaves: `git branch -m 626-x scratch` names
    no issue, so the count would restart in the branch's own empty folder. A
    worktree needs an issue to start a session, and a round needs one too."""
    monkeypatch.chdir(linked_worktree(repo, "scratch"))

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert "'scratch' names no issue" in result.output
    assert "git branch -m <key>-scratch" in result.output


def test_a_worktree_branch_naming_an_issue_can_start_a_round(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(linked_worktree(repo, "628-other"))

    assert run("review", "start", "security").exit_code == 0


def test_a_repository_with_no_tracker_is_never_asked_for_an_issue(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`wfctl start` makes the same exemption, since a repo that declined a tracker
    has no issues to name."""
    monkeypatch.chdir(linked_worktree(repo, "scratch", tracker=False))

    assert run("review", "start", "security").exit_code == 0


def test_the_main_checkout_can_start_a_round_on_any_branch(repo: Path) -> None:
    git(repo, "branch", "-m", "scratch")

    assert run("review", "start", "security").exit_code == 0


def test_a_detached_worktree_is_refused_with_a_remedy_that_works(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A detached HEAD has no branch to rename, so `git branch -m` fails there.
    `resolve_branch` also hands back the short hash, and an all-digit hash parses
    as an issue key, so the detached test has to run before the key test."""
    wt = linked_worktree(repo, "628-other")
    git(wt, "checkout", "-q", "--detach")
    monkeypatch.chdir(wt)

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert "detached HEAD" in result.output
    assert "git switch -c <key>-<slug>" in result.output
    assert "git branch -m" not in result.output


def test_a_round_that_loses_the_race_for_a_folder_takes_the_next_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two branches on one issue start a round together and both read a tally of
    zero. The loser's folder already exists, and it used to spend its turn on that
    collision and record nothing, so the cap let one extra round through (s2 on
    #673). It has to land on the next number, so both rounds are counted."""
    rounds = _paths.resolve_round_dir(repo, "626-review-round-cap")
    (_review._tally_dir(rounds, "security") / "001").mkdir(parents=True)
    monkeypatch.setattr(_review, "rounds_tallied", lambda *_: 0)
    _review._tally_round(rounds, "security", 0)
    monkeypatch.undo()

    assert _review.rounds_tallied(rounds, "security") == 2


# --- what keeps the count within one delivery ---------------------------------------


def test_a_new_process_at_the_cap_is_refused(repo: Path) -> None:
    """C4 of #1207. A restarted session reads the delivery record from disk."""
    start_rounds(4)

    result = subprocess.run(
        [sys.executable, "-c", "from wfctl.cli import app; app()", "review", "start", "security"],
        cwd=repo, capture_output=True, text=True,
    )

    assert result.returncode == 1, result.stdout
    assert "security has used 4 of 4 rounds" in result.stdout


def test_a_rebase_at_the_cap_is_refused(tmp_path: Path, repo: Path) -> None:
    """C5 of #1207. The rebased commits are new, and the rounds are not."""
    start_rounds(4)
    push_to_main(tmp_path, repo, "trunk")
    git(repo, "rebase", "-q", "origin/main")

    assert run("review", "start", "security").exit_code == 1


def test_a_branch_made_after_the_merge_keeps_the_open_deliverys_count(repo: Path) -> None:
    """C8 of #1207. A merge doesn't open a delivery. Only the user does."""
    start_rounds(4)
    git(repo, "push", "-q", "origin", f"{OLD}:main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "checkout", "-q", "-b", "626-after-merge", "origin/main")
    commit(repo, "b")

    assert run("review", "start", "security").exit_code == 1


@pytest.mark.parametrize(("used", "said"), [(4, "4 of 4 rounds"), (3, "round 4 of 4")])
def test_the_rounds_an_older_wfctl_ran_still_count(repo: Path, used: int, said: str) -> None:
    """C61 of #1207. An older wfctl left bare tally folders and no record, and an
    upgrade partway through a delivery gives none of those rounds back."""
    start_rounds(used)
    issue = _paths.resolve_round_dir(repo, OLD)
    for named in issue.glob("rounds/security/*/round.json"):
        named.unlink()
    (issue / "deliveries.json").unlink()

    assert said in run("review", "start", "security").output


# --- a rename to another issue's number ----------------------------------------------


def state(repo: Path, branch: str) -> Path:
    return _paths.resolve_agent_dir(repo, branch)


def capped(repo: Path, branch: str) -> tuple[str, ...]:
    """The groups `wfctl status` reads as at the cap."""
    found = _review.pending_at_head(repo, branch, for_status=True)
    assert found.error is None
    return found.capped


def refused_at_the_cap(repo: Path, branch: str, earlier: str) -> None:
    result = run("review", "start", "security")
    assert result.exit_code == 1, result.output
    assert "4 of 4 rounds" in result.output
    # A branch with no issue has no delivery to name, so its message stays short.
    here = "and 4 of them ran on this branch" if branch[0].isdigit() else "rounds on this branch"
    assert here in result.output
    assert f"4 of them ran while this branch was named {earlier}" in result.output
    assert "security" in capped(repo, branch)


def person_signs_off(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Result:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    head = git(repo, "rev-parse", "HEAD")
    result = CliRunner().invoke(app, ["review", "sign-off"], input=f"{head[:7]}\n")
    assert result.exit_code == 0, result.output
    return result


def test_a_rename_to_another_issue_at_the_cap_stays_at_the_cap(repo: Path) -> None:
    """C67 of #1207. The new number's tally is empty, so the rename used to give
    the branch 4 new rounds with nobody asked."""
    start_rounds(4)
    git(repo, "branch", "-m", NEW)

    refused_at_the_cap(repo, NEW, OLD)


def test_a_rename_to_another_issue_below_the_cap_keeps_its_rounds(repo: Path) -> None:
    """C67 of #1207."""
    start_rounds(2)
    git(repo, "branch", "-m", NEW)

    assert "delivery 1 · round 3 of 4" in run("review", "start", "security").output


def test_a_copy_to_another_issue_stays_at_the_cap(repo: Path) -> None:
    """C68 of #1207. `git branch -c` writes a different reflog entry."""
    start_rounds(4)
    git(repo, "branch", "-c", NEW)
    git(repo, "checkout", "-q", NEW)

    refused_at_the_cap(repo, NEW, OLD)


def test_a_rename_in_a_linked_worktree_stays_at_the_cap(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C68 of #1207. Every wfctl branch lives in a linked worktree."""
    wt = linked_worktree(repo, "628-other")
    monkeypatch.chdir(wt)
    start_rounds(4)
    git(wt, "branch", "-m", NEW)

    refused_at_the_cap(wt, NEW, "628-other")


def test_each_round_counts_once_through_several_renames(repo: Path) -> None:
    """C69 of #1207. After the rename back, the first name is the current one, and
    its round is already in that issue's tally."""
    said = []
    for name in (OLD, "700-second", "800-third", OLD):
        if name != git(repo, "branch", "--show-current"):
            git(repo, "branch", "-m", name)
        said.append(run("review", "start", "security").output.splitlines()[0])
        git(repo, "commit", "-q", "--amend", "-m", f"as {name}")

    assert [f"round {n} of 4" in line for n, line in enumerate(said, start=1)] == [True] * 4, said
    assert run("review", "start", "security").exit_code == 1


def test_a_rename_into_a_used_issue_charges_only_the_renamed_branch(repo: Path) -> None:
    """C70 of #1207. The issue's other branch never ran the earlier round."""
    start_rounds(1)
    git(repo, "checkout", "-q", "-b", "983-other", "main")
    commit(repo, "b")
    start_rounds(3)
    git(repo, "branch", "-m", OLD, NEW)

    git(repo, "checkout", "-q", NEW)
    assert run("review", "start", "security").exit_code == 1
    git(repo, "checkout", "-q", "983-other")
    assert "round 4 of 4" in run("review", "start", "security").output


def test_a_rename_into_an_issue_reviewed_before_this_change_counts_no_round_twice(
    repo: Path,
) -> None:
    """C22 of #1207. The issue's 2 rounds name no branch, and this branch's 2 runs
    are stored under another issue. They can't also stand in for the issue's."""
    start_rounds(2)
    git(repo, "checkout", "-q", "-b", "983-other", "main")
    commit(repo, "b")
    start_rounds(2)
    for p in state(repo, OLD).parent.rglob("*.json"):
        if p.name in ("round.json", "delivery.json", "deliveries.json"):
            p.unlink()
    git(repo, "branch", "-m", OLD, NEW)
    git(repo, "checkout", "-q", NEW)

    result = run("review", "start", "security")

    assert (
        "security has used 4 of 4 rounds in delivery 1 of #983, and 2 of them ran on this branch"
    ) in result.output
    assert f"2 of them ran while this branch was named {OLD}" in result.output


# --- what ends the earlier rounds -----------------------------------------------------


@pytest.fixture
def renamed(repo: Path) -> Path:
    """`983-new-name`, which used 4 of 4 rounds as `626-review-round-cap`."""
    start_rounds(4)
    git(repo, "branch", "-m", NEW)
    return repo


def test_a_full_sign_off_ends_the_earlier_rounds(
    renamed: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C71 of #1207."""
    person_signs_off(renamed, monkeypatch)
    commit(renamed, "b")

    assert "round 1 of 4" in run("review", "start", "security").output


@pytest.mark.parametrize(
    "fields", [{}, {"earlier": []}, {"earlier": {OLD: 4}}, {"earlier": {OLD: {"security": "4"}}}],
    ids=["missing", "a list", "a bare count", "a count as text"],
)
def test_a_sign_off_that_records_no_earlier_rounds_ends_none(
    renamed: Path, fields: dict[str, Any],
) -> None:
    """C71 of #1207. An older wfctl writes no such field. Reading it as none gives
    fewer rounds, never more."""
    head = git(renamed, "rev-parse", "HEAD")
    _review.sign_off(state(renamed, NEW), head, BRANCH_ID, {})
    path = state(renamed, NEW) / "reviews" / "sign-off.json"
    path.write_text(json.dumps({"sha": head, "at": "x", "rounds": {}, **fields}))
    commit(renamed, "b")

    refused_at_the_cap(renamed, NEW, OLD)


def test_a_sign_off_of_the_first_group_alone_ends_no_earlier_rounds(renamed: Path) -> None:
    """C71 of #1207."""
    _review.first_sign_off(state(renamed, NEW), git(renamed, "rev-parse", "HEAD"), "rabbit")

    refused_at_the_cap(renamed, NEW, OLD)


def test_a_delivery_opened_here_ends_the_earlier_rounds_for_good(renamed: Path) -> None:
    """C71 of #1207. They stay ended when another branch opens the next delivery,
    and when this branch is renamed again within its issue."""
    evidence.open_delivery(renamed, NEW, 2)
    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output

    git(renamed, "branch", "983-other")
    evidence.open_delivery(renamed, "983-other", 3)
    assert "delivery 3 · round 1 of 4" in run("review", "start", "security").output

    git(renamed, "branch", "-m", "983-newer-name")
    assert "delivery 3 · round 2 of 4" in run("review", "start", "security").output


def test_a_delivery_opened_from_another_branch_ends_no_earlier_rounds_here(renamed: Path) -> None:
    """C71 of #1207. The user decided about the other branch's rounds."""
    git(renamed, "branch", "983-other", "main")
    evidence.open_delivery(renamed, "983-other", 2)

    refused_at_the_cap(renamed, NEW, OLD)


def test_a_delivery_opened_from_one_copy_changes_nothing_for_the_other(repo: Path) -> None:
    """C71 of #1207. Neither copy came from the other."""
    start_rounds(4)
    git(repo, "branch", "-c", "983-a")
    git(repo, "branch", "-c", OLD, "983-b")
    evidence.open_delivery(repo, "983-a", 2)

    git(repo, "checkout", "-q", "983-a")
    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output
    git(repo, "checkout", "-q", "983-b")
    refused = run("review", "start", "security")
    assert refused.exit_code == 1, refused.output


def test_a_delivery_opened_by_the_branch_a_copy_came_from_changes_nothing_for_it(
    renamed: Path,
) -> None:
    """C71 of #1207. `983-b`'s reflog names `983-new-name` as a copy and the old
    name as a rename, so reading both alike would give `983-b` 4 new rounds."""
    git(renamed, "branch", "-c", "983-b")
    evidence.open_delivery(renamed, NEW, 2)
    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output

    git(renamed, "checkout", "-q", "983-b")
    assert run("review", "start", "security").exit_code == 1


# --- names with no issue, and a shared folder ------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"), [(OLD, "scratch"), ("scratch", NEW), ("scratch", "scratch-2")],
)
def test_a_name_with_no_issue_hides_no_rounds(repo: Path, before: str, after: str) -> None:
    """C72 of #1207. In the main checkout a branch needs no issue, so each of these
    renames would otherwise start at round 1."""
    if before != OLD:
        git(repo, "branch", "-m", before)
    start_rounds(4)
    git(repo, "branch", "-m", after)

    refused_at_the_cap(repo, after, before)


def test_a_shared_state_folder_counts_each_round_once(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C72 of #1207. With `WFCTL_STATE_DIR` set, both names read the same runs."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    start_rounds(2)
    git(repo, "branch", "-m", NEW)

    assert "round 3 of 4" in run("review", "start", "security").output


def test_a_rename_before_any_review_costs_nothing(repo: Path) -> None:
    """C74 of #1207."""
    git(repo, "branch", "-m", NEW)

    assert "round 1 of 4" in run("review", "start", "security").output


def test_a_branch_with_no_reflog_counts_as_before(repo: Path) -> None:
    """C74 of #1207. Git forgets a rename when its entry expires, and wfctl can't
    see one that git doesn't record."""
    start_rounds(2)
    git(repo, "branch", "-m", NEW)
    git(repo, "reflog", "expire", "--expire=now", "--all")

    assert "round 1 of 4" in run("review", "start", "security").output


def test_a_detached_head_in_the_main_checkout_can_start_a_round(repo: Path) -> None:
    """C74 of #1207. It has no local branch, so it has no earlier names."""
    git(repo, "checkout", "-q", "--detach")

    assert "round 1 of 4" in run("review", "start", "security").output


# --- the agent's sign-off after a rename ----------------------------------------------


def grant(repo: Path, branch: str) -> None:
    give_id(repo, branch)
    evidence.grant_auto_approve(state(repo, branch), True, BRANCH_ID)


def agent_is_refused(repo: Path, branch: str) -> None:
    tip = fix(repo)
    result = sign(tip)
    assert result.exit_code == 1, result.output
    assert f"✗ this branch ran reviews as {OLD}, so a person has to sign off" in result.output
    found = _review.pending_at_head(repo, branch, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open


@pytest.mark.parametrize("name", ["626-round-cap", NEW])
def test_the_agent_cannot_sign_off_past_a_rename(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """C73 of #1207. The blocker stays in the old name's folder, where the check
    of the last run doesn't look, so the rename used to hide it."""
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "branch", "-m", name)
    grant(repo, name)

    agent_is_refused(repo, name)

    person_signs_off(repo, monkeypatch)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def test_neither_a_delivery_nor_a_first_group_sign_off_lets_the_agent_past_a_rename(
    repo: Path,
) -> None:
    """C73 of #1207. Neither one accepts what the earlier rounds found."""
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "branch", "-m", NEW)
    grant(repo, NEW)
    evidence.open_delivery(repo, NEW, 2)
    rounds(repo, 4)
    agent_is_refused(repo, NEW)

    _review.first_sign_off(state(repo, NEW), git(repo, "rev-parse", "HEAD"), "rabbit")
    agent_is_refused(repo, NEW)


# --- the agent's sign-off on a second branch -------------------------------------------


SECOND = "626-second"


def agent_is_refused_with_rounds_elsewhere(repo: Path, here: int) -> None:
    result = sign(fix(repo))
    assert result.exit_code == 1, result.output
    assert (
        f"✗ security has used 4 of 4 rounds in delivery 1 of #626, and {here} of them ran on "
        "this branch, so a person has to sign off"
    ) in " ".join(result.output.split())
    found = _review.pending_at_head(repo, SECOND, for_status=True)
    assert set(found.capped) == {"security", "code"}
    assert not found.agent_may_sign and not found.agent_sign_off_open


def test_the_agent_cannot_sign_off_from_a_new_branch_that_ran_no_review(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The blocker stays in the first branch's folder, and unlike a rename, a new
    branch's reflog names no earlier branch. The issue's count still read 4 of 4, so
    the agent could sign off past the blocker. Once a person signs off and the
    rounds run here, the agent signs off as before."""
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)

    agent_is_refused_with_rounds_elsewhere(repo, 0)

    person_signs_off(repo, monkeypatch)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def test_one_clean_run_here_does_not_hide_a_blocker_from_another_branch(repo: Path) -> None:
    """Code review c1, run 001. The second branch had a clean run of its own, so
    asking only for a run here let the agent past the blocker the first branch
    found in round 4. Merging that branch carries its review notes but not its
    reports, so GitHub's recount passes too."""
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    rounds(repo, 1)
    git(repo, "checkout", "-q", OLD)
    rounds(repo, 3, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", SECOND)
    git(repo, "merge", "-q", "--no-edit", OLD)

    agent_is_refused_with_rounds_elsewhere(repo, 1)


def test_a_run_from_before_the_persons_sign_off_does_not_let_the_agent_sign_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second branch has a clean run of its own, but the person's sign-off came
    after it. The rounds used since then ran on the first branch, where they found a
    blocker the person never saw."""
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    rounds(repo, 1)
    fix(repo)
    person_signs_off(repo, monkeypatch)

    git(repo, "checkout", "-q", OLD)
    fix(repo)
    person_signs_off(repo, monkeypatch)
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", SECOND)
    git(repo, "merge", "-q", "--no-edit", OLD)

    agent_is_refused_with_rounds_elsewhere(repo, 0)


def test_rounds_that_name_no_branch_stop_the_agent(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review s1 and s2, run 002. An older wfctl recorded no branch for a
    round, and this branch's own runs stand in for it in the message. Here those
    runs came before the person's sign-off, and the rounds since then ran on the
    first branch, so the agent signed off past a blocker. Once a person signs off
    and the rounds run here, each one names this branch."""
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    rounds(repo, 4)
    fix(repo)
    person_signs_off(repo, monkeypatch)
    git(repo, "checkout", "-q", OLD)
    fix(repo)
    person_signs_off(repo, monkeypatch)
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", SECOND)
    git(repo, "merge", "-q", "--no-edit", OLD)
    for p in state(repo, SECOND).parent.rglob("*.json"):
        if p.name in ("round.json", "delivery.json", "deliveries.json"):
            p.unlink()

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    assert (
        "✗ security has used 4 of 4 rounds in delivery 1 of #626, and at most 4 of them ran "
        "on this branch, since 4 don't record which branch ran them, so a person has to "
        "sign off"
    ) in " ".join(result.output.split())
    assert "at most 4 of them ran on this branch" in run("review", "start", "security").output
    found = _review.pending_at_head(repo, SECOND, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open

    person_signs_off(repo, monkeypatch)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def second_signs_off_on_runs_no_tally_counted(
    repo: Path, monkeypatch: pytest.MonkeyPatch, *, older: bool,
) -> None:
    """The second branch has 4 runs from before the tally existed, and a person signs
    off on them, with an older wfctl if `older`. The first branch then runs 4 rounds
    and finds a blocker, and the second one merges it."""
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    rounds(repo, 4)
    shutil.rmtree(_paths.resolve_round_dir(repo, SECOND) / "rounds")
    for p in state(repo, SECOND).parent.rglob("*.json"):
        if p.name in ("delivery.json", "deliveries.json"):
            p.unlink()
    fix(repo)
    if older:
        _review.sign_off(
            state(repo, SECOND), git(repo, "rev-parse", "HEAD"), BRANCH_ID,
            {"security": 4, "code": 4},
        )
    else:
        person_signs_off(repo, monkeypatch)
    git(repo, "checkout", "-q", OLD)
    fix(repo)
    if not older:
        person_signs_off(repo, monkeypatch)
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", SECOND)
    git(repo, "merge", "-q", "--no-edit", OLD)


def test_a_sign_off_on_runs_no_tally_counted_still_counts_another_branchs_rounds(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review s1, run 003. The sign-off recorded 4 rounds while the tally held
    none, so the first branch's next 4 rounds took numbers the sign-off already
    covered. The second branch got 4 more rounds, and the agent signed off past the
    blocker."""
    second_signs_off_on_runs_no_tally_counted(repo, monkeypatch, older=False)

    agent_is_refused_with_rounds_elsewhere(repo, 0)
    assert run("review", "start", "security").exit_code == 1


def test_the_agent_does_not_build_on_an_older_wfctls_sign_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An older wfctl's sign-off can hold the same gap, and nothing on disk shows
    whether it does. The first branch's rounds aren't in the count, so the message
    says some may be missing, and the agent stops until a person signs off again."""
    second_signs_off_on_runs_no_tally_counted(repo, monkeypatch, older=True)
    rounds(repo, 4)

    result = sign(fix(repo))

    said = (
        "and 4 of them ran on this branch, but rounds another branch ran may be missing, since "
        "the last sign-off couldn't confirm the count"
    )
    assert result.exit_code == 1, result.output
    assert f"{said}, so a person has to sign off" in " ".join(result.output.split())
    assert said in " ".join(run("review", "start", "security").output.split())
    found = _review.pending_at_head(repo, SECOND, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open

    person_signs_off(repo, monkeypatch)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def test_a_cancelled_sign_off_does_not_claim_it_wrote_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review c2, run 003. The branch's older runs go into the issue's tally before
    the person answers, so a round started meanwhile gets a later number. They were
    used either way, and cancelling leaves them counted."""
    rounds(repo, 4)
    tally = _paths.resolve_round_dir(repo, OLD) / "rounds"
    shutil.rmtree(tally)
    fix(repo)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)

    result = CliRunner().invoke(app, ["review", "sign-off"], input="no\n")

    assert result.exit_code == 1
    assert result.output.splitlines()[-1].endswith("✗ not signed off")
    assert not (state(repo, OLD) / "reviews" / "sign-off.json").exists()
    assert len(list((tally / "security").iterdir())) == 4


def test_a_sign_off_does_not_hide_a_lost_tally(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adding folders for this branch's runs would make a deleted tally look whole, so
    the next start would count from a number nobody can check."""
    rounds(repo, 2)
    evidence.open_delivery(repo, OLD, 2)
    tally = _paths.resolve_round_dir(repo, OLD) / "rounds" / "security"
    shutil.rmtree(tally)
    fix(repo)

    said = person_signs_off(repo, monkeypatch).output

    assert "so this sign-off couldn't end any added rounds" in said
    assert "the agent can't sign off at the cap until a later sign-off" in " ".join(said.split())
    assert not tally.exists()


def test_a_sign_off_that_could_not_read_the_record_stops_the_agent(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review c1 and c2, run 003. This version wrote the sign-off, so the message
    can't blame an older wfctl."""
    grant(repo, OLD)
    rounds(repo, 2)
    record = _paths.resolve_round_dir(repo, OLD) / "deliveries.json"
    whole = record.read_text()
    record.write_text("{")
    fix(repo)
    person_signs_off(repo, monkeypatch)
    record.write_text(whole)
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    assert "since the last sign-off couldn't confirm the count" in " ".join(result.output.split())


def older_reviews_found_a_blocker(repo: Path, branch: str, second: str = SECOND) -> None:
    """`branch` ran 4 rounds and found a blocker before the tally existed. A second
    branch then starts from it."""
    if git(repo, "branch", "--show-current") != branch:
        git(repo, "branch", "-m", branch)
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    shutil.rmtree(_paths.resolve_round_dir(repo, branch) / "rounds")
    for p in _paths.project_state_dir(repo).rglob("*.json"):
        if p.name in ("delivery.json", "deliveries.json"):
            p.unlink()
    git(repo, "checkout", "-q", "-b", second)
    grant(repo, second)
    fix(repo)


@pytest.mark.parametrize("first", [OLD, "626-first/part"])
def test_another_branchs_reviews_from_before_the_tally_stop_the_agent(
    repo: Path, monkeypatch: pytest.MonkeyPatch, first: str,
) -> None:
    """Code review c1, run 003. No count holds the first branch's rounds, and the second
    branch has no older sign-off, so every counted round looked complete. A branch
    name with a slash keeps its state one folder deeper."""
    older_reviews_found_a_blocker(repo, first)
    rounds(repo, 4)

    result = sign(fix(repo))

    said = f"rounds another branch ran may be missing, since {first} was reviewed with an older wfctl"
    assert result.exit_code == 1, result.output
    assert f"{said}, so a person has to sign off" in " ".join(result.output.split())
    assert said in " ".join(run("review", "start", "security").output.split())
    found = _review.pending_at_head(repo, SECOND, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open

    person_signs_off(repo, monkeypatch)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def test_the_agent_stops_when_both_branches_have_older_reviews(repo: Path) -> None:
    """The user upgraded partway through the issue, so each branch has 2 reviews no
    count holds, and the first one's found a blocker. The message at the cap doesn't
    name the first branch (#1242), so this checks the refusal and the count alone."""
    git(repo, "checkout", "-q", "-b", SECOND)
    rounds(repo, 2)
    git(repo, "checkout", "-q", OLD)
    rounds(repo, 2, code={"c1": "BLOCKER: the count is wrong"})
    shutil.rmtree(_paths.resolve_round_dir(repo, OLD) / "rounds")
    for p in _paths.project_state_dir(repo).rglob("*.json"):
        if p.name in ("delivery.json", "deliveries.json"):
            p.unlink()
    git(repo, "checkout", "-q", SECOND)
    git(repo, "merge", "-q", "--no-edit", OLD)
    grant(repo, SECOND)
    rounds(repo, 2)

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    assert "security has used 4 of 4 rounds" in result.output
    assert "so a person has to sign off" in " ".join(result.output.split())
    found = _review.pending_at_head(repo, SECOND, for_status=True)
    assert not found.agent_may_sign and not found.agent_sign_off_open
    assert "agent-sign-off" not in run("review", "start", "code").output


def test_a_new_delivery_ends_the_doubt_about_another_branchs_older_reviews(repo: Path) -> None:
    """The usual second PR for an issue. Its first PR merged before the upgrade."""
    older_reviews_found_a_blocker(repo, OLD)
    evidence.open_delivery(repo, SECOND, 2)
    rounds(repo, 4)

    assert sign(fix(repo)).exit_code == 0


def test_older_reviews_stop_the_agent_when_the_issue_key_holds_a_slash(repo: Path) -> None:
    """Security review s2, run 004. With this `key_pattern`, the issue of
    `feat/626-first` is `feat/626`. wfctl looked for the issue in `feat`, the top
    folder alone, so it skipped the first branch and its blocker."""
    _configure_key_pattern(repo, r"[a-z]+/\d+")
    older_reviews_found_a_blocker(repo, "feat/626-first", second="feat/626-second")
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    said = "feat/626-first was reviewed with an older wfctl, so a person has to sign off"
    assert said in " ".join(result.output.split())


def test_reviews_on_a_branch_that_names_no_issue_do_not_stop_the_agent(repo: Path) -> None:
    """`626/foo` names no issue, so its runs never record a delivery. Its state is
    in a folder under `626`, and wfctl took that folder's name for issue 626. The
    agent then stopped on `626-second` and blamed an older wfctl."""
    git(repo, "branch", "-m", "626/foo")
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    fix(repo)
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 0, result.output


def test_another_issues_older_reviews_do_not_stop_the_agent(repo: Path) -> None:
    """Issue 62's folder name starts like issue 626's."""
    git(repo, "checkout", "-q", "-b", "62-other")
    commit(repo, "other")
    rounds(repo, 4, code={"c1": "BLOCKER: the count is wrong"})
    for p in _paths.project_state_dir(repo).rglob("delivery.json"):
        p.unlink()
    git(repo, "checkout", "-q", OLD)
    grant(repo, OLD)
    rounds(repo, 4)

    assert sign(fix(repo)).exit_code == 0


def test_a_new_delivery_ends_the_doubt_about_an_older_sign_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The delivery starts at a count the tally holds, so the older sign-off no longer
    decides which rounds count."""
    second_signs_off_on_runs_no_tally_counted(repo, monkeypatch, older=True)
    evidence.open_delivery(repo, SECOND, 2)
    rounds(repo, 4)

    assert sign(fix(repo)).exit_code == 0


def test_an_older_sign_off_that_covered_no_round_does_not_stop_the_agent(repo: Path) -> None:
    """It left no round out of the count, so every round is checked."""
    grant(repo, OLD)
    _review.sign_off(state(repo, OLD), git(repo, "rev-parse", "HEAD"), BRANCH_ID, {})
    fix(repo)
    rounds(repo, 4)

    assert sign(fix(repo)).exit_code == 0


def test_rounds_another_branch_ran_in_an_earlier_delivery_do_not_stop_the_agent(
    repo: Path,
) -> None:
    """The second branch ran every round of the open delivery. The first delivery's
    rounds belong to work that's done, so they don't hold up this one."""
    rounds(repo, 4)
    git(repo, "checkout", "-q", "-b", SECOND)
    grant(repo, SECOND)
    evidence.open_delivery(repo, SECOND, 2)
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 0, result.output


def test_the_agents_refusal_counts_from_the_open_delivery(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review c1 and c2, run 001. With a delivery opened after the sign-off, the
    refusal said 1 of 4 rounds ran since the sign-off, when 4 had."""
    grant(repo, OLD)
    rounds(repo, 1)
    fix(repo)
    person_signs_off(repo, monkeypatch)
    rounds(repo, 3)
    evidence.open_delivery(repo, OLD, 2)
    rounds(repo, 1)

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    assert "✗ security has run 1 of 4 rounds in delivery 2 of #626." in result.output


# --- a reflog git can't read ------------------------------------------------------------


@pytest.mark.parametrize("failure", ["git fails", "git prints nothing"])
def test_a_reflog_that_cannot_be_read_refuses_every_count(
    renamed: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    """C76 of #1207. Git 2.43 prints nothing and exits 0 for a reflog it can't
    open, the same as for a branch that was never renamed."""
    grant(renamed, NEW)
    if failure == "git fails":
        real = _review._git

        def broken(repo_root: Path, *args: str, **kwargs: Any) -> Any:
            if args[0] == "reflog":
                raise _review.ReviewError("git reflog failed: fatal: bad object")
            return real(repo_root, *args, **kwargs)

        monkeypatch.setattr(_review, "_git", broken)
        cause = unsigned = "git reflog failed: fatal: bad object"
    else:
        log = renamed / ".git" / "logs" / "refs" / "heads" / NEW
        log.unlink()
        log.mkdir()
        cause = str(log)
        # Auto-approve counts only while the reflog shows which branch it's for,
        # so the agent is refused before any round is counted (#1212).
        unsigned = "runs only while auto-approve is on, and it's off"
    head = git(renamed, "rev-parse", "HEAD")

    refusals = [
        (run("review", "start", "security"), cause),
        (run("review", "agent-sign-off", "--head", head), unsigned),
    ]
    for refused, why in refusals:
        assert refused.exit_code == 1, refused.output
        assert why in " ".join(refused.output.split())
    assert cause in (_review.pending_at_head(renamed, NEW, for_status=True).error or "")
    assert not (_paths.resolve_round_dir(renamed, NEW) / "rounds").exists()

    signed = person_signs_off(renamed, monkeypatch)
    said = " ".join(signed.output.split())
    assert "the earlier rounds still count" in said
    # Signing off again on the same commit writes nothing, so the advice can't say to.
    assert "run it again" not in said
    assert "The user's next sign-off, after another commit, ends them." in said
    assert "earlier" not in json.loads((state(renamed, NEW) / "reviews" / "sign-off.json").read_text())
    assert _review.pending_at_head(renamed, NEW).pending == {}
