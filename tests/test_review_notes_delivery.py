"""The review notes' delivery lines, which record on origin which delivery each
round and authorization belongs to (#1207).

GitHub can't read the state folder, so wfctl writes each round's delivery and
each authorization into the notes. The tests run the commands and check what
they write.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BRANCH_ID
from tests.test_review import CODE, SECURITY, commit, git, push_to_main, review_repo
from tests._review_rounds import fix, round_of, rounds
from tests._review_rounds import note as lines_on
from tests.test_review_cli import run
from tests.test_review_notes import note
from wfctl import _review, _review_notes, evidence
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "637-x"
PERSON = "signed off by a person"
OPENED = "issue 637 authorization 1 by a person: delivery 2, opened"
WHY = ("--reason", "x")
_N = itertools.count()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(repo)
    return repo


def added(number: int, count: int, delivery: int = 1, key: str = "637") -> str:
    return f"issue {key} authorization {number} by a person: delivery {delivery}, {count} more rounds"


# --- how the notes read ------------------------------------------------------------


def test_an_authorization_marks_no_commit_as_reviewed(repo: Path) -> None:
    """C27."""
    sha = commit(repo, "a")
    note(repo, sha, OPENED, added(2, 2, delivery=2), "issue 637 sign-off follows authorization 2")

    assert _review_notes.coverage_from_notes(repo, sha, [SECURITY, CODE]) == (
        {"security": None, "code": None}, (), (),
    )


# --- what the commands write ---------------------------------------------------------


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def state(repo: Path) -> Path:
    return _paths.resolve_agent_dir(repo, BRANCH)


def record_path(repo: Path) -> Path:
    return _paths.resolve_round_dir(repo, BRANCH) / "deliveries.json"


def authorize(*args: str) -> str:
    result = run("review", "authorize", *args, *WHY)
    assert result.exit_code == 0, result.output
    return result.output


def person_signs(repo: Path) -> str:
    result = run("review", "sign-off", "--head", head(repo))
    assert result.exit_code == 0, result.output
    return result.output


def local_limit(repo: Path) -> int:
    issue = evidence.issue_of(repo, BRANCH)
    assert issue is not None
    ledger = _review.round_ledger(repo, BRANCH, state(repo), issue.folder, issue)
    return ledger.standing("security", 4).limit


def test_a_completed_round_names_its_delivery(repo: Path) -> None:
    """C23. Today's line stays, since an older wfctl reads it."""
    commit(repo, "a")
    round_of(repo, "security")

    assert lines_on(repo, head(repo)) == [
        "reviewed by security", "issue 637 delivery 1 reviewed by security",
    ]


def test_a_completed_round_carries_what_still_applies(repo: Path) -> None:
    """C47. A rebase drops the commit that held an authorization, so the notes on
    origin hold it again where the rounds are."""
    commit(repo, "a")
    authorize("delivery", "2")
    authorize("rounds", "1", "--delivery", "2")
    commit(repo, "b")
    round_of(repo, "security")
    still = [OPENED, added(2, 1, delivery=2)]
    assert lines_on(repo, head(repo)) == [
        "reviewed by security", "issue 637 delivery 2 reviewed by security", *still,
    ]


def test_a_rebase_keeps_the_added_rounds(tmp_path: Path, repo: Path) -> None:
    """C26."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    push_to_main(tmp_path, repo, "elsewhere")
    git(repo, "rebase", "-q", "origin/main")
    round_of(repo, "security")

    assert added(1, 2) in lines_on(repo, head(repo))


def test_a_round_that_ends_after_the_next_delivery_opens_keeps_its_own(repo: Path) -> None:
    """C54. Naming the open delivery instead would count a round delivery 2 never ran."""
    commit(repo, "a")
    started = run("review", "start", "security")
    authorize("delivery", "2")
    _reports(repo, started.output)
    assert run("review", "check", "security").exit_code == 0

    assert lines_on(repo, head(repo)) == [
        OPENED, "reviewed by security", "issue 637 delivery 1 reviewed by security",
    ]


def _reports(repo: Path, said: str) -> None:
    lines = said.splitlines()
    folder = Path(lines[2].removeprefix("reports: "))
    for line in lines[3:]:
        (folder / f"{line.split()[0]}.md").write_text(
            f"Reviewed: {head(repo)[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
        )


def test_checking_an_older_run_again_names_the_same_delivery(repo: Path) -> None:
    """C55. Every check of a complete run writes its note again, to repair one that
    failed."""
    commit(repo, "a")
    round_of(repo, "security")
    authorize("delivery", "2")
    assert run("review", "check", "security").exit_code == 0

    assert [line for line in lines_on(repo, head(repo)) if "reviewed by" in line] == [
        "reviewed by security", "issue 637 delivery 1 reviewed by security",
    ]


def run_file(repo: Path) -> Path:
    return state(repo) / "reviews" / "security" / "runs" / "001" / "delivery.json"


def test_a_run_from_before_deliveries_writes_only_todays_line(repo: Path) -> None:
    """C55. GitHub reads it as delivery 1."""
    commit(repo, "a")
    _reports(repo, run("review", "start", "security").output)
    run_file(repo).unlink()

    result = run("review", "check", "security")

    assert lines_on(repo, head(repo)) == ["reviewed by security"]
    assert "⚠" not in result.output


@pytest.mark.parametrize("text", ["", "{", "[]", '{"issue": "637", "delivery": "1"}', '{"delivery": 1}'])
def test_a_malformed_delivery_file_completes_the_run_and_warns(repo: Path, text: str) -> None:
    """C64. The review is done, so a broken file beside it can't undo that."""
    commit(repo, "a")
    _reports(repo, run("review", "start", "security").output)
    run_file(repo).write_text(text)

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    assert "complete: security reviewed through" in result.output
    assert f"⚠ can't read {run_file(repo)}, so the note names no delivery" in " ".join(
        result.output.split()
    )
    assert lines_on(repo, head(repo)) == ["reviewed by security"]


