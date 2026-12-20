"""`wfctl review authorize`, the user's decision to give an issue more rounds.

It opens the issue's next delivery, or adds rounds to the open one. Neither one
approves a commit, so each test that needs commits covered signs off separately
(#1207).

Most tests run it as Claude Code's agent does, after the user approves it at the
prompt. The terminal tests patch `_at_terminal`.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import BRANCH_ID, give_id
from tests.test_review import SECURITY, commit, git, review_repo
from tests.test_review_deliveries import (
    BRANCH,
    BROKEN,
    RESTORE,
    agent_dir,
    deliveries,
    issue_dir,
    record_path,
    run,
    sign_off,
    start_rounds,
    tally_folder,
)
from wfctl import _review, evidence
from wfctl.cli import app

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

WHY = ("--reason", "The second change of #1079")
DELIVERY = ("delivery", "2")
ROUNDS = ("rounds", "2", "--delivery", "1")
EITHER = pytest.mark.parametrize("form", [DELIVERY, ROUNDS], ids=["delivery", "rounds"])


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(repo)
    git(repo, "branch", "-m", BRANCH)
    # After the rename, since an ID from before one doesn't count.
    give_id(repo, BRANCH)
    commit(repo, "a")
    return repo


def authorize(*args: str) -> Result:
    return run("review", "authorize", *args, *WHY)


def authorized(*args: str) -> str:
    result = authorize(*args)
    assert result.exit_code == 0, result.output
    return result.output


def recorded(repo: Path) -> list[dict]:
    return json.loads(record_path(repo).read_text())["deliveries"]


def events(repo: Path, branch: str = BRANCH) -> list[dict]:
    log = agent_dir(repo, branch) / "events.jsonl"
    found = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [e for e in found if e["event"] == "review-authorize"]


def everything(repo: Path) -> dict[str, bytes]:
    """Every file wfctl keeps for the issue and the branch, and the review notes.
    An empty lock file records nothing."""
    files = {
        str(p): p.read_bytes()
        for root in (issue_dir(repo), agent_dir(repo))
        for p in root.rglob("*") if p.is_file() and not p.name.endswith(".lock")
    }
    return {**files, "notes": git(repo, "for-each-ref", "refs/notes").encode()}


def refused(repo: Path, *args: str) -> str:
    """What the command says, after checking that it exited 1 and wrote nothing."""
    before = everything(repo)
    result = run("review", "authorize", *args)
    assert result.exit_code == 1, result.output
    assert everything(repo) == before
    return " ".join(result.output.split())


# --- opening the next delivery ------------------------------------------------------


def test_opening_the_next_delivery_gives_every_group_its_rounds_again(repo: Path) -> None:
    """C1. The #1079 sequence, through the command the user approves."""
    start_rounds(4)
    sign_off(repo)
    commit(repo, "b")
    start_rounds(4)
    start_rounds(3, "code")

    assert authorized(*DELIVERY).splitlines() == [
        "✓ opened delivery 2 of #1079; each group has 4 rounds",
        "  delivery 1 used: security 8, code 3",
        "  No commit is marked as reviewed.",
        "✓ sent review notes to origin",
    ]
    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output
    assert "delivery 2 · round 1 of 4" in run("review", "start", "code").output


@pytest.mark.parametrize("number", ["1", "3", "0"])
def test_only_the_next_delivery_opens(repo: Path, number: str) -> None:
    """C2. A repeated or skipped number means the user read a different state
    than the one on disk, so nothing opens."""
    start_rounds(2)

    said = refused(repo, "delivery", number, *WHY)

    assert said == "✗ delivery 1 of #1079 is open, so the next one is 2"


def test_the_same_approval_cannot_open_two_deliveries(repo: Path) -> None:
    """C2. An agent that runs an approved command again gets no second delivery."""
    start_rounds(2)
    authorized(*DELIVERY)

    assert refused(repo, *DELIVERY, *WHY) == "✗ delivery 2 of #1079 is open, so the next one is 3"


def test_a_delivery_opened_on_a_branch_with_more_runs_than_the_tally_starts_a_round(
    repo: Path,
) -> None:
    """C45. Runs from before the tally existed count toward the delivery's start.
    Without them in the tally, the next start reads them as lost folders."""
    start_rounds(3)
    for n in (1, 2, 3):
        (tally_folder(repo, n) / "round.json").unlink(missing_ok=True)
        tally_folder(repo, n).rmdir()
    record_path(repo).unlink(missing_ok=True)

    authorized(*DELIVERY)

    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output


def test_a_delivery_opened_with_rounds_left_carries_none_over(repo: Path) -> None:
    """C39."""
    start_rounds(2)
    authorized(*ROUNDS)
    authorized(*DELIVERY)

    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output


# --- adding rounds ------------------------------------------------------------------


