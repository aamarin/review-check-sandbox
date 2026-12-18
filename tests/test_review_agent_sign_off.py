"""Tests for `wfctl review agent-sign-off`, auto-approve's sign-off once the
round cap ends the review (`agent-signs-off-at-round-cap`, #905).

Every refusal here stops with nothing written, since the record's threat
model counts on the state directory and the notes staying as they were.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_review import commit, git, push_to_main, review_repo
from tests.test_review_cli import RABBIT_FIRST, run, state_of
from tests.conftest import BRANCH_ID, MODE_ON
from tests.test_shared_state_folder import lock_is_held
from wfctl import _review, _review_notes, evidence
from wfctl.core import _paths
from wfctl.evidence import review_folders

pytestmark = pytest.mark.usefixtures("ask_rules_installed")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.chdir(repo)
    return repo


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)

_N = itertools.count()
# The first line the cap refusal prints when the user has to decide.
ASK = (
    "  Before you mention this stop to the user, even beside another question, read each "
    "commit listed below (using `git show`). Then tell them:"
)
NOTES = "refs/notes/wfctl-review"


def state(tmp_path: Path) -> Path:
    return state_of(tmp_path)


def grant(tmp_path: Path) -> None:
    evidence.grant_auto_approve(state(tmp_path), True, BRANCH_ID)


def note(repo: Path, sha: str) -> list[str]:
    shown = git(repo, "notes", f"--ref={NOTES}", "show", sha) if _has_note(repo, sha) else ""
    return [line.strip() for line in shown.splitlines() if line.strip()]


def _has_note(repo: Path, sha: str) -> bool:
    listed = git(repo, "notes", f"--ref={NOTES}", "list")
    return any(line.endswith(sha) for line in listed.splitlines())


def round_of(repo: Path, group: str, findings: dict[str, str] | None = None) -> None:
    """Start a run of `group` at HEAD, write every reviewer's report, and
    complete it with `review check`, which writes the note."""
    started = run("review", "start", group)
    assert started.exit_code == 0, started.output
    lines = started.output.splitlines()
    reports = Path(lines[2].removeprefix("reports: "))
    head = git(repo, "rev-parse", "HEAD")
    for line in lines[3:]:
        rid = line.split()[0]
        body = (findings or {}).get(rid, "No findings.")
        verdict = "Request changes" if rid in (findings or {}) else "Approve"
        (reports / f"{rid}.md").write_text(
            f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n"
        )
    checked = run("review", "check", group)
    assert checked.exit_code == 0, checked.output


def rounds(repo: Path, n: int, *, code: dict[str, str] | None = None) -> None:
    """`n` rounds of security and code, each on a new commit. `code` holds the
    findings for code's last round."""
    for i in range(n):
        commit(repo, f"round-{next(_N)}")
        round_of(repo, "security")
        round_of(repo, "code", code if i == n - 1 else None)


def fix(repo: Path) -> str:
    return commit(repo, f"fix-{next(_N)}")


STOP = "  The run stops here. Ask the user to sign off with wfctl review sign-off --head {}."


def sign(head: str) -> object:
    return run("review", "agent-sign-off", "--head", head[:7])


# --- signing off ------------------------------------------------------------------


def test_at_the_cap_it_signs_off_writes_its_note_and_sends_it(
    tmp_path: Path, repo: Path,
) -> None:
    """C12. Four rounds of each group with no blocker, then a fix commit the
    cap leaves unreviewed: the agent signs off on that commit, in its own
    state file, and the note reaches `origin` so CI can recount it."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[:2] == [
        f"✓ signed off through {tip[:7]} as auto-approve",
        f"  Name this sign-off and {tip[:7]} in the PR body, with the issues filed "
        "for unfixed nonmaterial findings.",
    ]
    recorded = json.loads((state(tmp_path) / "reviews" / "agent-sign-off.json").read_text())
    assert (recorded["sha"], recorded["after"]) == (tip, None)
    assert not (state(tmp_path) / "reviews" / "sign-off.json").exists()
    assert "signed off by auto-approve" in note(repo, tip)
    assert git(repo, "ls-remote", "origin", NOTES).split()[0] == git(repo, "rev-parse", NOTES)
    assert _review.pending_at_head(repo, "637-x").pending == {}


def test_a_deleted_branchs_grant_signs_nothing_off_on_a_new_one(
    tmp_path: Path, repo: Path,
) -> None:
    """C35 of #1212. The old grant is still the newest mode event in the folder the
    new `637-x` inherits. The new branch has run its rounds, so the grant is the
    only thing left to refuse on."""
    assert run("auto-approve", "on").exit_code == 0
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-D", "637-x")
    git(repo, "checkout", "-q", "-b", "637-x")
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 1, result.output
    assert "runs only while auto-approve is on, and it's off" in result.output
    assert not (state(tmp_path) / "reviews" / "agent-sign-off.json").exists()


def old_rounds(tmp_path: Path, *groups: str) -> None:
    """Four rounds of each group that an older wfctl left at the top of the
    folder."""
    for group in groups:
        for n in range(1, 5):
            (tmp_path / "state" / "rounds" / group / f"{n:03d}").mkdir(parents=True)


@pytest.mark.parametrize("groups", [("security", "code"), ("code",)])
def test_old_rounds_alone_give_the_agent_no_sign_off(
    tmp_path: Path, repo: Path, groups: tuple[str, ...],
) -> None:
    """C12 of #1212. Nobody reviewed this branch, so a sign-off here would cover
    commits no reviewer read. With old rounds in `code` alone, `security` still
    has rounds left, and running them can't lead to a sign-off either."""
    grant(tmp_path)
    old_rounds(tmp_path, *groups)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        f"✗ {groups[0]} reached the cap on rounds from an older wfctl, which name no branch.",
        STOP.format(tip[:7]),
    ]
    assert_nothing_written(tmp_path, repo, tip)
    coverage = _review.pending_at_head(repo, "637-x", for_status=True)
    assert coverage.capped == groups
    assert (coverage.agent_may_sign, coverage.agent_sign_off_open) == (False, False)
    assert "agent-sign-off" not in run("status").output
    refused = run("review", "start", "code")
    assert "agent signs off" not in refused.output
    assert "agent-sign-off" not in refused.output
    assert ASK in refused.output.splitlines()


