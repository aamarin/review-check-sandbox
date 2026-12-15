"""Each delivery of an issue gets its own review rounds.

#1079 merged its first change after 8 review rounds, and its second change
started at the cap because wfctl counted every round on the issue (#1207). These
tests follow an issue across deliveries, and check that a lost or damaged
delivery record refuses a review rather than counting from 0.

`WFCTL_STATE_DIR` stays unset except where a test says otherwise, since a
shared folder has no delivery record.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from tests.test_review import SECURITY, commit, git, review_repo
from wfctl import _review, evidence
from wfctl.cli import app
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "1079-verification"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    git(repo, "branch", "-m", BRANCH)
    commit(repo, "a")
    return repo


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def start_rounds(n: int, group: str = "security") -> None:
    for _ in range(n):
        result = run("review", "start", group)
        assert result.exit_code == 0, result.output


def agent_dir(repo: Path, branch: str = BRANCH) -> Path:
    return _paths.resolve_agent_dir(repo, branch)


def issue_dir(repo: Path, branch: str = BRANCH) -> Path:
    return _paths.resolve_round_dir(repo, branch)


def record_path(repo: Path) -> Path:
    return issue_dir(repo) / "deliveries.json"


def tally_folder(repo: Path, number: int, group: str = "security") -> Path:
    return issue_dir(repo) / "rounds" / group / f"{number:03d}"


def sign_off(repo: Path, branch: str = BRANCH) -> None:
    _review.sign_off(
        agent_dir(repo, branch), git(repo, "rev-parse", "HEAD"),
        _review.round_counts(agent_dir(repo, branch), issue_dir(repo, branch)),
    )


def deliveries(**second: Any) -> dict[str, Any]:
    """A record with delivery 2 open after 2 security rounds, and 2 rounds added."""
    return {"deliveries": [
        {"number": 1, "opened_at": "2026-12-01T10:00:00Z", "started": {}, "added": []},
        {
            "number": 2, "opened_at": "2026-12-15T10:00:00Z", "started": {"security": 2},
            "authorization": 1, "branch": BRANCH, "earlier": {},
            "added": [{"authorization": 2, "rounds": 2, "at": "2026-12-15T12:00:00Z"}],
            **second,
        },
    ]}


# --- a delivery's own rounds --------------------------------------------------------


def test_the_next_delivery_of_an_issue_starts_at_round_one(tmp_path: Path, repo: Path) -> None:
    """C1. The #1079 sequence: 8 rounds and a sign-off in the first delivery, a
    merge, and a new branch that has to start at the cap until delivery 2 opens."""
    start_rounds(4)
    sign_off(repo)
    commit(repo, "b")
    start_rounds(4)
    git(repo, "push", "-q", "origin", f"{BRANCH}:main")
    git(repo, "fetch", "-q", "origin")
    second = "1079-second"
    git(repo, "checkout", "-q", "-b", second, "origin/main")
    commit(repo, "c")
    assert run("review", "start", "security").exit_code == 1

    evidence.open_delivery(repo, second, 2)

    result = run("review", "start", "security")
    assert result.exit_code == 0, result.output
    assert "security run 001 · delivery 2 · round 1 of 4" in result.output


def test_the_first_review_on_an_issue_opens_delivery_one(repo: Path) -> None:
    """C3. Nobody runs a command to open the first delivery."""
    result = run("review", "start", "security")

    assert "security run 001 · delivery 1 · round 1 of 4" in result.output
    first = json.loads(record_path(repo).read_text())["deliveries"]
    assert [(d["number"], d["started"], d["added"]) for d in first] == [(1, {}, [])]


@pytest.mark.parametrize(
    ("started", "signed", "tally", "start", "used"),
    [
        (8, None, 9, 8, 1),
        (8, 4, 10, 8, 2),
        (8, 9, 11, 9, 2),
        (8, 8, 8, 8, 0),
        (8, 12, 10, 8, 2),
        (0, 3, 5, 3, 2),
    ],
    ids=["no sign-off", "signed before", "signed after", "same count", "count above", "delivery 1"],
)
def test_the_later_of_the_delivery_and_the_sign_off_starts_the_count(
    started: int, signed: int | None, tally: int, start: int, used: int,
) -> None:
    """C19. A sign-off count above the tally can't be right, so it's ignored, and
    the rounds since the delivery started still count."""
    found = evidence.standing(
        "security", tally, 4,
        delivery=evidence.Delivery(2, "", started={"security": started}),
        signed=None if signed is None else evidence.SignOff("abc", {"security": signed}),
    )

    assert (found.start, found.used, found.limit) == (start, used, 4)


def test_a_sign_off_from_an_older_wfctl_comes_before_every_authorization(repo: Path) -> None:
    """C42. An older wfctl recorded no authorization number, and none existed when
    it ran, so the added rounds apply. A sign-off recorded after them ends them."""
    start_rounds(2)
    record_path(repo).write_text(json.dumps(deliveries()))
    signed = agent_dir(repo) / "reviews" / "sign-off.json"
    head = git(repo, "rev-parse", "HEAD")
    commit(repo, "b")
    signed.write_text(json.dumps({"sha": head, "at": "2026-12-01T10:00:00Z", "rounds": {"security": 2}}))
    assert "round 1 of 6" in run("review", "start", "security").output

    signed.write_text(json.dumps({"sha": head, "at": "x", "rounds": {"security": 2}, "authorization": 2}))
    assert "round 2 of 4" in run("review", "start", "security").output


def _sign_off_command(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Result:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    head = git(repo, "rev-parse", "HEAD")
    return CliRunner().invoke(app, ["review", "sign-off"], input=f"{head[:7]}\n")


def test_the_sign_off_command_records_the_authorization_it_follows(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C42. The rounds the user added before signing off no longer apply after it."""
    start_rounds(2)
    record_path(repo).write_text(json.dumps(deliveries()))

    assert _sign_off_command(repo, monkeypatch).exit_code == 0

    signed = json.loads((agent_dir(repo) / "reviews" / "sign-off.json").read_text())
    assert signed.get("authorization") == 2
    commit(repo, "b")
    assert "delivery 2 · round 1 of 4" in run("review", "start", "security").output


