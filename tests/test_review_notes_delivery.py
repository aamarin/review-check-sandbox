"""The review notes' delivery lines, which let GitHub count rounds the way the
local checks do (#1207).

GitHub can't read the state folder, so wfctl writes each round's delivery and
each authorization into the notes. The first half of this file writes notes by
hand and checks how they're read. The second half runs the commands and checks
what they write.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BRANCH_ID, use_state_folder
from tests.test_review import CODE, SECURITY, commit, git, push_to_main, review_repo
from tests.test_review_agent_sign_off import fix, round_of, rounds, sign
from tests.test_review_agent_sign_off import note as lines_on
from tests.test_review_cli import run
from tests.test_review_notes import note
from wfctl import _review, _review_notes, evidence
from wfctl.core import _paths

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

BRANCH = "637-x"
PERSON = "signed off by a person"
AGENT = "signed off by auto-approve"
AGENT_HERE = "issue 637 signed off by auto-approve"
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


def noted_rounds(repo: Path, n: int, delivery: int | None = 1, key: str = "637") -> None:
    """`n` commits both groups reviewed. With no `delivery`, the notes hold only
    the lines an older wfctl writes."""
    for _ in range(n):
        sha = commit(repo, f"noted-{next(_N)}")
        for group in ("security", "code"):
            note(repo, sha, f"reviewed by {group}")
            if delivery is not None:
                note(repo, sha, f"issue {key} delivery {delivery} reviewed by {group}")


def recount(repo: Path, *lines: str) -> _review_notes.AgentRecount:
    """GitHub's answer for an agent sign-off on a new commit carrying `lines`."""
    tip = commit(repo, f"tip-{next(_N)}")
    note(repo, tip, *(lines or (AGENT_HERE,)), AGENT)
    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)
    counted = tip in _review_notes.counted_agent_sign_offs(repo, tip, [SECURITY, CODE])
    assert found.counted == counted
    return found


# --- how GitHub reads them -----------------------------------------------------------


def test_rounds_an_older_wfctl_noted_belong_to_the_first_delivery(repo: Path) -> None:
    """C24. An open PR keeps its rounds when the trunk's wfctl starts to read
    deliveries."""
    noted_rounds(repo, 4, delivery=None)

    assert recount(repo).counted


def test_rounds_an_older_wfctl_noted_do_not_count_in_the_next_delivery(repo: Path) -> None:
    """C24. Those 4 rounds would otherwise let the agent end delivery 2 before any
    round of it ran."""
    noted_rounds(repo, 4, delivery=None)
    note(repo, commit(repo, "opened"), OPENED)

    found = recount(repo)

    assert found.shortfall == ("security", 0, None)
    assert found.limit == 4


@pytest.mark.parametrize(("ran", "counted"), [(7, False), (8, True)])
def test_two_additions_on_one_commit_both_count(repo: Path, ran: int, counted: bool) -> None:
    """C25. Notes hold one copy of each line, so without its own number the second
    addition would disappear into the first."""
    note(repo, commit(repo, "added"), added(1, 2), added(2, 2))
    noted_rounds(repo, ran)

    found = recount(repo)

    assert (found.limit, found.counted) == (8, counted)


@pytest.mark.parametrize(("ran", "counted"), [(4, False), (6, True), (7, True)])
def test_the_agent_signs_off_only_once_the_added_rounds_are_used(
    repo: Path, ran: int, counted: bool,
) -> None:
    """C28."""
    note(repo, commit(repo, "added"), OPENED, added(2, 2, delivery=2))
    noted_rounds(repo, ran, delivery=2)

    found = recount(repo)

    assert (found.limit, found.counted) == (6, counted)


