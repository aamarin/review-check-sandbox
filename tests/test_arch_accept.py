"""Tests for `wfctl arch accept` — the command surface of the promotion transition.

`_arch.accept` is covered in `test_arch_records.py`; what these cover is the part
that only exists at the console. Three of the refusals differ from each other
*only* in what they say, so a test that checked exit codes alone would pass over
a command that gave one message for all three — and the message is the whole
remedy a reader gets.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from wfctl.cli import app

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

# What the `Log` line says about how the user agreed, in each of the two
# settings that can accept. Typed out here rather than read from the code, so a
# reworded line fails a test instead of changing the record silently.
_AT_TERMINAL = "confirmed with --yes at a terminal"
_AT_PROMPT = "approved at the permission prompt"


def _record(
    root: Path, slug: str, status: str, log: str = "- 2026-03-14  proposed    — x",
    supersedes: str = "",
) -> Path:
    """A record with a `## Log` and a drawing, unlike `test_remaining_commands._record`.

    The transition under test appends to `## Log` and raises without one, so a
    helper that omitted it would make every test here fail for a reason none of
    them is about — and since #109, `accept` also refuses a record with no
    drawing under `## Boundary` and no declared kind, so both ship here too.
    The drawing gate itself is `test_arch_accept_drawing.py`'s own fixture.
    """
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    path.write_text(
        f"---\nstatus: {status}\ndiagram: state\n"
        + (f"supersedes: {supersedes}\n" if supersedes else "")
        + f"---\n\n# {slug}\n\n## Decision\n\nx\n\n"
        f"## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n## Log\n\n{log}\n"
    )
    return path


def _arch_root(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = agent_dir.parent / "docs" / "architecture"
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    # The real accept refuses without a terminal (FR-024), and CliRunner is
    # never one. The test for that refusal patches it back.
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    return root


def test_accepting_a_record_puts_it_in_the_contract_and_drops_the_withheld_count(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SC-003, end to end through both commands.

    The two halves are separately true and only interesting together: a record
    can be written to disk with `status: accepted` and still be withheld — an
    unreadable neighbour, a root the projection does not read — so the count line
    moving is what says the write reached the surface the feature exists for.
    """
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "a-decision", "proposed")
    _record(root, "another", "proposed")

    before = runner.invoke(app, ["arch", "context"]).output
    assert "2 records not shown (2 proposed)" in before

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #321"])

    assert result.exit_code == 0
    after = runner.invoke(app, ["arch", "context"]).output
    assert "a-decision" in after
    assert "1 record not shown (1 proposed)" in after


