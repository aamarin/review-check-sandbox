"""`attention` — the one field answering *does this worktree want a person and
what for* (US2).

Every assertion reads `PipelineReport.attention` directly, off a report built
by calling `build_report`, never through the CLI — proof that the condition and
its rank are derived once, in one place, and not recomputed by a view
(FR-009).
"""
from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import BRANCH_ID, MODE_ON
from wfctl._pipeline import _derive_attention, build_report
from wfctl.evidence import grant_auto_approve, record_blocked
from wfctl.cli import app

runner = CliRunner()


def _declare(storyctl_dir: types.SimpleNamespace, steps: dict) -> None:
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"steps": steps}))


def _report(storyctl_dir: types.SimpleNamespace):
    return build_report(storyctl_dir.spec_dir, storyctl_dir.repo_root, storyctl_dir.agent_dir)


def _stall_on(storyctl_dir: types.SimpleNamespace) -> None:
    """Four `resume`s with nothing touched — a real stall, on whatever step is
    current when this is called, written through the real commands rather than
    a hand-built events.jsonl (`test_stall.py`'s own end-to-end pattern)."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    for _ in range(4):
        assert runner.invoke(app, ["resume"]).exit_code == 0


# --- T010: presence, and the three kinds in isolation -----------------------

def test_attention_is_present_and_none_when_nothing_holds(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    report = _report(storyctl_dir)
    assert report.attention is None


def test_a_refused_action_reports_kind_blocked(storyctl_dir: types.SimpleNamespace) -> None:
    storyctl_dir.stage_upstream_of("tasks")
    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "issue-comment", "org policy", "decompose",
    )

    report = _report(storyctl_dir)
    assert report.attention is not None
    assert report.attention.kind == "blocked"
    assert report.attention.step == "decompose"


def test_an_outstanding_manual_pass_reports_kind_manual(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Declared on `decompose` rather than `brainstorm`: `brainstorm` carries
    its own built-in `architecture`/`design-doc` passes, both automatic, and
    an unaccepted architecture record on a fresh repo leaves `architecture`
    outstanding first in the cascade — never reaching a custom pass declared
    beside it."""
    storyctl_dir.stage_upstream_of("tasks")
    _declare(storyctl_dir, {
        "decompose": [{"name": "review", "manual": True, "evidence": "ghost.md"}],
    })

    report = _report(storyctl_dir)
    assert report.attention is not None
    assert report.attention.kind == "manual"
    assert report.attention.step == "decompose"
    assert report.attention.detail == "decompose.review"