def test_added_rounds_run_and_then_the_cap_holds_again(repo: Path) -> None:
    """C9. The earlier runs stay as they were, so nothing about them reads as
    approved."""
    start_rounds(4)
    runs = agent_dir(repo) / "reviews" / SECURITY.name / "runs"
    before = {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}

    assert authorized(*ROUNDS).splitlines() == [
        "✓ added 2 rounds to delivery 1 of #1079",
        "  security 4 of 6, code 0 of 6",
        "  No commit is marked as reviewed.",
        "✓ sent review notes to origin",
    ]

    assert {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()} == before
    assert "delivery 1 · round 5 of 6" in run("review", "start", "security").output
    assert "delivery 1 · round 6 of 6" in run("review", "start", "security").output
    assert run("review", "start", "security").exit_code == 1


def test_added_rounds_keep_auto_approve_on_and_the_next_round_starts(repo: Path) -> None:
    """C26 (`maintainer-signs-unreviewed-commits` L4). More review is one of the
    maintainer's three choices at the cap. If the stop turned auto-approve off,
    the agent would wait for a person at every later step too."""
    evidence.grant_auto_approve(agent_dir(repo), True, BRANCH_ID)
    start_rounds(4, "code")
    assert run("review", "start", "code").exit_code == 1

    authorized("rounds", "1", "--delivery", "1")

    started = run("review", "start", "code")
    assert started.exit_code == 0, started.output
    assert "delivery 1 · round 5 of 5" in started.output
    assert json.loads(run("status", "--json").output)["auto_approve"] is True


def test_one_added_round_is_named_in_the_singular(repo: Path) -> None:
    start_rounds(4)

    assert "✓ added 1 round to delivery 1" in authorized("rounds", "1", "--delivery", "1")


@pytest.mark.parametrize("number", ["1", "3"])
def test_rounds_go_only_to_the_open_delivery(repo: Path, number: str) -> None:
    """C10."""
    start_rounds(2)
    authorized(*DELIVERY)

    said = refused(repo, "rounds", "2", "--delivery", number, *WHY)

    assert said == f"✗ delivery 2 of #1079 is open, so rounds can't go to delivery {number}"


@pytest.mark.parametrize("count", [["0"], ["-1"], ["1.5"], ["two"], [""], []])
def test_an_invalid_number_of_rounds_is_refused(repo: Path, count: list[str]) -> None:
    """C11."""
    start_rounds(2)

    said = refused(repo, "rounds", *count, "--delivery", "1", *WHY)

    assert said == "✗ the number of rounds is a whole number of 1 or more"