def test_a_record_nobody_accepted_stays_out_of_the_contract(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The negative case. A rule that promotes everything is the same as no rule,
    and accepting one record is the moment a bug that promoted the set would be
    invisible — the command reports one success either way."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "a-decision", "proposed")
    _record(root, "untouched", "proposed")

    runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #321"])

    out = runner.invoke(app, ["arch", "context"]).output
    assert "untouched" not in out
    assert "1 record not shown" in out


def test_the_success_line_quotes_the_log_entry_it_wrote(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That line is the entire artifact of the command.

    A ✓ that only names the slug sends the reader to open the file to see what
    was recorded, which is the one thing they cannot check afterwards if it is
    wrong. Nobody types the wording any more (#756), so it says only how the
    user agreed, and at a terminal that is the `--yes`.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--yes"])

    assert result.exit_code == 0, result.output
    assert f"✓ a-decision is accepted — {_AT_TERMINAL}" in result.output
    assert f"accepted    — {_AT_TERMINAL}" in result.output
    assert path.read_text().endswith(f"accepted    — {_AT_TERMINAL}\n")


def test_accepting_twice_refuses_and_names_when_the_first_one_happened(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User Story 2 scenario 1: the refusal says *when*, not only *that*.

    Without the date the message is indistinguishable from a stale checkout or a
    typo'd slug that happened to hit an accepted record — and the reader's next
    move differs.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")
    runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #321"])
    after_first = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "again"])

    assert result.exit_code == 1
    assert "already accepted (" in result.output
    assert "Nothing to do" in result.output
    assert path.read_text() == after_first


_AMENDED_LOG = (
    "- 2026-03-14  proposed    — x\n"
    "- 2026-03-15  accepted    — on #321\n"
    "- 2026-03-16  amended     — #838: the guard lets through a quoted string"
)


def test_accepting_an_amended_record_writes_a_new_accepted_line(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#838: on #407 a record was amended after acceptance, the user ran the
    accept again, and the file didn't change, so the Log showed an amendment
    nobody had agreed to. The new line is the user's agreement to it.

    `_AMENDED_LOG` carries a citation someone typed before #756, and it's the
    only place that says where they agreed. So every earlier line is compared,
    not only the last one."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "accepted", log=_AMENDED_LOG)
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--yes"])

    assert result.exit_code == 0, result.output
    assert f"a-decision: amendment accepted — {_AT_TERMINAL}" in result.output
    after = path.read_text()
    assert after.startswith(before)
    added = after.removeprefix(before).splitlines()
    assert len(added) == 1
    assert added[0].startswith("- ") and added[0].endswith(f"accepted    — {_AT_TERMINAL}")


def test_an_amended_record_accepted_again_refuses_the_third_time(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the amendment is agreed to, the last Log line is `accepted`, so a
    third run has nothing new to agree to and writes nothing."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "accepted", log=_AMENDED_LOG)
    runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #838"])
    after_second = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "again"])

    assert result.exit_code == 1
    assert "already accepted (" in result.output
    assert path.read_text() == after_second


def test_an_amendment_followed_by_another_log_line_is_still_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#255, L7. The guard lists an `amended` line with no `accepted` line after
    it as waiting for the user, whatever comes last. The accept read only the
    last line, so a record ending `amended`, `implemented` was listed and then
    refused as already accepted, and the user had no command to clear it."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(
        root, "a-decision", "accepted",
        log=_AMENDED_LOG + "\n- 2026-03-17  implemented — #838",
    )

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #255"])

    assert result.exit_code == 0, result.output
    log = path.read_text().split("## Log\n", 1)[1].strip().splitlines()
    assert "accepted    — on #255" in log[-1]
    assert log[-2].startswith("- 2026-03-17  implemented")


def test_an_amendment_accepted_before_a_later_log_line_refuses(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side of the same rule: an `accepted` line after the amendment
    means the user agreed to it, and a later `implemented` line adds nothing new
    to agree to."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(
        root, "a-decision", "accepted",
        log=_AMENDED_LOG + "\n- 2026-03-17  accepted    — on #838\n"
        "- 2026-03-18  implemented — #838",
    )
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "again"])

    assert result.exit_code == 1
    assert "already accepted (" in result.output
    assert path.read_text() == before


def test_a_bare_accept_lists_an_amended_record_as_one_it_could_accept(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slug form accepts an amended record, but the listing a bare accept
    prints read only `proposed`, so it said nothing was promotable while the
    amendment waited. Found by Codex on #846."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "a-decision", "accepted", log=_AMENDED_LOG)

    result = runner.invoke(app, ["arch", "accept"])

    assert result.exit_code == 1
    assert "nothing is promotable" not in result.output
    assert "a-decision" in result.output


def test_the_dry_run_on_an_amended_record_says_the_amendment_would_be_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run walks the same path as the write, so it names the same
    outcome and leaves the file as it was."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "accepted", log=_AMENDED_LOG)
    before = path.read_text()

    result = runner.invoke(app, ["arch", "check-accept", "a-decision"])

    assert result.exit_code == 0, result.output
    assert "amendment would be accepted" in result.output
    assert path.read_text() == before


def test_an_accepted_record_with_no_logged_acceptance_still_answers_when(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reachable because `_set_status` requires a `## Log`, not an entry in it.

    Dropping the clause would leave a reader unable to tell a missing date from
    a record accepted today, which is the distinction the sentence exists for.
    """
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "a-decision", "accepted", log="- 2026-03-14  proposed    — x")

    out = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "x"]).output

    assert "already accepted (no acceptance logged)" in out


@pytest.mark.parametrize("status", ["superseded", "rejected", "retired"])
def test_an_ended_record_is_refused_with_the_reason_a_new_record_is_needed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """Distinct from already-accepted, because the reader's next action is.

    "Nothing to do" and "write a new record" are opposite instructions, and a
    shared "not proposed" message gives neither.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", status)
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "x"])

    assert result.exit_code == 1
    assert f"is {status}, not proposed" in result.output
    assert "new record" in result.output
    assert path.read_text() == before


