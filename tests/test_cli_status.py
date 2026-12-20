"""`wfctl status`'s pass rendering — indentation, `--all`, and the
no-passes-declared regression every repository would see first.

The state-name tests live in `test_pipeline_state_names.py`; this file is
about what the console draws from them, the way `test_pipeline_commands.py`
is for the eight built-in rows.
"""
from __future__ import annotations

import json
import re
import subprocess
import types
from datetime import date

import pytest
from typer.testing import CliRunner

import wfctl._completion as _completion
import wfctl.tracker
from wfctl.evidence import record_blocked
from wfctl.cli import app

runner = CliRunner()


def _declare(storyctl_dir: types.SimpleNamespace, steps: dict) -> None:
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"steps": steps}))


def _stall_on(storyctl_dir: types.SimpleNamespace) -> None:
    assert runner.invoke(app, ["start"]).exit_code == 0
    for _ in range(4):
        assert runner.invoke(app, ["resume"]).exit_code == 0


def test_a_repository_that_declares_nothing_renders_byte_identically(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """US1 acceptance 4: the regression every repository would see first. A
    repository that declares nothing beyond wfctl's built-in passes gets no
    indented row, blank line, or header of its own.

    Since #501 that premise is "nothing beyond the built-in passes" rather than
    "nothing at all". `plan` carries the plan review as a built-in pass,
    `implement` carries the store of the spec dir (#359), and `review` carries
    the one full verify run before the PR (#935). A built-in pass is
    not a declaration: every repository gets it with no `wfctl.json`, so it
    draws the same row before and after the empty file is written. Those
    three are the indented rows here, because `brainstorm`'s three passes are hidden
    while that step reads `skipped`. Any other indented row is one this
    repository never asked for.
    """
    storyctl_dir.make_spec_artifact("specify", content="# Spec\nsomething\n")

    before = runner.invoke(app, ["status"]).output
    (storyctl_dir.repo_root / "wfctl.json").write_text("{}")
    after = runner.invoke(app, ["status"]).output

    assert before == after
    indented = [line for line in after.splitlines() if line.startswith("  ")]
    # The column is sized to the longest pass name in the payload, which with
    # nothing declared is the built-in `software-design`.
    assert indented == [
        "  plan-review      ○", "  store-specs      ○", "  full-verify      ○",
    ], (
        f"an indented row appeared with nothing declared: {indented!r}"
    )


def test_a_declared_pass_renders_indented_under_its_step(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    _declare(storyctl_dir, {
        "brainstorm": [
            {"name": "ui-design", "command": "/pfms-ui-design-workflow", "evidence": "x.md"},
        ],
    })
    (storyctl_dir.repo_root / ".agents" / "commands").mkdir(parents=True)
    (storyctl_dir.repo_root / ".agents" / "commands" / "pfms-ui-design-workflow.md").write_text("x")

    out = runner.invoke(app, ["status"]).output

    lines = out.splitlines()
    brainstorm_idx = next(i for i, line in enumerate(lines) if line.startswith("brainstorm"))
    # A declared pass renders after every built-in pass, so the test reads the
    # whole block. A fixed offset would break each time a built-in is added.
    block = []
    for line in lines[brainstorm_idx + 1:]:
        if not line.startswith("  "):
            break
        block.append(line.strip())
    assert block[-1].startswith("ui-design"), block


def test_a_settled_away_pass_is_hidden_by_default_and_shown_with_all(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    _declare(storyctl_dir, {
        "brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}],
    })
    runner.invoke(app, ["step", "none", "brainstorm.ui-design", "--reason", "backend-only change"])

    default = runner.invoke(app, ["status"]).output
    everything = runner.invoke(app, ["status", "--all"]).output

    assert "ui-design" not in default
    assert "ui-design" in everything
    assert "backend-only change" in everything


def test_all_does_not_change_the_json_payload(storyctl_dir: types.SimpleNamespace) -> None:
    """FR-020: the flag selects a console rendering and nothing else — the
    payload always carries the full tree."""
    _declare(storyctl_dir, {
        "brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}],
    })
    runner.invoke(app, ["step", "none", "brainstorm.ui-design", "--reason", "backend-only"])

    plain = json.loads(runner.invoke(app, ["status", "--json"]).output)
    with_all = json.loads(runner.invoke(app, ["status", "--all", "--json"]).output)
    assert plain == with_all
    brainstorm = next(s for s in plain["steps"] if s["name"] == "brainstorm")
    ui_design = next(s for s in brainstorm["sub_steps"] if s["name"] == "ui-design")
    assert ui_design == {
        "name": "ui-design", "state": "skipped", "annotation": None,
        "command": None, "manual": True, "claimed": "backend-only", "is_current": False,
        "needs_person": False,
    }


def test_check_config_reports_no_configuration(storyctl_dir: types.SimpleNamespace) -> None:
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 0
    assert "no configuration to check" in result.output


def test_check_config_reports_no_passes_declared(storyctl_dir: types.SimpleNamespace) -> None:
    (storyctl_dir.repo_root / "wfctl.json").write_text("{}")
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 0
    assert "no passes declared" in result.output


def test_check_config_counts_passes_under_steps(storyctl_dir: types.SimpleNamespace) -> None:
    _declare(storyctl_dir, {
        "brainstorm": [{"name": "a", "manual": True, "evidence": "a.md"}],
        "specify": [{"name": "b", "manual": True, "evidence": "b.md"}],
    })
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 0
    assert "2 passes under 2 steps" in result.output


def test_check_config_exits_nonzero_on_a_finding(storyctl_dir: types.SimpleNamespace) -> None:
    _declare(storyctl_dir, {"brainstorm": [{"name": "a", "evidence": "a.md"}]})
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert "declares no command and is not marked manual" in result.output


def test_check_config_reports_a_declared_trunk_that_names_no_branch(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """`trunk_branch` answers None for this declaration rather than guessing,
    so this is the only place its author hears that it is wrong."""
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"trunk": "release"}))
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert "'trunk' names 'release', which is neither a local branch" in result.output


def test_check_config_says_what_a_declared_trunk_is_read_as(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    branch = subprocess.run(
        ["git", "-C", str(storyctl_dir.repo_root), "branch", "--show-current"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"trunk": branch}))
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 0
    assert f"trunk {branch}, read as {branch}" in result.output


def test_check_config_reports_both_needs_person_mistakes(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The two `needs_person` findings reach the person who runs the check, not
    only the parser's return value."""
    _declare(storyctl_dir, {"plan": [
        {"name": "a", "manual": True, "evidence": "a.md", "needs_person": "yes"},
        {"name": "b", "manual": True, "evidence": "b.md", "needs_person": True},
    ]})
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert "plan.a has a 'needs_person' that is not a boolean" in result.output
    assert "plan.b declares 'manual' and 'needs_person'" in result.output


# --- T014: the console rendering is untouched by `attention` (FR-002, SC-003) ---

def test_console_rendering_never_mentions_attention_in_any_state(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """`attention` is a JSON-only field, derived beside sentences the console
    already prints. Adding it must not add a word, a line or move a byte of
    what a person reading `wfctl status` sees — proven across all three
    conditions it answers for, plus the condition where none of them hold."""
    quiet = runner.invoke(app, ["status"]).output
    assert "attention" not in quiet.lower()

    storyctl_dir.stage_upstream_of("tasks")
    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "issue-comment", "refused", "decompose",
    )
    blocked = runner.invoke(app, ["status"]).output
    assert "attention" not in blocked.lower()
    assert "blocked: host refused issue-comment" in blocked


def test_console_rendering_unchanged_for_manual_and_stalled(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    storyctl_dir.make_spec_artifact("brainstorm")
    _declare(storyctl_dir, {
        "brainstorm": [{"name": "ui-design", "manual": True, "evidence": "ui-contract.md"}],
    })
    manual = runner.invoke(app, ["status"]).output
    assert "attention" not in manual.lower()

    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 open\n")
    _stall_on(storyctl_dir)
    stalled = runner.invoke(app, ["status"]).output
    assert "attention" not in stalled.lower()
    assert "was attempted 3 times and changed nothing" in stalled


# --- T025: the shape check is silent in front of a person (FR-015, SC-006) ---

def test_status_never_prints_anything_about_the_shape_check(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The comparison runs with the test suite and nowhere else — a mismatch
    between the shipped file and the live payload is the author's mistake, and
    it must surface where the author is, never on a person's screen. `version`
    itself is expected in the JSON payload (FR-011); what must never appear is
    a message *about* the check — a bump owed, a path named, a regeneration
    verb. Exercised across states, including one that is both blocked and
    stalled, since FR-015 is unconditional rather than a claim about the quiet
    case alone."""
    phrases = (
        "owes a major", "owes a minor", "unrecorded", "no longer emitted",
        "contract regenerate", "shape file", "status-payload",
    )

    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 open\n")
    _stall_on(storyctl_dir)
    record_blocked(
        storyctl_dir.agent_dir, "418-storyctl", "push", "refused", "decompose",
    )

    console = runner.invoke(app, ["status"]).output
    payload = runner.invoke(app, ["status", "--json"]).output
    for phrase in phrases:
        assert phrase not in console.lower()
        assert phrase not in payload.lower()


def _declare_sections(storyctl_dir: types.SimpleNamespace, sections: object) -> None:
    (storyctl_dir.repo_root / "wfctl.json").write_text(
        json.dumps({"change_sections": sections})
    )


def _write_template(storyctl_dir: types.SimpleNamespace, text: str) -> None:
    path = storyctl_dir.repo_root / ".github" / "pull_request_template.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_check_config_reports_a_listed_section_the_template_lacks(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A template with no such heading produces a PR that can never pass
    `check-body`, and the author editing `wfctl.json` is the one person placed
    to hear about it before opening one."""
    _declare_sections(storyctl_dir, ["Needs a spec?"])
    _write_template(storyctl_dir, "## Summary\n")
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert (
        "wfctl.json: 'change_sections' lists \"Needs a spec?\", which "
        ".github/pull_request_template.md doesn't have"
    ) in " ".join(result.output.split())


def test_check_config_reports_a_malformed_change_sections(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    _declare_sections(storyctl_dir, "x")
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert "'change_sections' must be a list of section headings" in " ".join(
        result.output.split()
    )


def test_check_config_reports_listed_sections_with_no_template(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    _declare_sections(storyctl_dir, ["Needs a spec?"])
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 1
    assert "'change_sections' lists sections, but no PR template was found" in " ".join(
        result.output.split()
    )


def test_check_config_adds_no_line_when_every_template_has_the_section(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The success output of a repository that opted in is the one it printed
    before, so a clean run has nothing new to read."""
    _declare_sections(storyctl_dir, ["Needs a spec?"])
    _write_template(storyctl_dir, "## Needs a spec?\n<!-- why -->\n")
    result = runner.invoke(app, ["check", "config"])
    assert result.exit_code == 0
    assert "change_sections" not in result.output
    assert "Needs a spec?" not in result.output


# --- `--session` (#432) ---


def _fail_if_tracker_called(monkeypatch) -> None:
    from wfctl.tracker import _tracker

    def refuse(*args, **kwargs):
        raise AssertionError("status reached the tracker")

    monkeypatch.setattr(wfctl.tracker, "read_text", refuse)
    monkeypatch.setattr(_tracker, "run_verb", refuse)


def _state_snapshot(storyctl_dir: types.SimpleNamespace) -> dict:
    return {
        p.relative_to(storyctl_dir.agent_dir): p.read_bytes()
        for p in storyctl_dir.agent_dir.rglob("*") if p.is_file()
    }


def test_plain_status_makes_no_tracker_call_and_writes_nothing(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`status` runs on every pipeline step and in the supervisory screen, so a
    tracker call there would add network time to every command that reads it
    (`432-session-report-is-a-status-flag`)."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    _fail_if_tracker_called(monkeypatch)
    before = _state_snapshot(storyctl_dir)
    for argv in (["status"], ["status", "--json"]):
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
    assert _state_snapshot(storyctl_dir) == before


def test_session_json_adds_its_own_keys_and_keeps_every_status_key(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A consumer of `status --json` reads the session JSON without change, so
    the session keys only add to that payload (`contracts/cli.md`)."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    plain = json.loads(runner.invoke(app, ["status", "--json"]).output)
    session = json.loads(runner.invoke(app, ["status", "--session", "--json"]).output)
    assert set(plain) <= set(session)
    assert set(session) - set(plain) == {
        "last_stop", "handoff", "commits_ahead", "commits", "uncommitted",
        "accepted_records", "applying_records", "issue_view", "parent", "change",
        "tracker_status", "change_state", "notices", "start", "scope", "spec_store",
    }


def test_session_json_carries_the_start_route_with_every_field(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C10. A missing key reads the same as a wfctl too old to say, so every
    route carries every field, and the check route's are null or empty on the
    others."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    start = json.loads(runner.invoke(app, ["status", "--session", "--json"]).output)["start"]

    assert set(start) == {
        "route", "reason", "next_command", "stale_since", "window_since", "window_scope",
        "window_commits", "window_commit_total", "window_actions", "window_action_total",
        "window_complete", "window_merged", "push_state",
    }
    # This repo has no tracker, so the issue read has no answer, and no handoff.
    assert start["route"] == "ask"
    assert start["next_command"]
    unset = {k: v for k, v in start.items() if k not in ("route", "reason", "next_command")}
    assert not any(unset.values()), unset


def test_the_console_start_line_names_the_same_command_as_the_json(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The console builds its report from a smaller payload than the JSON does.
    A key left out of it would print a start route with no command to take."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    (storyctl_dir.agent_dir / "session-summary.md").write_text("# Handoff\n\nRun the suite.\n")
    start = json.loads(runner.invoke(app, ["status", "--session", "--json"]).output)["start"]

    out = runner.invoke(app, ["status", "--session"]).output

    assert start["route"] == "handoff"
    assert (
        "Start: from the handoff · quote its first action, or take "
        f"{start['next_command']} if it names none"
    ) in out


def test_session_counts_the_records_arch_context_prints(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both readers go through `records_for_branch`, so their counts agree by
    construction, but only while `default_readers` passes the real branch. A
    fake reader can't show that, so this runs both commands on one spec folder
    and compares what each says (FR-010)."""
    arch = storyctl_dir.repo_root / "docs" / "architecture"
    (arch / "domain").mkdir(parents=True)
    (arch / "domain" / "wfctl.md").write_text(
        "# wfctl\n\nState: accepted\nContexts: install-and-drift, session-continuity\n\n## Body\n"
    )
    for slug, governs in (("a", ""), ("b", "install-and-drift"), ("c", "session-continuity"),
                          ("d", "session-continuity")):
        line = f"governs: {governs}\n" if governs else ""
        (arch / f"{slug}.md").write_text(
            f"---\nstatus: accepted\n{line}---\n\n# {slug}\n\n## Decision\n\nRule {slug}.\n"
        )
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(arch))
    (storyctl_dir.spec_dir / "design.md").write_text("# t\n\nContexts: install-and-drift\n\n## x\n")
    assert runner.invoke(app, ["start"]).exit_code == 0

    session = json.loads(runner.invoke(app, ["status", "--session", "--json"]).output)
    printed = runner.invoke(app, ["arch", "context"]).output

    shown = [slug for slug in "abcd" if f"\n{slug}\n" in printed]
    footer = re.search(r"^(\d+) accepted records? governs? only other contexts", printed, re.M)
    assert footer is not None, printed
    left_out = int(footer.group(1))
    assert shown == ["a", "b"]
    assert session["applying_records"] == len(shown)
    assert session["accepted_records"] == len(shown) + left_out


def test_session_writes_nothing_to_the_state_dir(storyctl_dir: types.SimpleNamespace) -> None:
    """The report has to be re-readable mid-session without claiming the branch
    again, which is why it's a `status` flag and not part of `start`."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    before = _state_snapshot(storyctl_dir)
    result = runner.invoke(app, ["status", "--session"])
    assert result.exit_code == 0, result.output
    assert "Session: " in result.output and "Handoff" in result.output
    assert _state_snapshot(storyctl_dir) == before


def test_session_leaves_out_the_notices_about_who_decides(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The two notices are for a person glancing at `status`. The session report
    is read by an agent at every session start, whose skill already carries the
    rule, so they cost tokens and say nothing new there."""
    assert runner.invoke(app, ["start"]).exit_code == 0
    plain = runner.invoke(app, ["status"]).output
    session = runner.invoke(app, ["status", "--session"]).output
    assert "will never merge" in plain and "your agent decides" in plain
    assert "will never merge" not in session
    assert "your agent decides" not in session


def _step_events(storyctl_dir: types.SimpleNamespace) -> list[dict]:
    lines = (storyctl_dir.agent_dir / "events.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e["event"] in ("start", "resume")]


def test_start_and_resume_record_the_task_counts(storyctl_dir: types.SimpleNamespace) -> None:
    """`wfctl measure` can't rebuild them later, since the records don't keep
    `tasks.md` as it stood at each event (`step-events-carry-task-counts`)."""
    storyctl_dir.make_spec_artifact("tasks", content="- [x] T001 a\n- [ ] T002 b\n")
    assert runner.invoke(app, ["start"]).exit_code == 0
    assert runner.invoke(app, ["resume"]).exit_code == 0

    found = _step_events(storyctl_dir)
    assert [e["event"] for e in found] == ["start", "resume"]
    assert [(e["tasks_total"], e["tasks_incomplete"]) for e in found] == [(2, 1), (2, 1)]


def test_a_box_the_completion_record_covers_is_not_an_incomplete_task(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A finished `implement` can leave a box unticked on purpose. Counting it
    would label the calls after a review as new build work."""
    tasks = "- [x] T001 a\n- [ ] T002 deferred\n"
    storyctl_dir.make_spec_artifact("tasks", content=tasks)
    record = storyctl_dir.spec_dir / _completion.RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(_completion.render(tasks, date(2026, 12, 14)))
    assert runner.invoke(app, ["start"]).exit_code == 0

    (found,) = _step_events(storyctl_dir)
    assert (found["tasks_total"], found["tasks_incomplete"]) == (2, 0)
