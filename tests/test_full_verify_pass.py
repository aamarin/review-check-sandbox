"""The `full-verify` pass under `review` (#935).

Once every review group has reviewed HEAD, a branch that has run only light
checks needs one full run before the PR opens. These tests pin when the pass
comes up, what it says, and that it routes to `/full-verify` rather than back
to the review panel.

The fixture has no review groups with unreviewed commits, so `review` reads
done as soon as `implement` does, and the pass is reached by finishing
`implement` with a light or full pass.
"""
from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest

from wfctl import _evidence, _verify
from wfctl._pipeline import build_report

FULL = [["pytest", "-q"], ["ruff", "check"]]
LIGHT = [["ruff", "check"]]


def _declare(repo: Path, config: dict) -> str:
    (repo / "wfctl.json").write_text(json.dumps(config))
    subprocess.run(["git", "-C", str(repo), "add", "wfctl.json"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "declare checks"],
        check=True, capture_output=True,
    )
    sha, _ = _verify.code_identity(repo)
    return sha


def _rec(command: list[list[str]], sha: str, **over: object) -> dict:
    base = {
        "command": command, "exit": 0, "failed": [], "sha": sha, "dirty": False,
        "inconclusive": False, "at": "2026-12-02T00:00:00Z",
    }
    base.update(over)
    return base


@pytest.fixture
def branch(storyctl_dir: types.SimpleNamespace) -> types.SimpleNamespace:
    storyctl_dir.stage_upstream_of("tasks")
    storyctl_dir.head = _declare(storyctl_dir.repo_root, {"verify": FULL, "verify_light": LIGHT})
    return storyctl_dir


def _report(ns: types.SimpleNamespace):  # type: ignore[no-untyped-def]
    return build_report(ns.spec_dir, ns.repo_root, ns.agent_dir)


def _step(report, name: str) -> dict:  # type: ignore[no-untyped-def]
    return next(s for s in report.steps if s["name"] == name)


def _pass(report) -> dict:  # type: ignore[no-untyped-def]
    return next(p for p in _step(report, "review")["sub_steps"] if p["name"] == "full-verify")


def test_the_pass_is_pending_until_implement_and_review_are_done(
    branch: types.SimpleNamespace,
) -> None:
    """A substep comes up only once its step's own reading is done, so a
    branch still in `implement` never sees a full run asked for."""
    report = _report(branch)
    assert _pass(report)["state"] == "pending"
    assert report.next_command == "wfctl verify --light"


def test_a_light_pass_alone_holds_review_on_a_full_run(branch: types.SimpleNamespace) -> None:
    """FR-007 and Story 2 scenario 1."""
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    report = _report(branch)
    p = _pass(report)
    assert p["state"] == "in_progress"
    assert p["annotation"] == (
        f"light pass at {branch.head[:7]}; the PR needs a full pass — run `wfctl verify`"
    )
    assert _step(report, "review")["state"] == "in_progress"
    assert report.next_command == "/full-verify"
    assert report.auto is True


def test_the_pass_carries_no_reason_so_it_routes_to_its_own_command(
    branch: types.SimpleNamespace,
) -> None:
    """A reason on the pass would roll up onto `review`, which then routes to the
    review panel with `auto: false` (research R4)."""
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    report = _report(branch)
    assert _step(report, "review").get("reason") is None
    assert report.next_command != "/fanning-out-code-review"


def test_a_full_pass_at_head_finishes_the_pass(branch: types.SimpleNamespace) -> None:
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head))
    report = _report(branch)
    p = _pass(report)
    assert (p["state"], p["annotation"]) == ("done", f"full pass at {branch.head[:7]}")
    assert not [w for w in report.warnings if w.get("pass") == "full-verify"]


