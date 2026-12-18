"""Branches that share a `WFCTL_STATE_DIR` keep their own state (#1212).

`WFCTL_STATE_DIR` used to name one folder for every branch, so auto-approve, a
sign-off, or a verify on one branch counted on the others, and one branch's
reviews used another's rounds. Every test here runs in two real worktrees on one
commit, since that is the setup where the mix-up happens
(`state-folder-per-branch`).
"""
from __future__ import annotations

import dataclasses
import fcntl
import json
import os
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import folders_of
from tests.test_review import commit, git
from wfctl import _evidence, _review, _review_config
from wfctl.core import _paths
from wfctl.session._restart import DEFAULT_THRESHOLD, END_TEXT, run_hook

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)


def status(shared: types.SimpleNamespace, branch: str) -> dict:
    result = shared.run(branch, "status", "--json")
    assert result.exit_code == 0, result.output
    payload: dict = json.loads(result.output)
    return payload


def start_rounds(shared: types.SimpleNamespace, branch: str, n: int) -> None:
    for _ in range(n):
        result = shared.run(branch, "review", "start", "code")
        assert result.exit_code == 0, result.output


def test_both_worktrees_name_one_folder(shared_worktrees: types.SimpleNamespace) -> None:
    """Every other test relies on this. Two folders would make them all pass."""
    for branch in ("11-aaa", "22-bbb"):
        shared_worktrees.use(branch)
        assert os.environ["WFCTL_STATE_DIR"] == str(shared_worktrees.folder)
    assert git(shared_worktrees.paths["11-aaa"], "rev-parse", "HEAD") == git(
        shared_worktrees.paths["22-bbb"], "rev-parse", "HEAD")