# --- a record that can't be trusted -------------------------------------------------


def test_a_person_can_sign_off_while_the_record_is_broken(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C63. The user's decision about the commits doesn't depend on the record. It
    can't end any added rounds, so it says so and records no number."""
    start_rounds(2)
    record_path(repo).write_text("{")

    result = _sign_off_command(repo, monkeypatch)

    assert result.exit_code == 0, result.output
    assert "couldn't end any added rounds" in " ".join(result.output.split())
    signed = json.loads((agent_dir(repo) / "reviews" / "sign-off.json").read_text())
    assert "authorization" not in signed
    assert _review.pending_at_head(repo, BRANCH).pending == {}



def _second(**fields: Any) -> str:
    return json.dumps(deliveries(**fields))


def _gap() -> str:
    record = deliveries()
    record["deliveries"][1]["number"] = 3
    return json.dumps(record)


BROKEN = {
    "empty": "",
    "not json": "{",
    "a list": "[]",
    "no deliveries": '{"deliveries": []}',
    "a gap in the numbers": _gap(),
    "number as text": _second(number="2"),
    "started as a list": _second(started=[]),
    "a negative start": _second(started={"security": -1}),
    "a start of true": _second(started={"security": True}),
    "a repeated authorization": _second(added=[{"authorization": 1, "rounds": 2, "at": "x"}]),
    "0 rounds": _second(added=[{"authorization": 2, "rounds": 0, "at": "x"}]),
    "negative rounds": _second(added=[{"authorization": 2, "rounds": -1, "at": "x"}]),
    "added as an object": _second(added={}),
    "no authorization": _second(authorization=None),
    "branch as a number": _second(branch=2),
    "earlier as a list": _second(earlier=[]),
}

RESTORE = "Ask the user to restore it from the review-authorize events in this issue's event logs"


def _refusals(repo: Path) -> dict[str, str]:
    """What each command that counts rounds says, with auto-approve on so the
    agent's sign-off gets as far as counting them."""
    evidence.grant_auto_approve(agent_dir(repo), True)
    head = git(repo, "rev-parse", "HEAD")
    start = run("review", "start", "security")
    signed = run("review", "agent-sign-off", "--head", head)
    assert (start.exit_code, signed.exit_code) == (1, 1), start.output + signed.output
    status = _review.pending_at_head(repo, BRANCH, for_status=True)
    return {
        "start": start.output, "agent": signed.output,
        "status": f"{status.error}\n{status.remedy}",
    }


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN.keys())
def test_a_broken_delivery_record_refuses_every_count(repo: Path, text: str) -> None:
    """C20. Counting from 0 here would hand out 4 new rounds to anyone who
    damaged the file."""
    start_rounds(2)
    record_path(repo).write_text(text)

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert str(record_path(repo)) in flat, command
        assert RESTORE in flat, command
    assert not tally_folder(repo, 3).exists()


