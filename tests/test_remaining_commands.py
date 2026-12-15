"""Tests for wfctl resume and end commands (Phase 7)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of
from wfctl.install import _workmux
from wfctl.arch._records import LEVEL_2_SECTION
from wfctl.cli import app

runner = CliRunner()


def test_resume_appends_event(agent_dir: Path) -> None:
    runner.invoke(app, ["start"])
    runner.invoke(app, ["resume"])
    events = (agent_dir / "events.jsonl").read_text().splitlines()
    event_types = [json.loads(e)["event"] for e in events]
    assert "resume" in event_types


def test_resume_exits_zero(agent_dir: Path) -> None:
    runner.invoke(app, ["start"])
    result = runner.invoke(app, ["resume"])
    assert result.exit_code == 0


def test_resume_not_initialized_exits_one(agent_dir: Path) -> None:
    result = runner.invoke(app, ["resume"])
    assert result.exit_code == 1


def test_resume_reports_the_step_the_artifacts_say(agent_dir: Path) -> None:
    """There is no stale value left to plant, so the assertion is the answer itself.

    The old shape of this test wrote `implement` into `current.json` and checked
    resume overwrote it. Nothing caches the step now: an empty spec dir has
    nothing past brainstorm, and that is what resume must say every time it is
    asked, with no write in between to be right or wrong about.
    """
    runner.invoke(app, ["start"])
    result = runner.invoke(app, ["resume"])
    assert result.exit_code == 0
    assert "step: brainstorm" in result.output


def test_end_writes_session_summary(agent_dir: Path) -> None:
    runner.invoke(app, ["start"])
    runner.invoke(app, ["end"])
    assert (agent_dir / "session-summary.md").exists()


def test_end_appends_an_end_event(agent_dir: Path) -> None:
    """The event log is what records that the session closed.

    `end` used to set `status: complete` on `current.json`. That field had no
    reader, and the file is gone — the log already carried the same fact.
    """
    runner.invoke(app, ["start"])
    runner.invoke(app, ["end"])
    events = (agent_dir / "events.jsonl").read_text().splitlines()
    assert json.loads(events[-1])["event"] == "end"


def test_log_shows_events(agent_dir: Path) -> None:
    runner.invoke(app, ["start"])
    runner.invoke(app, ["next"])
    result = runner.invoke(app, ["log"])
    assert result.exit_code == 0
    assert "start" in result.output
    assert "next" in result.output


def test_log_empty_before_start(agent_dir: Path) -> None:
    result = runner.invoke(app, ["log"])
    assert result.exit_code == 0
    assert "No events" in result.output


def test_state_dir_path_not_wrapped(agent_dir: Path, monkeypatch) -> None:
    """Output is consumed by $(wfctl state-dir); a wrapped path breaks callers."""
    monkeypatch.setenv("COLUMNS", "40")  # narrower than the path
    result = runner.invoke(app, ["state-dir"])
    assert result.exit_code == 0
    assert result.stdout.strip() == str(agent_dir)
    assert "\n" not in result.stdout.strip()


# --- doctor: the .workmux.yaml teardown-hook lint (#17) ---------------------
#
# `install-config` is seed-once, so fixing the upstream template never reaches a
# repo that was already seeded. This lint is the only path by which such a repo
# becomes protected, which is why its output strings are asserted rather than
# just its behaviour — the message *is* the deliverable.

_UNWIRED = "worktree_dir: wt\npre_remove: []\n"


def _seed_workmux(repo_root: Path, text: str = _UNWIRED) -> Path:
    wf = repo_root / ".workmux.yaml"
    wf.write_text(text)
    return wf


def _doctor(monkeypatch: pytest.MonkeyPatch, *, interactive: bool, answer: str = "y"):
    """Run doctor with the TTY seam forced. `_interactive` exists for this.

    Exit-code assertions below are safe because conftest stubs the tool-version
    check suite-wide — see `_tool_version_is_not_under_test`.
    """
    monkeypatch.setattr("wfctl.cli._interactive", lambda: interactive)
    return runner.invoke(app, ["doctor"], input=answer if interactive else "")


def test_doctor_warns_when_pre_remove_is_not_wired(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)
    result = _doctor(monkeypatch, interactive=False)
    assert "pre_remove does not call" in result.output
    assert "discard its untracked files and spec files" in result.output


def test_doctor_non_interactive_changes_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path /start-session takes: report, never prompt, never write."""
    repo_root = repo_of(agent_dir)
    wf = _seed_workmux(repo_root)
    before = wf.read_text()
    _doctor(monkeypatch, interactive=False)
    assert wf.read_text() == before


