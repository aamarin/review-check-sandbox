"""State an older wfctl left at the top of a shared `WFCTL_STATE_DIR` (#1212).

Every branch once wrote there, and most of those files name no branch, so wfctl
can't tell whose they are. They grant nothing and never change. Their review
rounds do count, as the lowest count any issue starts from, so that an upgrade
doesn't give back rounds already used (`state-folder-per-branch`).
"""
from __future__ import annotations

import json
import shutil
import types
from pathlib import Path

import pytest

from tests.conftest import BRANCH_ID
from tests.test_review import commit, git
from wfctl import _review
from wfctl._evidence import pr_verification_block
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

LAYOUTS = ["tally", "runs", "both"]


def old_tally(folder: Path, group: str, count: int) -> None:
    for n in range(1, count + 1):
        (folder / "rounds" / group / f"{n:03d}").mkdir(parents=True)


def old_runs(folder: Path, group: str, count: int) -> None:
    for n in range(1, count + 1):
        run = folder / "reviews" / group / "runs" / f"{n:03d}"
        run.mkdir(parents=True)
        (run / "run.json").write_text(json.dumps({
            "group": group, "run": n, "head": "a" * 40, "commits": [],
            "reviewers": [], "started_at": "2026-01-01T00:00:00Z", "completed_at": None,
        }))


def old_rounds(folder: Path, count: int, layout: str, group: str = "code") -> Path:
    """Leave `count` old rounds, and return the folder that holds them. With
    both layouts present, the runs hold one fewer, so the tally's count applies."""
    if layout in ("tally", "both"):
        old_tally(folder, group, count)
    if layout == "runs":
        old_runs(folder, group, count)
        return folder / "reviews" / group / "runs"
    if layout == "both":
        old_runs(folder, group, max(0, count - 1))
    return folder / "rounds" / group


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("count", [0, 3, 4, 5])
def test_old_rounds_are_the_lowest_count_an_issue_starts_from(
    shared_worktrees: types.SimpleNamespace, count: int, layout: str,
) -> None:
    """C9. Moving to a folder for each branch would otherwise start every issue
    at 0, whatever it had used."""
    old_rounds(shared_worktrees.folder, count, layout)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    if count < 4:
        assert result.exit_code == 0, result.output
        assert f"round {count + 1} of 4" in result.output
    else:
        assert result.exit_code == 1, result.output
        assert f"code has run {count} " in result.output


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_cap_names_the_folder_holding_the_old_rounds(
    shared_worktrees: types.SimpleNamespace, layout: str,
) -> None:
    """C10. The branch may have run no review, so a refusal that gives only the
    count looks like a bug to the user."""
    held = old_rounds(shared_worktrees.folder, 4, layout)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 1, result.output
    assert (
        f"  4 of these rounds are from an older wfctl and name no branch: {held}"
        in result.output.splitlines()
    )


def test_run_numbers_continue_after_the_old_ones(
    shared_worktrees: types.SimpleNamespace,
) -> None:
    """C19. A finding is filed under its run's number, so a second `code/1`
    would give two runs one name."""
    old_runs(shared_worktrees.folder, "code", 1)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "code run 002" in result.output


@pytest.mark.parametrize("largest", ["tally", "runs", "old"])
def test_start_and_status_count_the_same_rounds(
    shared_worktrees: types.SimpleNamespace, largest: str,
) -> None:
    """C26. If `start` and status counted differently, status would send an
    agent into a refusal."""
    shared = shared_worktrees
    root = shared.use("11-aaa")
    agent = _paths.resolve_agent_dir(root, "11-aaa")
    rounds = _paths.resolve_round_dir(root, "11-aaa")
    counts = {name: 4 if name == largest else 2 for name in ("tally", "runs", "old")}
    old_runs(agent, "code", counts["runs"])
    old_tally(rounds, "code", counts["tally"])
    for n in range(1, counts["old"] + 1):
        (shared.folder / "rounds" / "code" / f"{n:03d}").mkdir(parents=True, exist_ok=True)

    coverage = _review.pending_at_head(root, "11-aaa", for_status=True)
    refused = shared.run("11-aaa", "review", "start", "code")

    assert coverage.capped == ("code",)
    assert _review.rounds_in_window(agent, "code", BRANCH_ID, rounds) == 4
    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output


# --- what old state does to a command, and what a command does to it --------------


