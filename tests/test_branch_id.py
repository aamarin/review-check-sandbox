"""An approval counts only for the branch it was given to (#1212).

A state folder is named after its branch, and deleting a branch leaves the folder
behind. A new branch with the same name got the old one's auto-approve and its
extra review rounds. Each approval now saves the branch's ID, which git deletes
with the branch. The ID counts only while git's history shows that it's still the
same branch (`approvals-need-branch-history`).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import BRANCH_ID, git_repo, give_id
from tests.test_review import commit, git, push_to_main
from wfctl import _review, _review_notes
from wfctl.cli import app
from wfctl.core import BranchIdError, _paths, branch_id, ensure_branch_id

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "11-aaa"
WFCTL = str(Path(sys.executable).parent / "wfctl")


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)


@pytest.fixture(params=["shared", "default"])
def worktrees(
    request: pytest.FixtureRequest, shared_worktrees: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> types.SimpleNamespace:
    """`shared_worktrees` with `WFCTL_STATE_DIR` set and unset, since the folder
    outlives its branch in both setups."""
    if request.param == "default":
        monkeypatch.delenv("WFCTL_STATE_DIR")
    return shared_worktrees


def state(found: types.SimpleNamespace, branch: str = BRANCH) -> Path:
    return _paths.resolve_agent_dir(found.repo, branch)


def recreate(found: types.SimpleNamespace, branch: str = BRANCH) -> None:
    """Delete `branch` and make a new one with its name, on the same commit."""
    path = found.paths[branch]
    git(found.repo, "worktree", "remove", "--force", str(path))
    git(found.repo, "branch", "-D", branch)
    git(found.repo, "worktree", "add", "-q", "-b", branch, str(path), found.head)


def branches_with_an_id(found: types.SimpleNamespace) -> set[str]:
    """`637-x` always has one, since `review_repo` gives it one."""
    lines = git(found.repo, "config", "--local", "--get-regexp", r"^branch\..*\.wfctl-id$")
    return {line.split()[0].split(".")[1] for line in lines.splitlines()}


def ok(found: types.SimpleNamespace, branch: str, *args: str, input: str | None = None) -> str:
    result = found.run(branch, *args, input=input)
    assert result.exit_code == 0, result.output
    output: str = result.output
    return output


def auto_approve(found: types.SimpleNamespace, branch: str = BRANCH) -> object:
    return json.loads(ok(found, branch, "status", "--json"))["auto_approve"]


def use_the_rounds(found: types.SimpleNamespace, branch: str = BRANCH) -> None:
    for _ in range(4):
        ok(found, branch, "review", "start", "code")


def sign_off(found: types.SimpleNamespace, branch: str = BRANCH) -> str:
    head = git(found.paths[branch], "rev-parse", "HEAD")
    return ok(found, branch, "review", "sign-off", input=f"{head[:7]}\n")


def refused_at_the_cap(found: types.SimpleNamespace, branch: str = BRANCH) -> None:
    result = found.run(branch, "review", "start", "code")
    assert result.exit_code == 1, result.output
    assert re.search("code has (run|used) 4 of 4 rounds", result.output), result.output


def owed(found: types.SimpleNamespace, branch: str = BRANCH) -> tuple[str, ...]:
    """The commits `code` still has to review at the branch's tip."""
    return _review.pending_at_head(found.paths[branch], branch).pending.get("code", ())


def saved_id(repo: Path, branch: str = BRANCH) -> str | None:
    """The ID in git's settings, without the history entry saved after it."""
    found = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", f"branch.{branch}.wfctl-id"],
        capture_output=True, text=True,
    )
    return found.stdout.partition(" ")[0].strip() or None


@contextmanager
def locked_settings(repo: Path) -> Iterator[None]:
    """Leave git's settings locked, as a writer that was killed does."""
    lock = repo / ".git" / "config.lock"
    lock.touch()
    try:
        yield
    finally:
        lock.unlink()