def test_doctor_non_interactive_names_how_to_reach_the_fix(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without this the automated path reports a problem with no route to a fix."""
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)
    result = _doctor(monkeypatch, interactive=False)
    assert "from a terminal" in result.output


def test_doctor_states_where_unsaved_files_would_go_before_asking(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Consent to a change whose entire value is a destination the developer
    cannot otherwise see."""
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)
    result = _doctor(monkeypatch, interactive=False)
    assert "Unsaved files would be written to:" in result.output
    assert "/unsaved/" in result.output


def test_doctor_fails_over_an_unwired_hook_with_no_terminal(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path CI takes. No TTY means the offer is skipped, so the hook is still
    unwired when doctor returns — and the exit code says so."""
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)

    assert _doctor(monkeypatch, interactive=False).exit_code == 1


def test_doctor_fails_over_an_unwired_hook_when_the_fix_is_declined(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Declining leaves the drift in place, so it is still a finding."""
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)
    monkeypatch.setattr("typer.confirm", lambda *a, **k: False)

    assert _doctor(monkeypatch, interactive=True).exit_code == 1


def test_doctor_passes_when_the_offered_fix_is_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit code describes the repo when the run ends, not what was seen along
    the way. Accepting the offer leaves the repo protected, so there is nothing
    left to report — the one case where a check resolves its own finding.

    Asserts the file too: an exit code of 0 with the hook still unwired would be
    the dangerous version of this passing.
    """
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)
    monkeypatch.setattr("typer.confirm", lambda *a, **k: True)

    result = _doctor(monkeypatch, interactive=True)

    assert result.exit_code == 0
    assert _workmux.pre_remove_wired((repo_root / ".workmux.yaml").read_text())


# --- doctor: the swept transition reports (#36) -----------------------------
#
# Two reports were removed here: the leftover `.agent/` lint (#24) and the
# stale `archive-story` hook name. Both were transitional — nothing creates
# either condition any more — and each is now handled where it actually
# matters: the superseded directory by the rescue path in `archive-specs`,
# which runs at teardown rather than whenever someone happens to run doctor,
# and the retired hook name by the archive command reporting its own
# invocation. What follows guards their *absence*, because a silently
# reintroduced check is how this sweep gets undone.


def test_doctor_ignores_the_superseded_dir_entirely(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover `.agent/` is not doctor's business since #36.

    Deleting it destroys data, so the directory itself is untouched and still
    rescued at teardown — but reporting it here told the reader about a path
    they could not lose anything through, in a repo that may never be torn down.
    """
    repo_root = repo_of(agent_dir)
    (repo_root / ".agent").mkdir()
    (repo_root / ".agent" / "spec.md").write_text("legacy design\n")

    result = _doctor(monkeypatch, interactive=False)

    assert ".agent/" not in result.output
    assert "superseded" not in result.output
    assert result.exit_code == 0