def test_sorting_the_notes_changes_no_delivery_or_limit(repo: Path) -> None:
    """C29. Joining two machines' notes sorts the lines of each one."""
    note(repo, commit(repo, "added"), OPENED, added(2, 2, delivery=2))
    noted_rounds(repo, 6, delivery=2)
    assert recount(repo).counted
    for entry in git(repo, "notes", "--ref=wfctl-review", "list").splitlines():
        sha = entry.split()[1]
        lines = sorted(lines_on(repo, sha))
        git(repo, "notes", "--ref=wfctl-review", "add", "-f", "-m", "\n".join(lines), sha)
    tip = git(repo, "rev-parse", "HEAD")

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert (found.limit, found.counted) == (6, True)


@pytest.mark.parametrize(("lines", "limit"), [
    ([added(1, 2), added(1, 2)], 6),
    ([added(1, 2), added(1, 3)], 7),
    ([added(1, 3), added(1, 2)], 7),
    ([added(1, 2), "issue 637 sign-off follows authorization 1"], 4),
    ([added(1, 2), added(2, 1), "issue 637 sign-off follows authorization 1"], 5),
    ([added(1, 2), "issue 637 authorization 2 by a person: delivery 2, opened"], 4),
    ([added(1, 2, key="983")], 4),
    ([added(1, 0)], 4),
    ([added(1, -2)], 4),
    ([added(0, 2)], 4),
    (["issue 637 authorization 01 by a person: delivery 1, 2 more rounds"], 4),
    (["issue 637 authorization 1 by auto-approve: delivery 1, 2 more rounds"], 4),
    (["issue 637 authorization 1 by a person: delivery 1, 2 more rounds please"], 4),
    (["issue 637 authorization 1 by a person: delivery 1, two more rounds"], 4),
    (["authorization 1 by a person: delivery 1, 2 more rounds"], 4),
    ([added(1, 2), "issue 637 sign-off follows authorization one"], 6),
])
def test_repeated_conflicting_and_malformed_lines(
    repo: Path, lines: list[str], limit: int,
) -> None:
    """C40. When two lines disagree, the one that asks for more review applies. A
    line in any other form gives nothing and ends nothing."""
    half = len(lines) // 2
    note(repo, commit(repo, "one"), *lines[:half])
    note(repo, commit(repo, "two"), *lines[half:])

    assert recount(repo).limit == limit


def test_an_authorization_marks_no_commit_as_reviewed(repo: Path) -> None:
    """C27."""
    sha = commit(repo, "a")
    note(repo, sha, OPENED, added(2, 2, delivery=2), "issue 637 sign-off follows authorization 2")

    assert _review_notes.coverage_from_notes(repo, sha, [SECURITY, CODE]) == (
        {"security": None, "code": None}, (), (),
    )


def test_a_stacked_branch_reads_only_its_own_issues_authorizations(repo: Path) -> None:
    """C41. Each issue numbers its own authorizations. Read together, the lower
    issue's sign-off after its third hides the upper issue's first."""
    lower = commit(repo, "lower")
    note(repo, lower, "issue 500 sign-off follows authorization 3")
    note(repo, commit(repo, "added"), added(1, 2))
    noted_rounds(repo, 4)

    found = recount(repo)

    assert (found.limit, found.shortfall) == (6, ("security", 4, None))


def test_a_first_delivery_stacked_on_a_second_one_keeps_its_own_number(repo: Path) -> None:
    """C41."""
    note(repo, commit(repo, "lower"), "issue 500 authorization 1 by a person: delivery 2, opened")
    noted_rounds(repo, 4)

    assert recount(repo).counted


def test_the_lower_branchs_rounds_do_not_count_for_the_upper_issue(repo: Path) -> None:
    """C41. Each note has today's line too, which names no issue. Counting it would
    let the agent sign off on the upper issue after 1 of its 4 rounds."""
    noted_rounds(repo, 3, key="500")
    noted_rounds(repo, 1)

    assert recount(repo).shortfall == ("security", 1, None)