def test_rounds_run_after_a_sign_off_past_old_ones_let_the_agent_sign(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """C52 of #1212. The old count never drops, so a check that ignored the user's
    sign-off would refuse the agent on this issue for good."""
    grant(tmp_path)
    old_rounds(tmp_path, "security", "code")
    head = fix(repo)
    person = run("review", "sign-off", input=f"{head[:7]}\n")
    assert person.exit_code == 0, person.output
    rounds(repo, 4)

    result = sign(fix(repo))

    assert result.exit_code == 0, result.output


# --- rounds another branch ran, in a shared `WFCTL_STATE_DIR` ----------------------

SECOND = "637-second"
BLOCKER = {"c1": "BLOCKER: the count is wrong"}


def switch(repo: Path, branch: str, *flags: str) -> None:
    """Check out `branch` with auto-approve on, as each worktree of an unattended
    run has it."""
    git(repo, "checkout", "-q", *flags, branch)
    assert run("auto-approve", "on").exit_code == 0


def at_the_review_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the pipeline at `review`. Before that step, status never names a
    sign-off, so a check that it's missing would prove nothing."""
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "specs"))
    assert run("spec", "none", "--reason", "a test of the review step").exit_code == 0


def assert_a_person_has_to_sign(repo: Path, branch: str, here: int, since: str = "") -> None:
    """The command refuses and writes nothing, and nothing sends the agent to it."""
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1, result.output
    assert result.output.splitlines() == [
        f"✗ security has run 4 of 4 rounds{since}, the most review.rounds allows, and this "
        f"branch has a record of {here} of them, so a person has to sign off",
        STOP.format(tip[:7]),
    ]
    agent_dir = _paths.resolve_agent_dir(repo, branch)
    assert not (agent_dir / "reviews" / "agent-sign-off.json").exists()
    assert note(repo, tip) == []
    found = _review.pending_at_head(repo, branch, for_status=True)
    assert set(found.capped) == {"security", "code"}
    assert (found.agent_may_sign, found.agent_sign_off_open) == (False, False)
    refused = run("review", "start", "code")
    assert refused.exit_code == 1
    assert "agent-sign-off" not in refused.output
    assert ASK in refused.output.splitlines()


def test_a_second_branch_cannot_sign_off_past_the_firsts_blocker(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, terminal: None,
) -> None:
    """The first branch finds a blocker in round 4 of 4, and the second one starts
    from it. Its own folder holds no report, and the issue's count reads 4 of 4, so
    the agent signed off and sent the note. Once a person signs off and the rounds
    run here, the agent signs off as before."""
    switch(repo, "637-x")
    rounds(repo, 4, code=BLOCKER)
    switch(repo, SECOND, "-b")
    at_the_review_step(tmp_path, monkeypatch)

    assert_a_person_has_to_sign(repo, SECOND, 0)
    shown = " ".join(run("status").output.split())
    assert "agent-sign-off" not in shown
    assert "sign off" in shown and "← current" in shown

    head = git(repo, "rev-parse", "HEAD")
    assert run("review", "sign-off", input=f"{head[:7]}\n").exit_code == 0
    rounds(repo, 4)
    fix(repo)
    assert "agent-sign-off" in run("status").output
    assert sign(git(repo, "rev-parse", "HEAD")).exit_code == 0


def test_a_clean_run_here_does_not_hide_another_branchs_blocker(repo: Path) -> None:
    """One clean run of its own isn't enough, since the blocker came in a round the
    first branch ran."""
    switch(repo, SECOND, "-b")
    rounds(repo, 1)
    git(repo, "checkout", "-q", "637-x")
    rounds(repo, 3, code=BLOCKER)
    switch(repo, SECOND)
    git(repo, "merge", "-q", "--no-edit", "637-x")

    assert_a_person_has_to_sign(repo, SECOND, 1)


def test_runs_from_before_a_sign_off_do_not_stand_in_for_another_branchs(
    repo: Path, terminal: None,
) -> None:
    """The second branch ran 4 clean rounds, and a person signed off after them. The
    4 rounds since then ran on the first branch, so counting every run here would
    read as if this branch had run them."""
    def person_signs() -> str:
        tip = fix(repo)
        assert run("review", "sign-off", input=f"{tip[:7]}\n").exit_code == 0
        return tip

    switch(repo, SECOND, "-b")
    rounds(repo, 4)
    signed = person_signs()
    git(repo, "checkout", "-q", "637-x")
    person_signs()
    rounds(repo, 4, code=BLOCKER)
    switch(repo, SECOND)
    git(repo, "merge", "-q", "--no-edit", "637-x")

    assert_a_person_has_to_sign(repo, SECOND, 0, f" since the sign-off at {signed[:7]}")


def test_old_rounds_that_name_no_branch_stop_the_agent_below_the_cap_too(
    tmp_path: Path, repo: Path,
) -> None:
    """Two old rounds and two of this branch's own reach the cap together. The old
    ones may hold another branch's blocker, and nothing shows whose they are."""
    for group in ("security", "code"):
        for n in (1, 2):
            (tmp_path / "state" / "rounds" / group / f"{n:03d}").mkdir(parents=True)
    grant(tmp_path)
    rounds(repo, 2)

    assert_a_person_has_to_sign(repo, "637-x", 2)