@pytest.fixture(params=["one branch", "both branches"])
def old_folder(
    request: pytest.FixtureRequest, shared_worktrees: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> types.SimpleNamespace:
    """A folder an older wfctl used, with auto-approve on, a sign-off, a passed
    verify, and one code review at its top. Its events all name `11-aaa`, or name
    both branches.

    Real commands write the files in `11-aaa`'s own folder, and they're moved to
    the top without the branch ID, which an older wfctl didn't save.
    """
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    commit(shared.paths["11-aaa"], "wfctl.json", '{"verify": [["true"]]}')
    git(shared.paths["22-bbb"], "merge", "-q", "--ff-only", "11-aaa")
    shared.head = git(shared.paths["11-aaa"], "rev-parse", "HEAD")
    for args, typed in (
        (["start"], None), (["auto-approve", "on"], None), (["verify"], None),
        (["review", "start", "code"], None), (["review", "sign-off"], f"{shared.head[:7]}\n"),
    ):
        done = shared.run("11-aaa", *args, input=typed)
        assert done.exit_code == 0, done.output
    own = _paths.resolve_agent_dir(shared.repo, "11-aaa")
    for name in ("mode.json", "reviews/sign-off.json"):
        record = json.loads((own / name).read_text())
        record.pop("branch_id", None)
        (own / name).write_text(json.dumps(record))
    if request.param == "both branches":
        with (own / "events.jsonl").open("a") as log:
            log.write(json.dumps({
                "ts": "2026-12-01T00:00:00Z", "event": "start", "branch": "22-bbb",
                "step": "brainstorm",
            }) + "\n")
    for path in own.iterdir():
        path.rename(shared.folder / path.name)
    return shared


def test_old_approvals_and_results_count_for_no_branch(
    old_folder: types.SimpleNamespace,
) -> None:
    """C11. Both branches hold the commit that was signed off and verified, so
    nothing but the folder keeps the old files from counting here."""
    for branch in ("11-aaa", "22-bbb"):
        status = old_folder.run(branch, "status", "--json")
        root = old_folder.use(branch)

        assert json.loads(status.output)["auto_approve"] is False, branch
        assert old_folder.head in _review.pending_at_head(root, branch).pending.get("code", ())
        assert pr_verification_block(root) is not None, branch


def top_of(folder: Path) -> dict[str, bytes]:
    """Every file an older wfctl left, by path. Branch folders are left out."""
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.relative_to(folder).parts[0] != "work"
    }


def test_no_command_changes_the_old_files(old_folder: types.SimpleNamespace) -> None:
    """C16. wfctl can't tell whose they are, so a user may still want them as they
    were."""
    shared, before = old_folder, top_of(old_folder.folder)
    assert {"mode.json", "events.jsonl", "verify.json", "reviews/sign-off.json"} <= set(before)
    sign = f"{shared.head[:7]}\n"
    ran = []
    for branch in ("11-aaa", "22-bbb"):
        for args, typed in (
            (["start"], None), (["status"], None), (["doctor"], None),
            (["auto-approve", "on"], None), (["review", "start", "code"], None),
            (["review", "check", "code"], None),
            (["review", "agent-sign-off", "--head", shared.head[:7]], None),
            (["review", "sign-off"], sign), (["auto-approve", "off"], None),
            (["verify"], None), (["measure"], None), (["timings"], None), (["end"], None),
            (["hook", "worktree-remove"], None),
        ):
            result = shared.run(branch, *args, input=typed)
            assert result.exception is None or isinstance(result.exception, SystemExit), args
            ran.append((args[0], result.exit_code))
            assert top_of(shared.folder) == before, (branch, args)
    # A command that refused everything would change nothing either.
    assert [name for name, code in ran if code] == ["review", "review"] * 2, ran


OLD_NAMES = [
    "events.jsonl", "mode.json", "verify.json", "verify-light.json", "pre-open.json",
    "session-summary.md", "reviews/", "rounds/", "unsaved/",
]


@pytest.mark.parametrize("name", OLD_NAMES)
@pytest.mark.parametrize("command", ["start", "doctor"])
def test_start_and_doctor_name_the_old_state(
    shared_worktrees: types.SimpleNamespace, command: str, name: str,
) -> None:
    """C17. The user has to learn why auto-approve turned off and where the extra
    rounds came from. It's not a fault in the repository, so `doctor` passes."""
    path = shared_worktrees.folder / name.rstrip("/")
    path.parent.mkdir(exist_ok=True)
    path.mkdir() if name.endswith("/") else path.write_text("")

    result = shared_worktrees.run("11-aaa", command)

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    first = (
        f"ℹ {shared_worktrees.folder} holds state from an older wfctl that names no "
        f"branch: {name}"
    )
    assert first in lines
    assert lines[lines.index(first) + 1] == (
        "  It grants nothing, and wfctl won't change it. Its review rounds still count."
    )