def test_an_unreadable_status_says_to_fix_the_frontmatter(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The third refusal, and the one where acting on the message matters most:
    accepting would overwrite a status line whose contents nobody could recover
    from the file afterwards."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "banana")
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "x"])

    assert result.exit_code == 1
    assert "no readable status" in result.output
    assert "frontmatter" in result.output
    assert path.read_text() == before


def test_a_missing_citation_is_refused_before_anything_is_written(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The field the whole rule rests on.

    Not declared required to the option parser, because that would refuse the
    bare listing below for a citation it has no record to attach one to — so the
    check lives here and this is what proves it runs.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision"])

    assert result.exit_code == 1
    assert "--agreed is required" in result.output
    assert path.read_text() == before


@pytest.mark.parametrize("citation", ["", "   ", "<where>", "<where the human agreed>"])
def test_an_empty_or_placeholder_citation_is_refused(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, citation: str
) -> None:
    """A reader who pastes the help text back would otherwise commit a record
    whose evidence is the word `where` in angle brackets — the un-auditable
    transition wearing the command that exists to prevent it. Same guard
    `arch none --reason` carries, for the same reason."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", citation])

    assert result.exit_code == 1
    assert path.read_text() == before


@pytest.mark.parametrize("flags", [[], ["--yes"]], ids=["bare", "yes"])
def test_naming_no_record_lists_what_could_be_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    """FR-007. The count in `arch context` says how many are withheld and never
    which — which is how a backlog reached fourteen — so the names live here,
    where someone is already acting on one.

    `--yes` with no name lists too. The user approves the command by its text,
    so a command that names no record can't accept one (#756)."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "waiting", "proposed")
    _record(root, "also-waiting", "proposed")
    _record(root, "in-force", "accepted")
    before = _snapshot(root)

    result = runner.invoke(app, ["arch", "accept", *flags])

    assert result.exit_code == 1
    assert "    waiting\n" in result.output
    assert "    also-waiting\n" in result.output
    assert "in-force" not in result.output
    assert result.output.endswith("\n  wfctl arch accept <slug>... --yes\n")
    assert _snapshot(root) == before


def test_naming_no_record_with_nothing_promotable_still_exits_one(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Green over a no-op is the reading this repo refuses everywhere else.

    An earlier draft exited 0 here, reasoning that nothing was asked for that
    could not be given. A caller that asked to accept and accepted nothing has
    failed, and the reason it failed is not the caller's to guess from a 0.
    """
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "in-force", "accepted")

    result = runner.invoke(app, ["arch", "accept"])

    assert result.exit_code == 1
    assert "nothing is promotable" in result.output


def test_a_near_miss_slug_suggests_the_record_it_resembles(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slugs are sentences with hyphens, so the common failure is a partial one
    rather than a wrong one — and printing fifteen names when the reader typed
    fourteen of the right characters buries the answer in the remedy."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "promised-evidence-blocks-on-silence", "proposed")

    result = runner.invoke(app, ["arch", "accept", "promised-evidence", "--agreed", "x"])

    assert result.exit_code == 1
    assert "did you mean" in result.output
    assert "promised-evidence-blocks-on-silence" in result.output


def test_a_slug_resembling_nothing_falls_back_to_the_listing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One `✗` per refusal.

    The first shape printed the "no record" line and then the shared no-slug
    headline underneath it, so a single mistake arrived as two failures.
    """
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "waiting", "proposed")

    result = runner.invoke(app, ["arch", "accept", "zzzz", "--agreed", "x"])

    assert result.exit_code == 1
    assert result.output.count("✗") == 1
    assert "waiting" in result.output


def test_a_multi_line_citation_is_refused_and_names_the_flag(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The module refuses this too; this is the message a person can act on.

    `_set_status`'s wording has to be true for `supersede`'s reason as well, so it
    cannot name `--agreed`. A citation pasted whole from a review thread is the
    accidental case, and it is at least as likely as the deliberate one.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    result = runner.invoke(
        app,
        ["arch", "accept", "a-decision", "--agreed", "ok\n- 2020-01-01  accepted    — forged"],
    )

    assert result.exit_code == 1
    assert "--agreed must be one line" in result.output
    assert path.read_text() == before


def test_a_record_with_no_log_section_gets_a_sentence_not_a_traceback(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fourth failure, and the only one the write discovers rather than the guard.

    The three status refusals are chosen from `record.status`, which the command
    already holds; this one is raised by `_set_status`. Uncaught it arrived as a
    rich traceback — the one output shape that says nothing about what to do next,
    in a command whose other failures each say it in a sentence.
    """
    root = _arch_root(agent_dir, monkeypatch)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "a-decision.md"
    path.write_text("---\nstatus: proposed\n---\n\n# a-decision\n\nNo log here.\n")
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #321"])

    assert result.exit_code == 1
    assert "no '## Log' section" in result.output
    assert "Traceback" not in result.output
    assert path.read_text() == before


def test_the_echoed_entry_is_the_line_that_reached_the_file(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The console was the third caller of a column nobody had named.

    It hand-wrote `accepted` and four spaces while `_set_status` formatted the
    same field from `_LOG_STATUS_WIDTH`. They agreed by coincidence, and the two
    tests that pinned them held separate literals — so nothing would have caught
    the day they stopped agreeing. Comparing the echo to the file is what does.
    """
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "a-decision", "proposed")

    out = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "on #321"]).output

    written = path.read_text().splitlines()[-1]
    assert written in out