@pytest.mark.parametrize(("delivery", "counted"), [(None, True), (1, False)])
def test_a_sign_off_that_names_no_issue(
    repo: Path, delivery: int | None, counted: bool,
) -> None:
    """C58. An older wfctl writes none, and its branch holds no issue line either.
    Beside a line that names one, nothing shows which rounds to count."""
    noted_rounds(repo, 4, delivery=delivery)

    assert recount(repo, "an unrelated line").counted == counted


@pytest.mark.parametrize(("other", "counted"), [(0, False), (4, True)])
def test_a_sign_off_that_names_two_issues_has_to_pass_for_both(
    repo: Path, other: int, counted: bool,
) -> None:
    """C58."""
    noted_rounds(repo, other, key="500")
    noted_rounds(repo, 4)

    assert recount(repo, AGENT_HERE, "issue 500 signed off by auto-approve").counted == counted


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


def noted_limit(repo: Path) -> int | None:
    """The limit GitHub reads for an agent sign-off on a commit after HEAD."""
    return recount(repo).limit


def test_a_completed_round_names_its_delivery(repo: Path) -> None:
    """C23. Today's line stays, since an older wfctl reads it."""
    commit(repo, "a")
    round_of(repo, "security")

    assert lines_on(repo, head(repo)) == [
        "reviewed by security", "issue 637 delivery 1 reviewed by security",
    ]


def test_a_completed_round_and_the_agents_sign_off_carry_what_still_applies(repo: Path) -> None:
    """C47. A rebase drops the commit that held an authorization, so the notes GitHub
    needs are written again where the rounds are. The sign-off's own line goes
    last, so a partly written note never asks for fewer rounds."""
    commit(repo, "a")
    authorize("delivery", "2")
    authorize("rounds", "1", "--delivery", "2")
    commit(repo, "b")
    round_of(repo, "security")
    still = [OPENED, added(2, 1, delivery=2)]
    assert lines_on(repo, head(repo)) == [
        "reviewed by security", "issue 637 delivery 2 reviewed by security", *still,
    ]

    round_of(repo, "code")
    rounds(repo, 4)
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    tip = fix(repo)
    result = sign(tip)

    assert result.exit_code == 0, result.output
    assert lines_on(repo, tip) == [*still, AGENT_HERE, AGENT]


def test_a_rebase_keeps_the_added_rounds(tmp_path: Path, repo: Path) -> None:
    """C26."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    push_to_main(tmp_path, repo, "elsewhere")
    git(repo, "rebase", "-q", "origin/main")
    round_of(repo, "security")

    assert noted_limit(repo) == 6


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
    folder = Path(lines[1].removeprefix("reports: "))
    for line in lines[2:]:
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
    assert noted_limit(repo) == 6

    person_signs(repo)

    assert lines_on(repo, head(repo))[-2:] == [
        PERSON, "issue 637 sign-off follows authorization 1",
    ]
    assert (noted_limit(repo), local_limit(repo)) == (4, 4)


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
    assert (noted_limit(repo), local_limit(repo)) == (6, 6)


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

    assert (noted_limit(repo), local_limit(repo)) == (6, 6)


def test_a_sign_off_with_a_broken_record_ends_nothing_on_github(repo: Path) -> None:
    """C63. Once the user restores the record, both sides still hold the rounds."""
    commit(repo, "a")
    authorize("rounds", "2", "--delivery", "1")
    kept = record_path(repo).read_text()
    record_path(repo).write_text("{")
    person_signs(repo)
    record_path(repo).write_text(kept)

    assert PERSON in lines_on(repo, head(repo))
    assert (noted_limit(repo), local_limit(repo)) == (6, 6)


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
    assert (noted_limit(repo), local_limit(repo)) == (4, 4)


@pytest.mark.parametrize("broken", [0, 1, 2, 3])
def test_the_agents_sign_off_stops_at_the_first_line_it_cannot_write(
    repo: Path, monkeypatch: pytest.MonkeyPatch, broken: int,
) -> None:
    """C62. GitHub counts the agent's line, so it can't land without the lines that
    say how many rounds it needed."""
    commit(repo, "a")
    authorize("delivery", "2")
    authorize("rounds", "1", "--delivery", "2")
    rounds(repo, 5)
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    tip = fix(repo)
    every = [OPENED, added(2, 1, delivery=2), AGENT_HERE, AGENT]
    with monkeypatch.context() as patched:
        fail_at(patched, broken)
        assert sign(tip).exit_code == 1
    assert lines_on(repo, tip) == every[:broken]

    assert sign(tip).exit_code == 0
    assert lines_on(repo, tip) == every


# --- an authorization's own note -------------------------------------------------------


EITHER = pytest.mark.parametrize("form", [("rounds", "1", "--delivery", "1"), ("delivery", "2")])


@EITHER
def test_an_authorization_whose_note_fails_authorizes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, form: tuple[str, ...],
) -> None:
    """C36. The rounds used to be added with only a warning. GitHub reads the
    notes alone, so it went on counting the agent's earlier sign-off, and the PR
    could merge without the review the user had just asked for."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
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
    assert sign(tip).exit_code == 0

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