def test_the_agents_sign_off_holds_the_lock_a_start_takes(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It counts the rounds again before it writes. Without the lock, another branch's
    start could change the count between the two."""
    grant(tmp_path)
    rounds(repo, 4)
    held: list[bool] = []
    write = _review.agent_sign_off

    def watched(*args: Any, **kwargs: Any) -> None:
        held.append(lock_is_held(_paths.resolve_round_dir(repo, "637-x")))
        write(*args, **kwargs)

    monkeypatch.setattr(_review, "agent_sign_off", watched)

    assert sign(fix(repo)).exit_code == 0
    assert held == [True]


def test_the_agents_sign_off_names_its_branch_in_the_log(tmp_path: Path, repo: Path) -> None:
    """`wfctl timings` groups events by the branch each one names, so a sign-off
    that names none counts for no branch (#1196)."""
    grant(tmp_path)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0

    lines = (state(tmp_path) / "events.jsonl").read_text().splitlines()
    assert [e.get("branch") for e in map(json.loads, lines)
            if e["event"] == "review-agent-sign-off"] == ["637-x"]


def test_help_names_the_persons_sign_off() -> None:
    """FR-016. An agent reading the help learns the person's command is the
    way out when this one refuses."""
    result = run("review", "agent-sign-off", "--help")

    assert "wfctl review sign-off" in " ".join(result.output.split())


def test_a_rerun_after_the_note_was_lost_writes_it_again(tmp_path: Path, repo: Path) -> None:
    """C26. The state file is written before the note, so a failed note write
    leaves a sign-off CI can't see, and running the command again repairs it
    rather than refusing as a second sign-off."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    git(repo, "notes", f"--ref={NOTES}", "remove", tip)

    result = sign(tip)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == (
        f"✓ recorded auto-approve's sign-off through {tip[:7]} as a review note"
    )
    assert "signed off by auto-approve" in note(repo, tip)


# --- refusals ------------------------------------------------------------------------


def assert_nothing_written(tmp_path: Path, repo: Path, tip: str) -> None:
    assert not (state(tmp_path) / "reviews" / "agent-sign-off.json").exists()
    assert "signed off by auto-approve" not in note(repo, tip)


def test_with_auto_approve_off_it_refuses_and_names_the_persons_command(
    tmp_path: Path, repo: Path,
) -> None:
    """C2. Without auto-approve, the sign-off is the user's."""
    rounds(repo, 4)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ wfctl review agent-sign-off runs only while auto-approve is on, and it's off.",
        STOP.format(tip[:7]),
    ]
    assert_nothing_written(tmp_path, repo, tip)


def test_with_no_grant_behind_the_mode_it_refuses(tmp_path: Path, repo: Path) -> None:
    """C2. `mode.json` is one value an edit can set, so the grant event has to
    be there too, as `arch agent-accept` requires."""
    (state(tmp_path)).mkdir(parents=True, exist_ok=True)
    (state(tmp_path) / evidence.MODE_NAME).write_text(MODE_ON)
    rounds(repo, 4)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ wfctl review agent-sign-off found auto-approve on with no grant behind it "
        "in the event log.",
        "  The run stops here. Ask the user to run wfctl auto-approve on, or to sign "
        f"off with wfctl review sign-off --head {tip[:7]}.",
    ]
    assert_nothing_written(tmp_path, repo, tip)


def test_without_the_ask_rules_it_refuses(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C27, FR-019. Without the ask rule for `wfctl auto-approve on`, the agent
    could grant itself the mode and then end its own review."""
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr("wfctl.cli._protection_gaps", lambda root, agent="claude": ["x"])
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.startswith("✗ wfctl review agent-sign-off needs wfctl's protections")
    assert_nothing_written(tmp_path, repo, tip)


def test_a_head_that_isnt_the_tip_is_refused(tmp_path: Path, repo: Path) -> None:
    """C11. A commit added after the agent decided isn't one it checked."""
    grant(tmp_path)
    rounds(repo, 4)
    older = fix(repo)
    tip = fix(repo)

    result = sign(older)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ --head {older[:7]} isn't the tip, which is {tip[:7]}. Nothing written.",
        f"  Run it again with --head {tip[:7]}.",
    ]
    assert_nothing_written(tmp_path, repo, tip)
    assert "signed off by auto-approve" not in note(repo, older)


def test_a_cap_of_zero_leaves_every_sign_off_to_the_user(tmp_path: Path, repo: Path) -> None:
    """C3. A cap of 0 means every change needs a person (record E4)."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"rounds": 0}}))
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    grant(tmp_path)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ review.rounds is 0, so every change needs the user's sign-off.",
        STOP.format(tip[:7]),
    ]


def test_with_nothing_owed_there_is_nothing_to_sign(tmp_path: Path, repo: Path) -> None:
    """C30. Every group reviewed the tip, so a sign-off would cover nothing."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = git(repo, "rev-parse", "HEAD")

    result = sign(tip)

    assert result.exit_code == 0
    assert result.output.splitlines() == ["nothing unreviewed; no sign-off needed"]
    assert_nothing_written(tmp_path, repo, tip)


def test_a_group_with_rounds_left_runs_its_next_round(tmp_path: Path, repo: Path) -> None:
    """C4. The cap ends the review only once every owing group has used it."""
    grant(tmp_path)
    rounds(repo, 3)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ security has run 3 of 4 rounds on this branch.",
        "  Run wfctl review start security for its next round, then ask again.",
    ]
    assert_nothing_written(tmp_path, repo, tip)


def test_an_incomplete_last_run_stops_the_run(tmp_path: Path, repo: Path) -> None:
    """C24. A run with reports missing hasn't said whether it found a blocker."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    assert run("review", "start", "code").exit_code == 0
    tip = git(repo, "rev-parse", "HEAD")

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ code run 004 hasn't completed.",
        STOP.format(tip[:7]),
    ]


@pytest.mark.parametrize("line", [
    "BLOCKER wfctl/x.py:L3 — the lock is never released",
    "* Severity: Blocker — the lock is never released",
], ids=["bare", "severity-field"])
def test_a_blocker_in_the_last_round_stops_the_run(
    line: str, tmp_path: Path, repo: Path,
) -> None:
    """C5. A finding marked to fix before merging is the user's to waive."""
    grant(tmp_path)
    rounds(repo, 4, code={"c2": line})
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ code run 004: c2 reports a blocker: {line}",
        STOP.format(tip[:7]),
    ]
    assert_nothing_written(tmp_path, repo, tip)