def test_a_proposed_record_with_no_log_section_is_not_listed_as_promotable(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing's own suggested command must not fail.

    A record was `proposed` and appeared under "Proposed, and promotable" with
    no `## Log` section — its own suggested `wfctl arch accept <slug> --agreed`
    then raised. Found by Codex reviewing this diff.
    """
    root = _arch_root(agent_dir, monkeypatch)
    root.mkdir(parents=True, exist_ok=True)
    (root / "malformed.md").write_text("---\nstatus: proposed\n---\n\n# malformed\n\nNo log.\n")
    _record(root, "well-formed", "proposed")

    result = runner.invoke(app, ["arch", "accept"])

    assert "malformed" not in result.output
    assert "well-formed" in result.output


@pytest.mark.parametrize("dry_run", [False, True])
def test_accept_without_a_terminal_refuses_before_writing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    """The guard reads the command's text, so any alternative invocation it
    doesn't recognize, such as a shell alias, would let an agent sign off a
    drawing nobody looked at. The terminal check catches those. A dry run
    writes nothing, so it still runs anywhere (FR-024)."""
    root = _arch_root(agent_dir, monkeypatch)
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    args = ["arch", "accept", "a-decision", "--agreed", "on #321"]
    result = runner.invoke(app, [*args, "--dry-run"] if dry_run else args)

    if dry_run:
        assert result.exit_code == 0, result.output
    else:
        assert result.exit_code == 1
        assert "✗ wfctl arch accept needs a person at an interactive terminal" in result.output
    assert path.read_text() == before


# --- the host's prompt (#833) ------------------------------------------------------


def _no_terminal(monkeypatch: pytest.MonkeyPatch, claudecode: str | None) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    if claudecode is None:
        monkeypatch.delenv("CLAUDECODE", raising=False)
    else:
        monkeypatch.setenv("CLAUDECODE", claudecode)


@pytest.mark.parametrize("args", [[], ["--yes"]], ids=["bare", "yes"])
def test_with_no_terminal_under_claude_code_the_accept_writes_its_log_line(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, args: list[str],
) -> None:
    """Claude Code asked the user before the command ran, and that yes is the
    agreement, so `--yes` is optional. The Log line claims only what wfctl saw,
    which is the prompt. `--yes` is a word the agent typed, so it doesn't
    change the wording."""
    line = f"accepted    — {_AT_PROMPT}"
    root = _arch_root(agent_dir, monkeypatch)
    _no_terminal(monkeypatch, "1")
    path = _record(root, "a-decision", "proposed")

    result = runner.invoke(app, ["arch", "accept", "a-decision", *args])

    assert result.exit_code == 0, result.output
    assert line in path.read_text()
    assert line in result.output


def test_at_a_terminal_yes_is_still_required(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At a terminal nobody saw a prompt, so `--yes` is how the person says
    they agree, even with `CLAUDECODE` set in that shell. The Log line then
    names the terminal, since no prompt appeared."""
    root = _arch_root(agent_dir, monkeypatch)
    monkeypatch.setenv("CLAUDECODE", "1")
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    refused = runner.invoke(app, ["arch", "accept", "a-decision"])

    assert refused.exit_code == 1
    assert refused.output == "✗ Add --yes to accept:\n  wfctl arch accept a-decision --yes\n"
    assert path.read_text() == before

    accepted = runner.invoke(app, ["arch", "accept", "a-decision", "--yes"])

    assert accepted.exit_code == 0, accepted.output
    assert path.read_text().endswith(f"accepted    — {_AT_TERMINAL}\n")


@pytest.mark.parametrize("terminal", [True, False], ids=["terminal", "claude-code"])
def test_the_removed_citation_option_is_refused_and_accepts_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, terminal: bool,
) -> None:
    """#756. A command copied from an old document still carries `--agreed`.
    Ignoring the option would accept the record and drop the sentence the
    person typed, so it's an unknown option, refused before anything runs."""
    root = _arch_root(agent_dir, monkeypatch)
    if not terminal:
        _no_terminal(monkeypatch, "1")
    _record(root, "a-decision", "proposed")
    before = _snapshot(root)

    result = runner.invoke(app, ["arch", "accept", "a-decision", "--agreed", "x"])

    assert result.exit_code == 2
    assert "No such option" in result.output
    assert "--agreed" in result.output
    assert _snapshot(root) == before


