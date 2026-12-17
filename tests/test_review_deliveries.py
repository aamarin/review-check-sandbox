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
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from tests.conftest import BRANCH_ID, give_id
from tests.test_review import SECURITY, commit, git, push_to_main, review_repo
from tests.test_review_cli import RABBIT_FIRST
from wfctl import _evidence, _review, _review_notes, evidence
from wfctl.cli import app
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "1079-verification"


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
        agent_dir(repo, branch), git(repo, "rev-parse", "HEAD"), BRANCH_ID,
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


def _falling() -> str:
    """Delivery 3 starts below delivery 2, though rounds only count up."""
    record = deliveries()
    record["deliveries"].append({
        **record["deliveries"][1], "number": 3, "started": {}, "authorization": 3, "added": [],
    })
    return json.dumps(record)


BROKEN = {
    "a start below the one before": _falling(),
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
    "a delivery as text": json.dumps({"deliveries": ["1"]}),
    "earlier as a list": _second(earlier=[]),
}

RESTORE = "Ask the user to restore it from the review-authorize events in this issue's event logs"


def _refusals(repo: Path) -> dict[str, str]:
    """What each command that counts rounds says, with auto-approve on so the
    agent's sign-off gets as far as counting them."""
    evidence.grant_auto_approve(agent_dir(repo), True, BRANCH_ID)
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


def test_a_delivery_record_the_system_cannot_read_refuses_every_count(repo: Path) -> None:
    """C20. A folder in the file's place stands in for a permission or disk error,
    which root wouldn't get."""
    start_rounds(2)
    record_path(repo).unlink()
    record_path(repo).mkdir()

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert f"can't read {record_path(repo)}" in flat, command
        assert RESTORE in flat, command


def test_a_record_written_by_another_first_start_is_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C20. Status takes no lock, so another branch's first round can write the
    record just after status finds it missing. That isn't a lost record."""
    from wfctl.evidence import _deliveries

    start_rounds(1)
    kept = record_path(repo).read_text()
    record_path(repo).unlink()
    real = _deliveries._rounds_naming_a_delivery

    def written_meanwhile(issue: evidence.Issue) -> int:
        record_path(repo).write_text(kept)
        return real(issue)

    monkeypatch.setattr(_deliveries, "_rounds_naming_a_delivery", written_meanwhile)

    assert _review.pending_at_head(repo, BRANCH, for_status=True).error is None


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


def test_a_delivery_that_starts_where_the_last_one_did_is_read(repo: Path) -> None:
    """A delivery opened before any round ran in the one before it starts at the
    same count, so only a lower start is damage."""
    start_rounds(2)
    for number in ("2", "3"):
        opened = run("review", "authorize", "delivery", number, "--reason", "x")
        assert opened.exit_code == 0, opened.output

    start_rounds(1)


def _authorize_then_lose_the_record(repo: Path) -> None:
    """No round ran, so only the event log shows that the record existed."""
    given = run("review", "authorize", "delivery", "2", "--reason", "x")
    assert given.exit_code == 0, given.output
    record_path(repo).unlink()


def test_a_lost_record_with_no_rounds_is_found_in_the_event_log(repo: Path) -> None:
    """Delivery 2 read as delivery 1, so the user's next approval opened a second
    delivery 2 under a number already used."""
    _authorize_then_lose_the_record(repo)

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert f"{record_path(repo)} is missing, and the user authorized" in flat, command
        assert RESTORE in flat, command


def test_another_branchs_event_log_shows_the_lost_record(repo: Path) -> None:
    """Each branch has its own log, and the issue's record is shared."""
    _authorize_then_lose_the_record(repo)
    git(repo, "checkout", "-q", "-b", "1079-second")

    assert "the user authorized" in " ".join(run("review", "start", "security").output.split())


def _damage_the_log(repo: Path, change: Callable[[bytes], bytes]) -> Path:
    """Lose the record, then rewrite the authorization's line in the event log."""
    _authorize_then_lose_the_record(repo)
    log = agent_dir(repo) / "events.jsonl"
    log.write_bytes(b"".join(
        change(line) if b'"review-authorize"' in line else line
        for line in log.read_bytes().splitlines(keepends=True)
    ))
    return log


@pytest.mark.parametrize("damage", [b"\xff\n", b'["review-authorize"]\n', b'"review-authorize"\n'],
                         ids=["not utf-8", "a list", "text"])
def test_a_damaged_line_never_hides_the_authorization_beside_it(repo: Path, damage: bytes) -> None:
    """One bad byte skipped the whole log, so the record was written again as
    delivery 1 without the user's authorization. A line that isn't an object
    stopped the command with a traceback."""
    _damage_the_log(repo, lambda line: damage + line)

    for command, said in _refusals(repo).items():
        assert "the user authorized rounds" in " ".join(said.split()), command
    assert not record_path(repo).exists()