def test_auto_approve_on_one_branch_is_off_on_another(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C1. The live check in #1212 read it as on for both."""
    assert shared_worktrees.run("11-aaa", "auto-approve", "on").exit_code == 0

    assert status(shared_worktrees, "11-aaa")["auto_approve"] is True
    assert status(shared_worktrees, "22-bbb")["auto_approve"] is False


def test_a_sign_off_on_one_branch_covers_nothing_on_another(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C2. Both branches hold the signed-off commit, so a sign-off read from
    the shared folder would cover it on `22-bbb` too."""
    shared = shared_worktrees
    start_rounds(shared, "22-bbb", 4)
    signed = shared.run("11-aaa", "review", "sign-off", input=f"{shared.head[:7]}\n")
    assert signed.exit_code == 0, signed.output

    pending = _review.pending_at_head(shared.use("22-bbb"), "22-bbb").pending
    assert shared.head in pending.get("code", ())
    refused = shared.run("22-bbb", "review", "start", "code")
    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output


def test_a_verify_on_one_branch_leaves_another_needing_its_own(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C3. The result is matched on the commit and the tree, which are the same
    on both branches here."""
    shared = shared_worktrees
    commit(shared.paths["11-aaa"], "wfctl.json", '{"verify": [["true"]]}')
    git(shared.paths["22-bbb"], "merge", "-q", "--ff-only", "11-aaa")
    passed = shared.run("11-aaa", "verify")
    assert passed.exit_code == 0, passed.output

    own = _paths.resolve_agent_dir(shared.use("11-aaa"), "11-aaa")
    other = _paths.resolve_agent_dir(shared.use("22-bbb"), "22-bbb")
    assert (own / "verify.json").exists()
    assert not (other / "verify.json").exists()


def test_the_first_review_on_a_branch_is_round_one_with_no_history(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C14. The live check called it round 2 of 4 and gave its reviewers the
    other branch's run."""
    start_rounds(shared_worktrees, "11-aaa", 1)

    result = shared_worktrees.run("22-bbb", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 1 of 4" in result.output
    own = _paths.resolve_agent_dir(shared_worktrees.use("22-bbb"), "22-bbb")
    record = json.loads((own / "reviews" / "code" / "runs" / "001" / "run.json").read_text())
    assert "brief" not in record


def test_a_handoff_on_one_branch_is_not_shown_on_another(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C42. The handoff is one file, so the last branch to stop decided what
    every branch's next session read."""
    own = _paths.resolve_agent_dir(shared_worktrees.use("11-aaa"), "11-aaa")
    (own / "session-summary.md").write_text("# Session\n\nONLY-FOR-11\n")

    assert "ONLY-FOR-11" in shared_worktrees.run("11-aaa", "status", "--session").output
    assert "ONLY-FOR-11" not in shared_worktrees.run("22-bbb", "status", "--session").output


# --- the session restart (#1132) ------------------------------------------------


def transcript(path: Path) -> Path:
    path.write_text(json.dumps({"message": {"usage": {
        "input_tokens": DEFAULT_THRESHOLD + 5, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }}}) + "\n")
    return path


def reply_end(shared: types.SimpleNamespace, branch: str, tmp_path: Path, spawned: list) -> str | None:
    root = shared.use(branch)
    payload = json.dumps({
        "session_id": f"session-{branch}", "cwd": str(root),
        "transcript_path": str(transcript(tmp_path / f"{branch}.jsonl")),
    })
    return run_hook(payload, os.environ, spawned.append, lambda _root: branch)


def log(shared: types.SimpleNamespace, branch: str, event: str, **fields: object) -> None:
    from wfctl.core import append_event

    append_event(
        _paths.resolve_agent_dir(shared.use(branch), branch), event, branch=branch, **fields,
    )


def test_a_stop_on_one_branch_never_clears_anothers_pane(
    shared_worktrees: types.SimpleNamespace, tmp_path: Path,
) -> None:
    """C4. The first scan in #1132. `11-aaa` asked for its handoff and waits for
    its own stop. Clearing its pane on another branch's stop loses the session
    with no handoff written."""
    shared, spawned = shared_worktrees, []  # type: ignore[var-annotated]
    log(shared, "11-aaa", "start", session_id="session-11-aaa")
    reply_end(shared, "11-aaa", tmp_path, spawned)
    assert [p["texts"] for p in spawned] == [[END_TEXT]]
    log(shared, "11-aaa", "session-restart-send", session="session-11-aaa", text=END_TEXT, exit=0)

    log(shared, "22-bbb", "end")
    reply_end(shared, "11-aaa", tmp_path, spawned)

    assert [p["texts"] for p in spawned] == [[END_TEXT]]


@pytest.mark.parametrize("elsewhere", ["end", "start"])
def test_another_branchs_session_never_changes_the_ownership_notice(
    shared_worktrees: types.SimpleNamespace, tmp_path: Path, elsewhere: str,
) -> None:
    """C5. The second scan in #1132. After a subagents' hold, an `end` on this
    branch means the user took the notice's way out, and a `start` before it means
    another conversation took the branch. Another branch's `end` silenced a notice
    this one needs, and its `start` brought back one it doesn't."""
    shared = shared_worktrees
    log(shared, "11-aaa", "start", session_id="somebody-else")
    log(shared, "11-aaa", "session-restart", session="session-11-aaa",
        decision="hold-children", children=["r1"])
    if elsewhere == "start":
        log(shared, "22-bbb", "start", session_id="session-22-bbb")
        log(shared, "11-aaa", "end")
    else:
        log(shared, "22-bbb", "end")

    said = reply_end(shared, "11-aaa", tmp_path, [])

    if elsewhere == "end":
        assert said is not None and "no wfctl session open on this branch" in said
    else:
        assert said is None


# --- commands that answer for another branch --------------------------------------


def test_state_dir_names_another_branchs_own_folder(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C15. A handoff is written to this path before the branch's session starts,
    so it has to be the folder that session reads. It used to refuse."""
    asked = shared_worktrees.run("11-aaa", "state-dir", "--branch", "22-bbb")
    own = shared_worktrees.run("22-bbb", "state-dir")

    assert asked.exit_code == 0, asked.output
    assert asked.output == own.output


# --- used rounds stay used --------------------------------------------------------


def test_a_rename_in_a_shared_folder_keeps_the_round_count(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C6. A branch folder without the matching round lookup took this from 4
    rounds to 0."""
    start_rounds(shared_worktrees, "11-aaa", 4)
    git(shared_worktrees.paths["11-aaa"], "branch", "-m", "11-bbb")

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert "code has run 4 of 4 rounds" in result.output


def test_a_rename_to_no_issue_in_a_shared_folder_is_refused(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C8. The name has no issue to count rounds for, so its count would start
    again. The check was skipped when the variable was set."""
    root = shared_worktrees.paths["11-aaa"]
    (root / ".wf-skills-manifest.json").write_text('{"tracker": "github"}')
    git(root, "branch", "-m", "scratch")

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert "'scratch' names no issue" in result.output


def test_a_rename_to_another_issue_in_a_shared_folder_keeps_the_round_count(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C57. The new number's tally is empty, so only the branch's earlier name shows
    the rounds it ran."""
    start_rounds(shared_worktrees, "11-aaa", 4)
    git(shared_worktrees.paths["11-aaa"], "branch", "-m", "33-ccc")

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert "code has run 4 of 4 rounds" in result.output
    assert "4 of them ran while this branch was named 11-aaa" in result.output


def test_a_rename_to_no_issue_in_the_main_checkout_keeps_the_round_count(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C57. The main checkout can review a branch that names no issue, so nothing
    refuses the name there, and the count has to follow the branch."""
    shared = shared_worktrees
    shared.paths["main"] = shared.repo
    git(shared.repo, "checkout", "-q", "-b", "44-ddd", shared.head)
    start_rounds(shared, "main", 4)
    git(shared.repo, "branch", "-m", "scratch")

    result = shared.run("main", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert "code has run 4 of 4 rounds" in result.output


def test_a_second_branch_on_the_issue_continues_the_count(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C13. A second branch isn't a way to get another four rounds."""
    start_rounds(shared_worktrees, "11-aaa", 1)
    git(shared_worktrees.paths["22-bbb"], "branch", "-m", "11-bbb")

    result = shared_worktrees.run("22-bbb", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 2 of 4" in result.output


@pytest.mark.parametrize("here", [0, 1, 4])
def test_the_limit_message_says_how_many_rounds_this_branch_ran(
    shared_worktrees: types.SimpleNamespace, here: int,
) -> None:
    """The count covers the issue, so "4 of 4 rounds on this branch" could name
    rounds another branch ran. The user decides on a sign-off from this line, and
    wouldn't know to look at the other branch's findings."""
    git(shared_worktrees.paths["22-bbb"], "branch", "-m", "11-bbb")
    start_rounds(shared_worktrees, "22-bbb", here)
    start_rounds(shared_worktrees, "11-aaa", 4 - here)

    result = shared_worktrees.run("22-bbb", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert result.output.splitlines()[0] == (
        "✗ code has run 4 of 4 rounds on this branch, the most review.rounds allows"
        if here == 4 else
        "✗ code has run 4 of 4 rounds, the most review.rounds allows, "
        f"and this branch has a record of {here} of them"
    )


@pytest.mark.parametrize("here", [0, 1, 4])
def test_status_says_how_many_rounds_this_branch_ran(
    shared_worktrees: types.SimpleNamespace, here: int,
) -> None:
    """Status asks for the same sign-off as `review start`, and only `review start`
    said that another branch ran some of the rounds."""
    git(shared_worktrees.paths["22-bbb"], "branch", "-m", "11-bbb")
    start_rounds(shared_worktrees, "22-bbb", here)
    start_rounds(shared_worktrees, "11-aaa", 4 - here)

    coverage = _review.pending_at_head(shared_worktrees.use("22-bbb"), "11-bbb", for_status=True)

    assert _evidence._capped_reason(coverage, auto_approve=False) == (
        "code has run 4 of 4 rounds on this branch, the most review.rounds allows, "
        "so a person has to sign off"
        if here == 4 else
        "code has run 4 of 4 rounds, the most review.rounds allows, "
        f"and this branch has a record of {here} of them, so a person has to sign off"
    )


def test_status_gives_each_capped_groups_own_number(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """One number for two groups would be wrong for one of them."""
    git(shared_worktrees.paths["22-bbb"], "branch", "-m", "11-bbb")
    for group, here in (("security", 4), ("code", 1)):
        for branch, n in (("22-bbb", here), ("11-aaa", 4 - here)):
            for _ in range(n):
                assert shared_worktrees.run(branch, "review", "start", group).exit_code == 0

    coverage = _review.pending_at_head(shared_worktrees.use("22-bbb"), "11-bbb", for_status=True)

    assert _evidence._capped_reason(coverage, auto_approve=False) == (
        "security has run 4 of 4 rounds on this branch, the most review.rounds allows; "
        "code has run 4 of 4 rounds, the most review.rounds allows, "
        "and this branch has a record of 1 of them, so a person has to sign off"
    )


def lower_the_limit(monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    """The trunk's `review.rounds` as it reads after a change there lowers it."""
    read = _review.trunk_rounds
    monkeypatch.setattr(
        _review, "trunk_rounds", lambda *a, **k: dataclasses.replace(read(*a, **k), cap=cap),
    )


def sign_off_at_tip(shared: types.SimpleNamespace, worktree: str) -> str:
    tip = git(shared.paths[worktree], "rev-parse", "HEAD")
    signed = shared.run(worktree, "review", "sign-off", input=f"{tip[:7]}\n")
    assert signed.exit_code == 0, signed.output
    return tip


@pytest.mark.parametrize("here", [0, 3, 4])
def test_status_and_start_agree_once_the_limit_is_lowered(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, here: int,
) -> None:
    """Status printed the limit as the rounds used. With 3 rounds here and 1 on
    another branch, it said this branch had a record of 3 of 3, so the user could
    sign off without reading the other branch's findings."""
    git(shared_worktrees.paths["22-bbb"], "branch", "-m", "11-bbb")
    start_rounds(shared_worktrees, "22-bbb", here)
    start_rounds(shared_worktrees, "11-aaa", 4 - here)
    lower_the_limit(monkeypatch, 3)

    refused = shared_worktrees.run("22-bbb", "review", "start", "code")
    coverage = _review.pending_at_head(shared_worktrees.use("22-bbb"), "11-bbb", for_status=True)

    line = (
        "code has run 4 rounds on this branch, more than the 3 review.rounds allows"
        if here == 4 else
        "code has run 4 rounds, more than the 3 review.rounds allows, "
        f"and this branch has a record of {here} of them"
    )
    assert refused.exit_code == 1, refused.output
    assert refused.output.splitlines()[0] == f"✗ {line}"
    assert _evidence._capped_reason(coverage, auto_approve=False) == (
        f"{line}, so a person has to sign off"
    )


def test_status_and_start_name_the_sign_off_the_count_starts_at(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """Only `review start` named it, so status gave a count of 4 on an issue that
    had used 8 rounds and didn't say why."""
    shared = shared_worktrees
    git(shared.paths["22-bbb"], "branch", "-m", "11-bbb")
    start_rounds(shared, "22-bbb", 4)
    signed = sign_off_at_tip(shared, "22-bbb")
    commit(shared.paths["22-bbb"], "more")
    start_rounds(shared, "22-bbb", 1)
    commit(shared.paths["11-aaa"], "own")
    sign_off_at_tip(shared, "11-aaa")
    commit(shared.paths["11-aaa"], "another")
    start_rounds(shared, "11-aaa", 3)

    refused = shared.run("22-bbb", "review", "start", "code")
    coverage = _review.pending_at_head(shared.use("22-bbb"), "11-bbb", for_status=True)

    line = (
        f"code has run 4 of 4 rounds since the sign-off at {signed[:7]}, "
        "the most review.rounds allows, and this branch has a record of 1 of them"
    )
    assert refused.output.splitlines()[0] == f"✗ {line}"
    assert _evidence._capped_reason(coverage, auto_approve=False) == (
        f"{line}, so a person has to sign off"
    )


def test_two_branches_starting_at_once_get_one_last_round_between_them(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each branch locked only its own folder here, so both read 3 of 4 and 5
    rounds ran. The first start waits for the second to get as far as the tally,
    which it can do only when nothing holds it back."""
    shared = shared_worktrees
    git(shared.paths["22-bbb"], "branch", "-m", "11-bbb")
    start_rounds(shared, "11-aaa", 3)
    root = shared.use("11-aaa")
    group = _review_config.Group("code", "code-review", (_review_config.Reviewer("c1", "claude", None),))
    arrived, tally = threading.Barrier(2), _review._tally_round

    def wait_then_tally(*args: Any) -> Path:
        try:
            arrived.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return tally(*args)

    monkeypatch.setattr(_review, "_tally_round", wait_then_tally)
    said: list[str] = []

    def start(worktree: str, branch: str) -> None:
        here = shared.paths[worktree]
        try:
            started = _review.start(
                here, folders_of(_paths.resolve_agent_dir(here, branch)), group, branch=branch, cap=4,
                rounds_dir=_paths.resolve_round_dir(here, branch),
            )
            said.append(f"round {started.rounds + 1}")
        except _review.RoundCapReached:
            said.append("capped")

    both = [
        threading.Thread(target=start, args=names)
        for names in (("11-aaa", "11-aaa"), ("22-bbb", "11-bbb"))
    ]
    for t in both:
        t.start()
    for t in both:
        t.join()

    assert sorted(said) == ["capped", "round 4"]
    rounds = _paths.resolve_round_dir(root, "11-aaa") / "rounds" / "code"
    assert sorted(p.name for p in rounds.iterdir()) == ["001", "002", "003", "004"]


def lock_is_held(folder: Path) -> bool:
    """Whether another descriptor holds the lock on the folder that counts rounds."""
    with (folder / "deliveries.lock").open() as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def test_a_persons_sign_off_holds_the_lock_a_start_takes(
    shared_worktrees: types.SimpleNamespace, terminal: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It adds rounds to the count two branches share, as a start does."""
    shared = shared_worktrees
    start_rounds(shared, "11-aaa", 1)
    folder = _paths.resolve_round_dir(shared.use("11-aaa"), "11-aaa")
    held: list[bool] = []
    raise_tally = _review.bring_tally_up

    def watched(*args: Any) -> int:
        held.append(lock_is_held(folder))
        return raise_tally(*args)

    monkeypatch.setattr(_review, "bring_tally_up", watched)
    sign_off_at_tip(shared, "11-aaa")

    assert held == [True]


def test_a_renamed_branch_gets_no_approval_from_another(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C28. Both branches hold the signed-off commit, so the approval can only
    arrive through the folder."""
    shared = shared_worktrees
    assert shared.run("22-bbb", "auto-approve", "on").exit_code == 0
    assert shared.run("22-bbb", "review", "sign-off", input=f"{shared.head[:7]}\n").exit_code == 0
    git(shared.paths["11-aaa"], "branch", "-m", "11-ccc")

    assert status(shared, "11-aaa")["auto_approve"] is False
    pending = _review.pending_at_head(shared.use("11-aaa"), "11-ccc").pending
    assert shared.head in pending.get("code", ())


def test_a_restart_restores_no_round_and_no_approval(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C29."""
    shared = shared_worktrees
    start_rounds(shared, "11-aaa", 4)
    assert shared.run("22-bbb", "auto-approve", "on").exit_code == 0
    assert shared.run("11-aaa", "start").exit_code == 0

    refused = shared.run("11-aaa", "review", "start", "code")

    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output
    assert status(shared, "11-aaa")["auto_approve"] is False


def test_a_rebase_restores_no_round_and_no_approval(
    shared_worktrees: types.SimpleNamespace, terminal: None,
) -> None:
    """C30. The rebase puts the commit signed off on `22-bbb` under `11-aaa`."""
    shared = shared_worktrees
    commit(shared.paths["11-aaa"], "own")
    start_rounds(shared, "11-aaa", 4)
    signed = commit(shared.paths["22-bbb"], "other")
    assert shared.run("22-bbb", "auto-approve", "on").exit_code == 0
    assert shared.run("22-bbb", "review", "sign-off", input=f"{signed[:7]}\n").exit_code == 0
    git(shared.paths["11-aaa"], "rebase", "-q", "22-bbb")

    refused = shared.run("11-aaa", "review", "start", "code")

    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output
    pending = _review.pending_at_head(shared.use("11-aaa"), "11-aaa").pending
    assert signed in pending.get("code", ())
    assert status(shared, "11-aaa")["auto_approve"] is False