def test_a_missing_report_is_named_as_missing_not_as_a_blocker(
    tmp_path: Path, repo: Path,
) -> None:
    """A report gone from a completed run stops the sign-off, but the refusal
    read "c1 reports a blocker: no report that counts", which sends the user
    looking for a finding nobody wrote (code review c1 on #905, run 012)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    review_folders(repo, "637-x", state(tmp_path)).new_file("code", 4, "c1.md").unlink()

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ code run 004: c1 has no report that counts: no c1.md"
    )


def test_a_blocker_in_a_group_that_owes_nothing_still_stops_the_run(
    tmp_path: Path, repo: Path,
) -> None:
    """C5b, plan review PR-001. A blocker left unfixed is exactly the case
    where its group owes nothing, since a fix commit would make it owe."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    tip = fix(repo)
    round_of(repo, "code", {"c1": "BLOCKER x.py:L1 — broken"})

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ code run 004: c1 reports a blocker: BLOCKER x.py:L1 — broken"
    )


def test_any_security_finding_stops_the_run(tmp_path: Path, repo: Path) -> None:
    """C6. The record leaves no security finding to the agent."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security", {"s3": "* Severity: Low"})
    round_of(repo, "code")
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ security run 004: s3 reports a blocker: * Severity: Low"
    )


def test_a_first_group_that_never_reviewed_runs_first(tmp_path: Path, repo: Path) -> None:
    """C10. The agent's sign-off doesn't stand in for the trunk's first group."""
    grant(tmp_path)
    rounds(repo, 4)
    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ rabbit hasn't reviewed this branch, and the trunk runs it first.",
        "  Run wfctl review start rabbit, then ask again.",
    ]


def test_a_second_agent_sign_off_waits_for_the_user(tmp_path: Path, repo: Path) -> None:
    """C7. One agent sign-off per person's sign-off, so the agent can't keep
    adding commits past the cap."""
    grant(tmp_path)
    rounds(repo, 4)
    first = fix(repo)
    assert sign(first).exit_code == 0
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ auto-approve already signed off at {first[:7]} since the user's last sign-off.",
        STOP.format(tip[:7]),
    ]


def test_a_new_delivery_keeps_an_earlier_blocker_in_the_agents_way(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, terminal: None,
) -> None:
    """C53 of #1207. Opening a delivery accepts nothing, so a blocker the first
    group reported in delivery 1 still needs the user after delivery 2's rounds
    are used. The user's sign-off decides about it."""
    monkeypatch.delenv("WFCTL_STATE_DIR")
    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    evidence.grant_auto_approve(_paths.resolve_agent_dir(repo, "637-x"), True, BRANCH_ID)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "rabbit", {"r1": "BLOCKER: the count is wrong"})
    rounds(repo, 4)
    evidence.open_delivery(repo, "637-x", 2)
    rounds(repo, 4)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert "✗ rabbit run 001: r1 reports a blocker:" in result.output

    assert run("review", "sign-off", input=f"{tip[:7]}\n").exit_code == 0
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0