def test_a_lost_delivery_record_refuses_every_count(repo: Path) -> None:
    """C20. A round that names a delivery shows the record existed."""
    start_rounds(2)
    (tally_folder(repo, 2) / "round.json").write_text(json.dumps({"delivery": 2, "branch": BRANCH}))
    record_path(repo).unlink(missing_ok=True)

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert "can't count the rounds of #1079" in flat, command
        assert f"{record_path(repo)} is missing, and" in flat, command
        assert RESTORE in flat, command


def test_a_tally_below_the_deliverys_start_refuses_every_count(repo: Path) -> None:
    """C20. Deleting tally folders would otherwise lower the count."""
    start_rounds(2)
    record_path(repo).write_text(json.dumps(deliveries()))
    (tally_folder(repo, 2) / "round.json").unlink(missing_ok=True)
    tally_folder(repo, 2).rmdir()

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert str(tally_folder(repo, 2).parent) in flat, command
        assert "Ask the user to restore" in flat, command


@pytest.mark.parametrize("text", ["", "{", "[]", '{"delivery": "2"}'])
def test_a_malformed_round_file_never_hides_a_lost_record(repo: Path, text: str) -> None:
    """C64. With the record in place the bad file changes nothing. With the record
    gone, it still counts as a round that named a delivery."""
    start_rounds(1)
    (tally_folder(repo, 1) / "round.json").write_text(text)
    assert "round 2 of 4" in run("review", "start", "security").output
    assert _review.pending_at_head(repo, BRANCH, for_status=True).error is None

    for n in (1, 2):
        (tally_folder(repo, n) / "round.json").unlink(missing_ok=True)
    (tally_folder(repo, 1) / "round.json").write_text(text)
    record_path(repo).unlink(missing_ok=True)

    result = run("review", "start", "security")
    assert result.exit_code == 1, result.output
    assert "1 round names a delivery" in " ".join(result.output.split())


# --- interrupted and concurrent starts ----------------------------------------------