@pytest.mark.parametrize("command", ["start", "doctor"])
def test_a_folder_with_no_old_state_gets_no_notice(
    shared_worktrees: types.SimpleNamespace, command: str,
) -> None:
    """C18. The folder may be a Git repository, and it holds each project's
    folder."""
    (shared_worktrees.folder / ".git").mkdir(parents=True)
    (shared_worktrees.folder / "work").mkdir()

    result = shared_worktrees.run("11-aaa", command)

    assert result.exit_code == 0, result.output
    assert "older wfctl" not in result.output


def test_a_sign_off_past_old_rounds_opens_a_full_window(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C51. A sign-off that left the old rounds out of its counts would keep the
    group at the cap for good."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    old_tally(shared.folder, "code", 4)
    signed = shared.run("11-aaa", "review", "sign-off", input=f"{shared.head[:7]}\n")
    assert signed.exit_code == 0, signed.output
    commit(shared.paths["11-aaa"], "later")

    result = shared.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 1 of 4" in result.output


def test_moving_the_old_rounds_after_a_sign_off_gives_one_window_and_not_two(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The security review's finding. The sign-off counts 4 old rounds, and moving
    them dropped the real count to 0. The saved count was ignored until 4 new
    rounds reached it, and then it opened 4 more."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    old_rounds(shared.folder, 4, "both")
    signed = shared.run("11-aaa", "review", "sign-off", input=f"{shared.head[:7]}\n")
    assert signed.exit_code == 0, signed.output
    for name in ("rounds", "reviews"):
        shutil.move(shared.folder / name, shared.folder.parent / f"moved-{name}")
    commit(shared.paths["11-aaa"], "later")

    started = [shared.run("11-aaa", "review", "start", "code") for _ in range(5)]

    assert [r.exit_code for r in started] == [0, 0, 0, 0, 1], started[-1].output
    assert "round 4 of 4" in started[3].output


def test_canceling_a_sign_off_leaves_the_old_rounds_movable(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user can sign off or move the old files. A sign-off they canceled had
    already added the old rounds to the issue's count, so moving the files
    afterwards changed nothing."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    old_rounds(shared.folder, 4, "both")
    canceled = shared.run("11-aaa", "review", "sign-off", input="no\n")
    assert canceled.exit_code == 1, canceled.output
    for name in ("rounds", "reviews"):
        shutil.move(shared.folder / name, shared.folder.parent / f"moved-{name}")

    result = shared.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 1 of 4" in result.output


def test_a_round_started_during_the_sign_off_prompt_counts_after_it(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The count is saved only once the user confirms, and a round an agent starts
    while they read the prompt still has to use one of the new ones."""
    shared = shared_worktrees
    old_rounds(shared.folder, 3, "both")

    def start_then_confirm(head: str) -> None:
        started = shared.run("11-aaa", "review", "start", "code")
        assert "round 4 of 4" in started.output

    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    monkeypatch.setattr("wfctl.cli._typed_head_or_exit", start_then_confirm)
    signed = shared.run("11-aaa", "review", "sign-off")
    assert signed.exit_code == 0, signed.output
    commit(shared.paths["11-aaa"], "later")

    result = shared.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 2 of 4" in result.output


# --- each round counts once, whatever the branch was named --------------------------


def rename(shared: types.SimpleNamespace, worktree: str, *names: str) -> None:
    for name in names:
        git(shared.paths[worktree], "branch", "-m", name)


def sign_off(shared: types.SimpleNamespace, worktree: str) -> None:
    tip = git(shared.paths[worktree], "rev-parse", "HEAD")
    signed = shared.run(worktree, "review", "sign-off", input=f"{tip[:7]}\n")
    assert signed.exit_code == 0, signed.output


@pytest.fixture
def main_checkout(shared_worktrees: types.SimpleNamespace) -> types.SimpleNamespace:
    """The main checkout on `scratch`. Only there can a branch that names no issue
    run a review, and its folder holds both its runs and its tally."""
    shared = shared_worktrees
    shared.paths["main"] = shared.repo
    git(shared.repo, "checkout", "-q", "-b", "scratch", shared.head)
    return shared


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(
    "names", [["33-ccc"], ["scratch", "33-ccc"], ["one", "two", "33-ccc"], ["11-bbb"]],
    ids=["another issue", "through no issue", "three names", "same issue"],
)
def test_a_rename_counts_the_old_rounds_once(
    shared_worktrees: types.SimpleNamespace, names: list[str], layout: str,
) -> None:
    """The code review's finding. Each earlier name counted the old rounds again, so
    a branch that had run no review was refused at 4 of 4 with 1 old round."""
    old_rounds(shared_worktrees.folder, 1, layout)
    rename(shared_worktrees, "11-aaa", *names)

    result = shared_worktrees.run("11-aaa", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert "round 2 of 4" in result.output


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_rename_keeps_the_rounds_the_branch_ran_beside_the_old_ones(
    shared_worktrees: types.SimpleNamespace, layout: str,
) -> None:
    """Counting the old rounds once can't give back a round the branch used. It has
    2 old rounds and 1 of its own here, so one is left."""
    held = old_rounds(shared_worktrees.folder, 2, layout)
    first = shared_worktrees.run("11-aaa", "review", "start", "code")
    assert "round 3 of 4" in first.output
    rename(shared_worktrees, "11-aaa", "33-ccc")

    last = shared_worktrees.run("11-aaa", "review", "start", "code")
    refused = shared_worktrees.run("11-aaa", "review", "start", "code")
    coverage = _review.pending_at_head(
        shared_worktrees.use("11-aaa"), "33-ccc", for_status=True)

    assert last.exit_code == 0, last.output
    assert "round 4 of 4" in last.output
    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output
    lines = refused.output.splitlines()
    assert f"  2 of these rounds are from an older wfctl and name no branch: {held}" in lines
    assert "  1 of them ran while this branch was named 11-aaa" in lines
    assert coverage.capped == ("code",)


@pytest.mark.parametrize("ran, then", [(0, "round 3 of 4"), (1, "round 4 of 4")])
def test_a_sign_off_before_a_rename_adds_no_old_round_twice(
    main_checkout: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ran: int, then: str,
) -> None:
    """A start or a sign-off copies the old rounds into the tally of a branch that
    names no issue. That tally is in the branch's own folder, so leaving out only
    the top folder would still count them twice after the rename."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    old_rounds(main_checkout.folder, 2, "both")
    for _ in range(ran):
        assert main_checkout.run("main", "review", "start", "code").exit_code == 0
    sign_off(main_checkout, "main")
    rename(main_checkout, "main", "44-ddd")

    result = main_checkout.run("main", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert then in result.output


@pytest.mark.parametrize("old", [0, 1])
def test_an_interrupted_start_stays_used_after_a_rename(
    main_checkout: types.SimpleNamespace, old: int,
) -> None:
    """The second code review's finding. A start that fails before it writes
    `run.json` leaves its round only in the tally. Leaving out the whole tally, to
    avoid counting the old rounds twice, gave that round back after the rename."""
    old_rounds(main_checkout.folder, old, "both")
    assert main_checkout.run("main", "review", "start", "code").exit_code == 0
    runs = _paths.resolve_agent_dir(main_checkout.repo, "scratch") / "reviews" / "code" / "runs"
    [record] = runs.glob("*/run.json")
    record.unlink()
    assert main_checkout.run("main", "review", "start", "code").exit_code == 0
    rename(main_checkout, "main", "44-ddd")

    result = main_checkout.run("main", "review", "start", "code")

    assert result.exit_code == 0, result.output
    assert f"round {old + 3} of 4" in result.output


def test_a_sign_off_after_a_rename_opens_one_window(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sign-off ends the old rounds and the ones run under the earlier name, and
    moving the old files afterwards opens nothing more."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    old_rounds(shared.folder, 2, "both")
    assert shared.run("11-aaa", "review", "start", "code").exit_code == 0
    rename(shared, "11-aaa", "33-ccc")
    sign_off(shared, "11-aaa")
    for name in ("rounds", "reviews"):
        shutil.move(shared.folder / name, shared.folder.parent / f"moved-{name}")
    commit(shared.paths["11-aaa"], "later")

    started = [shared.run("11-aaa", "review", "start", "code") for _ in range(5)]

    assert [r.exit_code for r in started] == [0, 0, 0, 0, 1], started[-1].output
    assert "round 4 of 4" in started[3].output


def test_a_rename_brings_neither_auto_approve_nor_a_sign_offs_rounds(
    shared_worktrees: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Counting fewer rounds after a rename can't come from an approval that moved
    with the branch. With 4 old rounds, only the sign-off had opened more."""
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    shared = shared_worktrees
    old_rounds(shared.folder, 4, "both")
    assert shared.run("11-aaa", "auto-approve", "on").exit_code == 0
    sign_off(shared, "11-aaa")
    rename(shared, "11-aaa", "33-ccc")
    commit(shared.paths["11-aaa"], "later")

    status = shared.run("11-aaa", "status", "--json")
    refused = shared.run("11-aaa", "review", "start", "code")

    assert json.loads(status.output)["auto_approve"] is False
    assert refused.exit_code == 1, refused.output
    assert "code has run 4 of 4 rounds" in refused.output
