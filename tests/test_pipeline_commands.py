"""The step table agrees with the commands wfctl ships.

`_pipeline` maps each step to the slash command that advances it, and `wfctl next`
prints that command as the first thing a session reads. Nothing verified the
command existed until this file: a wrong name is indistinguishable from a right
one until someone runs it, which is how #23 went a week unnoticed.
"""
import json
import subprocess
import types
from datetime import date
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import (
    BRANCH_ID,
    ACCEPTABLE_RECORD,
    CLEAN_PLAN,
    CLEAN_SPEC,
    SPEC_SECTIONS,
    structured,
    write_design_record,
    write_plan_review,
)
import wfctl.core
from wfctl import _completion, _verify
from wfctl.cli import app
from wfctl._pipeline import (
    STORY_COMPLETE_CONSOLE,
    STORY_COMPLETE_FILE,
    _LOOSE_COMMANDS,
    _STEP_NAMES,
    _STEPS,
    _current_step_name,
    _infer_steps,
    next_step_content,
)
from wfctl._evidence import blocks
from wfctl.evidence import review_folders

runner = CliRunner()

# Resolved the way `_bundle` resolves it — `files("wfctl")`, not a second
# mechanism that agrees with it only by coincidence — but called here rather than
# read from `install.BUNDLE_ROOT`, which conftest's autouse `bundle` fixture
# repoints at a temporary tree holding one fake command. Reading the real shipped
# tree is this file's whole purpose, so it is that fixture's one exception.
_COMMANDS = Path(str(files("wfctl"))) / "agents" / "commands"

# The pipeline as it must remain. Spelled out rather than derived from the table
# under test — an expectation that reads its subject proves only that the subject
# is self-consistent. Order is part of it: `_STEP_NAMES` is the sequence the
# pipeline advances through, so a reordered table reroutes the workflow.
_EXPECTED_STEPS = [
    ("brainstorm", "/speckit.brainstorm", True),
    ("specify",    "/speckit.specify",    True),
    ("clarify",    "/speckit.clarify",    True),
    ("plan",       "/speckit.plan",       True),
    ("tasks",      "/speckit.tasks",      False),
    ("analyze",    "/speckit.analyze",    True),
    ("decompose",  "/speckit.decompose",  True),
    ("implement",  "/speckit.implement",  True),
    ("review",     "/fanning-out-code-review", True),
    ("pre-open",   "/pre-open",           True),
]


def _shipped() -> set[str]:
    return {p.stem for p in _COMMANDS.glob("*.md")}


def _shipped_with_plan_renamed() -> set[str]:
    """The #23 shape: a command file renamed out from under the table."""
    return (_shipped() - {"speckit.plan"}) | {"plan"}


def _named_commands() -> dict[str, str]:
    """Label → command, for every slash command wfctl emits.

    Not just the step table. `/end-session` is named only in `cli`'s completion
    messages, so a check that walked `_STEPS` alone would pass while the last
    instruction a session receives pointed at nothing.

    Not just the rows either. A built-in pass's command is `next_command`
    whenever the pass is outstanding, and `/plan-review` is the first pass
    command that is not its step's own. A walk over the rows alone passed while
    `wfctl status` sent every finished plan to a command that shipped nothing.
    A pass a person performs has no command, and is skipped.
    """
    named = {step: row.command for step, row in _STEPS.items()}
    named.update({
        f"{step}.{sub.name}": sub.command
        for step, row in _STEPS.items()
        for sub in row.sub_steps
        if sub.command is not None
    })
    named.update({f"story complete → {cmd}": cmd for cmd in _LOOSE_COMMANDS})
    return named


def _unresolved(shipped: set[str]) -> dict[str, str]:
    """Label → command, for every command absent from `shipped`.

    Takes the shipped names rather than globbing for them, so the failure cases
    below are ordinary values instead of filesystem states — no renaming tracked
    files and restoring them, which leaves the repo broken if a run is cut short.

    One-directional on purpose: shipped commands that nothing names are not
    drift. `speckit.checklist`, `speckit.brief` and `speckit.orchestrate` are
    commands the pipeline never advances to, and reporting them would be noise
    forever.
    """
    return {
        label: cmd
        for label, cmd in _named_commands().items()
        if cmd.removeprefix("/") not in shipped
    }


def _report(missing: dict[str, str], shipped: set[str]) -> str:
    """Both sides of the disagreement, so the reader can see which one moved.

    No candidate is nominated. Every command shares the `speckit.` prefix, which
    dominates similarity scoring and makes an automatic guess least reliable for
    exactly the prefix-added and prefix-dropped renames this file exists to
    catch. Showing both lists costs two lines and cannot be wrong.
    """
    return (
        f"commands wfctl names with no shipped file: {missing}\n"
        f"shipped commands: {sorted(shipped)}"
    )


def test_step_table_resolves_in_order() -> None:
    """Every step yields its command and auto flag, in pipeline order."""
    assert [(n, *next_step_content(n)) for n in _STEP_NAMES] == _EXPECTED_STEPS


def test_plan_carries_the_plan_review_pass_and_tasks_waits_for_review() -> None:
    """FR-001 and FR-003, as the table states them (research R4).

    The pass is built in, so no repository declares it. It is automatic since
    #946, because a review edits no plan, and its reader holds only the open
    BLOCKER reading for a person, so a revision does not run with nobody
    there. `tasks` requires review so that the stop after a clean review is
    in the payload rather than in a skill's memory. That value flipped back to
    `automatic` lets an attended run walk from a finished review into `tasks`,
    and no run shows it until a person finds tasks built over a plan they
    meant to read first.
    """
    passes = {sub.name: sub for sub in _STEPS["plan"].sub_steps}

    assert list(passes) == ["plan-review"]
    assert passes["plan-review"].command == "/plan-review"
    assert passes["plan-review"].on_finish == "automatic"
    assert _STEPS["tasks"].on_finish == "review_required"


def test_review_carries_the_full_verify_pass_and_runs_it_unattended() -> None:
    """#935. The pass's command has to be a shipped slash command, since an
    unattended loop emits it as `EXECUTE_COMMAND`, and automatic, so one full
    run before the PR doesn't stop a run that nobody is watching."""
    passes = {sub.name: sub for sub in _STEPS["review"].sub_steps}

    assert list(passes) == ["full-verify"]
    assert passes["full-verify"].command == "/full-verify"
    assert passes["full-verify"].on_finish == "automatic"


def test_an_undefined_step_yields_an_empty_command() -> None:
    """`next_cmd` treats an empty command as a finished pipeline.

    So an unknown step must come back empty rather than raise: "complete" is not
    a table entry, and it is the value `_current_step_name` returns for a story
    with nothing left to do.
    """
    assert next_step_content("complete") == ("", False)
    assert next_step_content("no-such-step") == ("", False)


def test_every_step_command_ships_in_the_bundle() -> None:
    shipped = _shipped()
    missing = _unresolved(shipped)
    assert not missing, _report(missing, shipped)


def test_a_renamed_command_is_caught() -> None:
    assert _unresolved(_shipped_with_plan_renamed()) == {"plan": "/speckit.plan"}


def test_an_empty_command_set_fails_rather_than_passing_vacuously() -> None:
    """A bundle with no commands cannot satisfy the table.

    Guards the partial-install case, and the check itself: an implementation that
    silently produced an empty comparison would pass every other test here.
    """
    assert _unresolved(set()) == _named_commands()


def test_commands_no_step_names_are_not_reported() -> None:
    """Shipped commands outside the pipeline are not drift, in either direction."""
    shipped = _shipped()
    assert "speckit.checklist" in shipped, "precondition: a non-step command ships"
    assert not _unresolved(shipped)


def test_end_session_is_covered_by_the_drift_check() -> None:
    """`/end-session` is named by no step, so only the loose inventory reaches it."""
    assert _unresolved(_shipped() - {"end-session"}) == {
        "story complete → /end-session": "/end-session"
    }