@pytest.mark.parametrize("flags", [[], ["--yes"]], ids=["bare", "yes"])
@pytest.mark.parametrize("env", [{}, {"WFCTL_AGENT": "claude"}])
def test_with_no_terminal_and_no_claude_code_the_accept_still_refuses(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], flags: list[str],
) -> None:
    """A host wfctl doesn't support runs no guard and shows no prompt. The
    user's profile sets `WFCTL_AGENT` in every shell, their own terminal
    included, so it says nothing about whether a prompt appeared. Nor does
    `--yes`, which an agent can type (#756)."""
    root = _arch_root(agent_dir, monkeypatch)
    _no_terminal(monkeypatch, None)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    path = _record(root, "a-decision", "proposed")
    before = path.read_text()

    result = runner.invoke(app, ["arch", "accept", "a-decision", *flags])

    assert result.exit_code == 1
    assert "needs a person at an interactive terminal" in result.output
    assert "wfctl arch check-accept" in result.output
    assert path.read_text() == before


# --- accepting a revision marks the record it supersedes (#891)


def _accepted_on(revision: Path) -> str:
    """The date the accept wrote into the revision's own `accepted` line.

    The command reads the clock once and writes that date into both records.
    Reading the clock again here would fail a run that crosses UTC midnight
    between the two reads, so the expected date comes from the revision."""
    last = revision.read_text().rstrip("\n").splitlines()[-1]
    assert "  accepted  " in last, last
    return last.split()[1]