def test_a_broken_record_leaves_the_added_rounds_out_and_warns(repo: Path) -> None:
    """C64. The run names its own delivery, so only the authorizations are missing."""
    commit(repo, "a")
    _reports(repo, run("review", "start", "security").output)
    record_path(repo).write_text("{")

    result = run("review", "check", "security")

    assert result.exit_code == 0, result.output
    assert "so the note leaves out any added rounds" in " ".join(result.output.split())
    assert lines_on(repo, head(repo)) == [
        "reviewed by security", "issue 637 delivery 1 reviewed by security",
    ]


@pytest.mark.parametrize("pinned", [True, False], ids=["WFCTL_STATE_DIR", "no issue"])
def test_a_branch_with_no_delivery_writes_only_todays_lines(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool,
) -> None:
    """C56."""
    if pinned:
        shared = tmp_path / "shared"
        shared.mkdir()
        (shared / "deliveries.json").write_text(json.dumps({"deliveries": [
            {"number": 1, "opened_at": "x", "started": {}, "added": [
                {"authorization": 1, "rounds": 2, "at": "x"}]},
        ]}))
        monkeypatch.setenv("WFCTL_STATE_DIR", str(shared))
    else:
        git(repo, "branch", "-m", "scratch")
    commit(repo, "a")
    round_of(repo, "security")
    assert lines_on(repo, head(repo)) == ["reviewed by security"]

    tip = fix(repo)
    person_signs(repo)
    assert lines_on(repo, tip) == [PERSON]


# --- the user's sign-off --------------------------------------------------------------


def test_a_persons_sign_off_ends_the_added_rounds_on_github_too(repo: Path) -> None:
    """C46."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    assert local_limit(repo) == 6

    person_signs(repo)

    assert lines_on(repo, head(repo))[-2:] == [
        PERSON, "issue 637 sign-off follows authorization 1",
    ]
    assert local_limit(repo) == 4


def test_a_sign_off_with_no_authorization_writes_only_todays_line(repo: Path) -> None:
    """C46. There's nothing for it to end."""
    tip = commit(repo, "a")
    person_signs(repo)

    assert lines_on(repo, tip) == [PERSON]


def test_a_sign_off_of_the_first_group_alone_ends_no_added_rounds_on_github(
    tmp_path: Path, repo: Path,
) -> None:
    """C57."""
    from tests.test_review_cli import RABBIT_FIRST

    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    signed = run("review", "sign-off", "--group", "rabbit", "--head", head(repo))
    assert signed.exit_code == 0, signed.output

    assert not any("follows" in line for line in lines_on(repo, head(repo)))
    assert local_limit(repo) == 6