def test_the_four_checks_agree_at_every_count(repo: Path) -> None:
    """C21. A disagreement either strands the branch or lets the agent end the
    review early. Delivery 1 used a round, so no check can count it here."""
    rounds(repo, 1)
    authorize("delivery", "2")
    authorize("rounds", "2", "--delivery", "2")
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)

    for used in range(7):
        tip = fix(repo)
        status = _review.pending_at_head(repo, BRANCH, for_status=True)
        github = _review_notes.agent_sign_off_counts(
            repo, tip, [SECURITY, CODE], cap=4, adding=(AGENT_HERE,),
        )
        if used == 6:
            break
        assert (status.capped, status.limit) == ((), 6), used
        assert (github.shortfall, github.limit) == (("security", used, None), 6)
        said = sign(tip)
        assert said.exit_code == 1
        assert f"security has run {used} of 6 rounds" in said.output
        started = run("review", "start", "security")
        assert f"delivery 2 · round {used + 1} of 6" in started.output
        _reports(repo, started.output)
        assert run("review", "check", "security").exit_code == 0
        round_of(repo, "code")

    assert (set(status.capped), status.agent_may_sign) == ({"security", "code"}, True)
    assert github.counted
    assert run("review", "start", "security").exit_code == 1
    assert sign(tip).exit_code == 0
    assert tip in _review_notes.counted_agent_sign_offs(repo, tip, [SECURITY, CODE])


def test_the_agents_sign_off_refuses_when_only_the_notes_name_an_issue(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C58. `WFCTL_STATE_DIR` was set partway through the branch, so this sign-off
    can't name the issue the earlier rounds name, and GitHub wouldn't count it."""
    rounds(repo, 1)
    shared = use_state_folder(monkeypatch, tmp_path / "shared", repo, "637-x")
    evidence.grant_auto_approve(shared, True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)

    said = sign(tip)

    assert said.exit_code == 1
    assert "this sign-off would name none, so the review check on GitHub" in " ".join(
        said.output.split()
    )
    assert AGENT not in lines_on(repo, tip)


def test_a_record_that_breaks_while_the_agent_signs_off_stops_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C60. The count is read again before the write, and one that can't be read
    doesn't show the review is over."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts

    def break_after_the_checks(*args: Any, **kwargs: Any) -> _review_notes.AgentRecount:
        found = real(*args, **kwargs)
        record_path(repo).write_text("{")
        return found

    monkeypatch.setattr(_review_notes, "agent_sign_off_counts", break_after_the_checks)

    said = sign(tip)

    assert said.exit_code == 1
    assert "✗ can't count the rounds of #637" in said.output
    assert _review.agent_signed_off(state(repo)) is None
    assert AGENT not in lines_on(repo, tip)


def test_a_lowered_cap_below_the_used_rounds_names_the_delivery(
    tmp_path: Path, repo: Path,
) -> None:
    """The limit here is the cap plus the added rounds, so naming `review.rounds`
    would give a number the user can't find in `wfctl.json`."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 1)
    authorize("rounds", "2", "--delivery", "1")
    rounds(repo, 5)
    assert sign(fix(repo)).exit_code == 0
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"rounds": 3}}))

    said = run("review", "start", "security").output

    assert "security has run 6 rounds, more than the 5 this delivery allows; the sign-off at" in said