def test_rounds_added_while_the_agent_signs_off_stop_it(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C60 of #1207. The user just gave the delivery more rounds, so the review
    isn't over and the agent can't end it."""
    monkeypatch.delenv("WFCTL_STATE_DIR")
    evidence.grant_auto_approve(_paths.resolve_agent_dir(repo, "637-x"), True, BRANCH_ID)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts

    def add_after_the_checks(*args: object, **kwargs: object) -> object:
        found = real(*args, **kwargs)  # type: ignore[arg-type]
        evidence.add_rounds(repo, "637-x", 1, 2)
        return found

    monkeypatch.setattr(_review_notes, "agent_sign_off_counts", add_after_the_checks)

    result = sign(tip)

    assert result.exit_code == 1, result.output
    assert "✗ security has run 4 of 6 rounds" in result.output
    assert "Nothing written." in result.output
    assert _review.agent_signed_off(_paths.resolve_agent_dir(repo, "637-x")) is None


def test_review_start_still_refuses_after_an_agent_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """C8. The agent's sign-off opens no round window, so the cap still holds
    until a person signs off."""
    grant(tmp_path)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ security has run 4 of 4 rounds on this branch, the most review.rounds allows"
    )


def test_the_local_recount_refuses_what_ci_would_not_count(
    tmp_path: Path, repo: Path,
) -> None:
    """C28, FR-020. The state directory shows four rounds, but one round's
    note is gone, so CI would count three. The command refuses before it
    writes a sign-off CI would fail."""
    grant(tmp_path)
    rounds(repo, 4)
    second = git(repo, "rev-parse", "HEAD~2")
    git(repo, "notes", f"--ref={NOTES}", "remove", second)
    tip = fix(repo)

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "✗ The review notes show security reviewed on 3 of 4 commits on this branch, "
        "so the review check on GitHub wouldn't count this sign-off.",
        STOP.format(tip[:7]),
    ]
    assert_nothing_written(tmp_path, repo, tip)


# --- the person's sign-off after the agent's ------------------------------------


def test_a_person_can_sign_off_on_the_agents_commit(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """C25, plan review PR-002. If CI refuses the agent's line, the user signs
    off on the same commit, so the person's command must still see the
    commits there and write its own line."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    result = run("review", "sign-off", input=f"{tip[:7]}\n")

    assert result.exit_code == 0, result.output
    assert tip[:7] in result.output
    assert f"✓ signed off through {tip[:7]}" in result.output
    assert "signed off by a person" in note(repo, tip)


# --- review start at the cap ---------------------------------------------------------


def test_review_start_at_the_cap_names_the_agent_path_under_auto_approve(
    tmp_path: Path, repo: Path,
) -> None:
    """C29, FR-021. Under auto-approve the cap ends the review, so the line
    tells the agent to file and sign off rather than to ask the user. It names
    the stop before the filing, since an agent acting on this line alone would
    otherwise file a security finding on a public tracker before the command
    checks for one (code review c1 on #905, run 001)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == (
        "  Auto-approve is on: on a blocker, any security finding, a material finding "
        "that wasn't fixed or couldn't be checked in any round since the user's last "
        "sign-off, an open "
        "test-plan question, or a testing policy departure opening-a-change Step 1 "
        "lists, ask the user and file nothing. Otherwise file the nonmaterial findings "
        "you didn't fix, "
        "then run "
        f"wfctl review agent-sign-off --head {tip[:7]}."
    )


def test_review_start_at_the_cap_asks_the_user_when_the_agent_cannot_sign(
    tmp_path: Path, repo: Path,
) -> None:
    """The skills file issues on this line before they run the agent's
    sign-off. After an earlier agent sign-off, or with a blocker in the last
    round, that command refuses, so the line sent the agent to file issues
    for a sign-off that could never happen (code review c1 and c2 on #905,
    run 003)."""
    grant(tmp_path)
    rounds(repo, 4)
    assert sign(fix(repo)).exit_code == 0
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_review_start_at_the_cap_names_an_unreadable_agent_sign_off_file(
    tmp_path: Path, repo: Path,
) -> None:
    """An unreadable agent sign-off file keeps the agent's sign-off refused,
    so the cap line asks the user. Only the agent's own command said why, and
    the agent never runs it once the line asks, so the user signed off at
    every cap and never heard of the file (code review c1 on #905, run 013)."""
    grant(tmp_path)
    rounds(repo, 4)
    path = state(tmp_path) / "reviews" / "agent-sign-off.json"
    path.write_text("{not json")
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    lines = result.output.splitlines()
    assert lines[1] == ASK
    assert lines[-1:] == [
        f"  wfctl can't read {path}, and a person's sign-off doesn't rewrite it, so "
        "the agent can't sign off at the cap until the user deletes it.",
    ]
    assert _review.pending_at_head(repo, "637-x", for_status=True).agent_sign_off_unreadable


def test_review_start_at_the_cap_asks_the_user_after_a_last_round_blocker(
    tmp_path: Path, repo: Path,
) -> None:
    """A capped group never reviews the fix, so the agent's sign-off refuses
    the blocker until the user signs off. The line named the agent's sign-off
    anyway, and the skills filed issues for a sign-off that never happened
    (code review c2 on #905, run 003)."""
    grant(tmp_path)
    rounds(repo, 4, code={"c1": "BLOCKER x.py:L3 — broken"})
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_review_start_at_the_cap_asks_the_user_while_a_last_round_is_open(
    tmp_path: Path, repo: Path,
) -> None:
    """If a session restarts mid-panel at the cap, it runs `review start`
    again. The agent's sign-off refuses a run that hasn't completed, but the
    line named it, so the skills filed issues for a sign-off that refused
    (code review c1 and c2 on #905, run 004)."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    assert run("review", "start", "code").exit_code == 0

    result = run("review", "start", "code")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_review_start_at_the_cap_ignores_an_open_run_in_a_group_that_owes_nothing(
    tmp_path: Path, repo: Path, terminal: None,
) -> None:
    """If the first group's run never completes, for example when CodeRabbit
    hits its hourly limit, the user signs off on that group alone. The group
    then owes nothing and never runs again, so its open run stays its latest.
    The agent's sign-off reads open runs only in groups that owe commits, and
    the line read every group, so it asked the user for good (code review c2
    on #905, run 005)."""
    grant(tmp_path)
    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)
    git(repo, "merge", "-q", "--ff-only", "origin/main")
    first = commit(repo, f"round-{next(_N)}")
    assert run("review", "start", "rabbit").exit_code == 0
    signed = run("review", "sign-off", "--group", "rabbit", input=f"{first[:7]}\n")
    assert signed.exit_code == 0, signed.output
    rounds(repo, 4)
    tip = fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == (
        "  Auto-approve is on: on a blocker, any security finding, a material finding "
        "that wasn't fixed or couldn't be checked in any round since the user's last "
        "sign-off, an open "
        "test-plan question, or a testing policy departure opening-a-change Step 1 "
        "lists, ask the user and file nothing. Otherwise file the nonmaterial findings "
        "you didn't fix, "
        "then run "
        f"wfctl review agent-sign-off --head {tip[:7]}."
    )
    assert sign(tip).exit_code == 0


def test_review_start_at_the_cap_runs_a_group_with_rounds_left_first(
    tmp_path: Path, repo: Path,
) -> None:
    """If security has used its rounds and code hasn't, the agent's sign-off
    refuses until code runs its last round. The line named the sign-off
    anyway, so the skills filed issues for one that refused (code review c4
    on #905, run 006)."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == (
        "  Auto-approve is on: run wfctl review start code for its next round first, "
        "and file nothing yet. The agent signs off once every group that owes commits "
        "has used its rounds."
    )


def test_review_start_at_the_cap_with_no_grant_asks_the_user_though_a_group_has_rounds_left(
    tmp_path: Path, repo: Path,
) -> None:
    """If the mode file has no grant behind it, no review round can add one,
    and the record checks the grant before it looks for rounds left. The line
    sent the run to code's next round instead, so an unattended run spent
    rounds on a sign-off that refuses (code review c1 and c2 on #905, run
    008)."""
    state(tmp_path).mkdir(parents=True, exist_ok=True)
    (state(tmp_path) / evidence.MODE_NAME).write_text(MODE_ON)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_review_start_at_the_cap_after_an_agent_sign_off_asks_the_user_though_a_group_has_rounds_left(
    tmp_path: Path, repo: Path,
) -> None:
    """If the agent already signed off since the user's last sign-off, no
    review round can undo that, so a second agent sign-off refuses. Code was
    up to date at the first one with a round left, so a later commit sent the
    run to code's next round. Only a stubbed status test pinned that the line
    asks the user instead (code review c1 and c2 on #905, run 009)."""
    grant(tmp_path)
    for i in range(4):
        commit(repo, f"round-{next(_N)}")
        round_of(repo, "security")
        if i % 2:
            round_of(repo, "code")
    first = fix(repo)
    round_of(repo, "code")
    assert sign(first).exit_code == 0
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_review_start_at_the_cap_runs_a_group_with_rounds_left_after_its_blocker(
    tmp_path: Path, repo: Path,
) -> None:
    """Code's blocker in its third round stops the agent's sign-off until
    code's next round, which reviews the fix and can clear it. The line asked
    the user instead, and stopped the run a round early (code review c2 on
    #905, run 007)."""
    grant(tmp_path)
    rounds(repo, 3, code={"c1": "BLOCKER x.py:L3 — broken"})
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "security")
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == (
        "  Auto-approve is on: run wfctl review start code for its next round first, "
        "and file nothing yet. The agent signs off once every group that owes commits "
        "has used its rounds."
    )


# --- the review check on GitHub ---------------------------------------------------


def ci_check(repo: Path) -> object:
    """`check reviews` the way CI runs it: detached, with `--base`."""
    git(repo, "checkout", "-q", "--detach")
    return run("check", "reviews", "--base", "main")


def test_ci_counts_the_agents_sign_off_and_says_so(tmp_path: Path, repo: Path) -> None:
    """C14. CI recounts the rounds from the notes and passes, and its line
    tells a reviewer that no person signed off on these commits."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    result = ci_check(repo)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "✓ Every commit on this PR has been reviewed.",
        f"  Commits through {tip[:7]} are covered by auto-approve's sign-off, not a person's.",
    ]


def test_ci_fails_an_agent_sign_off_the_notes_dont_support(
    tmp_path: Path, repo: Path,
) -> None:
    """C15. The agent writes its own state directory, so a note removed or
    never written leaves CI counting fewer rounds, and the PR fails."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    git(repo, "notes", f"--ref={NOTES}", "remove", git(repo, "rev-parse", "HEAD~2"))

    result = ci_check(repo)

    assert result.exit_code == 1
    assert tip[:7] in result.output


def test_ci_fails_an_agent_sign_off_while_the_first_group_never_reviewed(
    tmp_path: Path, repo: Path,
) -> None:
    """C16. The trunk's first group reviews every branch once, and the
    agent's line doesn't stand in for it."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    push_to_main(tmp_path, repo, "wfctl.json", RABBIT_FIRST)

    result = ci_check(repo)

    assert result.exit_code == 1
    assert "rabbit" in result.output


# --- the PR body --------------------------------------------------------------------


def sign_off_findings(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "body.md"
    path.write_text(body)
    result = run("check-body", str(path))
    return [line for line in result.output.splitlines() if "auto-approve's sign-off" in line]


def test_check_body_asks_for_the_agents_sign_off(tmp_path: Path, repo: Path) -> None:
    """C17, FR-014. The reviewer reads the body first, and the sign-off is one
    nobody approved in the session, so the body has to name its commit."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    assert sign_off_findings(tmp_path, "## Summary\n\nA change.\n") == [
        f"⚠ agent sign-off: the body doesn't name auto-approve's sign-off at {tip[:7]}. "
        "Add a line naming it and the issues filed."
    ]
    assert sign_off_findings(
        tmp_path, f"## Summary\n\nAuto-approve signed off at {tip[:7]}; filed #1.\n",
    ) == []


def test_check_body_says_nothing_without_an_agent_sign_off(tmp_path: Path, repo: Path) -> None:
    """C17. A branch the user signed off on, or one with no sign-off, needs no
    such line."""
    fix(repo)

    assert sign_off_findings(tmp_path, "## Summary\n\nA change.\n") == []


# --- PR #996 review -------------------------------------------------------------------


def test_a_broken_agent_sign_off_record_refuses_a_second_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """A broken record reads as no sign-off, so it covers nothing. Read the
    same way by the once-per-sign-off check, a hand edit would let the agent
    sign off again without a person (PR #996 review). A person's sign-off
    doesn't rewrite the file, so the refusal names the way out, or it would
    stay refused at every cap (code review c2 on #905, run 012)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    path = state(tmp_path) / "reviews" / "agent-sign-off.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")

    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"✗ wfctl can't read {path}, so it can't tell whether auto-approve already "
        "signed off since the user's last sign-off.",
        "  A person's sign-off doesn't rewrite the file, so this refusal stays until "
        "the user deletes it.",
        STOP.format(tip[:7]),
    ]
    assert path.read_text() == "{not json"
    assert "signed off by auto-approve" not in note(repo, tip)
    assert not _review.agent_sign_off_open(state(tmp_path), BRANCH_ID)


def test_a_failed_note_write_exits_one(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The local sign-off is written first, and CI sees nothing until the note
    is. Exiting 0 would read as done, so the failure exits 1 like the retry's
    does, and the retry still repairs it (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)

    def fail(*args: object, **kwargs: object) -> bool:
        raise _review.ReviewError("no notes today")

    monkeypatch.setattr("wfctl._review_notes.record", fail)
    result = sign(tip)

    assert result.exit_code == 1
    assert f"  Run `wfctl review agent-sign-off --head {tip[:7]}` again to record it." in (
        result.output.splitlines()
    )
    recorded = json.loads((state(tmp_path) / "reviews" / "agent-sign-off.json").read_text())
    assert recorded["sha"] == tip


def test_auto_approve_turned_off_before_the_write_refuses(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grant is checked again under the mode lock, right before the
    write, so a user who turns auto-approve off while the checks run isn't
    overruled (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts

    def revoke_then_count(*args: object, **kwargs: object) -> object:
        evidence.grant_auto_approve(state(tmp_path), False, None)
        return real(*args, **kwargs)

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", revoke_then_count)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ auto-approve was turned off while wfctl review agent-sign-off ran. Nothing written."
    )
    assert_nothing_written(tmp_path, repo, tip)


def test_review_start_at_the_agents_signed_tip_says_the_sign_off_covers_it(
    tmp_path: Path, repo: Path,
) -> None:
    """The guard counts the agent's sign-off as coverage, so `review start`
    at the same tip says so rather than asking the user for a sign-off. It
    gives no round back, so a newer commit still meets the cap (PR #996
    review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    covered = run("review", "start", "code")

    assert covered.exit_code == 0, covered.output
    assert covered.output.splitlines()[-1] == (
        f"code has run 4 of 4 rounds; the sign-off at {tip[:7]} covers every commit "
        "left to review"
    )
    fix(repo)
    capped = run("review", "start", "code")
    assert capped.exit_code == 1
    assert capped.output.startswith("✗ ")


def test_the_cap_line_asks_the_user_when_the_notes_wouldnt_count_the_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """The skills file issues on the line that names the agent's sign-off. If
    the notes show fewer rounds than the state directory, the command would
    refuse after the filing, so the line asks the user instead (PR #996
    review)."""
    grant(tmp_path)
    rounds(repo, 4)
    git(repo, "notes", f"--ref={NOTES}", "remove", git(repo, "rev-parse", "HEAD~2"))
    fix(repo)

    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_ci_names_no_agent_only_coverage_once_a_person_signs_the_same_commit(
    tmp_path: Path, repo: Path,
) -> None:
    """A person can sign off on the agent's commit when CI refuses the agent's
    line. Their note covers the commit, so the check doesn't tell a reviewer
    nobody signed off (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0
    _review_notes.record(repo, tip, _review_notes.SIGN_OFF_LINE)

    result = ci_check(repo)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["✓ Every commit on this PR has been reviewed."]


def test_check_body_wants_the_sha_on_a_line_naming_the_sign_off(
    tmp_path: Path, repo: Path,
) -> None:
    """The sha mentioned for another reason, such as a regression it caused,
    doesn't tell a reviewer that auto-approve signed off (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    assert sign_off_findings(
        tmp_path, f"## Summary\n\nFixes a regression from {tip[:7]}.\n",
    ) != []
    assert sign_off_findings(
        tmp_path, f"## Summary\n\nThe agent sign-off covers {tip}.\n",
    ) == []


def test_check_body_wants_the_sign_off_named_not_only_the_feature(
    tmp_path: Path, repo: Path,
) -> None:
    """A line naming auto-approve and the sha passed, so `Fixed an
    auto-approve regression introduced in <sha>` stood in for a disclosure
    that never said auto-approve signed off (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    assert sign_off_findings(
        tmp_path, f"## Summary\n\nFixed an auto-approve regression introduced in {tip[:7]}.\n",
    ) != []
    assert sign_off_findings(tmp_path, f"## Summary\n\nAgent sign-off: {tip[:7]}\n") == []
    assert sign_off_findings(tmp_path, f"## Summary\n\nAgent signoff at {tip[:7]}\n") == []


@pytest.mark.parametrize("line", [
    "Auto-approve signs off at {}.",
    "Auto-approve is signing off at {}.",
])
def test_check_body_reads_every_verb_form_of_sign_off(
    tmp_path: Path, repo: Path, line: str,
) -> None:
    """`sign(?:ed)?[- ]?off` matched "signed off" but not "signs off" or
    "signing off", so a body that named the sign-off in the present tense was
    reported as naming none (code review c1, run 018)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    assert sign_off_findings(tmp_path, f"## Summary\n\n{line.format(tip[:7])}\n") == []


@pytest.mark.parametrize("line", [
    "The design offsets {} by one.",
    "Consigned off to {}.",
    "Fix the sign offset in {}.",
    "{} signs offline.",
])
def test_check_body_wont_read_sign_off_inside_another_word(
    tmp_path: Path, repo: Path, line: str,
) -> None:
    """The pattern had no boundary before `sign`, so "design offsets" on a
    line with the sha counted as naming the agent's sign-off (code review c1
    and c3, run 019)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    assert sign(tip).exit_code == 0

    assert sign_off_findings(tmp_path, f"## Summary\n\n{line.format(tip[:7])}\n") != []


def test_status_reads_notes_it_cant_recount_as_asking_the_user(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A notes recount that raises turned status's whole review row into an
    error. Status answers no instead, and only the run-file half of that had
    a test (code review c2, run 018)."""
    grant(tmp_path)
    rounds(repo, 4)
    fix(repo)
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")

    def unreadable(*_: object, **__: object) -> object:
        raise _review.ReviewError("can't read the review notes")

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", unreadable)
    coverage = _review.pending_at_head(repo, branch, for_status=True)

    assert coverage.error is None
    assert coverage.capped
    assert not coverage.agent_may_sign


def test_a_head_that_moved_while_the_checks_ran_is_not_signed(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tip is read again under the mode lock. A commit made while the
    notes were recounted is one no group reviewed, and a sign-off saved for
    the old tip would also use up the one agent sign-off in this window
    (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts

    def count_then_commit(*args: object, **kwargs: object) -> object:
        counted = real(*args, **kwargs)
        commit(repo, f"late-{next(_N)}")
        return counted

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", count_then_commit)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ The branch tip moved off {tip[:7]} while wfctl review agent-sign-off ran. "
        "Nothing written."
    )
    assert _review.agent_signed_off(state(tmp_path)) is None
    assert _review_notes.AGENT_SIGN_OFF_LINE not in note(repo, tip)


def test_a_tip_that_cant_be_read_under_the_lock_refuses_without_a_traceback(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tip read under the lock sat outside the command's error handling,
    so a git failure there ended in a traceback (security review s1 and s2,
    run 019, on #905)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts

    def count_then_break_git(*args: object, **kwargs: object) -> object:
        counted = real(*args, **kwargs)

        def broken(*_: object, **__: object) -> str:
            raise _review.ReviewError("git rev-parse HEAD failed")

        monkeypatch.setattr("wfctl._review.head_commit", broken)
        return counted

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", count_then_break_git)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.output.splitlines() == [
        "✗ git rev-parse HEAD failed. Nothing written.",
        STOP.format(tip[:7]),
    ]
    assert _review.agent_signed_off(state(tmp_path)) is None


def test_a_persons_sign_off_made_while_the_checks_ran_refuses(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person's sign-off was read before the recount. A user who signed
    off meanwhile opened a new window, and the agent's record still named the
    old one, so the agent could sign off a second time in the new window
    (code review c1 and c2, run 016)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    earlier = git(repo, "rev-parse", "HEAD~1")
    real = _review_notes.agent_sign_off_counts

    def person_signs_then_count(*args: object, **kwargs: object) -> object:
        _review.sign_off(state(tmp_path), earlier, BRANCH_ID)
        return real(*args, **kwargs)

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", person_signs_then_count)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        "✗ The user signed off while wfctl review agent-sign-off ran. Nothing written."
    )
    assert _review.agent_signed_off(state(tmp_path)) is None


def test_status_reads_a_blocker_it_cant_judge_as_asking_the_user(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run file that can't be read raised out of the blocker scan, and the
    whole review row became an error. The other agent sign-off checks answer
    False there, which asks the user (code review c1 and c2, run 016)."""
    grant(tmp_path)
    rounds(repo, 4)
    fix(repo)
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")

    def unreadable(*_: object, **__: object) -> object:
        raise _review.ReviewError("can't read run.json")

    monkeypatch.setattr("wfctl._review.last_run_blocker", unreadable)
    coverage = _review.pending_at_head(repo, branch, for_status=True)

    assert coverage.error is None
    assert coverage.capped
    assert not coverage.agent_sign_off_open
    assert not coverage.agent_may_sign


def test_a_sign_off_another_run_wrote_meanwhile_is_not_replaced(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The earlier sign-off was read before the recount, and the write under
    the lock didn't read it again. Two runs at once could each sign off in
    one window, the second replacing the first's record (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    other = git(repo, "rev-parse", "HEAD~1")
    real = _review_notes.agent_sign_off_counts

    def sign_elsewhere_then_count(*args: object, **kwargs: object) -> object:
        _review.agent_sign_off(state(tmp_path), other, None)
        return real(*args, **kwargs)

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", sign_elsewhere_then_count)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0] == (
        f"✗ auto-approve already signed off at {other[:7]} since the user's last "
        "sign-off, from another run. Nothing written."
    )
    signed = _review.agent_signed_off(state(tmp_path))
    assert signed is not None and signed.sha == other


def test_review_start_at_the_cap_asks_the_user_after_a_capped_groups_blocker(
    tmp_path: Path, repo: Path,
) -> None:
    """Code's blocker in its last round stops the agent's sign-off, and no
    round of security can clear it. The line sent the run to security's last
    round anyway, which spent a round before the run stopped for the user
    (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 3)
    commit(repo, f"round-{next(_N)}")
    round_of(repo, "code", {"c1": "BLOCKER x.py:L3 — broken"})
    fix(repo)

    result = run("review", "start", "code")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK


def test_status_wont_name_the_agents_sign_off_the_notes_wouldnt_count(
    tmp_path: Path, repo: Path,
) -> None:
    """Status read only the state directory, so with four rounds there and
    three in the notes it pointed at the agent's sign-off, which refuses.
    The cap line already asked the user in that state (PR #996 review)."""
    grant(tmp_path)
    rounds(repo, 4)
    git(repo, "notes", f"--ref={NOTES}", "remove", git(repo, "rev-parse", "HEAD~2"))
    fix(repo)
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")

    coverage = _review.pending_at_head(repo, branch, for_status=True)

    assert coverage.capped
    assert not coverage.agent_may_sign


def _mode_lock_free(agent_dir: Path) -> bool:
    """Whether another descriptor can take `mode.lock` right now. `flock`
    locks belong to the open file, so a second open in this process is
    refused while the command under test holds it."""
    import fcntl
    import os

    fd = os.open(agent_dir / "mode.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(fd)
    return True


def test_a_persons_sign_off_is_written_under_the_lock_the_agent_takes(
    tmp_path: Path, repo: Path, terminal: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent's command reads the person's sign-off again and writes its
    own under the mode lock, but the person's command wrote without it. A
    sign-off landing between that read and that write left the agent's record
    naming the old window (CodeRabbit on PR #996, code review c2, run 017)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review.sign_off
    held: list[bool] = []

    def record_lock(agent_dir: Path, *args: object, **kwargs: object) -> None:
        held.append(not _mode_lock_free(agent_dir))
        real(agent_dir, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("wfctl._review.sign_off", record_lock)
    result = run("review", "sign-off", input=f"{tip[:7]}\n")

    assert result.exit_code == 0, result.output
    assert held == [True]


def test_an_agent_sign_off_that_breaks_while_the_checks_run_is_not_replaced(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file is checked for being unreadable before the recount, and the
    read under the lock turns a broken file into None, so the write replaced
    a record nobody could read (code review c2, run 017)."""
    grant(tmp_path)
    rounds(repo, 4)
    tip = fix(repo)
    real = _review_notes.agent_sign_off_counts
    path = _review.agent_sign_off_path(state(tmp_path))

    def break_file_then_count(*args: object, **kwargs: object) -> object:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        return real(*args, **kwargs)

    monkeypatch.setattr("wfctl._review_notes.agent_sign_off_counts", break_file_then_count)
    result = sign(tip)

    assert result.exit_code == 1
    assert result.output.splitlines()[0].startswith("✗ wfctl can't read ")
    assert result.output.splitlines()[0].endswith("Nothing written.")
    assert path.read_text() == "{not json"


def test_the_cap_line_names_only_the_head_its_coverage_check_read(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tip was read after the coverage check, so a commit made in between
    put a sha the check never judged into the line, and the agent filed
    issues for a sign-off that then refused (CodeRabbit on PR #996)."""
    grant(tmp_path)
    rounds(repo, 4)
    fix(repo)
    real = _review.pending_at_head

    def check_then_commit(*args: object, **kwargs: object) -> object:
        coverage = real(*args, **kwargs)
        commit(repo, f"meanwhile-{next(_N)}")
        return coverage

    monkeypatch.setattr("wfctl._review.pending_at_head", check_then_commit)
    result = run("review", "start", "security")

    assert result.exit_code == 1
    assert result.output.splitlines()[1] == ASK