def test_a_failed_full_run_at_head_holds_the_pass_with_its_own_reason(
    branch: types.SimpleNamespace,
) -> None:
    """The light pass after it would finish `implement`, but the full run that
    failed at the same commit still holds the PR."""
    _verify.write_record(
        branch.agent_dir, _rec(FULL, branch.head, exit=1, failed=[["pytest", "-q"]]),
    )
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    p = _pass(_report(branch))
    assert p["state"] == "in_progress"
    assert p["annotation"] == f"failed — 1 of 2 at {branch.head[:7]}: pytest -q"


def test_an_inconclusive_full_run_at_head_holds_the_pass(branch: types.SimpleNamespace) -> None:
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head, inconclusive=True))
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    p = _pass(_report(branch))
    assert p["state"] == "in_progress"
    assert p["annotation"] == "inconclusive — re-run `wfctl verify`"


def test_a_full_pass_survives_a_light_run_at_the_same_commit(
    branch: types.SimpleNamespace,
) -> None:
    """SC-004 and FR-012. The order the design record was written for: full
    once review is done, then a light run after a round that fixed nothing."""
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head))
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    p = _pass(_report(branch))
    assert (p["state"], p["annotation"]) == ("done", f"full pass at {branch.head[:7]}")


def test_without_a_light_list_the_pass_reads_the_full_record_alone(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """SC-005. `implement` already needed a full pass at HEAD here, so the pass
    reads done and the branch walks on to `pre-open` as it did before."""
    storyctl_dir.stage_upstream_of("tasks")
    head = _declare(storyctl_dir.repo_root, {"verify": FULL})
    _verify.write_record(storyctl_dir.agent_dir, _rec(FULL, head))
    report = _report(storyctl_dir)
    assert _pass(report)["state"] == "done"
    assert report.next_command == "/pre-open"


def test_without_a_definition_of_done_the_pass_claims_no_full_run(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A repository with no `verify` list has nothing to run, so the pass reads
    done. It said "full pass at <sha>" there, which named a run that never
    happened, on every repository that installs wfctl without a list."""
    storyctl_dir.stage_upstream_of("tasks")
    _declare(storyctl_dir.repo_root, {})
    p = _pass(_report(storyctl_dir))
    assert p["state"] == "done"
    assert "full pass" not in (p["annotation"] or "")


def test_the_full_reading_ignores_a_light_pass(branch: types.SimpleNamespace) -> None:
    """The PR gate reads only the full record, so a light pass is never
    presented as a full one (`design/935-verify-kinds-in-separate-records`)."""
    head = _verify.code_identity(branch.repo_root)
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    assert _evidence.full_readings(branch.repo_root, head)[0] == "unverified — run `wfctl verify`"
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head))
    assert _evidence.full_readings(branch.repo_root, head)[0] is None


def test_a_full_run_on_a_dirty_tree_doesn_t_hold_an_open_pr_s_light_pass(
    branch: types.SimpleNamespace, tracker: "_FakeTracker",
) -> None:
    """PR #940 review. A full run on uncommitted changes didn't test HEAD, so
    it isn't a known failure at HEAD the way a failed clean run is. It held the
    pass anyway, and asked for a local full run that the open PR's CI repeats."""
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head, dirty=True))
    assert _pass(_report(branch))["state"] == "done"


# --- an open PR ends local full runs (US3) ------------------------------------