@pytest.mark.parametrize("form", [("rounds", "1", "--delivery", "1"), ("delivery", "2")])
def test_more_rounds_give_the_agent_no_second_sign_off(repo: Path, form: tuple[str, ...]) -> None:
    """C50. It signs off once between the user's sign-offs, and an authorization
    accepts nothing."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    first = fix(repo)
    assert sign(first).exit_code == 0
    commit(repo, "more")
    authorize(*form)
    rounds(repo, 1 if form[0] == "rounds" else 4)
    tip = fix(repo)

    said = sign(tip)

    assert said.exit_code == 1
    assert f"auto-approve already signed off at {first[:7]}" in said.output
    assert _review_notes.agent_sign_off_counts(
        repo, tip, [SECURITY, CODE], cap=4, adding=(AGENT_HERE,),
    ).repeat == first


@pytest.mark.parametrize("form", [("rounds", "1", "--delivery", "1"), ("delivery", "2")])
def test_more_review_on_a_commit_the_agent_signed_stops_its_sign_off_counting(
    repo: Path, form: tuple[str, ...],
) -> None:
    """C66. The user just asked for more review of it, so GitHub waits for that
    review or for the user's own sign-off."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    assert tip in _review_notes.coverage_from_notes(repo, tip, [SECURITY, CODE])[1]

    authorize(*form)
    assert tip not in _review_notes.coverage_from_notes(repo, tip, [SECURITY, CODE])[1]

    note(repo, tip, PERSON)
    assert tip in _review_notes.coverage_from_notes(repo, tip, [SECURITY, CODE])[1]


@pytest.mark.parametrize("form", [("rounds", "1", "--delivery", "1"), ("delivery", "2")])
def test_more_review_of_a_commit_the_agent_signed_reopens_it_locally_too(
    repo: Path, form: tuple[str, ...],
) -> None:
    """The guard let the PR open while GitHub waited for the review the user had
    just asked for, since it read the agent's saved sign-off alone."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    assert _review.pending_at_head(repo, BRANCH).pending == {}

    authorize(*form)

    assert set(_review.pending_at_head(repo, BRANCH).pending) == {"security", "code"}
    assert run("review", "start", "security").exit_code == 0
    signed = _review.agent_signed_off(state(repo))
    assert signed is not None and signed.sha == tip


def test_a_round_another_branch_runs_while_the_agent_signs_off_stops_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The groups were at their limit again by the time the agent read the rounds
    a second time, so it signed off over a blocker it had never seen."""
    evidence.grant_auto_approve(state(repo), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts
    ran: list[bool] = []

    def run_meanwhile(*args: Any, **kwargs: Any) -> _review_notes.AgentRecount:
        found = real(*args, **kwargs)
        if not ran:
            ran.append(True)
            git(repo, "checkout", "-q", "-b", "637-second")
            commit(repo, "theirs")
            authorize("rounds", "1", "--delivery", "1")
            round_of(repo, "security", {"s1": "- [blocker] f.py:1 lets anyone in"})
            assert run("review", "start", "code").exit_code == 0
            git(repo, "checkout", "-q", BRANCH)
        return found

    monkeypatch.setattr(_review_notes, "agent_sign_off_counts", run_meanwhile)

    said = sign(tip)

    assert ran and said.exit_code == 1
    assert (
        "The user authorized more review while wfctl review agent-sign-off ran. Nothing written."
        in " ".join(said.output.split())
    )
    assert _review.agent_signed_off(state(repo)) is None