@contextmanager
def read_only(path: Path) -> Iterator[None]:
    mode = path.stat().st_mode
    path.chmod(0o555 if path.is_dir() else 0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this user can write to a read-only path")
        yield
    finally:
        path.chmod(mode)


# --- a reused name ----------------------------------------------------------------


def test_a_new_branch_with_a_deleted_ones_name_has_auto_approve_off(
    worktrees: types.SimpleNamespace,
) -> None:
    """C31. Nobody turned it on for this branch."""
    ok(worktrees, BRANCH, "auto-approve", "on")
    assert auto_approve(worktrees) is True

    recreate(worktrees)

    assert auto_approve(worktrees) is False


def test_a_branch_renamed_to_a_deleted_ones_name_gets_none_of_its_approvals(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C32. The renamed branch has an ID of its own, so a check for any ID at all
    would let the old approvals through."""
    found = shared_worktrees
    ok(found, BRANCH, "auto-approve", "on")
    use_the_rounds(found)
    sign_off(found)
    git(found.repo, "worktree", "remove", "--force", str(found.paths[BRANCH]))
    git(found.repo, "branch", "-D", BRANCH)
    ok(found, "22-bbb", "auto-approve", "on")
    git(found.paths["22-bbb"], "branch", "-m", BRANCH)
    commit(found.paths["22-bbb"], "later")

    assert auto_approve(found, "22-bbb") is False
    refused_at_the_cap(found, "22-bbb")


def test_a_reused_name_gets_no_rounds_from_the_old_sign_off(
    worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C33. The sign-off still covers the commit it named, since a person did
    approve that commit."""
    use_the_rounds(worktrees)
    sign_off(worktrees)
    recreate(worktrees)

    assert worktrees.head not in owed(worktrees)
    commit(worktrees.paths[BRANCH], "later")
    refused_at_the_cap(worktrees)


def test_one_project_name_in_two_places_shares_no_auto_approve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C36. Both repositories are named `app`, so they get the same folder."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "shared"))
    for name in ("WFCTL_BRANCH", "WFCTL_REPO_ROOT", "WFCTL_SPEC_DIR", "WFCTL_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    answers = []
    repos = [git_repo(tmp_path / parent / "app") for parent in ("one", "two")]
    for repo in repos:
        git(repo, "checkout", "-q", "-b", BRANCH)
    monkeypatch.chdir(repos[0])
    assert CliRunner().invoke(app, ["auto-approve", "on"]).exit_code == 0
    for repo in repos:
        monkeypatch.chdir(repo)
        result = CliRunner().invoke(app, ["status", "--json"])
        answers.append(json.loads(result.output)["auto_approve"])

    assert answers == [True, False]


# --- approvals with no usable ID --------------------------------------------------


def write_approvals(found: types.SimpleNamespace, **fields: object) -> None:
    """Save an auto-approve and a sign-off with `fields` added to each."""
    own = state(found)
    (own / "reviews").mkdir(parents=True, exist_ok=True)
    (own / "mode.json").write_text(json.dumps({"auto_approve": True, **fields}))
    with (own / "events.jsonl").open("a") as log:
        log.write(json.dumps({
            "ts": "2026-12-01T00:00:00Z", "event": "mode", "auto_approve": True, **fields,
        }) + "\n")
    (own / "reviews" / "sign-off.json").write_text(json.dumps({
        "sha": found.head, "at": "2026-12-01T00:00:00Z", "rounds": {"code": 4}, **fields,
    }))


@pytest.mark.parametrize("has_id", [True, False])
def test_an_approval_that_names_no_branch_is_given_again(
    shared_worktrees: types.SimpleNamespace, has_id: bool,
) -> None:
    """C34. An older wfctl saved it, and wfctl can't tell which branch it was
    for."""
    found = shared_worktrees
    if has_id:
        give_id(found.repo, BRANCH)
    use_the_rounds(found)
    write_approvals(found)

    assert auto_approve(found) is False
    assert found.head not in owed(found)
    commit(found.paths[BRANCH], "later")
    refused_at_the_cap(found)
    ok(found, BRANCH, "auto-approve", "on")
    assert auto_approve(found) is True


@pytest.mark.parametrize("in_git", ["a" * 32, ""])
@pytest.mark.parametrize("value", [None, 7, ""])
def test_a_value_that_is_no_id_grants_nothing(
    shared_worktrees: types.SimpleNamespace, value: object, in_git: str,
) -> None:
    """C54. An empty ID in both places would match if they were only compared."""
    found = shared_worktrees
    if in_git:
        give_id(found.repo, BRANCH)
    else:
        git(found.repo, "config", f"branch.{BRANCH}.wfctl-id", in_git)
    use_the_rounds(found)
    write_approvals(found, branch_id=value)

    assert auto_approve(found) is False
    commit(found.paths[BRANCH], "later")
    refused_at_the_cap(found)


@pytest.mark.parametrize("name", ["mode.json", "reviews/sign-off.json"])
def test_an_approval_that_isnt_json_grants_nothing_and_crashes_nothing(
    shared_worktrees: types.SimpleNamespace, terminal: None, name: str,
) -> None:
    """C54. `wfctl status` now reads the sign-off to say why it doesn't count,
    and a damaged file mustn't stop the screen that reports it."""
    found = shared_worktrees
    ok(found, BRANCH, "auto-approve", "on")
    use_the_rounds(found)
    sign_off(found)
    (state(found) / name).write_text("{")
    commit(found.paths[BRANCH], "later")

    ok(found, BRANCH, "status")
    ok(found, BRANCH, "start")
    if name == "mode.json":
        assert auto_approve(found) is False
    else:
        assert found.run(BRANCH, "review", "start", "code").exit_code == 1
        assert _review.runs_started(state(found), "code") == 4


# --- the same branch keeps its approvals ------------------------------------------


@pytest.mark.parametrize("change", [
    "rebase", "restart", "add the worktree again", "commit", "amend the approved commit",
    "collect garbage",
])
def test_a_branch_keeps_its_own_approvals(
    worktrees: types.SimpleNamespace, terminal: None, tmp_path: Path, change: str,
) -> None:
    """C37. A check that asked again after any of these would stop an unattended
    run halfway."""
    found, path = worktrees, worktrees.paths[BRANCH]
    ok(found, BRANCH, "auto-approve", "on")
    use_the_rounds(found)
    sign_off(found)
    if change == "rebase":
        push_to_main(tmp_path, found.repo, "upstream")
        git(path, "rebase", "-q", "origin/main")
    elif change == "restart":
        ok(found, BRANCH, "start")
    elif change == "commit":
        commit(path, "one more")
    elif change == "amend the approved commit":
        git(path, "commit", "-q", "--amend", "-m", "reworded")
    elif change == "collect garbage":
        git(found.repo, "gc", "-q")
    else:
        git(found.repo, "worktree", "remove", "--force", str(path))
        git(found.repo, "worktree", "add", "-q", str(path), BRANCH)
    commit(path, "later")

    assert auto_approve(found) is True
    assert "round 1 of 4" in ok(found, BRANCH, "review", "start", "code")


# --- a branch put in another's place (`approvals-need-branch-history`) ------------


def drop_worktree(found: types.SimpleNamespace, branch: str = BRANCH) -> None:
    """Git refuses to replace a branch that's checked out."""
    git(found.repo, "worktree", "remove", "--force", str(found.paths[branch]))


def put_in_place(found: types.SimpleNamespace, how: str) -> None:
    """Put `22-bbb` in the place of `11-aaa`, in the worktree of `22-bbb`, with a
    commit nobody reviewed."""
    drop_worktree(found)
    there = found.paths["22-bbb"]
    git(there, "branch", how, "22-bbb", BRANCH)
    git(there, "switch", "-q", BRANCH)
    commit(there, "later")


def approve_everything(found: types.SimpleNamespace) -> None:
    """Auto-approve, every round used, and a sign-off that opens four more."""
    ok(found, BRANCH, "auto-approve", "on")
    use_the_rounds(found)
    sign_off(found)


def no_approval_counts(found: types.SimpleNamespace, where: str = BRANCH) -> None:
    """Auto-approve is off, the rounds already used are still used, and the agent
    can't sign off."""
    assert auto_approve(found, where) is False
    refused_at_the_cap(found, where)
    head = git(found.paths[where], "rev-parse", "HEAD")
    assert found.run(where, "review", "agent-sign-off", "--head", head).exit_code == 1


@pytest.mark.parametrize("first", [None, "22-bbb", BRANCH])
@pytest.mark.parametrize("how", ["-M", "-C"])
def test_a_branch_forced_over_another_gets_none_of_its_approvals(
    worktrees: types.SimpleNamespace, terminal: None, how: str, first: str | None,
) -> None:
    """E9 and E10. Git keeps the replaced branch's settings, and so its ID. When
    both branches have one, git keeps both and reads the later line, so the test
    saves them in each order."""
    if first == "22-bbb":
        ok(worktrees, "22-bbb", "auto-approve", "on")
    approve_everything(worktrees)
    if first == BRANCH:
        ok(worktrees, "22-bbb", "auto-approve", "on")

    put_in_place(worktrees, how)

    no_approval_counts(worktrees, "22-bbb")


@pytest.mark.parametrize("how", ["-M", "-C"])
def test_a_branch_forced_over_another_brings_the_rounds_it_used(
    worktrees: types.SimpleNamespace, how: str,
) -> None:
    """The replaced branch never ran a review. Its approval not counting can't be
    a way for `22-bbb` to start again at round 1."""
    ok(worktrees, BRANCH, "auto-approve", "on")
    use_the_rounds(worktrees, "22-bbb")

    put_in_place(worktrees, how)

    no_approval_counts(worktrees, "22-bbb")


def test_approving_a_replaced_branch_brings_back_no_earlier_approval(
    worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """The user turns auto-approve on for the branch there now. With the old ID
    saved again, the old sign-off would open its rounds too."""
    approve_everything(worktrees)
    put_in_place(worktrees, "-M")

    ok(worktrees, "22-bbb", "auto-approve", "on")

    assert auto_approve(worktrees, "22-bbb") is True
    refused_at_the_cap(worktrees, "22-bbb")


@pytest.mark.parametrize("how", ["deleted by reference", "copied away and back"])
def test_a_branch_made_again_with_the_old_settings_gets_no_approval(
    worktrees: types.SimpleNamespace, terminal: None, how: str,
) -> None:
    """E7 and E8. Both leave the old ID in git's settings for the new branch."""
    approve_everything(worktrees)
    path = worktrees.paths[BRANCH]
    drop_worktree(worktrees)
    if how == "deleted by reference":
        git(worktrees.repo, "update-ref", "-d", f"refs/heads/{BRANCH}")
        git(worktrees.repo, "branch", BRANCH, worktrees.head)
    else:
        git(worktrees.repo, "branch", "-c", BRANCH, "11-tmp")
        git(worktrees.repo, "branch", "-M", "11-tmp", BRANCH)
    git(worktrees.repo, "worktree", "add", "-q", str(path), BRANCH)
    commit(path, "later")

    no_approval_counts(worktrees)


def forget_history(found: types.SimpleNamespace, branch: str = BRANCH) -> None:
    git(found.repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now",
        f"refs/heads/{branch}")


def test_an_approval_stops_counting_when_gits_history_is_missing(
    worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """E11. Nothing then shows that this is the branch the user approved. The
    sign-off still covers the commit it names."""
    approve_everything(worktrees)
    forget_history(worktrees)

    assert worktrees.head not in owed(worktrees)
    assert auto_approve(worktrees) is False
    commit(worktrees.paths[BRANCH], "later")
    no_approval_counts(worktrees)


def test_a_branch_with_no_history_gets_no_approval_until_it_has_some(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """An approval saved here could never be checked. The user has to hear why, and
    the next commit writes an entry."""
    found = shared_worktrees
    use_the_rounds(found)
    forget_history(found)

    result = found.run(BRANCH, "auto-approve", "on")
    said = sign_off(found)

    assert result.exit_code == 1, result.output
    assert "git has no history for 11-aaa" in result.output
    assert "⚠ This sign-off covers its commits but opens no more review rounds: " in said
    assert "git has no history for 11-aaa" in said
    assert found.head not in owed(found)
    commit(found.paths[BRANCH], "later")
    refused_at_the_cap(found)
    ok(found, BRANCH, "auto-approve", "on")
    assert auto_approve(found) is True


@pytest.mark.parametrize("setting", [True, False])
def test_a_worktree_added_from_a_bare_folder_needs_the_setting_or_a_commit(
    tmp_path: Path, setting: bool,
) -> None:
    """Git keeps no history there unless it's told to, so there is nothing to tie an
    approval to. `docs/reference.md` names both ways out, and this fails if either
    stops working."""
    source = git_repo(tmp_path / "source")
    project, tree = tmp_path / "project", tmp_path / "project" / "11-aaa"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".bare"))
    (project / ".git").write_text("gitdir: ./.bare\n")
    if setting:
        git(project, "config", "core.logAllRefUpdates", "true")
    git(project, "worktree", "add", "-q", "-b", BRANCH, str(tree))

    if not setting:
        with pytest.raises(BranchIdError, match="git has no history for 11-aaa"):
            ensure_branch_id(tree, BRANCH)
        # The setting doesn't write the entry that's missing. Only a commit does.
        git(project, "config", "core.logAllRefUpdates", "true")
        with pytest.raises(BranchIdError, match="Make a commit on it and try again"):
            ensure_branch_id(tree, BRANCH)
        git(project, "config", "--unset", "core.logAllRefUpdates")
        git(
            tree, "-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "-q", "--allow-empty", "-m", "one",
        )

    assert branch_id(tree, BRANCH) is None
    assert ensure_branch_id(tree, BRANCH) == branch_id(tree, BRANCH)


def test_an_id_copied_to_the_new_branch_grants_nothing(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """The whole setting is copied, so only the branch's history tells the two
    branches apart."""
    found = shared_worktrees
    approve_everything(found)
    key = f"branch.{BRANCH}.wfctl-id"
    old = git(found.repo, "config", "--local", key)
    recreate(found)
    git(found.repo, "config", "--local", key, old)
    commit(found.paths[BRANCH], "later")

    no_approval_counts(found)


def test_a_new_approval_outlives_the_entry_an_older_one_saved(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """Git deletes old entries. Turning auto-approve on again has to save the
    newest one, or it would stop counting when the first one goes."""
    found = shared_worktrees
    ok(found, BRANCH, "auto-approve", "on")
    commit(found.paths[BRANCH], "later")
    ok(found, BRANCH, "auto-approve", "on")
    while len(git(found.repo, "reflog", "show", "--format=%H", BRANCH).splitlines()) > 1:
        git(found.repo, "reflog", "delete", f"{BRANCH}@{{1}}")

    assert auto_approve(found) is True


def test_a_branch_reset_to_anothers_commits_keeps_its_approval_and_its_used_rounds(
    worktrees: types.SimpleNamespace,
) -> None:
    """E12, an accepted limit. Git records a reset the way it records ordinary work,
    so the approval stays. The test pins what still holds: no used round comes
    back, and the new commit still needs a review."""
    other = commit(worktrees.paths["22-bbb"], "other")
    ok(worktrees, BRANCH, "auto-approve", "on")
    use_the_rounds(worktrees)
    git(worktrees.paths[BRANCH], "reset", "-q", "--hard", other)

    assert auto_approve(worktrees) is True
    refused_at_the_cap(worktrees)
    assert other in owed(worktrees)


def test_auto_approve_from_the_creation_hook_counts_for_the_new_branch(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C38. The hook runs before the branch has had any session."""
    ok(shared_worktrees, BRANCH, "auto-approve", "on")
    ok(shared_worktrees, BRANCH, "start")

    assert auto_approve(shared_worktrees) is True


# --- an ID that can't be saved ----------------------------------------------------


@pytest.mark.parametrize("cause", ["locked", "read-only"])
def test_auto_approve_stays_off_when_the_id_cant_be_saved(
    shared_worktrees: types.SimpleNamespace, cause: str,
) -> None:
    """C39. A grant with no ID would read as on here and as off everywhere else."""
    found = shared_worktrees
    blocked = (
        locked_settings(found.repo) if cause == "locked" else read_only(found.repo / ".git")
    )
    with blocked:
        result = found.run(BRANCH, "auto-approve", "on")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines()[0] == (
        "✗ Couldn't turn auto-approve on: wfctl can't save this branch's ID in git's settings"
    )
    assert "could not lock config file" in result.output
    assert auto_approve(found) is False


def release_branch(found: types.SimpleNamespace, name: str, start: str) -> str:
    """Push `name` and leave it checked out nowhere, and return its tip."""
    tip = git(found.repo, "rev-parse", start)
    git(found.repo, "branch", "-f", name, tip)
    git(found.repo, "push", "-q", "-f", "origin", name)
    found.paths["main"] = found.repo
    return tip


def test_a_release_sign_off_covers_its_commits_with_no_id(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C40. A release must not wait on git's settings."""
    found = shared_worktrees
    tip = release_branch(found, "release/v9.9.9", BRANCH)
    with locked_settings(found.repo):
        ok(found, "main", "review", "sign-off", "--branch", "release/v9.9.9",
           input=f"{tip[:7]}\n")

    assert _review.pending_at_head(found.repo, "release/v9.9.9", head=tip).pending == {}


def test_a_sign_off_with_no_id_covers_its_commits_and_opens_no_rounds(
    worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C53. The blocker from the first plan review. The user has to hear that no
    round opened, or the next refusal looks like a lost sign-off."""
    use_the_rounds(worktrees)
    with locked_settings(worktrees.repo):
        said = sign_off(worktrees)

        assert f"✓ signed off through {worktrees.head[:7]}" in said
        warned = [
            line for line in said.splitlines()
            if line.startswith("⚠ This sign-off covers its commits but opens no more review rounds: ")
        ]
        assert len(warned) == 1, said
        assert "could not lock config file" in warned[0]
        saved = json.loads((state(worktrees) / "reviews" / "sign-off.json").read_text())
        assert "branch_id" not in saved
        assert worktrees.head not in owed(worktrees)
        commit(worktrees.paths[BRANCH], "later")
        refused_at_the_cap(worktrees)


@pytest.mark.parametrize("given_to", [None, "b" * 32])
def test_a_sign_off_for_another_branch_ends_no_rounds_from_an_earlier_name(
    worktrees: types.SimpleNamespace, terminal: None, given_to: str | None,
) -> None:
    """PR-040 of the plan review. After a rename to another issue, the sign-off saves
    the rounds run under the old name as ended. With no branch ID, or another
    branch's, it opens no rounds, so it can't end those either. Otherwise the
    branch starts again at round 1."""
    use_the_rounds(worktrees)
    git(worktrees.paths[BRANCH], "branch", "-m", "33-ccc")
    with locked_settings(worktrees.repo):
        sign_off(worktrees)
    path = state(worktrees, "33-ccc") / "reviews" / "sign-off.json"
    saved = json.loads(path.read_text())
    assert saved["earlier"] == {BRANCH: {"code": 4}} and "branch_id" not in saved
    if given_to:
        path.write_text(json.dumps({**saved, "branch_id": given_to}))
    commit(worktrees.paths[BRANCH], "later")

    refused_at_the_cap(worktrees)

    sign_off(worktrees)
    commit(worktrees.paths[BRANCH], "after a sign-off that counts")
    ok(worktrees, BRANCH, "review", "start", "code")


def test_a_sign_off_that_cant_be_saved_covers_nothing_and_says_so(
    worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C53. The command must not name a commit as covered when no file says it."""
    use_the_rounds(worktrees)
    with read_only(state(worktrees) / "reviews"):
        result = worktrees.run(BRANCH, "review", "sign-off", input=f"{worktrees.head[:7]}\n")

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    # The prompt leaves the cursor on its own line here, so this follows it.
    assert "✗ Couldn't save the sign-off: [Errno 13] Permission denied" in result.output
    assert "signed off through" not in result.output
    assert worktrees.head in owed(worktrees)


def test_a_sign_off_saved_without_its_event_says_which_part_failed(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C53. The file is what wfctl reads, so the sign-off stands. Saying it
    failed would send the user to sign off again."""
    found = shared_worktrees
    use_the_rounds(found)
    with read_only(state(found) / "events.jsonl"):
        result = found.run(BRANCH, "review", "sign-off", input=f"{found.head[:7]}\n")

    assert result.exit_code == 0, result.output
    assert f"✓ signed off through {found.head[:7]}" in result.output
    assert "⚠ The sign-off is saved, but its event isn't: " in result.output
    assert found.head not in owed(found)
    commit(found.paths[BRANCH], "later")
    assert "round 1 of 4" in ok(found, BRANCH, "review", "start", "code")


def test_sending_the_notes_without_its_event_says_they_were_sent(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C53. The notes are on `origin` by then, so an error would send the user to
    send them again."""
    found = shared_worktrees
    _review_notes.record(found.paths[BRANCH], found.head, "reviewed by security")
    own = state(found)
    own.mkdir(parents=True, exist_ok=True)
    (own / "events.jsonl").touch()
    with read_only(own / "events.jsonl"):
        result = found.run(BRANCH, "store", "reviews")

    assert result.exit_code == 0, result.output
    assert "⚠ The review notes are sent, but the event for it isn't saved: " in result.output
    assert "✓ sent review notes to origin" in result.output
    assert _review_notes.unsent(found.repo) is False


def test_a_sign_off_that_names_no_commit_leaves_status_working(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """Status says why a sign-off opens no rounds, and it reads the file again to
    do so. A damaged file can't be allowed to stop every status run."""
    found = shared_worktrees
    write_approvals(found, sha="")

    result = found.run(BRANCH, "status", "--json")

    assert result.exit_code == 0, result.output
    uncounted = json.loads(result.output)["uncounted_approvals"]
    assert [u["approval"] for u in uncounted] == ["auto-approve"]


def test_a_branch_has_no_id_when_git_cant_run(tmp_path: Path) -> None:
    """An approval then counts for no branch and the user is asked again, rather
    than the command stopping on a traceback."""
    assert branch_id(tmp_path / "gone", BRANCH) is None
    with pytest.raises(BranchIdError):
        ensure_branch_id(tmp_path / "gone", BRANCH)


def test_a_sign_off_for_another_branch_saves_that_branchs_id(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """The `main` checkout signs off for `11-aaa`. With the ID of the branch
    checked out there, the rounds would never open."""
    found = shared_worktrees
    use_the_rounds(found)
    git(found.paths[BRANCH], "push", "-q", "-u", "origin", BRANCH)
    found.paths["main"] = found.repo
    ok(found, "main", "review", "sign-off", "--branch", BRANCH, input=f"{found.head[:7]}\n")
    commit(found.paths[BRANCH], "later")

    assert "round 1 of 4" in ok(found, BRANCH, "review", "start", "code")
    saved = json.loads((state(found) / "reviews" / "sign-off.json").read_text())
    assert saved.get("branch_id") is not None
    assert saved["branch_id"] == saved_id(found.repo)
    assert saved_id(found.repo, "main") is None


# --- no ID for a branch that doesn't exist ----------------------------------------


@pytest.mark.parametrize("where", ["a branch not made yet", "a detached HEAD"])
def test_auto_approve_needs_a_branch_that_exists(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, where: str,
) -> None:
    """C50. Git saves a setting for a branch that doesn't exist, and a branch made
    later with that name would start with the approval."""
    found = shared_worktrees
    if where == "a detached HEAD":
        git(found.paths[BRANCH], "checkout", "-q", "--detach")
    else:
        monkeypatch.setenv("WFCTL_BRANCH", "11-later")

    result = found.run(BRANCH, "auto-approve", "on")

    assert result.exit_code == 1, result.output
    assert branches_with_an_id(found) == {"637-x"}


def test_a_sign_off_on_a_detached_head_covers_its_commits_and_opens_no_rounds(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C50. There's no branch to give the rounds to."""
    found = shared_worktrees
    git(found.paths[BRANCH], "checkout", "-q", "--detach")

    said = sign_off(found)

    assert "⚠ This sign-off covers its commits but opens no more review rounds: " in said
    name = _paths.resolve_branch(found.paths[BRANCH])
    assert found.head not in owed_at(found, name)
    assert branches_with_an_id(found) == {"637-x"}


def owed_at(found: types.SimpleNamespace, name: str) -> tuple[str, ...]:
    return _review.pending_at_head(found.paths[BRANCH], name).pending.get("code", ())


# --- approvals saved at the same moment -------------------------------------------


def outside(**over: str) -> dict[str, str]:
    """The environment of a wfctl in another terminal, with no agent's marker."""
    agents = ("CLAUDECODE", "BOBSHELL_CLI", "WFCTL_AGENT", "WFCTL_SESSION_ID")
    return {**{k: v for k, v in os.environ.items() if k not in agents}, **over}


def test_auto_approve_turned_on_for_twenty_branches_at_once_all_count(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C46. `git config` fails at once when another writer holds the lock, and
    creating several worktrees together runs this for each."""
    root = shared_worktrees.use(BRANCH)
    names = [f"11-b{n:02d}" for n in range(20)]
    for name in names:
        git(shared_worktrees.repo, "branch", name)
    started = [
        subprocess.Popen(
            [WFCTL, "auto-approve", "on"], cwd=root, env=outside(WFCTL_BRANCH=name),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) for name in names
    ]
    failed = [out for p in started for out in [p.communicate()[0]] if p.returncode]
    assert failed == []

    for name in names:
        asked = subprocess.run(
            [WFCTL, "status", "--json"], cwd=root, env=outside(WFCTL_BRANCH=name),
            capture_output=True, text=True,
        )
        assert json.loads(asked.stdout)["auto_approve"] is True, name


def test_two_first_approvals_on_one_branch_save_one_id(
    shared_worktrees: types.SimpleNamespace, terminal: None, tmp_path: Path,
) -> None:
    """C47. With nothing held between reading the ID and saving it, each command
    creates one, and the approval that saved first stops counting. Git is paused
    at its first save, which is where the second command has to wait."""
    found = shared_worktrees
    real, tools = shutil.which("git"), tmp_path / "tools"
    paused, go = tmp_path / "paused", tmp_path / "go"
    tools.mkdir()
    # Only a save passes the ID as an argument after the setting's name.
    (tools / "git").write_text(
        "#!/bin/sh\n"
        f'case "$*" in *wfctl-id\\ ?*) touch "{paused}"\n'
        f'  n=0; while [ ! -e "{go}" ] && [ $n -lt 50 ]; do sleep 0.1; n=$((n+1)); done;; esac\n'
        f'exec "{real}" "$@"\n'
    )
    (tools / "git").chmod(0o755)
    root = found.use(BRANCH)
    first = subprocess.Popen(
        [WFCTL, "auto-approve", "on"], cwd=root,
        env=outside(PATH=f"{tools}{os.pathsep}{os.environ['PATH']}"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    for _ in range(100):
        if paused.exists() or first.poll() is not None:
            break
        time.sleep(0.1)
    second = subprocess.Popen(
        [WFCTL, "auto-approve", "on"], cwd=root, env=outside(),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    time.sleep(1)
    go.touch()
    outputs = [p.communicate(timeout=30)[0] for p in (first, second)]

    assert [first.returncode, second.returncode] == [0, 0], outputs
    grants = [
        json.loads(line).get("branch_id")
        for line in (state(found) / "events.jsonl").read_text().splitlines()
        if json.loads(line)["event"] == "mode"
    ]
    assert saved_id(found.repo) is not None
    assert set(grants) == {saved_id(found.repo)}
    assert auto_approve(found) is True


@pytest.mark.parametrize("named", [None, "another"], ids=["no ID", "another branch's ID"])
def test_a_sign_off_for_another_branch_still_ends_the_rounds_the_user_added(
    tmp_path: Path, named: str | None,
) -> None:
    """Rounds the user added to a delivery end at the next sign-off. Ignoring that
    here brought ended rounds back. The sign-off doesn't show that this branch's
    count is complete, though, so a doubt about older rounds stays."""
    signed = tmp_path / "reviews" / "sign-off.json"
    signed.parent.mkdir(parents=True)
    signed.write_text(json.dumps({
        "sha": "abc", "at": "x", "rounds": {"code": 2}, "authorization": 2,
        "earlier": {"637-old": {"code": 2}}, **({"branch_id": named} if named else {}),
    }))

    found = _review.read_sign_off(tmp_path, BRANCH_ID)

    assert found is not None
    assert (found.sha, found.rounds, found.authorization) == ("abc", None, 2)
    assert not found.earlier and not found.in_tally
