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
from wfctl.core import append_event
from wfctl.evidence import grant_auto_approve, read_events, record_blocked, review_folders
from wfctl.session import _auto_continue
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
    _git(storyctl_dir.repo_root, "checkout", "-q", "-B", "418-storyctl")
    _commit(storyctl_dir.repo_root, "feature.txt")


def _review_every_group(storyctl_dir: types.SimpleNamespace) -> None:
    from wfctl import _review, _review_config

    repo, state = storyctl_dir.repo_root, storyctl_dir.agent_dir
    for group in _review_config.load(repo)[0]:
        started = _review.start(repo, review_folders(repo, "418-storyctl", state), group, cap=9)
        assert started.run is not None
        for reviewer in started.expected:
            started.run.new_file(f"{reviewer}.md").write_text(
                f"Reviewed: {started.head[:7]}\n\nNo findings.\n\nVerdict: Approve\n"
            )
        assert _review.check(review_folders(repo, "418-storyctl", state), group.name).complete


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


# --- #1104: a question the user hasn't answered --------------------------------
#
# The auto-continue hook logs a question the agent asked, and the prompt hook
# logs the user's reply. Status reads both, so the hold lives in the one
# payload every reader shares. The branch is `418-storyctl`, from the fixture.

BRANCH = "418-storyctl"
QUESTION = "Should I push `7-farewell`?"
WAITING = f'waiting for a reply: "{QUESTION}"'


@pytest.fixture
def unattended(storyctl_dir: types.SimpleNamespace) -> types.SimpleNamespace:
    storyctl_dir.stage_upstream_of("tasks")
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    return storyctl_dir


def _ask(d: types.SimpleNamespace, text: object = QUESTION, branch: str = BRANCH) -> None:
    append_event(d.agent_dir, "question", session="s1", branch=branch, text=text)


def _reply(d: types.SimpleNamespace, branch: str = BRANCH) -> None:
    append_event(
        d.agent_dir, "prompt", session="s1", kind="user", reply=True, branch=branch,
    )


def _held(d: types.SimpleNamespace) -> tuple[str, str] | None:
    attention = _report(d).attention
    return None if attention is None else (attention.kind, attention.detail)