@pytest.mark.parametrize("change", [
    lambda line: line[:-3] + b"\n",
    lambda line: line.replace(b'"issue": "1079"', b'"issue": "10\xff9"'),
], ids=["cut short", "a bad byte in the issue"])
def test_an_authorization_that_cannot_be_read_refuses_the_first_round(
    repo: Path, change: Callable[[bytes], bytes],
) -> None:
    """The damaged line may be this issue's authorization, and only the user can
    tell, so the refusal names the log and doesn't say the user authorized it."""
    log = _damage_the_log(repo, change)

    for command, said in _refusals(repo).items():
        flat = " ".join(said.split())
        assert f"{log} has an authorization wfctl can't read" in flat, command
        assert "the user authorized" not in flat, command
        assert "Ask the user to repair that log" in flat, command
    assert not record_path(repo).exists()


def test_a_log_the_system_cannot_read_refuses_the_first_round(repo: Path) -> None:
    """A folder in the file's place stands in for a permission or disk error."""
    other = agent_dir(repo).parent / "1080-other" / "events.jsonl"
    other.mkdir(parents=True)

    result = run("review", "start", "security")

    assert result.exit_code == 1, result.output
    assert f"can't read {other}" in " ".join(result.output.split())
    assert not record_path(repo).exists()


def test_another_issues_damaged_authorization_stops_no_other_issue(repo: Path) -> None:
    """Every issue's first round reads these logs, so one damaged line whose issue
    is still legible must not stop the rest of the project."""
    _damage_the_log(repo, lambda line: line[:-3] + b"\n")
    git(repo, "checkout", "-q", "-b", "1080-other")

    start_rounds(1)


def test_another_issues_authorization_shows_no_lost_record(repo: Path) -> None:
    """A new issue has no record either, and it has to start its first round."""
    _authorize_then_lose_the_record(repo)
    git(repo, "checkout", "-q", "-b", "1080-other")

    start_rounds(1)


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


# --- what the cap says --------------------------------------------------------------


COST = (
    "What another round is likely to cost, if `measurement.md` in the branch's spec folder "
    "shows what earlier rounds cost. Otherwise, say the cost is unknown."
)


def at_the_cap(repo: Path, branch: str = BRANCH) -> list[str]:
    """What `review start` says at the cap, after checking that status gives the
    same count and the same choices."""
    result = run("review", "start", "security")
    assert result.exit_code == 1, result.output
    lines = result.output.splitlines()
    reading = _evidence.review(_at_review(repo, branch))
    assert reading.reason is not None and reading.remedy is not None
    assert lines[0].removeprefix("✗ ") in reading.reason
    asked = reading.remedy.splitlines()
    assert asked == lines[-len(asked):]
    return lines


def _at_review(repo: Path, branch: str) -> Any:
    """What the review step reads once implement is done, on the real coverage."""
    from tests.test_evidence import _implemented

    return _implemented(repo, _review.pending_at_head(repo, branch, for_status=True))


def test_the_cap_message_names_the_delivery_and_each_choice(repo: Path) -> None:
    """C22 of #1207. The maintainer's three decisions each have their own command,
    so nobody signs off on unreviewed commits only to get more rounds."""
    start_rounds(4)
    head = git(repo, "rev-parse", "--short=7", "HEAD")

    assert at_the_cap(repo) == [
        "✗ security has used 4 of 4 rounds in delivery 1 of #1079, and 4 of them ran on this branch",
        "  Before you mention this stop to the user, even beside another question, read each "
        "commit listed below (using `git show`). Then tell them:",
        "    1. What those commits change.",
        "    2. What could go wrong if they accept those commits without a review, including "
        "any problem you saw while reading.",
        f"    3. {COST}",
        "  Then ask which they want, and run it only once they say to:",
        '  More review of this work: wfctl review authorize rounds <count> --delivery 1 --reason "<why>"',
        '  A new delivery: wfctl review authorize delivery 2 --reason "<why>"',
        f"  Accept the commits unreviewed: wfctl review sign-off --head {head}",
        "  Commits no review covers:",
        f"    security, code: {_unreviewed(repo)}",
    ]


def _unreviewed(repo: Path) -> str:
    """The branch's commits in short form, oldest first, as the message lists them."""
    shas = git(repo, "log", "--reverse", "--format=%h", "--abbrev=7", "origin/main..HEAD")
    return shas.replace("\n", " ")