def test_a_full_sign_off_ends_the_added_rounds(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C12. The sign-off accepts the work they were added for."""
    start_rounds(4)
    authorized(*ROUNDS)
    head = git(repo, "rev-parse", "HEAD")
    assert run("review", "sign-off", "--head", head).exit_code == 0
    commit(repo, "b")

    assert "round 1 of 4" in run("review", "start", "security").output


def test_a_new_delivery_ends_the_added_rounds(repo: Path) -> None:
    """C12."""
    start_rounds(4)
    authorized(*ROUNDS)
    start_rounds(1)
    authorized(*DELIVERY)

    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output


def test_a_sign_off_of_the_first_group_alone_keeps_the_added_rounds(repo: Path) -> None:
    """C57. It accepts nothing for the other groups, so their rounds stay."""
    start_rounds(4)
    authorized(*ROUNDS)
    _review.first_sign_off(agent_dir(repo), git(repo, "rev-parse", "HEAD"), "rabbit")
    commit(repo, "b")

    assert "round 5 of 6" in run("review", "start", "security").output


def test_two_branches_share_added_rounds_and_a_sign_off_ends_them_on_one(repo: Path) -> None:
    """C38. A sign-off covers one branch's commits, so the other keeps the rounds
    the user gave the delivery."""
    start_rounds(4)
    authorized(*ROUNDS)
    git(repo, "checkout", "-q", "-b", "1079-other")
    commit(repo, "c")
    assert "round 5 of 6" in run("review", "start", "security").output

    git(repo, "checkout", "-q", BRANCH)
    head = git(repo, "rev-parse", "HEAD")
    assert run("review", "sign-off", "--head", head).exit_code == 0
    commit(repo, "b")
    assert "round 1 of 4" in run("review", "start", "security").output

    git(repo, "checkout", "-q", "1079-other")
    assert run("review", "start", "security").exit_code == 1


# --- who may run it -----------------------------------------------------------------


@EITHER
@pytest.mark.parametrize("auto_approve", [True, False])
def test_with_no_prompt_and_no_terminal_it_refuses(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...], auto_approve: bool,
) -> None:
    """C13. Auto-approve answers wfctl's own stops, and this isn't one of them."""
    start_rounds(2)
    evidence.grant_auto_approve(agent_dir(repo), auto_approve, BRANCH_ID)
    monkeypatch.delenv("CLAUDECODE")

    said = refused(repo, *form, *WHY)

    assert said == "✗ wfctl review authorize needs a person at an interactive terminal"


@EITHER
@pytest.mark.parametrize("typed", ["", "yes\n", "7\n"])
def test_at_a_terminal_anything_but_the_delivery_number_writes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...], typed: str,
) -> None:
    """C49. Typing the number shows the person read which delivery it changes."""
    start_rounds(2)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    before = everything(repo)

    result = CliRunner().invoke(app, ["review", "authorize", *form, *WHY], input=typed)

    assert result.exit_code == 1, result.output
    assert "✗ not authorized; nothing written" in result.output
    assert everything(repo) == before


@EITHER
def test_at_a_terminal_the_delivery_number_approves_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C49 and C32. The event says a person approved it at a terminal."""
    start_rounds(2)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    number = "2" if form == DELIVERY else "1"

    result = CliRunner().invoke(app, ["review", "authorize", *form, *WHY], input=f"{number}\n")

    assert result.exit_code == 0, result.output
    assert [(e["authorization"], e["approved"]) for e in events(repo)] == [(1, "terminal")]


@EITHER
def test_it_needs_the_rule_that_makes_claude_code_ask(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C13. Without the `ask` rule no prompt appeared, so nobody approved it."""
    start_rounds(2)
    monkeypatch.setattr(
        "wfctl.cli._protection_gaps", lambda *_: ["the ask rule Bash(wfctl review authorize:*)"],
    )

    assert "✗ wfctl review authorize needs wfctl's protections" in refused(repo, *form, *WHY)


# --- when it refuses ----------------------------------------------------------------


@EITHER
def test_a_branch_with_no_issue_has_no_delivery(repo: Path, form: tuple[str, ...]) -> None:
    """C17."""
    git(repo, "checkout", "-q", "-b", "scratch")

    assert refused(repo, *form, *WHY) == "✗ 'scratch' names no issue, so it has no delivery"


@EITHER
def test_a_shared_state_folder_refuses_an_authorization(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C17. The folder can hold another issue's record."""
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(shared))

    result = run("review", "authorize", *form, *WHY)

    assert result.exit_code == 1
    assert " ".join(result.output.split()) == (
        "✗ WFCTL_STATE_DIR is set, so issues may share this state folder (#1212)"
    )
    assert not (shared / "deliveries.json").exists()


@EITHER
def test_a_cap_of_0_refuses_an_authorization(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C17. No review runs at a cap of 0, so the rounds would never be used."""
    cap = _review.trunk_rounds(repo)
    monkeypatch.setattr(
        _review, "trunk_rounds", lambda *_, **__: type(cap)(**{**vars(cap), "cap": 0}),
    )

    assert refused(repo, *form, *WHY) == (
        "✗ review.rounds is 0, so no review runs. Change it on the trunk first"
    )


@EITHER
@pytest.mark.parametrize("reason", [[], ["--reason", ""], ["--reason", " "], ["--reason", "<why>"]])
def test_a_missing_or_placeholder_reason_is_refused(
    repo: Path, form: tuple[str, ...], reason: list[str],
) -> None:
    """C17. The reason is the only record of why the user gave more rounds."""
    start_rounds(2)

    assert refused(repo, *form, *reason) == "✗ --reason has to say why"


@EITHER
@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN.keys())
def test_a_broken_record_refuses_an_authorization(
    repo: Path, form: tuple[str, ...], text: str,
) -> None:
    """C20."""
    start_rounds(2)
    record_path(repo).write_text(text)

    said = refused(repo, *form, *WHY)

    assert str(record_path(repo)) in said
    assert RESTORE in said


@EITHER
def test_a_lost_record_refuses_an_authorization(repo: Path, form: tuple[str, ...]) -> None:
    """C20. Opening delivery 2 over a lost record would hide the rounds it held."""
    start_rounds(2)
    record_path(repo).unlink()

    assert f"{record_path(repo)} is missing, and 2 rounds name a delivery" in refused(
        repo, *form, *WHY,
    )


def test_a_lowered_count_refuses_an_authorization(repo: Path) -> None:
    """C20."""
    start_rounds(2)
    record_path(repo).write_text(json.dumps(deliveries()))
    (tally_folder(repo, 2) / "round.json").unlink()
    tally_folder(repo, 2).rmdir()

    for form in (("delivery", "3"), ("rounds", "2", "--delivery", "2")):
        assert "Ask the user to restore the missing folders" in refused(repo, *form, *WHY)


@EITHER
def test_a_reflog_that_cannot_be_read_refuses_an_authorization(
    repo: Path, form: tuple[str, ...],
) -> None:
    """C76. Opening a delivery ends the rounds under earlier names, so it has to
    know them, and the totals it prints include them."""
    start_rounds(2)
    log = repo / ".git" / "logs" / "refs" / "heads" / BRANCH
    log.write_text("not a reflog\n")

    assert f"can't read the earlier names of {BRANCH}" in refused(repo, *form, *WHY)


# --- what it records ----------------------------------------------------------------


def test_an_opening_logs_everything_a_restore_needs(repo: Path) -> None:
    """C32. The user restores a lost record from these events, so each one holds
    the counts and the earlier names."""
    start_rounds(4)
    git(repo, "branch", "-m", "983-renamed")
    start = run("review", "start", "security")
    assert start.exit_code == 1, start.output

    result = authorize(*DELIVERY)

    assert result.exit_code == 0, result.output
    [event] = events(repo, "983-renamed")
    event.pop("ts", None)
    event.pop("event")
    assert event == {
        "issue": "983", "authorization": 1, "delivery": 2, "added": 0, "counts": {},
        "earlier": {BRANCH: {"security": 4}}, "reason": WHY[1], "approved": "prompt",
        "branch": "983-renamed",
    }


def test_an_addition_logs_its_rounds_and_the_counts(repo: Path) -> None:
    """C32."""
    start_rounds(3)
    start_rounds(1, "code")

    authorized(*ROUNDS)

    [event] = events(repo)
    event.pop("ts", None)
    event.pop("event")
    assert event == {
        "issue": "1079", "authorization": 1, "delivery": 1, "added": 2,
        "counts": {"security": 3, "code": 1},
        "reason": WHY[1], "approved": "prompt", "branch": BRANCH,
    }


@EITHER
def test_an_authorization_the_event_log_cannot_take_authorizes_nothing(
    repo: Path, form: tuple[str, ...],
) -> None:
    """The rounds were added with no record of why, and running the command again
    added them twice."""
    start_rounds(1)
    log = agent_dir(repo) / "events.jsonl"
    kept, before = log.read_text(), recorded(repo)
    log.unlink()
    log.mkdir()

    result = authorize(*form)

    assert result.exit_code == 1
    assert "Nothing was authorized" in " ".join(result.output.split())
    assert recorded(repo) == before

    log.rmdir()
    log.write_text(kept)
    authorized(*form)
    assert [e["authorization"] for e in events(repo)] == [1]


@EITHER
def test_an_authorization_the_record_cannot_take_is_given_once_when_run_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """The log is written first, so the second run logs the same number."""
    from wfctl.evidence import _deliveries

    start_rounds(1)
    before = recorded(repo)

    def full(*_: object) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(_deliveries, "write_atomic", full)
        result = authorize(*form)
    assert result.exit_code == 1
    assert "Nothing was authorized" in " ".join(result.output.split())
    assert recorded(repo) == before

    authorized(*form)

    assert [e["authorization"] for e in events(repo)] == [1, 1]
    last = recorded(repo)[-1]
    assert [last.get("authorization"), *(a["authorization"] for a in last["added"])] == (
        [1] if form == DELIVERY else [None, 1]
    )


def test_a_first_authorization_the_record_cannot_take_leaves_the_issue_usable(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An authorization logged with no record reads as a lost record, which would
    refuse every review after one failed write."""
    from wfctl.evidence import _deliveries

    def full(*_: object) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(_deliveries, "write_atomic", full)
        assert authorize(*ROUNDS).exit_code == 1

    assert events(repo) == []
    start_rounds(1)


# --- two at once --------------------------------------------------------------------


def test_two_additions_at_once_each_get_their_own_number(repo: Path) -> None:
    """C59. Two with one number would read as one on GitHub, and a record with a
    repeated number can't be read at all."""
    start_rounds(1)
    both = threading.Barrier(2, timeout=20)

    def add_two() -> None:
        both.wait()
        evidence.add_rounds(repo, BRANCH, 1, 2)

    two = [threading.Thread(target=add_two) for _ in range(2)]
    for t in two:
        t.start()
    for t in two:
        t.join(30)

    assert [a["authorization"] for a in recorded(repo)[0]["added"]] == [1, 2]


@EITHER
def test_an_authorization_whose_delivery_changed_while_it_waited_is_refused(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C59. The person read a state that no longer holds, so their answer can't
    apply to the new one."""
    start_rounds(2)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)

    def opened_meanwhile(_: str = "") -> str:
        evidence.open_delivery(repo, BRANCH, 2)
        return form[1] if form == DELIVERY else form[3]

    monkeypatch.setattr("builtins.input", opened_meanwhile)

    result = authorize(*form)

    assert result.exit_code == 1, result.output
    assert "✗ delivery 2 of #1079 is open" in result.output
    assert len(recorded(repo)) == 2
    assert recorded(repo)[1]["added"] == []
    assert [(e["delivery"], e["reason"]) for e in events(repo)] == [(2, "")]