class _FakeTracker:
    """The tracker's branch read, answering `answer` and counting each call, so
    a test can say both what the answer was and whether it was asked at all."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.answer: tuple[str | None, str] = ("#77 open", "ok")

    def __call__(self, repo_root: Path, branch: str) -> tuple[str | None, str]:
        self.calls.append(branch)
        return self.answer


@pytest.fixture
def tracker(monkeypatch: pytest.MonkeyPatch) -> _FakeTracker:
    fake = _FakeTracker()
    monkeypatch.setattr(_evidence, "_branch_change", fake)
    return fake


def test_an_open_pr_and_a_light_pass_finish_the_pass(
    branch: types.SimpleNamespace, tracker: _FakeTracker,
) -> None:
    """FR-009. CI runs the full suite on every push once the PR is open, so a
    local full run would repeat it."""
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    report = _report(branch)
    p = _pass(report)
    assert (p["state"], p["annotation"]) == (
        "done", f"light pass at {branch.head[:7]}; CI runs the full suite on the open PR",
    )
    assert report.next_command == "/pre-open"
    assert tracker.calls


@pytest.mark.parametrize("outcome", [{"exit": 1, "failed": [["pytest", "-q"]]}, {"inconclusive": True}])
def test_an_open_pr_doesn_t_excuse_a_full_run_that_failed_at_head(
    branch: types.SimpleNamespace, tracker: _FakeTracker, outcome: dict,
) -> None:
    """CI would fail on the same commit, so reading done would hide a known
    failure. The tracker isn't asked, since its answer can't change this."""
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head, **outcome))
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    assert _pass(_report(branch))["state"] == "in_progress"
    assert tracker.calls == []


@pytest.mark.parametrize("code", ["none", "no-tracker", "unsupported", "failed", "timeout", "bad-config"])
def test_every_answer_but_an_open_pr_asks_for_a_full_run(
    branch: types.SimpleNamespace, tracker: _FakeTracker, code: str,
) -> None:
    """FR-010. A failed lookup costs a test run and never lets a branch skip one."""
    tracker.answer = (None, code)
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    p = _pass(_report(branch))
    assert p["state"] == "in_progress"
    assert "the PR needs a full pass" in p["annotation"]


@pytest.mark.parametrize("line", ["merged #1243 Count rounds", "closed #900 An attempt"])
def test_a_merged_or_closed_pr_asks_for_a_full_run(
    branch: types.SimpleNamespace, tracker: _FakeTracker, line: str,
) -> None:
    """The PR lookup also reports a merged or closed PR since #434 (2026-12-19).
    Only an open PR runs CI on the branch's head, so only an open PR replaces
    the local full run."""
    tracker.answer = (line, "ok")
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    p = _pass(_report(branch))
    assert p["state"] == "in_progress"
    assert "the PR needs a full pass" in p["annotation"]


def test_the_tracker_isn_t_asked_before_review_is_done(
    branch: types.SimpleNamespace, tracker: _FakeTracker,
) -> None:
    """FR-010a. No step before review waits on the network."""
    _report(branch)
    assert tracker.calls == []


def test_the_tracker_isn_t_asked_once_a_full_pass_is_at_head(
    branch: types.SimpleNamespace, tracker: _FakeTracker,
) -> None:
    _verify.write_record(branch.agent_dir, _rec(FULL, branch.head))
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    _report(branch)
    assert tracker.calls == []


def test_the_tracker_isn_t_asked_without_a_light_list(
    storyctl_dir: types.SimpleNamespace, tracker: _FakeTracker,
) -> None:
    storyctl_dir.stage_upstream_of("tasks")
    head = _declare(storyctl_dir.repo_root, {"verify": FULL})
    _verify.write_record(storyctl_dir.agent_dir, _rec(FULL, head))
    _report(storyctl_dir)
    assert tracker.calls == []


def test_one_reading_of_the_full_record_answers_all_three_questions(
    branch: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #940 review. `build_evidence` read the full record twice, so a failed
    full run written between the reads counted as absent in one answer and as
    the failure in the other, and `full_verify` read done over it. Here the
    record vanishes after its first read, and the three answers still agree."""
    _verify.write_light_record(branch.agent_dir, _rec(LIGHT, branch.head))
    failed = _rec(FULL, branch.head, exit=1, failed=[["pytest", "-q"]])
    reads = iter([failed])
    monkeypatch.setattr(_verify, "load_record", lambda _dir: next(reads, None))
    block, full_at_head, light_at_head = _evidence.full_readings(
        branch.repo_root, _verify.code_identity(branch.repo_root),
    )
    assert full_at_head
    assert block is not None and "pytest -q" in block
    assert light_at_head == branch.head[:7]