def test_rounds_added_during_the_prompt_still_apply_on_github(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C60. The line gives the number the sign-off saw, not the latest one."""
    tip = commit(repo, "a")
    authorize("rounds", "1", "--delivery", "1")
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)

    def add_meanwhile(_: str = "") -> str:
        evidence.add_rounds(repo, BRANCH, 1, 2)
        return tip[:7]

    monkeypatch.setattr("builtins.input", add_meanwhile)
    assert run("review", "sign-off").exit_code == 0
    commit(repo, "b")
    round_of(repo, "security")

    assert local_limit(repo) == 6


def test_a_sign_off_with_a_broken_record_ends_nothing_on_github(repo: Path) -> None:
    """C63. Once the user restores the record, both sides still hold the rounds."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    kept = record_path(repo).read_text()
    record_path(repo).write_text("{")
    person_signs(repo)
    record_path(repo).write_text(kept)

    assert PERSON in lines_on(repo, head(repo))
    assert local_limit(repo) == 6


def fail_at(monkeypatch: pytest.MonkeyPatch, broken: int) -> None:
    """Make the note write numbered `broken`, from 0, fail."""
    real, calls = _review_notes.record, itertools.count()

    def record(*args: Any, **kwargs: Any) -> bool:
        if next(calls) == broken:
            raise _review.ReviewError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(_review_notes, "record", record)


@pytest.mark.parametrize("broken", [0, 1])
def test_signing_off_again_repairs_either_missing_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, broken: int,
) -> None:
    """C65. Without the second line GitHub keeps the added rounds and the local
    checks don't, and running the command again is the only way back."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    tip = fix(repo)
    both = [PERSON, "issue 637 sign-off follows authorization 1"]
    with monkeypatch.context() as patched:
        fail_at(patched, broken)
        assert "⚠ couldn't write the review note: disk full" in person_signs(repo)
    assert lines_on(repo, tip) == both[:broken]

    assert "✓ recorded the sign-off" in person_signs(repo)

    assert lines_on(repo, tip) == both
    assert local_limit(repo) == 4


# --- an authorization's own note -------------------------------------------------------


EITHER = pytest.mark.parametrize("form", [("rounds", "1", "--delivery", "1"), ("delivery", "2")])


@EITHER
def test_an_authorization_whose_note_fails_authorizes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C36. The rounds used to be added with only a warning, so the notes on
    origin missed an authorization the state folder held."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    fix(repo)
    before = record_path(repo).read_text()

    with monkeypatch.context() as patched:
        fail_at(patched, 0)
        failed = run("review", "authorize", *form, *WHY)

    said = " ".join(failed.output.split())
    assert failed.exit_code == 1
    assert "✗ couldn't write the review note: disk full. Nothing was authorized" in said
    assert "Run the command again" in said
    assert record_path(repo).read_text() == before

    authorize(*form)

    assert set(_review.pending_at_head(repo, BRANCH).pending) == {"security", "code"}
    assert run("check", "reviews").exit_code == 1


@EITHER
def test_rounds_that_cannot_be_saved_leave_a_note_that_asks_for_review(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """The note goes first, so a save that stops between the two asks for a review
    too many rather than one too few, and the next run repeats no line."""
    from wfctl.evidence import _deliveries

    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)

    def full(*_: object) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(_deliveries, "write_atomic", full)
        assert run("review", "authorize", *form, *WHY).exit_code == 1
    assert run("check", "reviews").exit_code == 1

    noted = lines_on(repo, tip)
    authorize(*form)
    assert lines_on(repo, tip) == noted


def test_an_authorization_whose_note_is_not_sent_names_the_command_that_sends_it(
    repo: Path,
) -> None:
    """C36."""
    commit(repo, "a")
    origin = git(repo, "remote", "get-url", "origin")
    git(repo, "remote", "set-url", "origin", str(repo / "nowhere"))

    said = authorize("rounds", "2", "--delivery", "1")
    assert "⚠ couldn't send review notes" in said
    assert "wfctl store reviews" in said

    git(repo, "remote", "set-url", "origin", origin)
    assert run("store", "reviews").exit_code == 0
    assert git(repo, "ls-remote", "origin", "refs/notes/wfctl-review")


# --- every check gives one answer ------------------------------------------------------


def test_the_checks_agree_at_every_count(repo: Path) -> None:
    """C21. A disagreement between status and `review start` either strands the
    branch or ends the review early. Delivery 1 used a round, so no check can
    count it here."""
    rounds(repo, 1)
    authorize("delivery", "2")
    authorize("rounds", "2", "--delivery", "2")
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)

    for used in range(7):
        fix(repo)
        status = _review.pending_at_head(repo, BRANCH, for_status=True)
        if used == 6:
            break
        assert (status.capped, status.limit) == ((), 6), used
        started = run("review", "start", "security")
        assert f"delivery 2 · round {used + 1} of 6" in started.output
        _reports(repo, started.output)
        assert run("review", "check", "security").exit_code == 0
        round_of(repo, "code")

    assert set(status.capped) == {"security", "code"}
    assert run("review", "start", "security").exit_code == 1


def test_a_lowered_cap_below_the_used_rounds_names_the_delivery(
    tmp_path: Path, repo: Path,
) -> None:
    """The limit here is the cap plus the added rounds, so naming `review.rounds`
    would give a number the user can't find in `wfctl.json`."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 1)
    authorize("rounds", "2", "--delivery", "1")
    rounds(repo, 5)
    fix(repo)
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"rounds": 3}}))

    said = run("review", "start", "security").output

    assert "security has used 6 rounds in delivery 1 of #637, more than the 5 it allows" in said