def test_branches_sharing_a_state_folder_keep_their_questions_apart(
    unattended: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C11 [O10]. `WFCTL_STATE_DIR` can put every branch in one log. Without
    the branch on both events, a reply in one worktree would release an agent
    waiting in another."""
    _ask(unattended)
    _reply(unattended, branch="500-other")
    assert _held(unattended) == ("approval", WAITING)

    monkeypatch.setenv("WFCTL_BRANCH", "500-other")
    assert _held(unattended) is None


@pytest.mark.parametrize("args", [["status"], ["status", "--session"]])
def test_status_prints_the_open_question_on_one_line(
    unattended: types.SimpleNamespace, args: list[str],
) -> None:
    """C12 [O11]. A new session reads `status --session`, so the question has
    to be there too. Rich wraps at 80 columns and reads `[/b]` as markup, which
    would break the line or crash the command."""
    text = (
        "Should I keep `list[bar]` in the signature and drop the [/b] tag from the "
        "template, or leave both of them exactly as they are?"
    )
    _ask(unattended, text)

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert f'waiting for a reply: "{text}"' in lines
    following = next(i for i, line in enumerate(lines) if line.startswith("next:"))
    assert lines.index(f'waiting for a reply: "{text}"') < following


@pytest.mark.parametrize("args", [["status"], ["status", "--session"]])
def test_status_prints_no_waiting_line_without_a_question(
    unattended: types.SimpleNamespace, args: list[str],
) -> None:
    """C12 [O11]."""
    assert "waiting for a reply" not in runner.invoke(app, args).output


@pytest.mark.parametrize("text", [None, 3, ["Should I?"], ""])
def test_a_malformed_question_event_holds_nothing(
    unattended: types.SimpleNamespace, text: object,
) -> None:
    """C13 [O12]. The log is a file anyone can edit, and status runs at every
    session start, so a bad line is skipped."""
    _ask(unattended, text)

    assert _held(unattended) is None


@pytest.mark.parametrize(
    "fields",
    [
        {}, {"reply": True}, {"branch": BRANCH}, {"reply": "yes", "branch": BRANCH},
        {"reply": 1, "branch": BRANCH}, {"reply": True, "branch": 418},
        {"reply": False, "branch": BRANCH},
    ],
)
def test_a_prompt_event_that_isnt_a_clear_reply_leaves_the_question_open(
    unattended: types.SimpleNamespace, fields: dict,
) -> None:
    """C13 [O12]. An older wfctl writes `prompt` with neither field. Reading
    that as a reply would release the agent on its own restart."""
    _ask(unattended)
    append_event(unattended.agent_dir, "prompt", session="s1", kind="user", **fields)

    assert _held(unattended) == ("approval", WAITING)


def test_turning_auto_approve_off_stops_reporting_the_question(
    unattended: types.SimpleNamespace,
) -> None:
    """C14 [O13]. In an attended session the user reads the question where the
    agent asked it."""
    _ask(unattended)
    assert _held(unattended) == ("approval", WAITING)

    grant_auto_approve(unattended.agent_dir, False, None)

    assert _held(unattended) is None


def test_a_block_outranks_the_question_which_returns_after_it(
    unattended: types.SimpleNamespace,
) -> None:
    """C15 [O14]."""
    _ask(unattended)
    record_blocked(unattended.agent_dir, BRANCH, "push", "org policy", "decompose")
    assert _held(unattended) == ("blocked", "push")

    assert runner.invoke(app, ["report-action", "push"]).exit_code == 0

    assert _held(unattended) == ("approval", WAITING)


def test_the_newest_question_shows_and_one_reply_closes_both(
    unattended: types.SimpleNamespace,
) -> None:
    """C18 [O17]. The user answers what they can see, so a reply can't leave
    an older question holding the run with nothing on screen to explain it."""
    _ask(unattended, "Which branch?")
    _ask(unattended)
    assert _held(unattended) == ("approval", WAITING)

    _reply(unattended)

    assert _held(unattended) is None


def test_the_json_payload_reports_the_question_in_its_current_shape(
    unattended: types.SimpleNamespace,
) -> None:
    """C22 [O21]. The hook and the orchestrate skill already stop on
    `attention`, so the question needs no key of its own and no new version."""
    before = json.loads(runner.invoke(app, ["status", "--json"]).output)
    _ask(unattended)

    after = json.loads(runner.invoke(app, ["status", "--json"]).output)

    assert after["attention"] == {
        "kind": "approval", "step": after["current"], "detail": WAITING,
    }
    assert after["version"] == before["version"]
    assert after.keys() == before.keys()


def test_a_question_holds_a_branch_with_no_spec_folder(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C26 [O25]. A new branch has no spec folder until brainstorm writes one,
    and an agent can ask before that."""
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    _ask(storyctl_dir)

    attention = build_report(None, storyctl_dir.repo_root, storyctl_dir.agent_dir).attention

    assert attention is not None
    assert (attention.kind, attention.detail) == ("approval", WAITING)


def test_a_review_cap_outranks_the_question(storyctl_dir: types.SimpleNamespace) -> None:
    """C29 [O14]. A sign-off is an approval the user has to give, and answering
    the question wouldn't give it."""
    _commit(storyctl_dir.repo_root, "wfctl.json", '{"review": {"rounds": 0}}\n')
    _on_a_feature_branch(storyctl_dir)
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    _ask(storyctl_dir)

    assert _held(storyctl_dir) == ("approval", SIGN_OFF)


def test_the_log_prints_a_question_holding_markup(
    unattended: types.SimpleNamespace,
) -> None:
    """C30 [O28]. Rich reads `[/b]` as a closing tag with nothing open and
    raises, so one question would stop `wfctl log` for the branch."""
    _ask(unattended, "Drop [/b]?")

    result = runner.invoke(app, ["log"])

    assert result.exit_code == 0, result.output
    assert "Drop [/b]?" in " ".join(result.output.split())


# The two hooks together: one logs the question, the other logs the reply.


def _prompt(d: types.SimpleNamespace, text: str) -> None:
    stdin = json.dumps({"session_id": "s1", "cwd": str(d.repo_root), "prompt": text})
    assert runner.invoke(app, ["hook", "user-prompt"], input=stdin).exit_code == 0


def _stop(d: types.SimpleNamespace, message: str) -> dict | None:
    stdin = json.dumps({
        "session_id": "s1", "cwd": str(d.repo_root), "background_tasks": [],
        "last_assistant_message": message,
    })
    out = _auto_continue.run_hook(
        stdin, {},
        read_status=lambda _r: json.loads(runner.invoke(app, ["status", "--json"]).output),
    )
    return None if out is None else json.loads(out)


@pytest.mark.parametrize("answer", ["yes, push it", "/speckit.implement"])
def test_the_users_reply_closes_the_question_and_the_run_goes_on(
    unattended: types.SimpleNamespace, answer: str,
) -> None:
    """C9 [O6]. The reply alone closes it. After that the run has to move
    again, or one question would end an unattended run for good."""
    _prompt(unattended, "/speckit.implement")
    _stop(unattended, QUESTION)
    assert _held(unattended) == ("approval", WAITING)

    _prompt(unattended, answer)
    assert _held(unattended) is None

    _prompt(unattended, "/speckit.implement")
    out = _stop(unattended, "The first task is done.")
    assert out is not None and out["decision"] == "block"
    assert [e["event"] for e in read_events(unattended.agent_dir)].count("auto-continue") == 1


def test_a_subagents_report_leaves_the_question_open(
    unattended: types.SimpleNamespace,
) -> None:
    """C19 [O18]. Claude Code submits the report as a prompt, so a reviewer
    finishing would otherwise answer the agent's question for the user."""
    _prompt(unattended, "/speckit.implement")
    _stop(unattended, QUESTION)

    _prompt(unattended, "<task-notification>\n<task-id>a1</task-id>\n</task-notification>")

    assert _held(unattended) == ("approval", WAITING)


# --- #1104: `wfctl ask`, which holds the run without reading a message --------


def _asked(d: types.SimpleNamespace) -> list[str]:
    return [e["text"] for e in read_events(d.agent_dir) if e.get("event") == "question"]


def _run_ask(d: types.SimpleNamespace, text: str):
    """`wfctl ask` on a file holding `text`, the way the skills say to run it."""
    question = d.repo_root.parent / "question.txt"
    question.write_text(text)
    return runner.invoke(app, ["ask", "--from", str(question)])


@pytest.mark.parametrize(
    "message",
    ["Let me know about the push.", "```\nShould I push?\n```", "Ready for a review slot.", ""],
)
def test_a_question_the_agent_records_holds_whatever_its_message_says(
    unattended: types.SimpleNamespace, message: str,
) -> None:
    """C40. The question mark was the only thing that held the run for an
    ordinary decision, so a request worded as a statement was sent on. The first
    stop names the question, since the message may not, and an idle pane with no
    reason looks like a crash."""
    _prompt(unattended, "/speckit.implement")

    result = _run_ask(unattended, QUESTION)

    assert result.exit_code == 0, result.output
    assert WAITING in " ".join(result.output.split())
    out = _stop(unattended, message)
    assert out is not None and out["systemMessage"].endswith(WAITING)
    assert _stop(unattended, message) is None
    assert _held(unattended) == ("approval", WAITING)


def test_only_the_users_reply_closes_a_recorded_question(
    unattended: types.SimpleNamespace,
) -> None:
    """C41. A restart types `/start-session`, and `report-action` lifts a hold
    `report-block` filed. Neither is the user's answer."""
    _prompt(unattended, "/speckit.implement")
    assert _run_ask(unattended, QUESTION).exit_code == 0

    _prompt(unattended, "/start-session")
    assert runner.invoke(app, ["report-action", QUESTION]).exit_code == 0
    assert _held(unattended) == ("approval", WAITING)

    _prompt(unattended, "yes, push it")
    assert _held(unattended) is None


def test_asking_in_the_message_too_records_one_question(
    unattended: types.SimpleNamespace,
) -> None:
    """C42. The skills tell the agent to do both, so this is the usual case. The
    user sees the question once, and one reply closes it."""
    _prompt(unattended, "/speckit.implement")
    for _ in range(2):
        assert _run_ask(unattended, QUESTION).exit_code == 0
    assert _asked(unattended) == [QUESTION]

    message = f"The work is done. {QUESTION}"
    out = _stop(unattended, message)
    assert out is not None and out["systemMessage"].endswith(WAITING)
    assert _stop(unattended, message) is None

    _prompt(unattended, "yes, push it")
    assert _held(unattended) is None


def test_a_question_that_contains_the_open_one_is_recorded(
    unattended: types.SimpleNamespace,
) -> None:
    """C47. The command printed ✓ over the longer question and logged nothing,
    so after a restart a "yes" would have answered the shorter one."""
    _prompt(unattended, "/speckit.implement")
    longer = "Should I push? And should I delete the release tag?"
    assert _run_ask(unattended, "Should I push?").exit_code == 0

    assert _run_ask(unattended, longer).exit_code == 0

    assert _held(unattended) == ("approval", f'waiting for a reply: "{longer}"')


def test_a_message_ending_on_part_of_the_question_keeps_the_rest(
    unattended: types.SimpleNamespace,
) -> None:
    """C50. The hook reads only a message's last sentence, so an agent that
    repeats what it recorded would leave status showing "Should I go on?"."""
    _prompt(unattended, "/speckit.implement")
    asked = "The push deletes the release tag. Should I go on?"
    assert _run_ask(unattended, asked).exit_code == 0

    out = _stop(unattended, f"The work is done. {asked}")

    assert out is not None and out["systemMessage"].endswith(f'"{asked}"')
    assert _held(unattended) == ("approval", f'waiting for a reply: "{asked}"')


RECORDED = "The push deletes the release tag. Should I run git push?"


@pytest.mark.parametrize(
    "message",
    ["Shall I go ahead?", "Should I run `git push`?", f"{RECORDED} Sound good?"],
)
def test_a_question_in_a_message_never_replaces_the_recorded_one(
    unattended: types.SimpleNamespace, message: str,
) -> None:
    """C54. The hook stored the message's last question over the one the agent
    recorded. After a restart, a "yes" to "Sound good?" would have approved a
    push without the user reading about the tag."""
    _prompt(unattended, "/speckit.implement")
    assert _run_ask(unattended, RECORDED).exit_code == 0

    out = _stop(unattended, message)

    held = f'waiting for a reply: "{RECORDED}"'
    assert out is not None and out["systemMessage"].endswith(held)
    assert _held(unattended) == ("approval", held)
    assert _stop(unattended, message) is None
    assert _held(unattended) == ("approval", held)

    _prompt(unattended, "yes, push it")
    assert _held(unattended) is None


def test_recording_the_question_a_message_asked_keeps_it_from_being_replaced(
    unattended: types.SimpleNamespace,
) -> None:
    """C55. A new session repeats the open question and records it. The command
    skipped a question that was already open, so the next message could still
    replace it."""
    _prompt(unattended, "/speckit.implement")
    _stop(unattended, QUESTION)
    assert _run_ask(unattended, QUESTION).exit_code == 0

    assert _stop(unattended, "Sound good?") is None

    assert _held(unattended) == ("approval", WAITING)


def test_a_recorded_question_hidden_by_another_hold_prints_once_it_clears(
    unattended: types.SimpleNamespace,
) -> None:
    """C56. The first stop marked the question as shown while it printed a
    refusal instead. Once that cleared, the run stopped with no reason on
    screen."""
    _prompt(unattended, "/speckit.implement")
    assert _run_ask(unattended, QUESTION).exit_code == 0
    assert runner.invoke(app, ["report-block", "push", "--reason", "denied"]).exit_code == 0
    out = _stop(unattended, "Let me know.")
    assert out is not None and "push" in out["systemMessage"]

    assert runner.invoke(app, ["report-action", "push"]).exit_code == 0

    out = _stop(unattended, "Let me know.")
    assert out is not None and out["systemMessage"].endswith(WAITING)
    assert _stop(unattended, "Let me know.") is None


def test_a_question_recorded_in_the_users_turn_prints_after_a_restart(
    unattended: types.SimpleNamespace,
) -> None:
    """C57. A stop in the user's own turn prints nothing, so it can't count as
    showing the question. The restarted session is where the user needs it."""
    _prompt(unattended, "what's left?")
    assert _run_ask(unattended, QUESTION).exit_code == 0
    assert _stop(unattended, "Let me know.") is None

    _prompt(unattended, "/start-session")

    out = _stop(unattended, "Still waiting.")
    assert out is not None and out["systemMessage"].endswith(WAITING)
    assert _held(unattended) == ("approval", WAITING)


def test_asking_with_auto_approve_off_records_nothing(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C43. The user is at the prompt. A question kept from an attended session
    would hold the run as soon as they turned auto-approve on."""
    _prompt(storyctl_dir, "/speckit.implement")

    result = _run_ask(storyctl_dir, QUESTION)

    assert result.exit_code == 0, result.output
    assert "auto-approve is off" in result.output
    assert _asked(storyctl_dir) == []


@pytest.mark.parametrize("text", ["", "  \n ", "\x1b\x07"])
def test_asking_nothing_is_refused(unattended: types.SimpleNamespace, text: str) -> None:
    """C44. Status skips an empty question, so exiting 0 would tell the agent
    the run is held when it isn't."""
    _prompt(unattended, "/speckit.implement")

    result = _run_ask(unattended, text)

    assert result.exit_code == 1 and "empty" in result.output
    assert _asked(unattended) == []


def test_a_question_file_that_cant_be_read_is_refused(
    unattended: types.SimpleNamespace, tmp_path: Path,
) -> None:
    """C44, for a mistyped path and for bytes that aren't text."""
    _prompt(unattended, "/speckit.implement")
    (tmp_path / "binary").write_bytes(b"\xff\xfe\xff")

    for name in ("missing", "binary"):
        result = runner.invoke(app, ["ask", "--from", str(tmp_path / name)])
        assert result.exit_code == 1 and "can't read" in result.output
    assert _asked(unattended) == []


def test_a_recorded_question_is_kept_as_one_clean_line(
    unattended: types.SimpleNamespace,
) -> None:
    """C45. Status prints it on a terminal, and `[/b]` is markup to rich. The
    agent wrote this text to be the question, so a leading `__` is part of it."""
    _prompt(unattended, "/speckit.implement")

    assert _run_ask(unattended, "Drop [/b]\n\x1bnow?").exit_code == 0
    assert _asked(unattended)[-1] == "Drop [/b] now?"
    assert _run_ask(unattended, "__init__.py should go?").exit_code == 0
    assert _asked(unattended)[-1] == "__init__.py should go?"


def test_a_question_too_long_to_show_is_refused(unattended: types.SimpleNamespace) -> None:
    """C51. The Stop hook cuts the start, since its text always ends at the
    question mark. Here the question often comes above its options, so a cut
    would leave the user with options and no question."""
    _prompt(unattended, "/speckit.implement")
    question = "How do you want to go on? "

    result = _run_ask(unattended, question + "1. Run the full suite. " * 10)

    assert result.exit_code == 1 and "200" in result.output
    assert _asked(unattended) == []
    assert _run_ask(unattended, question.ljust(200, "a")).exit_code == 0
    assert len(_asked(unattended)[-1]) == 200


@pytest.mark.parametrize("fields", [None, {}, {"reply": True, "branch": "500-other"}])
def test_asking_where_no_reply_is_logged_is_refused(
    unattended: types.SimpleNamespace, fields: dict | None,
) -> None:
    """C48. Only the prompt hook logs a reply. An agent without that hook, or
    with one from an older wfctl, would hold the run with nothing able to close
    the question."""
    if fields is not None:
        append_event(unattended.agent_dir, "prompt", session="s1", kind="user", **fields)

    result = _run_ask(unattended, QUESTION)

    assert result.exit_code == 1 and "reply" in result.output
    assert _held(unattended) is None


def test_a_question_typed_into_the_command_is_refused(
    unattended: types.SimpleNamespace,
) -> None:
    """C49. Inside double quotes, the shell runs a command in backticks before
    wfctl starts, so asking whether to push would push."""
    _prompt(unattended, "/speckit.implement")

    assert runner.invoke(app, ["ask", QUESTION]).exit_code != 0
    assert _asked(unattended) == []


@pytest.mark.parametrize("skill", ["start-session", "speckit-orchestrate"])
def test_both_skills_tell_the_agent_to_record_its_question(skill: str) -> None:
    """C46. A command no skill names is never run, and one the skill may not
    run stops at a permission prompt with nobody there. The question comes from
    a file, for the reason C49 gives, and a file written with `echo` would run
    the command just the same."""
    text = (
        Path(_auto_continue.__file__).parents[1] / "agents" / "skills" / skill / "SKILL.md"
    ).read_text()

    assert "wfctl ask --from <file>" in text
    assert 'wfctl ask "' not in text
    assert "with your file tool" in " ".join(text.split())
    assert "Bash(wfctl ask*)" in text.split("---")[1]
    assert " Write " in text.split("---")[1]