def test_more_rounds_at_the_cap_never_read_as_accepting_the_commits(repo: Path) -> None:
    """#1181 and #1207 each changed this message. The user has to see which commits
    have no review, and that only the sign-off accepts them. If either authorize line
    said so too, asking for more review would let the commits merge without one."""
    commit(repo, "second")
    start_rounds(4)

    lines = at_the_cap(repo)

    rounds, delivery, sign_off = (
        next(line for line in lines if command in line)
        for command in ("authorize rounds", "authorize delivery", "review sign-off")
    )
    assert "Accept" in sign_off
    for line in (rounds, delivery):
        assert "accept" not in line.lower() and "sign-off" not in line
    assert lines[-2:] == ["  Commits no review covers:", f"    security, code: {_unreviewed(repo)}"]
    assert len(_unreviewed(repo).split()) >= 2


def test_the_cap_lists_every_commit_the_sign_off_goes_on_to_accept(repo: Path) -> None:
    """CodeRabbit on PR #1257. A commit on the local main that was never pushed is in
    no review's range, but a sign-off accepts it. The message left it out, so the user
    said yes to one commit and the sign-off accepted two."""
    git(repo, "checkout", "-q", "main")
    unpushed = commit(repo, "local-main-only")
    git(repo, "checkout", "-q", BRANCH)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge main", "main")
    start_rounds(4)

    groups, listed = at_the_cap(repo)[-1].strip().split(": ")

    assert unpushed[:7] in listed.split()
    signed = run("review", "sign-off", "--head", git(repo, "rev-parse", "HEAD"))
    assert signed.exit_code == 0, signed.output
    rows = [line.split() for line in signed.output.splitlines() if "✓" not in line]
    accepted: dict[str, list[str]] = {}
    for group, sha, *_ in rows:
        accepted.setdefault(group, []).append(sha)
    assert accepted == {group: listed.split() for group in groups.split(", ")}