def _accept(slug: str = "new") -> Result:
    return runner.invoke(app, ["arch", "accept", slug, "--agreed", "on #891"])


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(root.iterdir())}


def test_accepting_a_revision_marks_the_accepted_record_it_supersedes(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SC-002: the older record's diff is its status line and one Log line.

    Before #891 the author marked the older record by hand after the accept,
    and when nobody did, two accepted records disagreed in the contract. The
    test compares every line because "changes nothing else" is the part of the
    rule a looser check, such as `"superseded" in text`, would miss.
    """
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted")
    new = _record(root, "new", "proposed", supersedes="old")
    before = old.read_text().splitlines()

    result = _accept()

    assert result.exit_code == 0, result.output
    assert "✓ old is superseded by new" in result.output
    date = _accepted_on(new)
    expected = [
        "status: superseded" if line == "status: accepted" else line for line in before
    ] + [f"- {date}  superseded  — by new"]
    assert old.read_text().splitlines() == expected
    assert f"Logged: - {date}  superseded  — by new" in result.output


def test_a_revision_with_no_supersedes_writes_only_its_own_two_lines(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that names no predecessor prints the same two lines it did
    before #891 and leaves every other file as it was."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "old", "accepted")
    _record(root, "new", "proposed")
    before = _snapshot(root)

    result = _accept()

    assert result.exit_code == 0, result.output
    assert len(result.output.strip().splitlines()) == 2
    assert _snapshot(root)["old.md"] == before["old.md"]


def test_reaccepting_an_amended_revision_marks_a_predecessor_still_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accepting an amendment is still an accept of the decision, so a
    predecessor left accepted is marked then."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted")
    _record(root, "new", "accepted", log=_AMENDED_LOG, supersedes="old")

    result = _accept()

    assert result.exit_code == 0, result.output
    assert "amendment accepted" in result.output
    assert "status: superseded\n" in old.read_text()


def test_a_redraw_of_the_revision_leaves_the_predecessor_alone(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A redraw signs off a drawing, not the decision. The predecessor was
    handled when the decision was accepted, so the redraw writes nothing to it."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted")
    _record(root, "new", "accepted", supersedes="old")
    monkeypatch.setattr("wfctl.arch.needs_reaccept", lambda r: False)
    monkeypatch.setattr("wfctl.arch.needs_redraw", lambda r: True)
    monkeypatch.setattr("wfctl.arch.redraw", lambda r, d, c, expect=None: f"- {d}  redrawn     — x")
    before = old.read_bytes()

    result = _accept()

    assert result.exit_code == 0, result.output
    assert "drawing signed off" in result.output
    assert "superseded" not in result.output
    assert old.read_bytes() == before


def test_an_amended_predecessor_is_marked_and_drops_out_of_the_listing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare accept lists an accepted record amended since its acceptance as
    waiting for agreement (#838). Once a revision replaces it, there's nothing
    left to agree to, so the mark takes it off that list."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted", log=_AMENDED_LOG)
    _record(root, "new", "proposed", supersedes="old")

    result = _accept()

    assert result.exit_code == 0, result.output
    assert "status: superseded\n" in old.read_text()
    listing = runner.invoke(app, ["arch", "accept"]).output
    assert "    old\n" not in listing


@pytest.mark.parametrize("error", ["oserror", "valueerror"])
def test_a_mark_that_fails_keeps_the_acceptance_and_prints_the_line_to_add(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    """The revision's `accepted` line is written first and stays. When the
    second write fails, the user gets the one line that finishes the job, in
    the format wfctl would have written, with the path shortened."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted")
    new = _record(root, "new", "proposed", supersedes="old")
    before = old.read_bytes()

    def fail(record: object, date: str, reason: str) -> str:
        if error == "oserror":
            raise OSError("disk full")
        raise ValueError(f"{old} has no status line")

    monkeypatch.setattr("wfctl.arch.supersede", fail)

    result = _accept()

    assert result.exit_code == 1
    assert "status: accepted\n" in new.read_text()
    assert old.read_bytes() == before
    out = result.output
    assert "✗ old could not be marked superseded: " in out
    assert str(old) not in out
    assert "Add this line to its ## Log and set its status to superseded:" in out
    assert f"  - {_accepted_on(new)}  superseded  — by new" in out