def test_a_repeated_step_with_unchanged_evidence_reports_kind_stalled(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 open\n")
    _stall_on(storyctl_dir)

    report = _report(storyctl_dir)
    assert report.attention is not None
    assert report.attention.kind == "stalled"
    assert report.attention.step == "implement"


# --- T011: rank, and the unreported condition stays readable ----------------

def test_blocked_outranks_stalled_and_the_stall_stays_readable(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 open\n")
    _stall_on(storyctl_dir)  # stall recorded against "implement"

    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "push", "refused", "decompose",
    )

    report = _report(storyctl_dir)
    assert report.attention.kind == "blocked"
    assert report.attention.step == "decompose"
    # The stall is still there, in the field it has always been in.
    assert report.stall is not None
    assert report.stall.step == "implement"


def test_blocked_outranks_manual_and_the_pass_stays_readable(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.stage_upstream_of("tasks")
    _declare(storyctl_dir, {
        "decompose": [{"name": "review", "manual": True, "evidence": "ghost.md"}],
    })
    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "issue-comment", "refused", "decompose",
    )

    report = _report(storyctl_dir)
    assert report.attention.kind == "blocked"
    assert report.attention.step == "decompose"

    decompose = next(s for s in report.steps if s["name"] == "decompose")
    review = next(s for s in decompose["sub_steps"] if s["name"] == "review")
    assert review["state"] == "in_progress"
    assert review["manual"] is True


def test_manual_outranks_stalled_and_the_stall_stays_readable(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.stage_upstream_of("tasks")
    _declare(storyctl_dir, {
        "decompose": [{"name": "review", "manual": True, "evidence": "ghost.md"}],
    })
    _stall_on(storyctl_dir)  # decompose is current throughout — stall lands on it too

    report = _report(storyctl_dir)
    assert report.attention.kind == "manual"
    assert report.attention.step == "decompose"
    assert report.stall is not None
    assert report.stall.step == "decompose"


# --- T012: block detail is the raw action, never the rendered sentence ------

def test_block_detail_is_the_raw_action_not_the_rendered_annotation(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.stage_upstream_of("tasks")
    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "issue-comment", "org policy", "decompose",
    )

    report = _report(storyctl_dir)
    decompose = next(s for s in report.steps if s["name"] == "decompose")

    assert report.attention.detail == "issue-comment"
    assert decompose["annotation"] == "blocked: host refused issue-comment"
    assert report.attention.detail != decompose["annotation"]

    # Reword the rendered sentence in place. `detail` was captured from
    # `StandingBlock.action` when the report was built, not read back from
    # this string — a reword here must not move it.
    decompose["annotation"] = "a completely different sentence"
    assert report.attention.detail == "issue-comment"


# --- T013: stall detail is pinned, as an observation -------------------------

def test_stall_detail_is_pinned_as_an_observation(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The wording itself is not a property any assertion can hold — only that
    it does not move without someone editing this line, which is what makes a
    later reword visible in review."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 open\n")
    _stall_on(storyctl_dir)

    report = _report(storyctl_dir)
    assert report.attention.detail == "implement repeated 3 times with evidence unchanged"


# --- #1009: the `approval` kind -----------------------------------------------
#
# An approval is a hold only a person can clear: a review past its round cap
# that the agent can't sign off, a proposed record the agent can't accept, or a
# clarify question the repository can't answer. Under auto-approve, the
# auto-continue Stop hook lets the stop through on any `attention`. Without
# these, the hook sends the agent back 3 times into a hold it can't clear and
# then stops with "didn't move", which names the wrong reason.


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(repo: Path, name: str, text: str = "x\n") -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _on_a_feature_branch(
    storyctl_dir: types.SimpleNamespace, tasks: str = "- [x] T001 done\n",
) -> None:
    storyctl_dir.stage_upstream_of("tasks", tasks=tasks)
    _git(storyctl_dir.repo_root, "checkout", "-q", "-b", "418-storyctl")
    _commit(storyctl_dir.repo_root, "feature.txt")


def _review_every_group(storyctl_dir: types.SimpleNamespace) -> None:
    from wfctl import _review, _review_config

    repo, state = storyctl_dir.repo_root, storyctl_dir.agent_dir
    for group in _review_config.load(repo)[0]:
        started = _review.start(repo, state, group, cap=9)
        assert started.run is not None
        for reviewer in started.expected:
            (started.run.path / f"{reviewer}.md").write_text(
                f"Reviewed: {started.head[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
            )
        assert _review.check(state, group.name).complete


def _step(report, name: str) -> dict:
    return next(s for s in report.steps if s["name"] == name)


SIGN_OFF = "wfctl review sign-off"
ACCEPT = "wfctl arch accept"


def test_a_cap_of_zero_reports_approval_with_the_sign_off(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C12 [O11]. `review start` refuses every group at a cap of 0, so a person
    has to sign off. Before #1009 this was only a reason on the step, which
    the auto-continue hook can't tell apart from one the agent can fix."""
    _commit(storyctl_dir.repo_root, "wfctl.json", '{"review": {"rounds": 0}}\n')
    _on_a_feature_branch(storyctl_dir)

    report = _report(storyctl_dir)

    assert report.attention is not None
    assert (report.attention.kind, report.attention.step) == ("approval", "review")
    assert report.attention.detail == SIGN_OFF


def test_a_cap_of_zero_under_auto_approve_still_reports_approval(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C12 [O11]. The agent's sign-off refuses a cap of 0, so auto-approve
    doesn't clear the hold."""
    _commit(storyctl_dir.repo_root, "wfctl.json", '{"review": {"rounds": 0}}\n')
    _on_a_feature_branch(storyctl_dir)
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)

    report = _report(storyctl_dir)

    assert report.attention is not None
    assert report.attention.kind == "approval"


def _block() -> types.SimpleNamespace:
    return types.SimpleNamespace(action="push")


def _manual() -> types.SimpleNamespace:
    return types.SimpleNamespace(command=None, name="ui-design")


def _stalled() -> types.SimpleNamespace:
    return types.SimpleNamespace(step="review", passes=4)


@pytest.mark.parametrize(
    ("block", "approval", "outstanding", "stall", "kind"),
    [
        (_block(), ("review", SIGN_OFF), _manual(), _stalled(), "blocked"),
        (None, ("review", SIGN_OFF), _manual(), _stalled(), "approval"),
        (None, None, _manual(), _stalled(), "manual"),
        (None, None, None, _stalled(), "stalled"),
    ],
)
def test_the_rank_is_blocked_approval_manual_stalled(
    block, approval, outstanding, stall, kind: str,
) -> None:
    """C13 [O12]. Cause before symptom. A refused action is why an approval
    can't be acted on, and an approval explains a manual pass or a stall."""
    attention = _derive_attention("review", block, outstanding, stall, approval)

    assert attention is not None and attention.kind == kind


def test_the_approval_returns_once_a_block_on_the_same_step_clears(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C13 [O12]. `attention` holds one condition, and a block on the review
    step replaces the step's reason with its own. Status derives `attention`
    on every read, so once the action is taken the sign-off is waiting again,
    and no field has to carry the outranked approval meanwhile."""
    _commit(storyctl_dir.repo_root, "wfctl.json", '{"review": {"rounds": 0}}\n')
    _on_a_feature_branch(storyctl_dir)
    record_blocked(storyctl_dir.agent_dir, "418-storyctl", "push", "org policy", "review")

    blocked = _report(storyctl_dir).attention
    assert runner.invoke(app, ["report-action", "push"]).exit_code == 0
    cleared = _report(storyctl_dir).attention

    assert blocked is not None and blocked.kind == "blocked"
    assert cleared is not None
    assert (cleared.kind, cleared.detail) == ("approval", SIGN_OFF)


# Records for the decision table. An untracked record counts as on the branch,
# since `records_on_this_branch` reads `git status` as well as the commits.
def _record_text(slug: str, extra: str = "", front: str = "") -> str:
    return (
        f"---\nstatus: proposed\ndiagram: state\n{front}---\n\n# {slug}\n\n## Decision\n\nx\n\n"
        f"## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n{extra}"
        "## Log\n\n- 2026-03-14  proposed    — x\n"
    )


def _arch(storyctl_dir: types.SimpleNamespace) -> Path:
    path = storyctl_dir.repo_root / "docs" / "architecture"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _no_grant(agent_dir: Path) -> None:
    """The mode on with no `mode` event behind it, as a hand edit leaves it."""
    (agent_dir / "mode.json").write_text(MODE_ON)


def _amend_trunk_record(storyctl_dir: types.SimpleNamespace) -> None:
    with (_arch(storyctl_dir) / "trunk-decision.md").open("a") as f:
        f.write("- 2026-03-15  amended     — y\n")


@pytest.mark.parametrize(
    ("slug", "extra", "front", "granted"),
    [
        ("branch-decision", "## Threat model\n\nx\n\n", "", True),
        ("testing-policy-cli", "", "", True),
        ("branch-decision", "", "supersedes: older-decision\n", True),
        ("branch-decision", "", "", False),
    ],
    ids=["threat-model", "testing-policy", "supersedes", "no-grant"],
)
def test_a_record_the_agent_cant_accept_reports_approval(
    storyctl_dir: types.SimpleNamespace, slug: str, extra: str, front: str, granted: bool,
) -> None:
    """C25 [O20]. `agent-accept` refuses these, and the guard refuses the PR
    while any stays proposed. Without the approval, an unattended run reaches
    pre-open and stops there with no reason a person can read."""
    storyctl_dir.stage_upstream_of("tasks")
    if granted:
        grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    else:
        _no_grant(storyctl_dir.agent_dir)
    (_arch(storyctl_dir) / f"{slug}.md").write_text(_record_text(slug, extra, front))

    report = _report(storyctl_dir)

    assert report.attention is not None
    assert report.attention.kind == "approval"
    assert report.attention.detail == f"{ACCEPT} {slug}"
    assert report.attention.step == report.current


def test_a_record_from_the_trunk_the_branch_edits_reports_approval(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C25 [O20]. `agent-accept` refuses every record that was on the trunk,
    so editing one puts it back in a person's hands (E5)."""
    _commit(storyctl_dir.repo_root, "docs/architecture/trunk-decision.md",
            _record_text("trunk-decision"))
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    _amend_trunk_record(storyctl_dir)

    report = _report(storyctl_dir)

    assert report.attention is not None
    assert report.attention.detail == f"{ACCEPT} trunk-decision"


def test_a_record_the_agent_can_accept_reports_no_approval(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C25 [O20]. The agent accepts this record itself, so stopping for a
    person would hold a run that nothing needs to hold."""
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    (_arch(storyctl_dir) / "branch-decision.md").write_text(_record_text("branch-decision"))

    assert _report(storyctl_dir).attention is None


def test_a_refused_record_with_auto_approve_off_reports_no_approval(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C25 [O20]. In an attended session the person is at the prompt, and the
    hook lets every stop through, so the record source reads nothing."""
    storyctl_dir.stage_upstream_of("tasks")
    (_arch(storyctl_dir) / "testing-policy-cli.md").write_text(
        _record_text("testing-policy-cli")
    )

    assert _report(storyctl_dir).attention is None


def test_a_refused_record_holds_at_implement_review_and_pre_open(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C26 [O20]. The approval stays while the record stays proposed, whatever
    step is current, so the run stops before pre-open (E4)."""
    _commit(storyctl_dir.repo_root, "docs/architecture/trunk-decision.md",
            _record_text("trunk-decision"))
    _on_a_feature_branch(storyctl_dir, tasks="- [ ] T001 open\n")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    _amend_trunk_record(storyctl_dir)
    _commit(storyctl_dir.repo_root, "docs/architecture/trunk-decision.md",
            (_arch(storyctl_dir) / "trunk-decision.md").read_text())

    seen = []
    report = _report(storyctl_dir)
    seen.append((report.current, report.attention))
    (storyctl_dir.spec_dir / "tasks.md").write_text("- [x] T001 done\n")
    report = _report(storyctl_dir)
    seen.append((report.current, report.attention))
    _review_every_group(storyctl_dir)
    report = _report(storyctl_dir)
    seen.append((report.current, report.attention))

    assert [current for current, _ in seen] == ["implement", "review", "pre-open"]
    for current, attention in seen:
        assert attention is not None, current
        assert (attention.kind, attention.step, attention.detail) == (
            "approval", current, f"{ACCEPT} trunk-decision",
        )


def test_blocked_over_a_refused_record_leaves_the_fact_listing_it(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C13 [O12]. The record stays readable in the `architecture accepted`
    fact while a refused action outranks it."""
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    (_arch(storyctl_dir) / "testing-policy-cli.md").write_text(
        _record_text("testing-policy-cli")
    )
    current = _report(storyctl_dir).current
    record_blocked(storyctl_dir.agent_dir, "418-storyctl", "push", "org policy", current)

    report = _report(storyctl_dir)

    assert report.attention is not None and report.attention.kind == "blocked"
    fact = next(f for f in report.facts if f.name == "architecture accepted")
    assert "testing-policy-cli" in fact.detail


def test_brainstorm_held_on_a_missing_record_reports_no_approval(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C14 [O13]. The agent can clear this hold by writing the record or by
    declaring that none is needed, so it isn't a person's approval."""
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(storyctl_dir.repo_root / "docs" / "architecture"))
    storyctl_dir.make_spec_artifact("brainstorm")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)

    report = _report(storyctl_dir)

    assert _step(report, "brainstorm")["reason"] is not None
    assert report.attention is None or report.attention.kind != "approval"


_SESSION = (
    "## Session {date}\n\n- Verdict: {verdict}\n\n| Category | Status |\n| --- | --- |\n{rows}\n"
)


def _clarify_scan(storyctl_dir: types.SimpleNamespace, *sessions: tuple[str, str]) -> Path:
    scan = storyctl_dir.spec_dir / "scans" / "clarify.md"
    scan.parent.mkdir(parents=True, exist_ok=True)
    scan.write_text("# Clarify scan\n\n" + "\n".join(
        _SESSION.format(date=date, verdict="unsatisfied", rows=rows) for date, rows in sessions
    ))
    return scan


def test_an_outstanding_clarify_question_reports_approval_at_clarify(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C27 [O21]. Under auto-approve, clarify answers its questions from the
    repository and leaves one it can't answer `Outstanding` for a person.
    Without this, the run goes on past a question nobody answered."""
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    scan = _clarify_scan(
        storyctl_dir, ("2026-12-08", "| Scope | Resolved |\n| Data model | Outstanding |"),
    )

    report = _report(storyctl_dir)

    assert report.attention is not None
    assert (report.attention.kind, report.attention.step) == ("approval", "clarify")
    assert "/speckit.clarify" in report.attention.detail
    assert str(scan) in report.attention.detail
    assert "Data model" in report.attention.detail


@pytest.mark.parametrize(
    "sessions",
    [
        (("2026-12-08", "| Scope | Resolved |\n| Data model | Deferred |"),),
        (("2026-12-01", "| Data model | Outstanding |"),
         ("2026-12-08", "| Data model | Resolved |")),
    ],
    ids=["answered", "answered-later"],
)
def test_a_clarify_scan_with_nothing_outstanding_now_reports_none(
    storyctl_dir: types.SimpleNamespace, sessions: tuple[tuple[str, str], ...],
) -> None:
    """C27 [O21]. A later session can settle what an earlier one left open,
    and a later step answers a `Deferred` row without a person."""
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    _clarify_scan(storyctl_dir, *sessions)

    assert _report(storyctl_dir).attention is None


def test_records_kept_outside_the_repository_report_no_approval(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[O20]. Git can't say what this branch changed under a path it doesn't
    track, so no record there reads as the branch's, the same answer the
    `architecture accepted` fact gives."""
    outside = storyctl_dir.repo_root.parent / "records-elsewhere"
    outside.mkdir(exist_ok=True)
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(outside))
    (outside / "testing-policy-cli.md").write_text(_record_text("testing-policy-cli"))
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)

    assert _report(storyctl_dir).attention is None