def test_a_finished_pipeline_prints_the_checked_completion_messages(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """`cli` emits the constants the drift check guards — not its own literals.

    Asserting the constants contain `/end-session` proves nothing on its own:
    `cli` could inline the literal again and every other test here would still
    pass, which is exactly the drift this file exists to catch. So drive the real
    command to a finished pipeline and compare its output against the constants.
    """
    for step in ("brainstorm", "plan", "analyze", "decompose"):
        storyctl_dir.make_spec_artifact(step)
    # A spec that reads as clarified: the section clarify writes, no open markers.
    storyctl_dir.make_spec_artifact("specify", structured("# Spec\n\n## Clarifications\n\nnone\n"))
    storyctl_dir.make_spec_artifact("tasks", "- [x] T001 done\n")
    # And a reviewed plan, since an unreviewed one appends a warning to the file.
    write_plan_review(storyctl_dir.spec_dir)
    storyctl_dir.pre_opened()

    result = runner.invoke(app, ["next"])

    assert result.exit_code == 0
    assert STORY_COMPLETE_CONSOLE in result.output
    assert (storyctl_dir.agent_dir / "next-step.md").read_text() == STORY_COMPLETE_FILE


def test_the_failure_report_carries_both_sides() -> None:
    shipped = _shipped_with_plan_renamed()
    report = _report(_unresolved(shipped), shipped)
    assert "/speckit.plan" in report, "names the entry that failed to resolve"
    assert "'plan'" in report, "shows the new name, so a rename is visible as one"


# --- the design-step advance check --------------------------------------------
#
# `storyctl_dir` is a real git repo, which this check needs: "was the arch root
# touched by this change?" is a git question, and the answer is what separates a
# record written for this feature from one written last year.


def _arch_root(storyctl_dir: types.SimpleNamespace, monkeypatch) -> Path:
    root = storyctl_dir.repo_root / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    return root


def test_advancing_past_design_needs_an_answer(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The gate: a design step that drew a boundary and recorded nothing.

    0 of 11 designs carried the Boundaries and Ownership section the skill
    mandates, which is the evidence this check exists on — the question was not
    refused, it went unanswered.

    Reported through the payload rather than as a refusal beside it. The old
    shape exited 1 from `next` while `status` went on naming the command that
    had just been refused; `status` is where a reader looks, so that is where
    the reason has to be.
    """
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    assert runner.invoke(app, ["next"]).exit_code == 0
    out = runner.invoke(app, ["status"]).output
    assert "brainstorm   ▶" in out
    assert "no architecture record" in out
    # Both remedies, because both are legitimate: a record for a change that
    # draws a boundary, `arch none` for one that does not. A gate naming only
    # one turns the excluded changes into records that say nothing.
    assert "docs/architecture/" in out
    assert 'wfctl arch none --reason "<why>"' in out
    # The record branch names a directory, not a filename. `<slug>.md` was
    # printed literally and the gate counts untracked files, so writing a file
    # of that exact name cleared it — no command, no commit, no record.
    assert "<slug>" not in out
    # The step, not a remedy. Both answers clear this gate and only one of them
    # is a command, so a `next_command` naming a remedy names the cheaper answer
    # and hides the other — and the string it would name carries a `<why>`
    # placeholder a reader can paste straight back.
    assert "next: /speckit.brainstorm" in out


def test_a_record_written_for_this_change_advances(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """A record in the working tree is the answer, whatever its status — a
    proposed record still means the question was put."""
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    root.mkdir(parents=True)
    (root / "layer-model.md").write_text(ACCEPTABLE_RECORD)
    write_design_record(root)

    # `exit_code == 0` alone is not the assertion. Since the gate reports
    # through the payload rather than by refusing, every `next` exits 0 —
    # inverting `design_block` to always block leaves that check passing. The
    # step's own state is what moved.
    assert "brainstorm   ●" in runner.invoke(app, ["status"]).output
    assert "no architecture record" not in runner.invoke(app, ["status"]).output


def test_a_level_3_record_alone_does_not_answer_the_boundary_question(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`design/` sits under the arch root, and "was the root touched?" is a
    recursive question in git. So a feature that moves a boundary and writes
    only a level-3 record — which governs one feature and is barred from drawing
    a boundary at all — would satisfy a gate asking who owns the truth. #121
    item 3 makes every such record land in the branch diff, so without this the
    gate would be permanently answered for any feature that writes one."""
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    (root / "design").mkdir(parents=True)
    (root / "design" / "122-a-choice.md").write_text("---\nstatus: proposed\n---\n\n# x\n")

    out = runner.invoke(app, ["status"]).output

    assert "brainstorm   ▶" in out
    assert "no architecture record" in out


def test_a_domain_model_alone_does_not_answer_the_boundary_question(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`model-the-domain` writes its document at level 2, beside the records and
    during the very pass this gate reads. Left out of `non_record_subtrees`, a
    modeling round that wrote a glossary and drew nothing would clear a gate
    whose only question is whether the boundary was put — the answer is the
    record or `wfctl arch none`, never the description (#464)."""
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    (root / "domain").mkdir(parents=True)
    (root / "domain" / "ledger.md").write_text("# Ledger domain model\n")

    out = runner.invoke(app, ["status"]).output

    assert "brainstorm   ▶" in out
    assert "no architecture record" in out


def test_a_claimed_pass_does_not_answer_the_boundary_question(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """SC-006, the wrong answer that looks like success: a pass exception sits
    in the same `exceptions/` folder as the boundary exception, so a reader that
    took any file there as the boundary answer would read the gate cleared with
    nobody having drawn one. Only `boundary.md` answers it."""
    import json as _json

    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    (storyctl_dir.repo_root / "wfctl.json").write_text(_json.dumps(
        {"steps": {"brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}]}}
    ))

    runner.invoke(app, ["step", "none", "brainstorm.ui-design", "--reason", "backend-only"])

    out = runner.invoke(app, ["status"]).output
    assert "brainstorm   ▶" in out
    assert "no architecture record" in out


def test_a_declaration_advances(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`arch none` is the whole escape hatch. Without it the check has no
    answer for a change that genuinely draws no boundary, and the only way past
    would be to write a record that says nothing."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    declared = runner.invoke(app, ["arch", "none", "--reason", "copy edit, no new state"])
    assert declared.exit_code == 0
    assert declared.output == (
        '✓ Recorded: no boundary changed — "copy edit, no new state"\n'
        "  Put the reason in the PR body.\n"
    )

    assert "no architecture record" not in runner.invoke(app, ["status"]).output


def test_the_exception_lands_in_the_spec_folder_not_the_architecture_folder(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The architecture folder changes only when the architecture does
    (`design-exceptions-live-with-specs`). A file there for every branch that
    drew nothing was 15 commits of noise in a folder a reader goes to for
    decisions, so the exception now sits beside the branch's other specs.
    """
    import subprocess

    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    runner.invoke(app, ["arch", "none", "--reason", "copy edit, no new state"])

    written = storyctl_dir.spec_dir / "exceptions" / "boundary.md"
    assert written.read_text() == "# No new boundary\n\ncopy edit, no new state\n"
    assert not root.exists()
    tracked = subprocess.run(
        # -uall: the default collapses an untracked tree to `?? docs/`, which
        # would hide a file written anywhere under it.
        ["git", "-C", str(storyctl_dir.repo_root), "status", "--porcelain", "-uall"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert "docs/" not in tracked


def test_arch_none_creates_the_spec_folder_when_there_is_none(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """Scenario 1.2. `arch none` is often the first thing a branch writes, so
    it creates the spec folder rather than refusing (FR-003).

    Brainstorm stays current, since a spec folder holding only `exceptions/` is
    not a design. Its state moves from `pending` to `in_progress`, because once
    the folder exists brainstorm reads its own state as `done` and rolls up
    behind the `design-doc` pass. That move is expected, and pinned so a later
    change to it is a decision rather than a surprise.
    """
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.spec_dir.rmdir()

    before = json.loads(runner.invoke(app, ["status", "--json"]).output)
    result = runner.invoke(app, ["arch", "none", "--reason", "copy edit"])
    after = json.loads(runner.invoke(app, ["status", "--json"]).output)

    assert result.exit_code == 0
    assert (storyctl_dir.spec_dir / "exceptions" / "boundary.md").is_file()
    states = {s["name"]: s["state"] for s in before["steps"]}
    assert states["brainstorm"] == "pending"
    assert after["current"] == "brainstorm"
    assert {s["name"]: s["state"] for s in after["steps"]}["brainstorm"] == "in_progress"


def test_a_second_arch_none_replaces_the_first_reason(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """Scenario 1.3. One change makes one boundary answer, so a branch that
    runs `arch none` twice has changed its mind rather than answered twice.
    """
    _arch_root(storyctl_dir, monkeypatch)

    runner.invoke(app, ["arch", "none", "--reason", "first reason"])
    runner.invoke(app, ["arch", "none", "--reason", "second reason"])

    body = (storyctl_dir.spec_dir / "exceptions" / "boundary.md").read_text()
    assert "second reason" in body
    assert "first reason" not in body


def test_an_exception_answers_the_gate_without_asking_git(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The exception is read before git is asked whether a record was touched
    (research R3). It is an answer that doesn't depend on git, so the gate
    reads it with one file read and no subprocess, and a git that can't answer
    has no say in it.
    """
    from wfctl.core import _paths

    def git_must_not_be_asked(*args: object, **kwargs: object) -> bool | None:
        raise AssertionError("the gate asked git after finding the exception")

    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["arch", "none", "--reason", "copy edit"])
    # `_evidence` reads this through `wfctl.core`, which caches a name the first
    # time it's read, so a patch on `_paths` alone misses it. `_paths` calls it
    # internally too, so both get patched. The package goes first: patched
    # second, monkeypatch would read the fake through it and restore that.
    monkeypatch.setattr(wfctl.core, "touched_on_this_branch", git_must_not_be_asked)
    monkeypatch.setattr(_paths, "touched_on_this_branch", git_must_not_be_asked)

    from wfctl._evidence import _architecture_answered

    assert _architecture_answered(storyctl_dir.spec_dir, storyctl_dir.repo_root) is None


def test_an_old_declaration_does_not_answer_the_gate(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """SC-003's first deliberate change, scenario 4.2. An older wfctl still
    writes `declarations/<branch>.md` under the arch root. That folder is now
    excluded like `scans/`, so an old declaration doesn't release the gate and
    the branch has to answer in its spec folder (FR-007).
    """
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    (root / "declarations").mkdir(parents=True)
    (root / "declarations" / "418-storyctl.md").write_text("# No new boundary\n\nold\n")

    out = runner.invoke(app, ["status"]).output

    assert "brainstorm   ▶" in out
    assert "no architecture record" in out


def test_a_feature_with_no_design_step_is_not_gated(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """Not every change needs a design. `design-levels` excludes a change that
    moves no boundary, and a pipeline that never reached design has nothing to advance
    past — gating it would demand a record for work no boundary question was
    ever asked about."""
    _arch_root(storyctl_dir, monkeypatch)

    # Asserted on the step, not the exit code: `next` exits 0 for a blocked step
    # too now, so an exit-code check here passes whatever the gate decides.
    # `–` is `skipped` — no design was drawn, so there is nothing to gate.
    out = runner.invoke(app, ["status"]).output
    assert "no architecture record" not in out
    assert runner.invoke(app, ["next"]).exit_code == 0


def test_the_gate_is_one_transition_not_the_rest_of_the_pipeline(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """Held up through plan and tasks, the gate refuses work that already
    answered by moving on — and there is no `arch none` for a feature that is
    three steps past the question. Eight existing `next` tests failed on the
    wide version, which is the blast radius in miniature."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    storyctl_dir.make_spec_artifact("specify", structured("# Spec\n\n## Clarifications\n\nnone\n"))

    result = runner.invoke(app, ["next"])

    assert result.exit_code == 0
    assert "/speckit.plan" in result.output
    # The gate is past, not merely quiet. Without this the test passes with
    # `design_block` inverted to always block, because the reason would land on
    # `brainstorm` while `next` still routed to plan.
    assert "no architecture record" not in runner.invoke(app, ["status"]).output


def test_resume_is_gated_too(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`speckit-orchestrate` advances the pipeline with `wfctl resume`, not
    `wfctl next` — so a gate wired only into `next` is walked past by the one
    path that actually runs. Both write `next-step.md`; both are the advance."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["start"])

    assert runner.invoke(app, ["resume"]).exit_code == 0
    assert "no architecture record" in runner.invoke(app, ["status"]).output
    # The file an agent reads carries the reason, not just the command. Without
    # it this said "run this to continue" over a blocked step, and the only view
    # that explained why was the one an agent does not read.
    written = (storyctl_dir.agent_dir / "next-step.md").read_text()
    assert written.startswith("Next step: /speckit.brainstorm")
    assert "why: no architecture record for this change" in written

    runner.invoke(app, ["arch", "none", "--reason", "no new state"])
    runner.invoke(app, ["resume"])
    assert "no architecture record" not in runner.invoke(app, ["status"]).output


def test_resume_reports_the_auto_flag_of_the_step_it_resumed_to(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`resume` re-sourced `auto` from the report; nothing covered its output.

    Every `auto: true/false` assertion in the suite targeted `wfctl next`, so
    `resume` could have written the wrong flag — or stopped writing one — with
    the suite green. Both values, because a flag hardcoded either way passes a
    test that only checks the other.

    An empty feature is `brainstorm`, and it advances: what the flag governs is
    entering the design step, whose output lands in the working tree. The pause
    that matters sits one step later and belongs to `design_gate` rather than to
    the table — `test_resume_is_gated_too` is where that half is pinned.

    Since #325 the false half comes from that gate rather than from the table.
    No step is `review_required` any more, so a run only reports `auto: false`
    when the current step is blocked — and this test is now one of the places
    that would notice if `next_step_content`'s guard above the table lookup ever
    stopped firing.
    """
    _arch_root(storyctl_dir, monkeypatch)
    runner.invoke(app, ["start"])

    advances = runner.invoke(app, ["resume"])

    assert "step: brainstorm" in advances.output
    assert "auto: true" in advances.output

    # A design step with no record behind it. Until #325 this half used a marked
    # spec, because `clarify` was then the earliest step the table flagged
    # `False`; the flip left no step that does, so the only remaining source of
    # `auto: false` is a blocked one — which is the property #325 rests on rather
    # than a workaround for having removed the old source.
    storyctl_dir.make_spec_artifact("brainstorm")

    stops = runner.invoke(app, ["resume"])

    assert "/speckit.brainstorm" in stops.output
    assert "auto: false" in stops.output
    assert "auto: false" in (storyctl_dir.agent_dir / "next-step.md").read_text()


def test_an_out_of_tree_arch_root_does_not_stop_arch_none(
    storyctl_dir: types.SimpleNamespace, monkeypatch, tmp_path_factory
) -> None:
    """`arch none` used to refuse when the arch root sat outside the working
    tree, since its file would never reach the diff. The exception now goes to
    the spec folder, which is never in the diff either, and the reviewer reads
    the PR body instead, so where the arch root lives no longer matters.
    """
    outside = tmp_path_factory.mktemp("outside-the-repo")
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(outside))
    storyctl_dir.make_spec_artifact("brainstorm")

    result = runner.invoke(app, ["arch", "none", "--reason", "copy edit"])

    assert result.exit_code == 0
    assert (storyctl_dir.spec_dir / "exceptions" / "boundary.md").is_file()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("reason", ["   ", "<why>"])
def test_an_empty_or_placeholder_reason_writes_nothing(
    storyctl_dir: types.SimpleNamespace, monkeypatch, reason: str
) -> None:
    """Scenario 1.4. An empty claim is the silent omission the check exists to
    stop, and a pasted `<why>` is the same thing with characters in it. Both
    refuse before the spec folder is touched, so no half-made answer is left
    for the gate to read."""
    _arch_root(storyctl_dir, monkeypatch)

    assert runner.invoke(app, ["arch", "none", "--reason", reason]).exit_code == 1
    assert not (storyctl_dir.spec_dir / "exceptions").exists()


def test_a_bracketed_root_reaches_the_reader(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`[wip]` is a legal directory name that rich reads as a style tag: a
    message naming it printed `docs//architecture/`, a path that does not
    exist, and `[/y]` raised MarkupError so the message never printed at all.

    Asserted against `arch context` because that is now the shortest path to an
    interpolated location. The escaping lives in `_arch_location`, which every
    caller shares — one caller forgetting is the silent failure it exists to
    prevent, so any one of them covers it."""
    root = storyctl_dir.repo_root / "docs" / "[wip]" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))

    result = runner.invoke(app, ["arch", "context"])

    assert result.exit_code == 0
    assert "docs/[wip]/architecture/" in result.output


def test_a_refused_resume_does_not_advance_state(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The event log advanced and `next-step.md` stayed stale, so the two
    disagreed about where the session was — after a command that reported
    failure.

    They cannot disagree any more, because neither is written past a refusal
    that no longer happens: `resume` re-infers, finds the design step unfinished
    and writes that. The assertion is the agreement rather than the absence —
    a blocked design step resumes to itself, and the file an agent reads names
    the step `status` prints."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["start"])

    assert runner.invoke(app, ["resume"]).exit_code == 0

    assert (storyctl_dir.agent_dir / "next-step.md").read_text().startswith(
        "Next step: /speckit.brainstorm"
    )
    assert "brainstorm   ▶" in runner.invoke(app, ["status"]).output


# --- the implement arm, once a definition of done exists (#69) ----------------
#
# Before #69 `implement` read complete from two artifacts the implementing agent
# writes: a sentinel file, or every checkbox ticked. These assert that a
# configured definition of done gets the last word over both.


def _implement_state(spec_dir: Path, repo_root: Path) -> tuple[str, str]:
    """Return (state, annotation) for the implement step."""
    step = next(s for s in _infer_steps(spec_dir, repo_root) if s.name == "implement")
    return step.state, step.annotation or ""


def _commit_all(root: Path, message: str = "c") -> None:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", message], check=True, capture_output=True
    )


@pytest.fixture
def gated(storyctl_dir: types.SimpleNamespace) -> types.SimpleNamespace:
    """A story whose tasks are all complete, in a repo with a definition of done.

    Every test below starts from the state that used to read `●` unconditionally.
    """
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n- [x] T002 done\n")
    ok = storyctl_dir.repo_root / "ok.py"
    ok.write_text("pass\n")
    storyctl_dir.command = ["python3", str(ok)]
    (storyctl_dir.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [storyctl_dir.command]})
    )
    _commit_all(storyctl_dir.repo_root, "definition of done")
    return storyctl_dir


def _record(d: types.SimpleNamespace, **over: object) -> dict:
    sha, dirty = _verify.code_identity(d.repo_root)
    rec = {
        "command": [d.command], "exit": 0, "failed": [],
        "sha": sha, "dirty": dirty, "inconclusive": False,
        "at": "2026-08-25T00:00:00Z",
    }
    rec.update(over)
    return rec


def test_no_definition_of_done_leaves_the_old_behaviour_untouched(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """SC-001. A repository that never adopts this sees no change at all."""
    storyctl_dir.stage_upstream_of("tasks")
    assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == "done"


def test_a_sentinel_alone_no_longer_reports_complete(
    gated: types.SimpleNamespace,
) -> None:
    """FR-005, and the defect in #69's title.

    The sentinel is written by the agent that did the work. With a definition of
    done configured it stops being sufficient on its own.
    """
    (gated.spec_dir / "checklists").mkdir(exist_ok=True)
    (gated.spec_dir / "checklists" / "implement-complete.md").write_text("done\n")
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "unverified" in annotation


def test_never_verified_reports_unverified(gated: types.SimpleNamespace) -> None:
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "run `wfctl verify`" in annotation


def test_a_passing_current_record_reports_complete(gated: types.SimpleNamespace) -> None:
    _verify.write_record(gated.agent_dir, _record(gated))
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "done"


def test_a_failed_run_names_the_failing_commands(gated: types.SimpleNamespace) -> None:
    """SC-006: which command failed, from `status` alone, without opening a file."""
    _verify.write_record(
        gated.agent_dir, _record(gated, exit=1, failed=[["uv", "run", "mypy", "wfctl/"]])
    )
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "failed" in annotation and "uv run mypy wfctl/" in annotation


def test_a_failed_command_with_a_quoted_argument_keeps_its_quotes_in_status(
    gated: types.SimpleNamespace,
) -> None:
    """`status` joined a failed command with plain spaces, so `["f.py", "a b"]`
    read as `f.py a b`, a different command from the one `wfctl verify` printed
    and logged."""
    _verify.write_record(
        gated.agent_dir, _record(gated, exit=1, failed=[["python3", "f.py", "a b"]])
    )
    _, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert "python3 f.py 'a b'" in annotation


def test_an_inconclusive_run_asks_for_a_rerun(gated: types.SimpleNamespace) -> None:
    _verify.write_record(gated.agent_dir, _record(gated, inconclusive=True))
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress" and "inconclusive" in annotation


def test_a_passing_record_with_open_checkboxes_stays_in_progress(
    gated: types.SimpleNamespace,
) -> None:
    """Verification is an additional condition, never a replacement.

    A green definition of done says the code is sound, not that the work is
    finished.
    """
    gated.make_spec_artifact("tasks", "- [x] T001 done\n- [ ] T002 not done\n")
    _verify.write_record(gated.agent_dir, _record(gated))
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "in_progress"


def test_a_record_with_no_tasks_file_still_reports_not_started(
    gated: types.SimpleNamespace,
) -> None:
    """A verdict about nothing does not begin the step."""
    (gated.spec_dir / "tasks.md").unlink()
    _verify.write_record(gated.agent_dir, _record(gated))
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "pending"


def test_status_never_runs_the_definition_of_done(gated: types.SimpleNamespace) -> None:
    """FR-009 and SC-002. Inferring the step must stay cheap enough for every
    session start; shelling out to a test suite there is not acceptable."""
    marker = gated.repo_root / "ran.txt"
    prog = gated.repo_root / "sentinel.py"
    prog.write_text(f"open({str(marker)!r}, 'w').write('1')\n")
    (gated.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [["python3", str(prog)]]})
    )
    _infer_steps(gated.spec_dir, gated.repo_root)
    assert not marker.exists()


def test_a_blocked_implement_routes_to_verification(gated: types.SimpleNamespace) -> None:
    """FR-008. Sending the user back to `/speckit.implement` here is advice that
    cannot work: every task is already ticked, so there is nothing to implement."""
    result = runner.invoke(app, ["next"])
    assert result.exit_code == 0
    assert "wfctl verify" in result.output
    assert (gated.agent_dir / "next-step.md").read_text().startswith("Next step: wfctl verify")


def test_a_blocked_implement_does_not_advance_unattended(
    gated: types.SimpleNamespace,
) -> None:
    """#148. `implement` advances without a prompt, so the halt is now carried by
    one `False` — the one `next_step_content` returns alongside `wfctl verify`.

    Before the flip both branches said `auto: false` and the route above was the
    only thing this state proved. Orchestration reads the flag, not the command:
    a `true` here would emit `EXECUTE_COMMAND` for a story whose definition of
    done has not passed.
    """
    runner.invoke(app, ["next"])
    assert "auto: false" in (gated.agent_dir / "next-step.md").read_text()


def test_open_tasks_still_route_to_the_step_command(gated: types.SimpleNamespace) -> None:
    """The work itself is what remains, so the step command is right.

    #148 added the flag assertion. Routing and advancing are two answers here,
    and the command alone pinned only the first: a `next_step_content` that
    returned the step command with a hardcoded `False` — implement never
    advancing unattended, the whole point of the flip undone — passed all 863
    tests. `test_step_table_resolves_in_order` does not reach this, because it
    calls `next_step_content` without a repo or a spec dir and so never enters
    the implement branch at all.
    """
    gated.make_spec_artifact("tasks", "- [ ] T001 not done\n")
    result = runner.invoke(app, ["next"])
    assert "/speckit.implement" in result.output
    assert "auto: true" in (gated.agent_dir / "next-step.md").read_text()


def test_the_sentinel_closes_the_tasks_even_with_a_box_left_open(
    gated: types.SimpleNamespace,
) -> None:
    """#262. `speckit-implement` writes the sentinel when it reaches step 9b,
    precisely for the story whose boxes were never a reliable signal — tasks
    executed outside the skill. So the sentinel beside an open box is the
    ordinary state, not a corrupt one.

    `_infer_steps` reads both routes and reports `in_progress`; the routing path
    read only the boxes, saw work left, and returned `auto: true` for a story
    whose definition of done has not passed. `state` is what the two disagreed
    about, so an assertion on it passes against the defect — the flag is the
    whole test.

    The record carries a copy holding T002 open, since #264 reads a record with
    no copy as closing the tasks only once every box is ticked.
    """
    gated.make_spec_artifact("tasks", "- [x] T001 done\n- [ ] T002 open\n")
    (gated.spec_dir / _completion.RECORD).write_text(
        _completion.render("- [x] T001 done\n- [ ] T002 open\n", date(2026, 10, 9))
    )
    result = runner.invoke(app, ["next"])
    assert "wfctl verify" in result.output
    assert "auto: false" in (gated.agent_dir / "next-step.md").read_text()


def test_a_task_added_after_completion_routes_to_implement_not_verification(
    gated: types.SimpleNamespace,
) -> None:
    """#264, FR-010 and SC-001. The record's copy holds T001 alone, so T002 is
    work the record never saw. Read by existence, the record closed the tasks
    and `next` sent the agent to `wfctl verify`, which can only report on the
    code already written.
    """
    gated.make_spec_artifact("tasks", "- [x] T001 done\n- [ ] T002 added later\n")
    (gated.spec_dir / _completion.RECORD).write_text(
        _completion.render("- [x] T001 done\n", date(2026, 10, 9))
    )
    result = runner.invoke(app, ["next"])
    assert "/speckit.implement" in result.output
    assert "wfctl verify" not in result.output


def test_a_verified_story_reports_complete_rather_than_a_next_step(
    gated: types.SimpleNamespace,
) -> None:
    _verify.write_record(gated.agent_dir, _record(gated))
    gated.pre_opened()
    result = runner.invoke(app, ["next"])
    assert STORY_COMPLETE_CONSOLE in result.output


# --- US2: a stale pass is not a pass -----------------------------------------

def test_a_moved_commit_makes_a_passing_record_stale(gated: types.SimpleNamespace) -> None:
    _verify.write_record(gated.agent_dir, _record(gated))
    (gated.repo_root / "later.py").write_text("pass\n")
    _commit_all(gated.repo_root, "later")
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "stale" in annotation and "HEAD is" in annotation


def test_an_uncommitted_edit_makes_a_passing_record_stale(
    gated: types.SimpleNamespace,
) -> None:
    """The commit did not move, and the code did.

    A sha-only record still matches here, which is why identity carries the tree
    state too — this is the row an agent spends most of its life in.
    """
    _verify.write_record(gated.agent_dir, _record(gated))
    (gated.repo_root / "ok.py").write_text("raise SystemExit(1)\n")
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "uncommitted changes" in annotation


def test_an_untracked_file_makes_a_passing_record_stale(
    gated: types.SimpleNamespace,
) -> None:
    """A new source file is untracked until it is added, so excluding untracked
    files would let never-verified code sit inside a green verdict."""
    _verify.write_record(gated.agent_dir, _record(gated))
    (gated.repo_root / "brand_new.py").write_text("def f(): ...\n")
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "in_progress"


def test_changing_the_definition_of_done_makes_a_passing_record_stale(
    gated: types.SimpleNamespace,
) -> None:
    """A pass under the old definition is not a pass under the new one.

    The record stores the commands it ran, not just the verdict, so this is
    detectable without re-running anything.
    """
    _verify.write_record(gated.agent_dir, _record(gated))
    (gated.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [gated.command, ["python3", "-c", "pass"]]})
    )
    _commit_all(gated.repo_root, "stricter definition")
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert "definition of done changed" in annotation


def test_a_reordered_definition_of_done_is_a_different_definition(
    gated: types.SimpleNamespace,
) -> None:
    """Comparison is exact, order included.

    Reordering does not change what gets checked, but a permissive comparison
    would have to justify each permission it grants — and every one of those is a
    way for a record to outlive the thing it described.
    """
    second = ["python3", "-c", "pass"]
    (gated.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [gated.command, second]})
    )
    _commit_all(gated.repo_root, "two commands")
    _verify.write_record(gated.agent_dir, _record(gated, command=[gated.command, second]))
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "done"

    (gated.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [second, gated.command]})
    )
    _commit_all(gated.repo_root, "same two, swapped")
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "in_progress"


def test_a_failure_on_a_moved_commit_reports_the_failure_not_the_staleness(
    gated: types.SimpleNamespace,
) -> None:
    """Branch order, pinned deliberately rather than left to the implementation.

    Both conditions hold. The user can act on the failure; the staleness is only
    reachable after fixing it, so naming staleness first would send them to
    re-run a definition of done that is going to fail again.
    """
    _verify.write_record(gated.agent_dir, _record(gated, exit=1, failed=[gated.command]))
    (gated.repo_root / "later.py").write_text("pass\n")
    _commit_all(gated.repo_root, "later")
    state, annotation = _implement_state(gated.spec_dir, gated.repo_root)
    assert state == "in_progress"
    assert annotation.count("failed") and "HEAD is" not in annotation


def test_a_fresh_checkout_of_a_verified_branch_reports_unverified(
    gated: types.SimpleNamespace, tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SC-005. The record is per-checkout and never committed, so a clone has none.

    That reads as 'nothing has been verified here', which is true: no definition
    of done has run on this machine against this tree.
    """
    _verify.write_record(gated.agent_dir, _record(gated))
    assert _implement_state(gated.spec_dir, gated.repo_root)[0] == "done"

    clone = tmp_path_factory.mktemp("clone") / "wfctl"
    subprocess.run(
        ["git", "clone", "-q", str(gated.repo_root), str(clone)],
        check=True, capture_output=True,
    )
    fresh_state = clone / ".agent-runs"
    fresh_state.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(fresh_state))
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(clone))

    state, annotation = _implement_state(gated.spec_dir, clone)
    assert state == "in_progress" and "unverified" in annotation


# --- wfctl step complete implement (#264) ------------------------------------
#
# The completion record now carries a copy of `tasks.md`, and the copy is only
# worth anything if it is taken at the moment the step finishes. So wfctl
# writes the record, and refuses wherever a record written then would say
# something false.


def _complete(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["step", "complete", *args])
    return result.exit_code, result.output


def test_step_complete_writes_the_record_with_a_copy_and_says_what_it_accepted(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-001 and Story 2 #1. The tally is printed so the agent sees how many
    incomplete tasks the record has just accepted as finished."""
    tasks = "- [x] T001 done\n- [ ] T002 done outside the skill\n"
    storyctl_dir.stage_upstream_of("tasks", tasks=tasks)

    code, output = _complete("implement")

    assert code == 0, output
    assert "Recorded implement complete, with a copy of tasks.md (2 tasks, 1 incomplete)" in output
    record = (storyctl_dir.spec_dir / _completion.RECORD).read_text()
    assert record.startswith("Implementation complete: ")
    assert _completion.copy_of(record) == tasks
    assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == "done"


def test_step_complete_refuses_any_step_but_implement(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-002 and Story 2 #3. No other step has a completion record, so a
    name that is not `implement` is a typo, and writing anything for it would
    leave a file no reader looks at."""
    storyctl_dir.stage_upstream_of("tasks")

    code, output = _complete("plan")

    assert code == 1
    assert "step complete records only implement, not plan" in output
    assert not (storyctl_dir.spec_dir / _completion.RECORD).exists()


def test_step_complete_refuses_a_branch_with_no_feature_directory(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """contracts/cli.md. There is no `tasks.md` to copy, and no directory to
    write the record into."""
    monkeypatch.setenv("WFCTL_BRANCH", "999-no-such-feature")

    code, output = _complete("implement")

    assert code == 1
    assert "No feature directory for this branch" in output


def test_step_complete_refuses_a_feature_with_no_tasks_file(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-003. A record with nothing to copy would read as a record with no
    copy, which is the shape this command exists to stop writing."""
    storyctl_dir.stage_upstream_of("decompose")

    code, output = _complete("implement")

    assert code == 1
    assert "No tasks.md in" in output and "nothing to record" in output
    assert not (storyctl_dir.spec_dir / _completion.RECORD).exists()


def test_step_complete_refuses_while_a_step_before_implement_is_current(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-003a and Story 2 #4. A record written now would copy every task as
    incomplete, so no task could ever count as new work, and with no
    definition of done the story would read complete with nothing built."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 not built\n")
    (storyctl_dir.spec_dir / "checklists" / "analysis-report.md").unlink()

    code, output = _complete("implement")

    assert code == 1
    assert "implement is not reached yet: analyze is the current step" in output
    assert not (storyctl_dir.spec_dir / _completion.RECORD).exists()


def test_step_complete_refuses_while_decompose_stands_in_front_of_implement(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The limit the spec's Edge Cases records. With no delivery plan and a
    task open, `decompose` is current, and the refusal names it so the agent
    knows which step to run first."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 not built\n")
    (storyctl_dir.spec_dir / "delivery.md").unlink()

    code, output = _complete("implement")

    assert code == 1
    assert "decompose is the current step" in output


def test_step_complete_runs_once_the_story_reads_complete(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-003a and Story 2 #5. With every box ticked and no definition of
    done, the pipeline has moved past `implement` before the agent reaches
    the step that finishes it. Refusing there would refuse every ordinary
    finish."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")

    code, output = _complete("implement")

    assert code == 0, output
    assert "(1 task, 0 incomplete)" in output
    assert (storyctl_dir.spec_dir / _completion.RECORD).is_file()


def test_a_second_step_complete_replaces_the_record_and_its_copy(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A story reopened by a new task is finished again by running the
    command again, and the record then covers the task list as it is now."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")
    assert _complete("implement")[0] == 0

    tasks = "- [x] T001 done\n- [x] T002 added and done\n"
    (storyctl_dir.spec_dir / "tasks.md").write_text(tasks)
    assert _complete("implement")[0] == 0

    record = (storyctl_dir.spec_dir / _completion.RECORD).read_text()
    assert _completion.copy_of(record) == tasks


# --- US3: projects without a definition of done are untouched ----------------

@pytest.mark.parametrize(
    "tasks, expected",
    [
        ("", "pending"),
        ("- [ ] T001 not done\n", "in_progress"),
        ("- [x] T001 done\n", "done"),
        ("- [x] T001 done\n- [ ] T002 not done\n", "in_progress"),
    ],
    ids=["no-tasks", "open-boxes", "all-ticked", "partly-ticked"],
)
def test_every_implement_state_is_unchanged_without_a_definition_of_done(
    storyctl_dir: types.SimpleNamespace, tasks: str, expected: str
) -> None:
    """SC-001. The degrade path, asserted across the whole arm rather than once.

    A repository that never adopts this must see the release it had before. One
    spot check would not catch a branch that changed only for, say, the sentinel
    route.
    """
    storyctl_dir.stage_upstream_of("tasks", tasks=tasks or "- [ ] x\n")
    if not tasks:
        (storyctl_dir.spec_dir / "tasks.md").unlink()
    else:
        (storyctl_dir.spec_dir / "tasks.md").write_text(tasks)
    assert not (storyctl_dir.repo_root / _verify.CONFIG_PATH).exists()
    assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == expected


def test_the_sentinel_route_still_works_without_a_definition_of_done(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The sentinel keeps its existing job: tasks run outside the skill.

    Verification is an AND on top, so removing this route would break every
    project that has not adopted the feature. Since #264 the record says T001
    was accepted open through its copy, which holds T001 incomplete.
    """
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 not done\n")
    (storyctl_dir.spec_dir / "checklists").mkdir(exist_ok=True)
    (storyctl_dir.spec_dir / _completion.RECORD).write_text(
        _completion.render("- [ ] T001 not done\n", date(2026, 10, 9))
    )
    assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == "done"


def test_a_record_with_no_copy_no_longer_closes_an_open_box(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """#264. A one-line record cannot say whether T001 was open when the step
    finished or was added since, so it closes the tasks only once every box is
    ticked. Every record written before the copy existed reads this way."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [ ] T001 not done\n")
    (storyctl_dir.spec_dir / "checklists").mkdir(exist_ok=True)
    (storyctl_dir.spec_dir / _completion.RECORD).write_text("done\n")
    assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == "in_progress"


def test_an_empty_verify_list_is_the_same_as_no_file(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Three spellings of 'not adopted' must be indistinguishable."""
    storyctl_dir.stage_upstream_of("tasks")
    for payload in ("{}", '{"verify": []}', '{"other": 1}'):
        (storyctl_dir.repo_root / _verify.CONFIG_PATH).write_text(payload)
        assert _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)[0] == "done"


def test_a_malformed_definition_of_done_blocks_rather_than_degrades(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The one case that must NOT degrade quietly.

    Silent degradation on a broken config is indistinguishable from the defect
    this feature removes: the step would read complete because the checker never
    ran.
    """
    storyctl_dir.stage_upstream_of("tasks")
    (storyctl_dir.repo_root / _verify.CONFIG_PATH).write_text('{"verify": ["pytest -q"]}')
    state, annotation = _implement_state(storyctl_dir.spec_dir, storyctl_dir.repo_root)
    assert state == "in_progress" and "malformed" in annotation


# --- what the four states draw (#74) ------------------------------------------
#
# `_infer_steps` carries names now; `cli._STATE_GLYPH` is the only place one
# becomes a symbol. These pin the rendered line for each state, so the encoding
# change is provably invisible to a human reading `wfctl status`.


def _status_lines(storyctl_dir: types.SimpleNamespace) -> list[str]:
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


def test_each_state_draws_the_symbol_it_drew_before_it_had_a_name(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Three of the four states in one render, asserted as literal lines.

    A spec with no design and no plan: brainstorm was passed by, specify and
    clarify are behind, plan is where the reader is sent. Byte-identical to the
    output before the state names existed — the renderer is the only thing that
    knows a glyph, and it knows the same ones.
    """
    storyctl_dir.make_spec_artifact("specify", content=CLEAN_SPEC)

    lines = _status_lines(storyctl_dir)
    assert "brainstorm   –" in lines          # skipped
    assert "specify      ●" in lines          # done
    assert "plan         ○  ← current" in lines  # pending, and the cursor
    assert "tasks        ○" in lines


def test_in_progress_draws_the_cursor_glyph(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The fourth state, which needs a spec that clarify has not finished with.

    Separate from the test above because no single feature directory reaches all
    four: `in_progress` is what a step in flight reads, and every step before it
    has to be behind the reader for it to be the one drawn.
    """
    storyctl_dir.make_spec_artifact("brainstorm")
    storyctl_dir.make_spec_artifact(
        "specify", content=structured("# Spec\n\n[NEEDS CLARIFICATION: which?]\n")
    )

    lines = _status_lines(storyctl_dir)
    assert "brainstorm   ●" in lines
    assert "clarify      ▶  ← current" in lines


def test_the_json_view_and_the_console_view_agree(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Asserting the two agree is the point of the flag, not a side check.

    A fact added to one branch and not the other is the drift `--json` exists to
    prevent: an agent reading the machine view and a human reading the block
    would be told different things about the same feature directory.
    """
    storyctl_dir.make_spec_artifact("specify", content=CLEAN_SPEC)
    storyctl_dir.make_spec_artifact("plan")
    storyctl_dir.make_spec_artifact("tasks", content="- [ ] T001 open\n")
    write_plan_review(storyctl_dir.spec_dir)

    result = runner.invoke(app, ["status", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    console = _status_lines(storyctl_dir)

    glyphs = {"done": "●", "in_progress": "▶", "pending": "○", "skipped": "–"}
    for step in payload["steps"]:
        expected = f"{step['name'].ljust(12)} {glyphs[step['state']]}"
        if step["annotation"]:
            expected += f"  {step['annotation']}"
        if step["is_current"]:
            expected += "  ← current"
        assert expected in console

    assert f"next: {payload['next_command']}" in console
    assert payload["current"] == "analyze"
    assert payload["branch"] == "418-storyctl"
    assert payload["issue"] == "418"
    assert payload["session_started"] is False


def test_no_glyph_reaches_the_json_view(storyctl_dir: types.SimpleNamespace) -> None:
    """At any depth, not just on `state` — an annotation carrying one is the same defect."""
    storyctl_dir.make_spec_artifact("specify", content=CLEAN_SPEC)

    result = runner.invoke(app, ["status", "--json"])

    assert not set(result.output) & set("●▶○–")


# --- the six states from design.md, as literal rendered lines ------------------
#
# Every one of these was captured from the real command before the change, and
# four of the six were wrong. Asserting the literal line rather than a substring
# is the point: the defects were in what the line *said*, not in whether it
# appeared.


def test_state_1_nothing_exists_yet(storyctl_dir: types.SimpleNamespace) -> None:
    """No spec dir at all. Brainstorm is where a new feature starts."""
    import shutil
    shutil.rmtree(str(storyctl_dir.spec_dir))

    lines = _status_lines(storyctl_dir)

    assert "(no spec dir found)" in lines
    assert "brainstorm   ○  ← current" in lines
    assert "next: /speckit.brainstorm" in lines


def test_state_2_an_empty_spec_dir_renders_the_same_as_no_spec_dir(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """States 1 and 2 are the same situation and used to get opposite advice.

    An empty directory read `brainstorm –`, which routed past design to specify.
    Whether a directory happens to exist is not a fact about the feature.
    """
    lines = _status_lines(storyctl_dir)

    assert "brainstorm   ○  ← current" in lines
    assert "specify      ○" in lines
    assert "next: /speckit.brainstorm" in lines


def test_state_3_a_marked_spec_routes_to_clarify(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Markers are clarify's job, so specify is not where the reader is sent back to."""
    storyctl_dir.make_spec_artifact("brainstorm")
    storyctl_dir.make_spec_artifact(
        "specify", content=structured("# Spec\n\n[NEEDS CLARIFICATION: which?]\n")
    )

    lines = _status_lines(storyctl_dir)

    assert "specify      ▶" in lines
    assert "clarify      ▶  ← current" in lines
    assert "next: /speckit.clarify" in lines


def test_state_4_a_spec_that_predates_the_gate_shows_clarify_skipped(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Planning already passed through where clarify now sits.

    True for a human who has read `_pipeline.py`; the drawing was false for an
    agent, because `–` and `●` are both "does not block" and nothing recovers
    which one it has. `--json` is where that difference now survives.
    """
    storyctl_dir.make_spec_artifact("brainstorm")
    storyctl_dir.make_spec_artifact("specify", content=structured("# Spec\n\nNo markers.\n"))
    storyctl_dir.make_spec_artifact("plan")
    write_plan_review(storyctl_dir.spec_dir)

    lines = _status_lines(storyctl_dir)

    assert "specify      ●" in lines
    # Since #309 the line carries why it passed: the plan's existence, not a scan.
    assert "clarify      –  ⚠ scan never ran" in lines
    assert "plan         ●" in lines

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    states = {s["name"]: s["state"] for s in payload["steps"]}
    assert states["clarify"] == "skipped"
    assert states["specify"] == "done"


def test_state_5_implementing_but_unverified(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Two observed facts, neither concluded — the state the others should look like."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")
    (storyctl_dir.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [["true"]]})
    )

    lines = _status_lines(storyctl_dir)

    assert "implement    ▶  1/1 done  unverified — run `wfctl verify`  ← current" in lines
    assert "next: wfctl verify" in lines


def test_state_6_a_finished_story_says_so(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The terminal state used to render as an absence: no cursor, no line.

    The sentence existed only in `resume`, so the one command an agent asks for
    position told it nothing at the moment there was nothing left to do.
    """
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")
    storyctl_dir.make_spec_artifact("decompose")
    storyctl_dir.pre_opened()

    lines = _status_lines(storyctl_dir)

    assert "implement    ●  1/1 done" in lines
    assert not any("← current" in line for line in lines)
    assert f"next: {STORY_COMPLETE_CONSOLE}" in lines


@pytest.mark.parametrize("command", ["next", "resume"])
def test_the_file_an_agent_reads_names_the_command_status_prints(
    storyctl_dir: types.SimpleNamespace, command: str
) -> None:
    """`next-step.md` and the `next:` line are two views of one payload.

    They diverged in the state that matters most: tasks all ticked and the
    definition of done not passed. `status` routed to `wfctl verify`, and
    `resume` sent the session back to `/speckit.implement`, where there was no
    task left to do — so the agent ran the step again, changed nothing, and was
    told the same thing next time.
    """
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")
    (storyctl_dir.repo_root / _verify.CONFIG_PATH).write_text(
        json.dumps({"verify": [["true"]]})
    )
    runner.invoke(app, ["start"])

    runner.invoke(app, [command])
    written = (storyctl_dir.agent_dir / "next-step.md").read_text()

    assert "Next step: wfctl verify" in written
    assert "next: wfctl verify" in runner.invoke(app, ["status"]).output


# --- a declared pass's routing (#339) ------------------------------------------


def test_a_manual_pass_names_the_pass_and_never_a_command(
    storyctl_dir: types.SimpleNamespace, monkeypatch,
) -> None:
    """FR-007, FR-022a: a person performs this pass, so `next` and `status`
    name the qualified pass rather than handing out a command nobody ships."""
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")  # design.md, satisfying design-doc
    runner.invoke(app, ["arch", "none", "--reason", "no new boundary"])  # satisfies architecture
    write_design_record(root)  # satisfies software-design
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps(
        {"steps": {"brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}]}}
    ))
    runner.invoke(app, ["start"])

    result = runner.invoke(app, ["next"])
    written = (storyctl_dir.agent_dir / "next-step.md").read_text()

    assert result.exit_code == 0
    assert "brainstorm.ui-design" in written
    assert "auto: false" in written
    assert "a person performs this pass" in written

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    assert payload["next_command"] == "brainstorm.ui-design"
    assert payload["auto"] is False


def test_auto_approve_does_not_stop_at_a_review_required_pass(
    storyctl_dir: types.SimpleNamespace, monkeypatch,
) -> None:
    """FR-021b: autonomy is one switch, not one per kind of gate — the same
    grant that already answers a design gate unattended also carries a
    declared pass's default `review_required` past the pause."""
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["arch", "none", "--reason", "no new boundary"])
    write_design_record(root)
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps(
        {"steps": {"brainstorm": [
            {"name": "ui-design", "command": "/pfms-ui-design-workflow", "evidence": "x.md"},
        ]}}
    ))
    (storyctl_dir.repo_root / ".agents" / "commands").mkdir(parents=True)
    (storyctl_dir.repo_root / ".agents" / "commands" / "pfms-ui-design-workflow.md").write_text("x")
    runner.invoke(app, ["auto-approve", "on"])

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    assert payload["next_command"] == "/pfms-ui-design-workflow"
    assert payload["auto"] is True


# --- the inconclusive rule (#100) ---------------------------------------------
#
# The gates disagreed here and each was locally right: `verification_block`
# blocks because the repo asked for the check, `design_block` proceeds because
# nothing promised a git answer. `blocks` is where that stops being two policies.


def test_promised_evidence_blocks_when_it_cannot_be_read() -> None:
    """The repo declared the check, so a missing answer is a missing answer.

    Asserted on the rule rather than only through `verification_block`, because
    the rule is what the next gate consults and a gate-shaped test would let it
    be re-derived per gate — which is how two policies got here."""
    assert blocks("inconclusive", "repo-declared") is True
    assert blocks("inconclusive", "accepted-record") is True


def test_ambient_evidence_proceeds_when_it_cannot_be_read() -> None:
    """Nothing undertook to produce a git fact, so silence is not a missing
    answer — and refusing on it stops a pipeline with no action that unblocks
    it, which is the case `design_gate`'s docstring was written for."""
    assert blocks("inconclusive", "ambient") is False


def test_the_rule_only_reaches_the_inconclusive_case() -> None:
    """A verdict that read the evidence is the gate's answer whoever owns it.
    Without this, a rule keyed on the owner could quietly re-answer a gate that
    already had evidence against the work."""
    assert blocks("unsatisfied", "ambient") is True
    assert blocks("unsatisfied", "repo-declared") is True
    assert blocks("satisfied", "ambient") is False
    assert blocks("satisfied", "repo-declared") is False


def test_an_unreadable_arch_root_holds_the_design_step_and_names_the_way_out(
    storyctl_dir: types.SimpleNamespace, monkeypatch, tmp_path: Path
) -> None:
    """The repo-declared rule end to end for brainstorm. An arch root outside the
    repository is the reachable way git cannot answer: `touched_on_this_branch`
    returns None. The step used to advance on that silence, and since #648 it
    holds, because the repository can settle it with `design_record_checks`.
    `decompose`'s tracker read is where the ambient rule still advances a step.

    `tmp_path` *is* `repo_root` for this fixture, so the root has to be hung off
    its parent: a path under `tmp_path` is in-tree, and git answers about it."""
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(tmp_path.parent / "outside-the-repo"))
    storyctl_dir.make_spec_artifact("brainstorm")

    out = runner.invoke(app, ["status"]).output

    assert "brainstorm   ▶" in out
    assert "git can't see whether this branch wrote a record" in out
    assert '{ "design_record_checks": "off" }' in out

    (storyctl_dir.repo_root / "wfctl.json").write_text('{ "design_record_checks": "off" }')

    assert "brainstorm   ●" in runner.invoke(app, ["status"]).output


def test_a_blocked_design_step_is_never_automatic(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """#283 flipped `brainstorm` to automatic, which is right for a step that
    finished. A blocked one has not.

    Left automatic, the payload tells `speckit-orchestrate` to emit
    EXECUTE_COMMAND for `/speckit.brainstorm` against a `design.md` that already
    exists — and to do it again next pass, because running the step is not what
    writes the record. The table answers whether the loop may proceed past a
    finished step; the gate answers whether it finished."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    assert _STEPS["brainstorm"].on_finish == "automatic", "guards the premise, not the rule"

    command, auto = next_step_content("brainstorm", "no architecture record")
    assert command == "/speckit.brainstorm"
    assert auto is False

    runner.invoke(app, ["next"])
    assert "auto: false" in (storyctl_dir.agent_dir / "next-step.md").read_text()


def test_a_placeholder_reason_is_refused(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`<why>` is the shape documentation and error messages write, so it is the
    string a reader pastes back — and it cleared the gate permanently, wrote a
    committed declaration whose body was `<why>`, and printed a green ✓.

    Same argument as the empty-reason branch it sits beside: a declaration is a
    claim a reviewer disagrees with, and nobody can disagree with a placeholder.
    Worst under `auto_approve`, the mode with no human in it."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    result = runner.invoke(app, ["arch", "none", "--reason", "<why>"])

    assert result.exit_code == 1
    assert "placeholder" in result.output
    assert "brainstorm   ▶" in runner.invoke(app, ["status"]).output, "gate still held"


def test_the_json_view_carries_the_block_reason(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The console renders the reason twice — as an annotation and as the help
    block — and an agent reads neither. Without this the payload could stop
    carrying `reason` and every console assertion in this file would still pass,
    which is the hole `test_the_json_view_carries_the_auto_flag` documents for
    `auto`."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    step = next(s for s in payload["steps"] if s["name"] == "brainstorm")

    assert step["reason"] == "no architecture record for this change"


def test_an_out_of_tree_arch_root_is_named_absolutely(tmp_path: Path) -> None:
    """`arch_location` moved out of `cli` with only its in-tree branch covered.

    Out-of-tree has no relative form worth showing, and `relative_to` raises
    rather than returning one — so the branch that is missing is the one that
    would take the whole command down."""
    from wfctl.core._paths import arch_location

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "records"
    outside.mkdir()

    assert arch_location(outside, repo) == str(outside)


def test_an_arch_root_at_the_repo_root_is_named_absolutely(tmp_path: Path) -> None:
    """`relative_to` returns `Path(".")` there, and "./" beside a slug reads as
    a stray typo rather than a location."""
    from wfctl.core._paths import arch_location

    repo = tmp_path / "repo"
    repo.mkdir()

    assert arch_location(repo, repo) == str(repo)


def test_the_json_view_carries_the_remedy_and_not_only_the_reason(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The reason says a record is missing; it does not say where one goes, and
    the arch root is per-repo so no consumer can name it from a constant.

    That path was built inside the console branch, so `status` printed the fix
    and `status --json` printed only the complaint — and `speckit-orchestrate`,
    the consumer that acts, reads JSON. It would have had to resolve the arch
    root a second time to render what `status` renders, which is the second
    inference path `pipeline-state-is-one-payload` forbids."""
    # A bracketed root, not the plain fixture one. Against `docs/architecture`
    # `escape()` is the identity, so the unescaped assertion below passes with
    # the escaping put back — the whole point of moving `arch_location` out of
    # `cli` goes unpinned, which is what a reviewer caught it doing.
    root = storyctl_dir.repo_root / "docs" / "[wip]"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    storyctl_dir.make_spec_artifact("brainstorm")

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    step = next(s for s in payload["steps"] if s["name"] == "brainstorm")

    assert step["remedy"] is not None
    # Both branches, because both are legitimate answers, and the resolved path
    # rather than a constant — that path is the half a constant cannot carry.
    assert "docs/[wip]/" in step["remedy"]
    assert 'wfctl arch none --reason "<why>"' in step["remedy"]
    # Unescaped: a JSON consumer has no rich to undo `\\[wip]`, and would go
    # looking for a directory of that name.
    assert "\\[" not in step["remedy"]
    # And the console, which does have rich, prints the real one.
    assert "docs/[wip]/" in runner.invoke(app, ["status"]).output
    # Only the step that is blocked carries one.
    assert all(s["remedy"] is None for s in payload["steps"] if s["name"] != "brainstorm")


def test_the_remedy_reaches_the_file_an_agent_acts_on(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`next-step.md` gained `why:` so a blocked step said what was wrong. It
    still did not say what to do about it, and this is the one blocked step
    whose fix is not the command on the line above — one of its two answers is
    a file to write."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["start"])

    for command in ("next", "resume"):
        assert runner.invoke(app, [command]).exit_code == 0
        written = (storyctl_dir.agent_dir / "next-step.md").read_text()
        assert "why: no architecture record for this change" in written, command
        assert "docs/architecture/" in written, command
        assert 'wfctl arch none --reason "<why>"' in written, command
        # Keyed. Unlabelled, the block's last line is the nearest antecedent of
        # "Run this command to continue." — which names the step, two lines up.
        assert "how:\n" in written, command
        # And the record branch names no path a reader can create verbatim. The
        # gate counts an *untracked* file, so a literal `<slug>.md` cleared it
        # with no command and no commit — the `<why>` defect on the other half.
        assert "<slug>" not in written, command


def test_a_blocked_decompose_says_why_in_the_file_an_agent_reads(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """`decompose` sets a blocking reason like the other two arms and was the one
    left off the payload, so `status` showed the reason while `next-step.md` said
    "Run this command to continue" with nothing about what was missing — the
    failure the field was added to close, reproduced in the field itself."""
    _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    (storyctl_dir.repo_root / "docs" / "architecture").mkdir(parents=True, exist_ok=True)
    (storyctl_dir.repo_root / "docs" / "architecture" / "b.md").write_text(
        "---\nstatus: proposed\n---\n\n# x\n"
    )
    storyctl_dir.make_spec_artifact("specify", content=CLEAN_SPEC)
    storyctl_dir.make_spec_artifact("plan")
    storyctl_dir.make_spec_artifact("tasks", content="- [ ] T001 open\n")
    write_plan_review(storyctl_dir.spec_dir)
    (storyctl_dir.spec_dir / "checklists").mkdir(exist_ok=True)
    (storyctl_dir.spec_dir / "checklists" / "analysis-report.md").write_text("# r\n")
    # The rows are only read inside this section — a table without the heading is
    # a delivery plan predating the map, which reads `done` by design.
    (storyctl_dir.spec_dir / "delivery.md").write_text(
        "# Delivery\n\n## Issue Grouping Map\n\n"
        "| Issue | Tasks |\n|---|---|\n| _(TBD)_ | T001 |\n"
    )
    # A key pattern is what makes an unkeyed row readable as one; with no tracker
    # the step cannot block and the test would pass against any code.
    trackers = storyctl_dir.repo_root / ".agents" / "trackers"
    trackers.mkdir(parents=True, exist_ok=True)
    (trackers / "custom.json").write_text(json.dumps({"verbs": {"list": ["gh", "issue", "list"]}}))
    # Merged, not overwritten — the fixture's manifest carries `spec_root`, and
    # replacing it sends resolution somewhere else entirely.
    manifest = storyctl_dir.repo_root / ".wf-skills-manifest.json"
    existing = json.loads(manifest.read_text()) if manifest.exists() else {}
    existing["tracker"] = "custom"
    manifest.write_text(json.dumps(existing))

    runner.invoke(app, ["next"])
    written = (storyctl_dir.agent_dir / "next-step.md").read_text()

    assert "issue row" in written, written


def _reported(spec: Path, repo: Path) -> tuple[str | None, str, bool]:
    """(current step, command, auto) as inference actually reports them.

    Two of the tests below asserted `next_step_content` directly and named a state
    in `spec.md` they never built, so the argument passed in was the claim rather
    than the evidence. This runs the walk.
    """
    raw = _infer_steps(spec, repo)
    name = _current_step_name(raw)
    blocked = next((s.reason for s in raw if s.name == name), None)
    return (name, *next_step_content(name, blocked))


def test_clarify_runs_itself_whether_or_not_markers_are_still_standing(
    tmp_path: Path,
) -> None:
    """FR-003, in both states that reach a reader.

    `pending` is the obvious one. The second is the one worth a test: a spec
    whose `[NEEDS CLARIFICATION]` markers are still standing reads `in_progress`,
    and the natural expectation is that it blocks. It does not, because
    `_evidence.clarify` sets no reason there — re-entering the step is what
    resolves a marker, so routing to it is the answer rather than the problem.

    That is also the state where routing matters most. Both `specify` and
    `clarify` read `in_progress` with markers up, and the walk picks `clarify`
    deliberately: `/speckit.specify` would rewrite `spec.md` from the template and
    take the Clarifications section with it.

    Inferred from a marked spec rather than asserted against
    `next_step_content("clarify", None)`. That call cannot see a marker — the
    `None` is the claim under test, not a check of it — so the version that
    passed it argued for its own premise.
    """
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "spec.md").write_text(CLEAN_SPEC.replace("## Clarifications", "## Later"))
    assert _reported(plain, tmp_path) == ("clarify", "/speckit.clarify", True)

    marked = tmp_path / "marked"
    marked.mkdir()
    (marked / "spec.md").write_text(
        CLEAN_SPEC + "\n[NEEDS CLARIFICATION: which of two readings?]\n"
    )
    assert _reported(marked, tmp_path) == ("clarify", "/speckit.clarify", True)


def test_analyze_runs_itself_when_no_report_has_been_written() -> None:
    """FR-004. `analyze` has one reachable current-state and this is it."""
    assert next_step_content("analyze", None) == ("/speckit.analyze", True)


def test_the_reported_flag_is_the_table_and_nothing_else() -> None:
    """#325's FR-006 and FR-007, as #501 amended them. Both are prohibitions and
    so cover nothing on their own.

    They say what may not be built: no second site computing the flag, and no
    dependence on branch state or on any of the four facts the payload carries.
    They also said no dependence on a grant, and #501 reversed that half: a
    grant now answers a `review_required` row, as it already answered a
    `review_required` pass (research R4). So the flag is the table's value, or
    `True` under a grant, and never anything else. Nothing fails when a
    prohibition is only believed, so it is stated here as one property over the
    whole table instead.

    The second loop is what makes the reversal visible. The first calls with the
    default `auto_approve=False`, so it went on passing when the grant began to
    reach step rows, and a later change that let a grant reach a blocked step
    would pass it too.

    A per-step arm for any step breaks a `blocked` assertion in either loop.
    `implement` is the one arm that exists and it lives under `blocked`, which
    those assertions cover rather than exempt.

    The synthetic row is what makes the first loop mean anything, and it is here
    because of what #325 removed. Deriving the expectation from the same table the
    function reads leaves both sides moving together, so
    `return (row.command, True)` — the function ignoring the table entirely —
    satisfies it for every real row. Until #325 two steps were `review_required`
    and that mutant died on them; with the table uniformly automatic, the whole
    suite passed it. Verified by mutation, not assumed: the constant-`True` form
    passed 1488 tests before this row existed.
    """
    for name, step in _STEPS.items():
        _, auto = next_step_content(name, None)
        assert auto == (step.on_finish == "automatic"), name

        _, auto_blocked = next_step_content(name, "some reason")
        assert auto_blocked is False, name

    for name in _STEPS:
        _, auto = next_step_content(name, None, auto_approve=True)
        assert auto is True, name

        _, auto_blocked = next_step_content(name, "some reason", auto_approve=True)
        assert auto_blocked is False, name


def test_a_review_required_step_would_still_be_reported_as_one(monkeypatch) -> None:
    """The mutant #325 stopped killing: `next_step_content` ignoring the table.

    After #325 no step was `review_required`, so every real row expected `True`
    and a function that returned `True` unconditionally was indistinguishable
    from one that read the row. This put a `review_required` row back for the
    length of one test, which was then the only way to ask whether the value is
    read.

    Since #501 `tasks` is a real `review_required` row, and
    `test_step_table_resolves_in_order` kills that mutant as well. This test
    stays because it does not depend on which real row happens to wait: if
    `tasks` became automatic again, the question would still be asked here.

    `monkeypatch.setitem` rather than a fixture: the row is the subject of this
    one assertion, and a table mutated for a whole module is a table the next
    reader has to notice before trusting anything else in it.
    """
    monkeypatch.setitem(
        _STEPS, "clarify", _STEPS["clarify"]._replace(on_finish="review_required")
    )
    assert next_step_content("clarify", None) == ("/speckit.clarify", False)


def test_a_skipped_clarify_never_reaches_a_reader(tmp_path: Path) -> None:
    """An edge case the spec names, and the reason it needs no guard of its own.

    `clarify` reads `skipped` for a spec that predates the gate — one where
    `plan.md` already exists. #325 flipped its `on_finish` value, and the worry
    that invites is a skipped step being run by an unattended pass. It cannot be:
    `_current_step_name` never selects a `skipped` step, so the value is never
    read for one.
    """
    spec = tmp_path / "spec"
    spec.mkdir()
    # Not `CLEAN_SPEC`: that carries a `## Clarifications` section, which is the
    # evidence the scan ran, and clears `clarify` to `done`. The skipped arm is
    # the spec that has no such section and a `plan.md` regardless — planning
    # already passed through where `clarify` now sits.
    (spec / "spec.md").write_text("# Spec\n\n" + SPEC_SECTIONS)
    (spec / "plan.md").write_text(CLEAN_PLAN)
    write_plan_review(spec)

    steps = {s.name: s.state for s in _infer_steps(spec, tmp_path)}
    assert steps["clarify"] == "skipped"
    # The step it lands on, not merely "not clarify". `brainstorm` is `skipped`
    # here too and comes first, so a walk that wrongly selected skipped steps
    # would return `brainstorm` and satisfy an inequality against `clarify`.
    assert _current_step_name(_infer_steps(spec, tmp_path)) == "tasks"


def test_resume_says_a_manual_pass_is_a_persons_to_perform(
    storyctl_dir: types.SimpleNamespace, monkeypatch,
) -> None:
    """The twin of `test_a_manual_pass_names_the_pass_and_never_a_command`,
    for the other writer of the same file.

    `next` substituted `MANUAL_PASS_WHY` at its own call site. `resume`
    serialises the step's `reason` off the report, which is None while a manual
    pass is outstanding — the step's own reading is `done` by then — so it
    wrote `Next step: brainstorm.ui-design` under "run this command to
    continue" over a pass nothing ships a command for. One file, two composers,
    and the field only one of them filled.
    """
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["arch", "none", "--reason", "no new boundary"])
    write_design_record(root)
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps(
        {"steps": {"brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}]}}
    ))
    runner.invoke(app, ["start"])

    assert runner.invoke(app, ["resume"]).exit_code == 0
    written = (storyctl_dir.agent_dir / "next-step.md").read_text()

    assert "brainstorm.ui-design" in written
    assert "a person performs this pass" in written


def test_the_manual_sentence_does_not_reroute_the_step_to_its_own_command(
    storyctl_dir: types.SimpleNamespace, monkeypatch,
) -> None:
    """Why the substitution lands after routing and not before.

    `next_step_content` reads a non-None `blocked` as a held step and returns
    the step's *own* command before it ever looks at the outstanding pass. Fill
    the reason earlier and `brainstorm.ui-design` becomes `/speckit.brainstorm`
    — the sentence explaining the pass would have buried the pass.
    """
    root = _arch_root(storyctl_dir, monkeypatch)
    storyctl_dir.make_spec_artifact("brainstorm")
    runner.invoke(app, ["arch", "none", "--reason", "no new boundary"])
    write_design_record(root)
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps(
        {"steps": {"brainstorm": [{"name": "ui-design", "manual": True, "evidence": "x.md"}]}}
    ))

    payload = json.loads(runner.invoke(app, ["status", "--json"]).output)
    brainstorm = next(s for s in payload["steps"] if s["name"] == "brainstorm")

    assert payload["next_command"] == "brainstorm.ui-design"
    assert brainstorm["reason"] == "a person performs this pass"


# --- #649: `arch none --context` ----------------------------------------------


def _with_name_list(
    storyctl_dir: types.SimpleNamespace, monkeypatch, names: str = "session-continuity, attention"
) -> Path:
    from tests.conftest import write_domain_page

    root = _arch_root(storyctl_dir, monkeypatch)
    write_domain_page(root, names, outside="workmux")
    return root


def test_arch_none_with_a_context_writes_that_contexts_exception(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """One context gets its own file, so a "no" for it never answers another."""
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(
        app, ["arch", "none", "--context", "session-continuity", "--reason", "Copy change"]
    )

    assert result.exit_code == 0, result.output
    assert (
        '✓ Recorded: session-continuity needs no new boundary — "Copy change"' in result.output
    )
    assert "Put the reason in the PR body." in result.output
    written = storyctl_dir.spec_dir / "exceptions" / "session-continuity" / "boundary.md"
    assert written.is_file()
    assert not (storyctl_dir.spec_dir / "exceptions" / "boundary.md").exists()


def test_arch_none_accepts_an_outside_party_as_a_context(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "none", "--context", "workmux", "--reason", "No hooks"])

    assert result.exit_code == 0, result.output


def test_arch_none_with_a_context_needs_a_name_list(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """Without a list there is nothing to check the name against, and a typed
    name becomes a folder."""
    _arch_root(storyctl_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "none", "--context", "a", "--reason", "x y"])

    assert result.exit_code == 1
    assert "--context needs a name list on the domain page" in result.output
    assert "domain/ has none" in result.output
    assert not (storyctl_dir.spec_dir / "exceptions").exists()


def test_arch_none_refuses_a_context_that_is_not_on_the_list_and_prints_the_list(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(
        app, ["arch", "none", "--context", "sesion-continuity", "--reason", "Copy change"]
    )

    assert result.exit_code == 1
    assert "sesion-continuity is not on the domain page. It lists:" in result.output
    assert "session-continuity" in result.output and "attention" in result.output
    assert not (storyctl_dir.spec_dir / "exceptions").exists()


def test_arch_none_refuses_a_path_as_a_context(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """The name becomes a folder under `exceptions/`, so `../x` must be refused
    as not on the list before it reaches the file system."""
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "none", "--context", "../x", "--reason", "Copy change"])

    assert result.exit_code == 1
    assert not (storyctl_dir.spec_dir / "exceptions").exists()
    assert not (storyctl_dir.spec_dir / "x").exists()


def test_the_bare_arch_none_is_refused_in_a_repo_with_a_name_list(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    """A branch-wide "no" would answer no listed context, so writing one leaves
    a branch that looks answered and isn't (FR-011)."""
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "none", "--reason", "Copy change"])

    assert result.exit_code == 1
    assert "checks each context separately" in result.output
    assert 'wfctl arch none --context <name> --reason "<why>"' in result.output
    assert not (storyctl_dir.spec_dir / "exceptions").exists()


def test_the_empty_reason_refusal_still_runs_before_the_context_checks(
    storyctl_dir: types.SimpleNamespace, monkeypatch
) -> None:
    _with_name_list(storyctl_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "none", "--context", "nope", "--reason", " "])

    assert "--reason cannot be empty" in result.output


# --- the review step (User Story 1) ---------------------------------------------
#
# `storyctl_dir` stays on the default branch, where every commit is already on
# the trunk and `review` always reads done. These tests cut the feature branch
# off it, so the branch has commits of its own for the groups to review.


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(repo: Path, name: str, text: str = "x\n") -> str:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _implemented_on_a_feature_branch(storyctl_dir: types.SimpleNamespace) -> str:
    """Implement reads done, and the branch has one commit past the trunk."""
    storyctl_dir.stage_upstream_of("tasks", tasks="- [x] T001 done\n")
    _git(storyctl_dir.repo_root, "checkout", "-q", "-B", "418-storyctl")
    return _commit(storyctl_dir.repo_root, "feature.txt")


def _review_every_group(storyctl_dir: types.SimpleNamespace) -> None:
    """Complete one run of each default group, with a counted report from
    every reviewer, the way `wfctl review check` records a finished panel."""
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


def _review_row(payload: dict) -> dict:
    return next(s for s in payload["steps"] if s["name"] == "review")


def _payload() -> dict:
    result = runner.invoke(app, ["status", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_review_follows_implement_and_names_the_panel(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Scenario 1. The gap #679 was opened for: implement done no longer reads
    as a finished story."""
    _implemented_on_a_feature_branch(storyctl_dir)

    payload = _payload()

    assert [s["name"] for s in payload["steps"]][-3:] == ["implement", "review", "pre-open"]
    assert payload["current"] == "review"
    assert payload["next_command"] == "/fanning-out-code-review"
    assert payload["auto"] is True
    assert _review_row(payload)["annotation"] == "security, code: not reviewed yet (1 commit)"


def test_review_reads_done_once_every_group_reviewed_head(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Scenario 2."""
    _implemented_on_a_feature_branch(storyctl_dir)
    _review_every_group(storyctl_dir)

    payload = _payload()

    assert _review_row(payload)["state"] == "done"
    assert payload["current"] == "pre-open"
    assert payload["next_command"] == "/pre-open"


def test_review_reads_done_when_a_person_approved_head(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Scenario 3."""
    from wfctl import _review

    head = _implemented_on_a_feature_branch(storyctl_dir)
    _review.sign_off(storyctl_dir.agent_dir, head, BRANCH_ID)

    assert _review_row(_payload())["state"] == "done"


def test_one_commit_after_a_complete_review_reopens_review(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Scenario 4, with no definition of done configured, so `implement` stays
    done and the new commit shows on the review row directly."""
    reviewed = _implemented_on_a_feature_branch(storyctl_dir)
    _review_every_group(storyctl_dir)
    _commit(storyctl_dir.repo_root, "later.txt")

    payload = _payload()

    assert payload["current"] == "review"
    assert _review_row(payload)["annotation"] == (
        f"security, code: 1 commit unreviewed since {reviewed[:7]}"
    )


@pytest.mark.parametrize("approved", [False, True])
def test_the_review_row_reads_done_exactly_when_the_guard_finds_nothing_unreviewed(
    storyctl_dir: types.SimpleNamespace, approved: bool,
) -> None:
    """Scenario 5, FR-004 and SC-001. The branch has no level-2 record, so the
    guard's record check has nothing to refuse, and its answer is the review
    check alone."""
    from wfctl import _review

    head = _implemented_on_a_feature_branch(storyctl_dir)
    if approved:
        _review.sign_off(storyctl_dir.agent_dir, head, BRANCH_ID)

    guard = _review.pending_at_head(storyctl_dir.repo_root, "418-storyctl", head=head)
    row = _review_row(_payload())

    assert guard.error is None
    assert (row["state"] == "done") == (guard.pending == {})


def _pre_open_row(payload: dict) -> dict:
    return next(s for s in payload["steps"] if s["name"] == "pre-open")


def test_pre_open_follows_a_finished_review_and_runs_unattended(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-001. With no pre-open result, the step names its command and stays
    automatic, so an unattended run reaches the checks before the PR body."""
    head = _implemented_on_a_feature_branch(storyctl_dir)
    _review_every_group(storyctl_dir)

    payload = _payload()

    assert payload["current"] == "pre-open"
    assert payload["next_command"] == "/pre-open"
    assert payload["auto"] is True
    assert _pre_open_row(payload)["annotation"] == f"not run on {head[:7]}"


def test_pre_open_waits_for_the_review(storyctl_dir: types.SimpleNamespace) -> None:
    """FR-002. The checks read the final branch, and the review groups commit
    fixes, so a run before the review finishes checks a branch that moves."""
    _implemented_on_a_feature_branch(storyctl_dir)

    assert _pre_open_row(_payload())["state"] == "pending"


def test_a_no_spec_branch_does_not_skip_pre_open(storyctl_dir: types.SimpleNamespace) -> None:
    """FR-001. A recorded "no spec" skips the spec rows, and a branch that
    skipped the spec still changes records the checks have to read."""
    _git(storyctl_dir.repo_root, "checkout", "-q", "-B", "418-storyctl")
    head = _commit(storyctl_dir.repo_root, "fix.txt")
    _spec_none(NO_SPEC)
    _review_every_group(storyctl_dir)

    row = _pre_open_row(_payload())

    assert row["state"] == "in_progress"
    assert row["annotation"] == f"not run on {head[:7]}"


def test_a_cap_of_zero_stops_an_unattended_run_and_asks_for_the_person(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """`review start` refuses every group at a cap of 0 until a person
    approves, so the row blocks rather than starting a panel that fails."""
    _commit(storyctl_dir.repo_root, "wfctl.json", '{"review": {"rounds": 0}}\n')
    _implemented_on_a_feature_branch(storyctl_dir)

    payload = _payload()
    row = _review_row(payload)

    assert payload["auto"] is False
    assert row["reason"] == "review.rounds is 0, so a person has to sign off"
    assert "wfctl review sign-off" in row["remedy"]


def test_step_complete_implement_succeeds_while_review_is_current(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """FR-013 and FR-007. The completion record can be written again after
    the tasks closed, and writing it marks nothing about review: only a
    complete run or a person's approval does."""
    _implemented_on_a_feature_branch(storyctl_dir)

    code, output = _complete("implement")

    assert code == 0, output
    assert _review_row(_payload())["state"] == "in_progress"


# --- the no-spec route (User Stories 2 and 3) ------------------------------------

NO_SPEC = "No behavior change: copy only. No significant design decision. No ownership change."
SPEC_ROWS = ["brainstorm", "specify", "clarify", "plan", "tasks", "analyze", "decompose"]


def _spec_none(*reason: str) -> tuple[int, str]:
    result = runner.invoke(app, ["spec", "none", "--reason", *reason])
    return result.exit_code, result.output


def test_spec_none_records_the_reason_and_prints_the_path(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """User Story 2, scenario 1 (FR-008)."""
    code, output = _spec_none(NO_SPEC)

    written = storyctl_dir.spec_dir / "exceptions" / "spec.md"
    assert code == 0, output
    assert written.is_file()
    assert NO_SPEC in written.read_text()
    assert str(written) in " ".join(output.split()) or "exceptions/spec.md" in output
    assert "Put the reason in the PR body." in output


@pytest.mark.parametrize("reason", ["", "  ", "<why>"])
def test_spec_none_refuses_an_empty_or_placeholder_reason(
    storyctl_dir: types.SimpleNamespace, reason: str,
) -> None:
    """User Story 2, scenario 5 (FR-009)."""
    code, _ = _spec_none(reason)

    assert code == 1
    assert not (storyctl_dir.spec_dir / "exceptions" / "spec.md").exists()


@pytest.mark.parametrize("artifact", ["design.md", "spec.md", "plan.md", "tasks.md"])
def test_spec_none_refuses_a_branch_that_already_has_a_spec(
    storyctl_dir: types.SimpleNamespace, artifact: str,
) -> None:
    """User Story 2, scenario 4 (FR-009). The artifact would outrank the
    answer the moment it was written."""
    (storyctl_dir.spec_dir / artifact).write_text("x\n")

    code, output = _spec_none(NO_SPEC)

    assert code == 1
    assert artifact in output
    assert not (storyctl_dir.spec_dir / "exceptions" / "spec.md").exists()


def test_a_no_spec_branch_skips_the_spec_rows_and_routes_to_verify(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User Story 2, scenario 2 (FR-010, FR-011). With a definition of done
    declared and never run, `implement` is current and `wfctl verify` is next."""
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"verify": ["true"]}))
    _spec_none(NO_SPEC)

    payload = _payload()
    by_name = {s["name"]: s for s in payload["steps"]}

    assert all(by_name[n]["state"] == "skipped" for n in SPEC_ROWS)
    assert all(by_name[n]["annotation"] == "no spec" for n in SPEC_ROWS)
    assert payload["current"] == "implement"
    assert payload["next_command"] == "wfctl verify"
    assert payload["no_spec"] == {
        "reason": NO_SPEC,
        "path": str(storyctl_dir.spec_dir / "exceptions" / "spec.md"),
    }


def test_a_no_spec_branch_keeps_every_pass_listed_as_skipped(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Every step lists all of its passes, so a declared pass such as
    `plan-walkthrough` reads skipped rather than disappearing."""
    (storyctl_dir.repo_root / "wfctl.json").write_text(json.dumps({"steps": {"plan": [
        {"name": "plan-walkthrough", "manual": True, "evidence": "plan-walkthrough.md"},
    ]}}))
    _spec_none(NO_SPEC)

    steps = {s["name"]: s for s in _payload()["steps"]}

    assert [p["name"] for p in steps["plan"]["sub_steps"]] == ["plan-review", "plan-walkthrough"]
    assert all(p["state"] == "skipped" for p in steps["plan"]["sub_steps"])
    assert all(p["state"] == "skipped" for p in steps["brainstorm"]["sub_steps"])


def test_a_no_spec_branch_reaches_review_once_verified(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """User Story 2, scenario 3 and SC-003. With no definition of done the
    answer alone finishes `implement`, and the branch's own commit leaves
    `review` current."""
    _git(storyctl_dir.repo_root, "checkout", "-q", "-B", "418-storyctl")
    _commit(storyctl_dir.repo_root, "fix.txt")
    _spec_none(NO_SPEC)

    payload = _payload()

    assert payload["current"] == "review"
    assert payload["next_command"] == "/fanning-out-code-review"
    facts = {f["name"]: f for f in payload["facts"]}
    assert facts["artifacts written"]["value"] == "n/a"


def test_the_console_shows_the_spec_rows_as_one_line(
    storyctl_dir: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    _spec_none(NO_SPEC)

    output = runner.invoke(app, ["status"]).output

    assert "brainstorm … decompose" in output
    assert "skipped: no spec" in output
    assert "specify" not in output.replace("speckit.specify", "")
    assert NO_SPEC not in output


def test_a_no_spec_branch_with_no_commit_of_its_own_is_not_complete(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Found by the review panel on this change. A fresh branch has nothing for
    the review groups to review, and with no definition of done `implement`
    had nothing to check, so the story read complete the moment the "no" was
    recorded and an unattended run stopped with the work undone."""
    _git(storyctl_dir.repo_root, "checkout", "-q", "-B", "418-storyctl")
    _spec_none(NO_SPEC)

    payload = _payload()
    implement = next(s for s in payload["steps"] if s["name"] == "implement")

    assert payload["current"] == "implement"
    assert payload["auto"] is False
    assert implement["reason"] == "no commits on this branch yet"
    assert "commit it" in implement["remedy"]


def test_a_clean_merge_of_the_trunk_does_not_start_a_no_spec_branch(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Found by Codex on #683. A `--no-ff` merge of the trunk into an untouched
    branch is a commit the trunk lacks and changes nothing, and counting it let
    the story read complete with no change written."""
    repo = storyctl_dir.repo_root
    trunk = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    _git(repo, "checkout", "-q", "-B", "418-storyctl")
    _git(repo, "checkout", "-q", trunk)
    _commit(repo, "upstream.txt")
    _git(repo, "checkout", "-q", "418-storyctl")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", trunk)
    _spec_none(NO_SPEC)

    implement = next(s for s in _payload()["steps"] if s["name"] == "implement")

    assert implement["reason"] == "no commits on this branch yet"


def test_next_names_a_stale_no_spec_answer_as_status_does(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """Found by the review panel on this change. `next-step.md` is the file
    an agent acts on, and it has to list the warnings `status --json` does."""
    _spec_none(NO_SPEC)
    (storyctl_dir.spec_dir / "design.md").write_text("# Design\n")

    runner.invoke(app, ["next"])

    written = (storyctl_dir.agent_dir / "next-step.md").read_text()
    assert "exceptions/spec.md says no spec, but design.md exists" in written


def test_status_json_carries_a_null_no_spec_without_an_answer(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    assert _payload()["no_spec"] is None


def test_a_no_spec_answer_beside_a_design_doc_is_ignored_and_named(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """User Story 3 (FR-012). The artifact outranks the answer, and the warning
    names the stale file so a person can delete it."""
    _spec_none(NO_SPEC)
    (storyctl_dir.spec_dir / "design.md").write_text("# Design\n")

    payload = _payload()
    stale = storyctl_dir.spec_dir / "exceptions" / "spec.md"

    assert payload["no_spec"] is None
    assert payload["current"] == "brainstorm"
    assert {
        "step": "brainstorm", "pass": None,
        "reason": "exceptions/spec.md says no spec, but design.md exists",
        "remedy": f"rm {stale}",
    } in payload["warnings"]