@pytest.mark.parametrize(("old_text", "supersedes", "line"), [
    (None, "ghost", "supersedes 'ghost', which is not a record here"),
    (None, "new", "supersedes itself"),
    ("---\nstatus: accepted\n---\n\n# old\n", "old",
     "supersedes 'old', which has no ## Log section to record it in"),
    ("---\nstatus: bogus\n---\n\n# old\n\n## Log\n\n- x\n", "old",
     "supersedes 'old', which has no status wfctl can read"),
])
def test_a_predecessor_the_accept_cannot_mark_refuses_before_any_write(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
    old_text: str | None, supersedes: str, line: str,
) -> None:
    """If the accept found one of these after the revision's write, the
    revision would stay accepted beside a predecessor nobody marked. So each
    one stops the run before either write."""
    root = _arch_root(agent_dir, monkeypatch)
    if old_text is not None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "old.md").write_text(old_text)
    _record(root, "new", "proposed", supersedes=supersedes)
    before = _snapshot(root)

    result = _accept()

    assert result.exit_code == 1, result.output
    assert _snapshot(root) == before
    lines = result.output.splitlines()
    head = lines.index("✗ new cannot be accepted yet.")
    assert lines[head + 1].strip() == line


def test_the_revisions_own_blocker_prints_before_the_supersedes_refusal(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The revision's own problems come first, since the author fixes them in
    the file they already have open."""
    root = _arch_root(agent_dir, monkeypatch)
    root.mkdir(parents=True, exist_ok=True)
    (root / "new.md").write_text(
        "---\nstatus: proposed\nsupersedes: ghost\n---\n\n# new\n\n## Decision\n\nx\n\n"
        "## Log\n\n- 2026-03-14  proposed    — x\n"
    )

    result = _accept()

    assert result.exit_code == 1
    after_head = result.output.split("✗ new cannot be accepted yet.\n", 1)[1].splitlines()
    assert "ghost" not in after_head[0]
    assert any("supersedes 'ghost'" in line for line in after_head[1:])


@pytest.mark.parametrize(("status", "log", "message"), [
    ("proposed", "- 2026-03-14  proposed    — x", "old is proposed, so it stays as it is."),
    ("rejected", "- 2026-03-14  rejected    — x", "old is rejected, so it stays as it is."),
    ("retired", "- 2026-03-14  retired     — x", "old is retired, so it stays as it is."),
    ("superseded", "- 2026-03-14  superseded  — by new",
     "old is already superseded by new."),
    ("superseded", "- 2026-03-14  superseded  — by other",
     "old is already superseded by other, so it stays as it is."),
    ("superseded", "- 2026-03-14  superseded  — x",
     "old is already superseded, so it stays as it is."),
])
def test_a_predecessor_that_is_not_accepted_stays_as_it_is(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
    status: str, log: str, message: str,
) -> None:
    """Only an accepted predecessor is in the contract, so only that one is
    marked. The accept leaves any other status alone and says why."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", status, log=log)
    _record(root, "new", "proposed", supersedes="old")
    before = old.read_bytes()

    result = _accept()

    assert result.exit_code == 0, result.output
    assert f"ℹ {message}" in result.output
    assert old.read_bytes() == before