def test_a_start_that_stops_after_the_record_costs_no_round(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C51. The record is written first, so a round can never name a delivery the
    record doesn't hold. A start that stops between the two leaves only the record."""
    def stop(*_: object, **__: object) -> None:
        raise RuntimeError("stopped")

    with monkeypatch.context() as patch:
        patch.setattr(_review, "_tally_round", stop)
        assert run("review", "start", "security").exit_code == 1

    assert record_path(repo).exists()
    assert "delivery 1 · round 1 of 4" in run("review", "start", "security").output


def _start(repo: Path, branch: str, said: list[str]) -> None:
    try:
        started = _review.start(
            repo, agent_dir(repo, branch), SECURITY, branch=branch, cap=4,
            rounds_dir=issue_dir(repo, branch),
        )
        said.append(f"round {started.rounds + 1}")
    except _review.RoundCapReached:
        said.append("capped")


def test_two_branches_starting_at_once_cannot_both_take_the_last_round(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C35. Each branch locks its own group folder, so both used to read 3 of 4
    and both started. The first start here waits for the second one to get as far
    as the tally, which it can do only when nothing holds it back."""
    start_rounds(3)
    other = "1079-other"
    git(repo, "branch", other)
    arrived = threading.Barrier(2)
    tally = _review._tally_round

    def wait_then_tally(*args: Any, **kwargs: Any) -> Any:
        try:
            arrived.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return tally(*args, **kwargs)

    monkeypatch.setattr(_review, "_tally_round", wait_then_tally)
    said: list[str] = []
    both = [threading.Thread(target=_start, args=(repo, b, said)) for b in (BRANCH, other)]
    for t in both:
        t.start()
    for t in both:
        t.join()

    assert sorted(said) == ["capped", "round 4"]


def test_a_round_that_starts_while_a_delivery_opens_belongs_to_one_of_them(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C35. The opening reads the counts and then writes them. A round that lands
    between the two would name delivery 1 and be counted in delivery 2."""
    start_rounds(3)
    counted, tallied = threading.Event(), threading.Event()
    counts, tally = _review.round_counts, _review._tally_round

    def slow_counts(*args: Any, **kwargs: Any) -> Any:
        found = counts(*args, **kwargs)
        # Only the opening passes the issue's folder. Its look at the branch's
        # earlier names calls this too, before it takes the lock.
        if len(args) > 1:
            counted.set()
            tallied.wait(timeout=1)
        return found

    def watched_tally(*args: Any, **kwargs: Any) -> Any:
        found = tally(*args, **kwargs)
        tallied.set()
        return found

    monkeypatch.setattr(_review, "round_counts", slow_counts)
    monkeypatch.setattr(_review, "_tally_round", watched_tally)
    said: list[str] = []
    opening = threading.Thread(target=evidence.open_delivery, args=(repo, BRANCH, 2))
    opening.start()
    counted.wait(timeout=1)
    _start(repo, BRANCH, said)
    opening.join()

    assert said == ["round 1"]
    opened = json.loads(record_path(repo).read_text())["deliveries"][-1]
    assert (opened["number"], opened["started"]) == (2, {"security": 3})
    assert json.loads((tally_folder(repo, 4) / "round.json").read_text())["delivery"] == 2


# --- what stays as it was -----------------------------------------------------------


def test_an_older_wfctl_still_finds_the_names_and_fields_it_reads(repo: Path) -> None:
    """C52. Another worktree can run an older wfctl on the same state folder."""
    start_rounds(1)
    sign_off(repo)

    names = [p.name for p in (issue_dir(repo) / "rounds" / "security").iterdir()]
    signed = json.loads((agent_dir(repo) / "reviews" / "sign-off.json").read_text())
    ran = json.loads((_review.group_dir(agent_dir(repo), "security") / "runs/001/run.json").read_text())
    assert names == ["001"]
    assert {"sha", "at", "rounds"} <= signed.keys()
    assert signed["rounds"] == {"security": 1}
    assert set(ran) == {
        "group", "skill", "run", "base", "head", "commits", "reviewers", "started_at",
        "completed_at", "method",
    }


@pytest.mark.parametrize("pinned", [True, False], ids=["WFCTL_STATE_DIR", "no issue"])
def test_a_branch_with_no_issue_folder_of_its_own_counts_as_before(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool,
) -> None:
    """C56. `WFCTL_STATE_DIR` can hold several issues' state, so a record found
    there may belong to another issue. A broken one shows nothing reads it."""
    branch = BRANCH if pinned else "scratch"
    if pinned:
        monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "pinned"))
    else:
        git(repo, "branch", "-m", branch)
    record = issue_dir(repo, branch) / "deliveries.json"
    record.write_text("{")

    result = run("review", "start", "security")

    assert "security run 001 · round 1 of 4" in result.output
    assert _review.pending_at_head(repo, branch, for_status=True).error is None
    assert record.read_text() == "{"
    state = issue_dir(repo, branch)
    assert not [*state.rglob("round.json"), *state.rglob("delivery.json")]