def test_doctor_ignores_a_hook_naming_the_former_command(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such a repo is protected — the alias dispatches — so doctor stays quiet.

    The report moved to `archive-specs` itself, which fires at the moment the
    hook runs rather than whenever doctor happens to be invoked. Asserting the
    silence here is what keeps the two from both reporting it.
    """
    repo_root = repo_of(agent_dir)
    _seed_workmux(
        repo_root,
        'pre_remove:\n  - command -v wfctl && wfctl archive-story "$X"\n',
    )

    result = _doctor(monkeypatch, interactive=False)

    assert "archive-story" not in result.output
    assert "renamed" not in result.output
    assert result.exit_code == 0


def test_doctor_wires_the_hook_when_confirmed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = repo_of(agent_dir)
    wf = _seed_workmux(repo_root)
    _doctor(monkeypatch, interactive=True, answer="y\n")
    text = wf.read_text()
    assert _workmux.pre_remove_wired(text)
    assert "worktree_dir: wt" in text, "the rest of the file must survive"


def test_doctor_replaces_the_placeholder_with_the_hook(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retrofit writes into a file the repo owns and has customized.

    Sized from WIRED_PRE_REMOVE rather than a literal, so the hook's shape can
    change — as it did when it became a block scalar — without this asserting the
    old one back into place.
    """
    from wfctl.install import _workmux
    repo_root = repo_of(agent_dir)
    wf = _seed_workmux(repo_root)
    before = wf.read_text().splitlines()
    _doctor(monkeypatch, interactive=True, answer="y\n")
    grew = len(_workmux.WIRED_PRE_REMOVE.rstrip("\n").splitlines()) - 1
    assert len(wf.read_text().splitlines()) == len(before) + grew


def test_doctor_declining_writes_nothing_and_is_not_recorded(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drift recurs, so it is re-reported rather than silenced by one decline."""
    repo_root = repo_of(agent_dir)
    wf = _seed_workmux(repo_root)
    _doctor(monkeypatch, interactive=True, answer="n\n")
    assert wf.read_text() == _UNWIRED
    again = _doctor(monkeypatch, interactive=False)
    assert "pre_remove does not call" in again.output


def test_doctor_refuses_a_customized_pre_remove(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = repo_of(agent_dir)
    custom = "worktree_dir: wt\npre_remove:\n  - echo mine\n"
    wf = _seed_workmux(repo_root, custom)
    result = _doctor(monkeypatch, interactive=True, answer="y\n")
    assert wf.read_text() == custom, "a hook we don't understand is never rewritten"
    assert "yourself" in result.output
    assert _workmux.REMOVE_HOOK in result.output


def test_doctor_silent_when_no_workmux_config(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not every repo uses workmux."""
    result = _doctor(monkeypatch, interactive=False)
    assert "pre_remove" not in result.output


def test_doctor_silent_when_already_wired(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root, f"worktree_dir: wt\n{_workmux.WIRED_PRE_REMOVE}")
    result = _doctor(monkeypatch, interactive=False)
    assert "pre_remove does not call" not in result.output


def test_doctor_never_reports_an_unsubstituted_prefix(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cosmetic warning beside a data-loss warning trains the reader to skim
    past both. This has no task-level symptom, so only a test holds the line."""
    repo_root = repo_of(agent_dir)
    _seed_workmux(
        repo_root,
        f'# window_prefix: "<project>__"\n{_workmux.WIRED_PRE_REMOVE}',
    )
    result = _doctor(monkeypatch, interactive=False)
    assert "window_prefix" not in result.output
    assert "<project>" not in result.output


def test_doctor_still_warns_when_archive_story_appears_outside_the_hook(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mention elsewhere in the file must not silence the warning.

    The lint scans the `pre_remove:` block only. Scanning the whole file let an
    unrelated occurrence — a pane command here — report the repo as protected
    while `pre_remove: []` left teardown unwired.
    """
    repo_root = repo_of(agent_dir)
    _seed_workmux(
        repo_root,
        "windows:\n"
        "  - name: term\n"
        "    panes:\n"
        "      - command: wfctl archive-story --help\n"
        "pre_remove: []\n",
    )
    result = _doctor(monkeypatch, interactive=False)
    assert "pre_remove does not call" in result.output


def test_doctor_treats_either_command_name_identically(
    agent_dir: Path, tmp_path: Path
) -> None:
    """Both names archive, so both must read as protected and exit the same.

    The report distinguishing them was removed in #36. What survives is that
    neither produces the "not archiving" warning and neither moves the exit
    code — /start-session runs doctor and must not read a pre-rename hook as
    broken.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])

    (repo_root / ".workmux.yaml").write_text(
        'pre_remove:\n  - command -v wfctl && wfctl archive-story "$X"\n'
    )
    former = runner.invoke(app, ["doctor"])

    (repo_root / ".workmux.yaml").write_text(
        'pre_remove:\n  - wfctl archive-specs "$X"\n'
    )
    current = runner.invoke(app, ["doctor"])

    assert former.exit_code == current.exit_code
    for out in (former.output, current.output):
        # Keyed to `pre_remove` specifically: `post_create` has its own
        # "does not call" warning, and a bare substring match would catch it.
        assert "pre_remove does not call" not in out
        assert "renamed to" not in out


def test_unwired_warning_names_the_current_command(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message is the deliverable — it tells someone what to add.

    It named `archive-story` after the rename, so following it would have wired
    the compatibility alias rather than the command. The existing warning test
    asserts the sentence but not the command, so nothing caught it.
    """
    repo_root = repo_of(agent_dir)
    _seed_workmux(repo_root)

    out = _doctor(monkeypatch, interactive=False).output

    assert "wfctl hook worktree-remove" in out
    assert "`wfctl archive-story`" not in out
    assert "`wfctl archive-specs`" not in out


def test_doctor_says_when_pre_remove_swallows_the_stop(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook ending in `|| true` is reported, with the one change that fixes it."""
    repo_root = repo_of(agent_dir)
    (repo_root / ".workmux.yaml").write_text(
        'pre_remove:\n  - command -v wfctl && wfctl archive-specs "$X" || true\n'
    )

    result = _doctor(monkeypatch, interactive=False)

    assert result.exit_code == 1
    assert "`|| true`" in result.output
    assert "Wire it now" not in result.output


# --- wfctl arch context -------------------------------------------------------
#
# `agent_dir` supplies the repo root; the arch root is pointed at a directory
# under it per test, so a record set is built by writing files and nothing else.


def _record(
    root: Path,
    slug: str,
    status: str,
    decision: str = "x",
    supersedes: str = "",
    governs: str = "",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    # Emitted only when asked: an empty `supersedes:` is a *value*, not an absent
    # key, and `validate` would read the empty string as a claim to check.
    link = f"supersedes: {supersedes}\n" if supersedes else ""
    link += f"governs: {governs}\n" if governs else ""
    # `Owns truth` is what makes a file at the arch root a level-2 record, and
    # since #419 `doctor` says so: without it these fixtures are records that
    # weighed nothing, and every test here that asserts a *silent* doctor would
    # be reading a placement warning instead. From the constant rather than
    # typed, so the section cannot be renamed out from under the fixture.
    path.write_text(
        f"---\nstatus: {status}\n{link}---\n\n# {slug}\n\n"
        f"## {LEVEL_2_SECTION}\n\nwfctl owns \"x?\"\n\n## Decision\n\n{decision}\n"
    )
    return path


def _arch_root(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = repo_of(agent_dir) / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    return root


def test_arch_context_lists_only_accepted_records(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The projection is the whole point: a superseded record read as live is
    the confusion `status` exists to prevent."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "layer-model", "accepted", "wfctl/agents/ is source.")
    _record(root, "old-way", "superseded", "The way it used to work.")
    _record(root, "dead-idea", "rejected", "Never built.")

    result = runner.invoke(app, ["arch", "context"])

    assert result.exit_code == 0
    assert "1 accepted decision" in result.output
    assert "layer-model" in result.output
    assert "wfctl/agents/ is source." in result.output
    assert "old-way" not in result.output
    assert "The way it used to work." not in result.output


def test_arch_context_prints_a_carried_block_without_reflowing_it(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The half of #226 that lives in the printer, which nothing else reaches:
    every other check is against `_arch.decision_text`, so swapping the block
    back to `textwrap.fill` reflows the drawing the change exists to carry and
    the suite stays green. Pinned below the block's own width because rich
    re-wraps at the terminal edge unless told not to, and one tmux split is
    already inside that range."""
    root = _arch_root(agent_dir, monkeypatch)
    monkeypatch.setenv("COLUMNS", "40")
    _record(root, "mapped", "accepted",
            "Placement is decided by scope:\n\n"
            "```\na fact about one file        → that file\n```")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "  a fact about one file        → that file" in out


def test_arch_context_counts_what_it_left_out(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record silently missing from the contract reads as a decision nobody
    made — so the excluded ones are counted by status, not dropped."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "in-force", "accepted")
    _record(root, "replaced", "superseded")
    _record(root, "gone", "retired")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "2 records not shown" in out
    assert "1 superseded" in out
    assert "1 retired" in out


def test_arch_context_empty_root_is_not_an_error(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo has no records until it writes its first one. Reporting that
    state as a failure would describe a normal repo as broken."""
    _arch_root(agent_dir, monkeypatch)

    result = runner.invoke(app, ["arch", "context"])

    assert result.exit_code == 0
    assert "no accepted decisions" in result.output
    assert "holds no records yet" in result.output


def test_arch_context_names_an_unreadable_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Excluded and said so. Dropping it silently loses the one signal that a
    record needs fixing, and the author is the only one who can fix it."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "good", "accepted")
    root.mkdir(parents=True, exist_ok=True)
    (root / "draft-notes.md").write_text("no frontmatter here\n")

    result = runner.invoke(app, ["arch", "context"])

    assert result.exit_code == 0
    assert "1 record has no readable status" in result.output
    assert "draft-notes.md" in result.output
    assert "good" in result.output


def test_arch_context_unrecognised_status_is_never_in_force(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The load-bearing case (quickstart.md): defaulting an unparseable record
    to in-force presents an unreviewed decision as binding."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "garbage", "acepted", "Typo'd status, not a decision.")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "no accepted decisions" in out
    assert "Typo'd status, not a decision." not in out


# The branch's contexts narrow the records `arch context` prints (#700). The
# domain page gives the name list and the branch's design.md gives the
# `Contexts` line, both written per test like the records above.


def _domain(root: Path, contexts: str = "install-and-drift, session-continuity, workmux") -> None:
    (root / "domain").mkdir(parents=True, exist_ok=True)
    (root / "domain" / "wfctl.md").write_text(
        f"# wfctl\n\nState: accepted\nContexts: {contexts}\n\n## Body\n"
    )


def _design(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, header: str | None
) -> None:
    """The branch's spec folder, holding a design.md whose header is `header`,
    or no design.md at all when it is None."""
    specs = repo_of(agent_dir) / "specs"
    folder = specs / "342-state-workflow"
    folder.mkdir(parents=True, exist_ok=True)
    if header is not None:
        (folder / "design.md").write_text(f"# t\n\n{header}\n\n## Problem\n")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))


def _narrowing_set(root: Path) -> None:
    _domain(root)
    _record(root, "everywhere", "accepted", "Binds every change.")
    _record(root, "session-only", "accepted", "About sessions.", governs="session-continuity")
    _record(root, "install-too", "accepted", "About installs.",
            governs="install-and-drift, workmux")


def test_arch_context_leaves_out_a_record_for_another_context(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The point of #700: a branch that changes installs doesn't need the
    records about sessions. The footer gives the count and the command, since
    an agent that doesn't know records were left out can't go looking."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift")

    result = runner.invoke(app, ["arch", "context"])
    out = result.output

    assert result.exit_code == 0
    assert "# Architectural contract — 2 of 3 accepted decisions apply to this branch" in out
    assert "Contexts: install-and-drift" in out
    assert "everywhere" in out and "install-too" in out
    assert "session-only" not in out and "About sessions." not in out
    assert (
        "1 accepted record governs only other contexts — "
        "`wfctl arch context --all` prints them"
    ) in out


def test_arch_context_singular_header_reads_applies(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)
    _record(root, "install-only", "accepted", governs="install-and-drift")
    _record(root, "session-only", "accepted", governs="session-continuity")
    _record(root, "workmux-only", "accepted", governs="workmux")
    _design(agent_dir, monkeypatch, "Contexts: workmux")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "1 of 3 accepted decisions applies to this branch" in out
    assert "2 accepted records govern only other contexts" in out


def test_arch_context_keeps_the_status_footer_last_when_narrowed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The records-not-shown line counts by status, a separate fact from the
    branch's contexts, so narrowing leaves it as it was and below the new line.
    It's the last line about records, and the `Views` block follows it (#739)."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _record(root, "replaced", "superseded")
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift")

    output = runner.invoke(app, ["arch", "context"]).output
    out = output[: output.index("\nViews\n")].rstrip().splitlines()

    assert out[-1].startswith("1 record not shown (1 superseded)")
    assert out[-2].startswith("1 accepted record governs only other contexts")


def test_arch_context_is_unchanged_when_the_contexts_cover_every_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing left out reads as today's output: "3 of 3 apply" would be a line
    that tells the agent nothing."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift, session-continuity")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "# Architectural contract — 3 accepted decisions" in out
    assert "apply to this branch" not in out
    assert "Contexts:" not in out
    assert "--all" not in out


def test_arch_context_can_leave_out_every_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no record to print, the empty-set branch would say "no accepted
    decisions" over three accepted records, and the agent would never learn
    `--all` prints them."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)
    for slug in ("one", "two", "three"):
        _record(root, slug, "accepted", governs="session-continuity")
    _design(agent_dir, monkeypatch, "Contexts: workmux")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "# Architectural contract — 0 of 3 accepted decisions apply to this branch" in out
    assert "no accepted decisions" not in out
    assert "3 accepted records govern only other contexts" in out


def test_arch_context_prints_every_record_when_the_branch_lists_no_contexts(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first session has no spec folder, and a branch that skips the spec
    pipeline has no Contexts line. Neither says which records apply, so all
    print, and a line says why, so the agent doesn't read the set as narrowed."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    reason = (
        "Every accepted record is printed, since design.md lists no contexts "
        "for this branch yet."
    )
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(repo_of(agent_dir) / "no-specs"))

    for header in ("missing folder", None, "Title only", "Contexts:"):
        if header != "missing folder":
            _design(agent_dir, monkeypatch, None if header == "Title only" else header)
        out = runner.invoke(app, ["arch", "context"]).output

        assert "3 accepted decisions" in out, header
        assert "session-only" in out, header
        assert reason in out, header


def test_arch_context_prints_every_record_when_a_context_is_misspelled(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A misspelled name would leave out the records for the context it meant,
    so every record prints and the warning names the name to fix."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift, sesion-continuity")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "session-only" in out
    assert (
        "⚠ Every accepted record is printed, since design.md lists "
        "sesion-continuity, which isn't on the domain page."
    ) in out


def test_arch_context_without_a_name_list_prints_as_before(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo that never adopted contexts sees no difference, not even a line
    telling it to list contexts it has no page for."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "everywhere", "accepted")
    _record(root, "session-only", "accepted", governs="session-continuity")
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift")

    out = runner.invoke(app, ["arch", "context"]).output

    assert "# Architectural contract — 2 accepted decisions" in out
    assert "session-only" in out
    assert "Every accepted record is printed" not in out
    assert "--all" not in out


def test_arch_context_all_prints_every_record_with_no_branch_line(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--all` is the command the narrowed footer names, so it has to print
    what was left out, and it says nothing about the branch it ignored."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift")

    out = runner.invoke(app, ["arch", "context", "--all"]).output

    assert "# Architectural contract — 3 accepted decisions" in out
    assert "session-only" in out
    assert "Contexts:" not in out
    assert "apply to this branch" not in out
    assert "Every accepted record is printed" not in out
    assert "--all" not in out


# --- arch context --index ------------------------------------------------------

_FULL_LEAD = "Every record that binds every change prints in full:"
_INDEX_LEAD = (
    "Every other record that applies prints as an index entry. Before work in a "
    "context, run `wfctl arch context` and read the decision of each entry naming "
    "that context:"
)


def _titled(root: Path, slug: str, title: str, decision: str, governs: str = "") -> None:
    """A record whose title differs from its slug, which `_record` can't write."""
    _record(root, slug, "accepted", decision, governs=governs)
    path = root / f"{slug}.md"
    path.write_text(path.read_text().replace(f"# {slug}\n", f"# {title}\n", 1))


def _slug_lines(out: str) -> list[str]:
    """The slugs in the order they print. Each entry, full or index, starts at
    column 0 with the slug, and no other line in the record entries does."""
    import re

    return [m.group(1) for m in re.finditer(r"^([a-z0-9][a-z0-9-]*)(?: \(|$)", out, re.M)]


def _outside_the_entries(out: str) -> tuple[str, str]:
    """The header line, and every line from the footer down to the end."""
    import re

    lines = out.splitlines()
    start = next(
        i for i, line in enumerate(lines)
        if re.match(r"^(\d|⚠|Every accepted|Views$)", line)
    )
    return lines[0], "\n".join(lines[start:])


def test_arch_context_index_prints_a_governed_record_as_one_entry(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The saving #1078 is for: a record that binds only some contexts prints its
    slug, its contexts, and its title, and not its decision. A record that binds
    every change, and one whose `governs` field names something off the domain
    page, still print their decisions, since nobody can tell from a title alone
    which context the second one meant."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)
    _titled(root, "everywhere", "Every change", "Binds every change.")
    _titled(root, "session-only", "Sessions restart cleanly", "About sessions.",
            governs="session-continuity, workmux")
    _titled(root, "typo", "A misplaced rule", "Placed nowhere.", governs="sesion-continuity")
    _design(agent_dir, monkeypatch, "Contexts: session-continuity")

    out = runner.invoke(app, ["arch", "context", "--index"]).output

    assert "Binds every change." in out
    assert "Placed nowhere." in out
    assert "\nsession-only (session-continuity, workmux)\n  Sessions restart cleanly\n" in out
    assert "About sessions." not in out


@pytest.mark.parametrize(
    "header, extra",
    [
        (None, []),
        ("Contexts: install-and-drift", []),
        ("Contexts: install-and-drift, sesion-continuity", []),
        ("Contexts: install-and-drift", ["--all"]),
    ],
    ids=["no-design", "listed", "unknown-context", "all"],
)
def test_arch_context_index_prints_the_records_the_default_form_prints(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, header: str | None, extra: list[str]
) -> None:
    """No record that binds the branch may drop out of the index, which is the
    decision #1078's handoff put first. So for every branch state, the slugs
    `--index` prints are the default form's, and the header and footer are the
    same, including the line that says records were left out and `--all`.
    Compared as sequences, so a regrouped order fails too: only the split into
    two groups may move a record."""
    root = _arch_root(agent_dir, monkeypatch)
    _narrowing_set(root)
    _record(root, "also-everywhere", "accepted", "Binds every change too.")
    _record(root, "install-only", "accepted", "About installs only.",
            governs="install-and-drift")
    _record(root, "replaced", "superseded")
    _design(agent_dir, monkeypatch, header)

    full = runner.invoke(app, ["arch", "context", *extra]).output
    index = runner.invoke(app, ["arch", "context", "--index", *extra]).output

    binding = ["also-everywhere", "everywhere"]
    assert sorted(_slug_lines(full)) == sorted(_slug_lines(index))
    assert _slug_lines(index) == binding + [s for s in _slug_lines(full) if s not in binding]
    assert _outside_the_entries(index) == _outside_the_entries(full)


def test_arch_context_index_without_a_name_list_prints_the_default_form(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no name list, wfctl can't tell whether a `governs` field names a real
    context, so every record binds every change and `--index` changes nothing.
    A repo that never adopted contexts gets every decision either way."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "everywhere", "accepted", "Binds every change.")
    _record(root, "session-only", "accepted", "About sessions.", governs="session-continuity")

    full = runner.invoke(app, ["arch", "context"]).output
    index = runner.invoke(app, ["arch", "context", "--index"]).output

    assert index == full
    assert "About sessions." in index


def test_arch_context_index_prints_a_lead_line_only_over_a_group_it_names(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second lead line is the agent's instruction for reading an entry's
    decision, so it names the command. A lead line over nothing would describe
    records that aren't there, so with no index entries neither lead line
    prints and the output is the default form's."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)
    _record(root, "session-only", "accepted", "About sessions.", governs="session-continuity")
    _design(agent_dir, monkeypatch, "Contexts: session-continuity")

    governed_only = runner.invoke(app, ["arch", "context", "--index"]).output

    assert _FULL_LEAD not in governed_only
    assert _INDEX_LEAD in governed_only.replace("\n", " ")

    (root / "session-only.md").unlink()
    _record(root, "everywhere", "accepted", "Binds every change.")

    binding_only = runner.invoke(app, ["arch", "context", "--index"]).output

    assert binding_only == runner.invoke(app, ["arch", "context"]).output
    assert _FULL_LEAD not in binding_only and "index entry" not in binding_only


def test_arch_context_index_prints_both_lead_lines_over_both_groups(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each group opens with its lead line, the full entries first. The second
    lead line prints as one line and the terminal wraps it, so a narrow pane
    doesn't split the command it names across two lines."""
    root = _arch_root(agent_dir, monkeypatch)
    monkeypatch.setenv("COLUMNS", "200")
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, None)

    lines = runner.invoke(app, ["arch", "context", "--index"]).output.splitlines()

    full_at, index_at = lines.index(_FULL_LEAD), lines.index(_INDEX_LEAD)
    assert full_at < lines.index("everywhere") < index_at
    assert index_at < lines.index("session-only (session-continuity)")


def test_arch_context_index_with_all_names_all_in_its_lead_line(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under `--all`, the index lists records for contexts the branch doesn't
    list, and the default form leaves those out. A lead line that sent the agent
    to plain `wfctl arch context` would send it to a command that can't print
    the decision it was told to read."""
    root = _arch_root(agent_dir, monkeypatch)
    monkeypatch.setenv("COLUMNS", "200")
    _narrowing_set(root)
    _design(agent_dir, monkeypatch, "Contexts: install-and-drift")

    every = runner.invoke(app, ["arch", "context", "--index", "--all"]).output
    branch = runner.invoke(app, ["arch", "context", "--index"]).output

    assert "run `wfctl arch context --all` and read" in every
    assert "run `wfctl arch context` and read" in branch


def test_arch_context_index_lists_a_record_with_no_title_and_prints_brackets_literally(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-written record can skip its heading, and it still has to be listed.
    A title or a context can carry brackets, which rich would read as markup and
    drop, so every value from a record prints as written."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)
    _record(root, "untitled", "accepted", governs="session-continuity")
    path = root / "untitled.md"
    path.write_text(path.read_text().replace("# untitled\n", "", 1))
    _titled(root, "bracketed", "Reads [bold]config[/bold] once", "x", governs="workmux")
    _design(agent_dir, monkeypatch, "Contexts: session-continuity, workmux")

    out = runner.invoke(app, ["arch", "context", "--index"]).output

    assert "\nuntitled (session-continuity)\n\n" in out
    assert "  Reads [bold]config[/bold] once\n" in out


def test_arch_context_index_with_no_accepted_records_prints_the_empty_text(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty arch root is normal, and `--index` says so the same way."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain(root)

    index = runner.invoke(app, ["arch", "context", "--index"])

    assert index.exit_code == 0
    assert index.output == runner.invoke(app, ["arch", "context"]).output
    assert "no accepted decisions" in index.output


def test_doctor_reports_a_malformed_definition_of_done(agent_dir: Path) -> None:
    """A broken `wfctl.json` is drift, and drift fails the build (#41's contract).

    Absent degrades honestly; broken means the implement gate silently never
    runs. Only someone who runs `wfctl verify` would otherwise find out, and the
    people who most need to know are the ones whose CI calls `doctor`.
    """
    import os
    repo_root = Path(os.environ["WFCTL_REPO_ROOT"])
    (repo_root / "wfctl.json").write_text('{"verify": ["pytest -q"]}\n')

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "wfctl.json" in result.output


def test_doctor_is_silent_when_no_definition_of_done_exists(agent_dir: Path) -> None:
    """Not adopting the feature is not a finding."""
    result = runner.invoke(app, ["doctor"])
    assert "wfctl.json" not in result.output


def test_doctor_fails_on_a_dangling_supersedes(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect #113 named: `validate()` was written, tested, and unreachable,
    so a record pointing at a predecessor that is not there read exactly like a
    healthy set. A test that calls `validate()` proves nothing about that."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "new-way", "accepted", supersedes="never-existed")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "new-way" in result.output
    assert "never-existed" in result.output
    # The line is the whole repair instruction — this check names no command, so
    # a reader who cannot find the records cannot act on the finding.
    assert "docs/architecture/" in result.output


def test_doctor_reports_an_orphaned_supersession_without_failing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VR-002 is a warning and stays one through doctor: mid-review the successor
    sits on an unmerged branch, and a CI job that goes red for the normal state
    of a record under review is a check people learn to route around (#41)."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "orphan", "superseded")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "orphan" in result.output
    assert "no record supersedes it" in result.output


def test_doctor_says_nothing_about_a_healthy_record_set(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check that fires on a healthy set is worse than no check — every later
    finding is read past. A resolved supersession is healthy, not noteworthy."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "old-way", "superseded")
    _record(root, "new-way", "accepted", supersedes="old-way")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "old-way" not in result.output
    assert "new-way" not in result.output


def _policy(root: Path, slug: str, status: str, front: str, sections: str) -> None:
    """A `testing-policy*` record carrying `Owns truth`, so the placement
    check stays quiet and doctor's only finding is the shape."""
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{slug}.md").write_text(
        f"---\nstatus: {status}\ndiagram: data-flow\n{front}---\n\n# {slug}\n\n"
        f"## {LEVEL_2_SECTION}\n\nThe maintainer.\n\n{sections}"
    )


def test_doctor_warns_on_a_malformed_proposed_policy_without_failing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A draft is mid-edit, so an error would fail every session while the
    author is still writing it. `accept` refuses the same problems, so a draft
    that is never fixed still can't take effect."""
    root = _arch_root(agent_dir, monkeypatch)
    _policy(root, "testing-policy-ci", "proposed", "owner: someone\n", "## Rules\n\n- a\n")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0, result.output
    # Joined, since rich wraps a long finding at the terminal width.
    flat = " ".join(result.output.split())
    fix = "give it a testing policy's shape, or rename it"
    assert (
        "⚠ testing-policy-ci: has 'owner' in its frontmatter, which a testing "
        f"policy doesn't carry — {fix}"
    ) in flat, result.output
    assert (
        "⚠ testing-policy-ci: is a repo-wide testing policy with no '## Exemptions' "
        f"section — {fix}"
    ) in flat, result.output


def test_doctor_fails_on_a_malformed_accepted_policy(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An accepted policy is in force, and planning reads it as one, so a
    malformed one is a standing problem until a record replaces it."""
    root = _arch_root(agent_dir, monkeypatch)
    _policy(root, "testing-policy-ci", "accepted", "", "## Rules\n\n- a\n")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1, result.output
    assert (
        "✗ testing-policy-ci: is a repo-wide testing policy with no '## Exemptions' "
        "section — supersede it with a record that has a testing policy's shape"
    ) in " ".join(result.output.split()), result.output


def test_doctor_reports_a_policy_for_each_rule_in_the_issue(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#890 lists four rules. One record breaks each, so a rule the check
    forgot shows up as a record doctor stayed quiet about."""
    root = _arch_root(agent_dir, monkeypatch)
    ok = "## Rules\n\n- a\n\n## Exemptions\n\n- b\n"
    _policy(root, "testing-policy-key", "proposed", "owner: x\n", ok)
    _policy(root, "testing-policy-wide", "proposed", "", "## Rules\n\n- a\n")
    _policy(root, "testing-policy-area", "proposed", "governs: arch\n", ok)
    _policy(root, "testing-policy-misnamed", "proposed", "", "## Decision\n\nNot a policy.\n")

    result = runner.invoke(app, ["doctor"])

    flat = " ".join(result.output.split())
    for line in [
        "testing-policy-key: has 'owner'",
        "testing-policy-wide: is a repo-wide testing policy with no '## Exemptions'",
        "testing-policy-area: is an area testing policy, so it can't carry '## Rules'",
        "testing-policy-misnamed: is a repo-wide testing policy with no '## Rules'",
    ]:
        assert line in flat, (line, result.output)


def _domain_page(root: Path, *header: str) -> None:
    (root / "domain").mkdir(parents=True, exist_ok=True)
    (root / "domain" / "wfctl.md").write_text(
        "# Domain\n\nState: accepted\n" + "".join(f"{line}\n" for line in header) + "\n## Body\n"
    )


def test_doctor_fails_on_a_governs_name_missing_from_the_domain_page(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typo in `governs` leaves the record answering nothing, and the first
    sign would be a branch pausing on the context it was meant to cover."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain_page(root, "Contexts: session-continuity, attention")
    _record(root, "a-rule", "accepted", governs="sesion-continuity")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "a-rule" in result.output
    assert "sesion-continuity" in result.output


def test_doctor_reports_a_malformed_entry_on_the_domain_page(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry is left off the list, so a record naming it would be reported
    as unknown with no hint that the page is what is wrong."""
    root = _arch_root(agent_dir, monkeypatch)
    _domain_page(root, "Contexts: attention, session continuity")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "wfctl" in result.output
    assert "session continuity" in result.output


def test_doctor_accepts_a_governs_name_on_the_list(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _arch_root(agent_dir, monkeypatch)
    _domain_page(root, "Contexts: attention", "Outside parties: workmux")
    _record(root, "a-rule", "accepted", governs="attention, workmux")

    assert "a-rule" not in runner.invoke(app, ["doctor"]).output


def test_doctor_ignores_governs_in_a_repo_with_no_name_list(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo that never modeled its domain has nothing to be wrong against."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "a-rule", "accepted", governs="anything")

    result = runner.invoke(app, ["doctor"])

    assert "a-rule" not in result.output
    assert "anything" not in result.output