def test_the_cap_says_why_when_it_cannot_tell_what_a_sign_off_accepts(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Naming only the commits it could find would bring back the short list."""
    def fails(*_: object, **__: object) -> None:
        raise _review.ReviewError("git log timed out")

    start_rounds(4)
    monkeypatch.setattr(_review_notes, "unlisted", fails)

    lines = at_the_cap(repo)

    assert lines[1] == "  wfctl can't list the unreviewed commits: git log timed out"
    assert lines[-1].startswith("  Accept the commits unreviewed: ")


def test_the_cap_never_points_at_a_commit_list_it_could_not_print(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent told to read the commits below, with none below, would pick some
    itself and describe them to the user as everything a sign-off accepts."""
    def fails(*_: object, **__: object) -> None:
        raise _review.ReviewError("git log timed out")

    start_rounds(4)
    monkeypatch.setattr(_review_notes, "unlisted", fails)

    lines = at_the_cap(repo)

    assert lines[2:6] == [
        "  Before you mention this stop to the user, even beside another question, tell them:",
        "    1. That wfctl can't say which commits have no review, so accepting them could let "
        "through a change nobody has checked.",
        f"    2. {COST}",
        "  Then ask which they want, and run it only once they say to:",
    ]
    assert "below" not in "\n".join(lines)


def test_the_cap_keeps_its_three_choices_when_the_commits_cannot_be_listed(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed read can't turn the three choices back into a sign-off alone."""
    start_rounds(4)
    monkeypatch.setattr(_review, "pending_at_head", lambda *a, **k: _review.HeadCoverage(
        pending={}, since={}, capped=(), trunk_ref=None, error="git log timed out", remedy=None,
    ))

    lines = run("review", "start", "security").output.splitlines()

    assert lines[1] == "  wfctl can't list the unreviewed commits: git log timed out"
    assert [line.split(":")[0].strip() for line in lines[-3:]] == [
        "More review of this work", "A new delivery", "Accept the commits unreviewed",
    ]


@pytest.mark.parametrize(("here", "before_this_change"), [(0, False), (1, False), (1, True), (3, True)])
def test_the_cap_message_counts_the_rounds_this_branch_ran(
    repo: Path, here: int, before_this_change: bool,
) -> None:
    """C22. The #1079 branch met the cap with none of its own rounds used, and
    the message has to show that. A round an older wfctl counted names no
    branch, so the branch's run records stand in for it."""
    start_rounds(4 - here)
    git(repo, "checkout", "-q", "-b", "1079-second")
    commit(repo, "b")
    start_rounds(here)
    if before_this_change:
        for p in agent_dir(repo).parent.rglob("*.json"):
            if p.name in ("round.json", "delivery.json", "deliveries.json"):
                p.unlink()
        assert not record_path(repo).exists()

    ran = (
        f"at most {here} of them ran on this branch, since 4 don't record which branch ran them"
        if before_this_change else f"{here} of them ran on this branch"
    )
    assert at_the_cap(repo, "1079-second")[0] == (
        f"✗ security has used 4 of 4 rounds in delivery 1 of #1079, and {ran}"
    )


def test_one_round_that_names_no_branch_makes_the_count_a_limit(repo: Path) -> None:
    """Code review c1 and c2, run 002. The message stated the estimate as a fact, so
    the user could sign off without hearing that another branch may have run some of
    the rounds. With no older run here to match it, the count is exact."""
    start_rounds(4)
    (tally_folder(repo, 2) / "round.json").unlink()
    assert at_the_cap(repo)[0].endswith("and 3 of them ran on this branch")

    next(agent_dir(repo).rglob("security/runs/002/delivery.json")).unlink()
    assert at_the_cap(repo)[0].endswith(
        "and at most 4 of them ran on this branch, since 1 doesn't record which branch ran it"
    )


def test_a_malformed_round_file_is_not_counted_as_this_branchs(repo: Path) -> None:
    """C22. It names no branch, and nothing shows this one ran it."""
    start_rounds(4)
    (tally_folder(repo, 2) / "round.json").write_text("{")

    assert "and 3 of them ran on this branch" in at_the_cap(repo)[0]


def test_the_cap_message_counts_added_rounds_and_only_this_deliverys(repo: Path) -> None:
    """C22. The earlier delivery's rounds are over, so the message leaves them out."""
    start_rounds(2)
    evidence.open_delivery(repo, BRANCH, 2)
    evidence.add_rounds(repo, BRANCH, 2, 1)
    start_rounds(5)

    lines = at_the_cap(repo)
    assert lines[0] == (
        "✗ security has used 5 of 5 rounds in delivery 2 of #1079, and 5 of them ran on this branch"
    )
    assert any("authorize delivery 3" in line for line in lines)


def test_a_count_past_a_lowered_cap_does_not_read_as_a_miscount(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C22. "4 of 3" would look like wfctl counted wrong."""
    start_rounds(4)
    cap = _review.trunk_rounds(repo)
    monkeypatch.setattr(_review, "trunk_rounds", lambda *_, **__: replace(cap, cap=3))

    assert at_the_cap(repo)[0] == (
        "✗ security has used 4 rounds in delivery 1 of #1079, more than the 3 it allows, "
        "and 4 of them ran on this branch"
    )


def test_a_first_group_at_the_cap_is_offered_only_its_own_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """C48. It reviews once for each branch. More rounds would go to every group,
    and an ordinary sign-off would waive security and code."""
    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)
    git(repo, "rebase", "-q", "origin/main")
    start_rounds(4, "rabbit")

    result = run("review", "start", "rabbit")

    assert result.exit_code == 1, result.output
    assert "authorize" not in result.output
    assert "--group rabbit" in result.output.splitlines()[-1]


def test_a_release_branch_signs_off_as_before(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C44. It names no issue, so it has no delivery to end."""
    start_rounds(1)
    evidence.open_delivery(repo, BRANCH, 2)
    before = record_path(repo).read_bytes()
    release = "release/v0.33.0"
    git(repo, "checkout", "-q", "-b", release)
    head = commit(repo, "b")

    assert _sign_off_command(repo, monkeypatch).exit_code == 0

    assert _review.pending_at_head(repo, release).pending == {}
    note = git(repo, "notes", "--ref=wfctl-review", "show", head)
    assert note.split("\n") == [_review_notes.SIGN_OFF_LINE]
    assert record_path(repo).read_bytes() == before


def test_rounds_added_during_a_sign_offs_prompt_still_apply(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C60. The sign-off ends what the user had given when it began to ask, and
    not rounds they gave while they read it."""
    start_rounds(4)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    head = git(repo, "rev-parse", "HEAD")

    def add_meanwhile(_: str = "") -> str:
        evidence.add_rounds(repo, BRANCH, 1, 2)
        return head[:7]

    monkeypatch.setattr("builtins.input", add_meanwhile)
    assert run("review", "sign-off").exit_code == 0
    commit(repo, "b")

    assert "round 1 of 6" in run("review", "start", "security").output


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
            repo, evidence.review_folders(repo, branch, agent_dir(repo, branch)), SECURITY,
            branch=branch, cap=4,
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
    ran = json.loads((agent_dir(repo) / "reviews/security/runs/001/run.json").read_text())
    assert names == ["001"]
    assert {"sha", "at", "rounds"} <= signed.keys()
    assert signed["rounds"] == {"security": 1}
    assert set(ran) == {
        "group", "skill", "run", "base", "head", "commits", "reviewers", "started_at",
        "completed_at", "method", "round",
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
    # A round names its branch and no delivery.
    assert [json.loads(p.read_text()).get("delivery") for p in state.rglob("round.json")] == [None]
    assert not [*state.rglob("delivery.json")]
    # A branch with no issue shares its count with no other branch.
    assert (state / "deliveries.lock").exists() == pinned
