"""The next session says when the last stop left the handoff as it found it (#354).

`wfctl end` runs at step 3 of `/end-session` and the agent rewrites the handoff
at step 4, so `end` cannot tell a refreshed handoff from a stale one: at that
moment the old one is always there. What `end` can do is record what the file
held, and `wfctl start` in the next session compares. A handoff that still
matches was not touched after the stop, which is the case where the next
session would otherwise quote last session's first action as this one's.

The design record is `docs/architecture/design/354-end-records-the-handoff-hash.md`.
`NO_COLOR` is set once in `conftest.py`.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import types
from pathlib import Path

from typer.testing import CliRunner

from wfctl import evidence
from wfctl.cli import app
from wfctl.session import _restart, _session

runner = CliRunner()

BRANCH = "418-storyctl"

# A handoff in `worktree-handoff`'s shape: no scaffold title, so neither the
# In Flight check nor the next-action check judges it, and a first action the
# next session would quote.
HANDOFF = (
    "This is a handoff written before the branch existed.\n\n"
    "## Where to start\n"
    "Rebase onto main, then run the suite.\n"
)

STALE = "the handoff hasn't changed since the last stop at"


def _summary(d: types.SimpleNamespace) -> Path:
    return d.agent_dir / "session-summary.md"


def _events(d: types.SimpleNamespace) -> list[dict]:
    lines = (d.agent_dir / "events.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _stops(d: types.SimpleNamespace) -> list[dict]:
    return [e for e in _events(d) if e.get("event") == "end"]


def _append(d: types.SimpleNamespace, record: dict) -> None:
    with open(d.agent_dir / "events.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")


def _stop_over(d: types.SimpleNamespace, handoff: str | bytes | None) -> dict:
    """`start`, put the handoff in place, `end`; return the stop it recorded.

    The log then holds a `start` and the `end` under test, which is the shape
    every integration case below starts from unless it says otherwise.
    """
    runner.invoke(app, ["start"])
    if isinstance(handoff, bytes):
        _summary(d).write_bytes(handoff)
    elif handoff is not None:
        _summary(d).write_text(handoff)
    result = runner.invoke(app, ["end", "--continued"])
    assert result.exit_code == 0, result.output
    return _stops(d)[-1]


def _start(d: types.SimpleNamespace) -> str:
    result = runner.invoke(app, ["start"])
    assert result.exit_code == 0, result.output
    return result.output


def _line(ts: str) -> str:
    return (
        f"⚠ the handoff hasn't changed since the last stop at {ts}, "
        "so it may be from before that session."
    )


# --- the digest ------------------------------------------------------------


def test_the_digest_ignores_the_section_the_restart_appends() -> None:
    """C9. The restart's amend rewrites the file after the stop, and it also
    trims trailing newlines on the way (`body.rstrip("\\n") + "\\n"`). A digest
    that saw either would read every restarted session as refreshed, which is
    the case where the handoff matters most."""
    before = HANDOFF + "\n\n"
    after = (
        before.rstrip("\n") + "\n" + "\n"
        f"{_session.RESTART_NOTE_HEADING}\n\n- 2026-12-13T19:00:00Z — push\n"
    )

    assert _session.handoff_digest(before) == _session.handoff_digest(after)
    assert _session.handoff_digest(HANDOFF) != _session.handoff_digest(
        HANDOFF + "- one more line\n"
    )


def test_the_amend_and_the_digest_share_one_heading() -> None:
    """C17. Two copies of the heading drift apart with nothing going red, and
    then the amend counts as a refresh again. A heading that only looks like it
    is a person's edit, and counts as a change."""
    source = inspect.getsource(_restart.amend_summary_for_late_events)
    assert "RESTART_NOTE_HEADING" in source
    assert "## Recorded After" not in source

    near_miss = HANDOFF + "\n## Recorded after this summary\n\n- pushed\n"
    assert _session.handoff_digest(near_miss) != _session.handoff_digest(HANDOFF)


# A handoff whose In Flight section sits between two others, as the end-session
# template puts it, so a cut that runs to the end of the file would show.
IN_FLIGHT_HANDOFF = (
    "This is a handoff written before the branch existed.\n\n"
    "## In Flight\n\n"
    "- Nothing; between tasks\n\n"
    "## Where to start\n"
    "Rebase onto main, then run the suite.\n"
)


def _with_question(handoff: str) -> str:
    return handoff.replace(
        "- Nothing; between tasks\n",
        "- Asked the maintainer: run the review? No answer yet.\n",
    )


def test_recording_a_question_in_in_flight_is_not_a_refresh() -> None:
    """#434 PR-041. The agent writes a question it asks to In Flight in the same
    turn (FR-015). If that write changed the digest, an outdated handoff would
    read as current the moment a question is recorded, and the next session
    would quote its stale first action. The maintainer ruled that In Flight is
    left out of the check."""
    assert _session.handoff_digest(IN_FLIGHT_HANDOFF) == _session.handoff_digest(
        _with_question(IN_FLIGHT_HANDOFF)
    )


def test_an_edit_outside_in_flight_still_counts_as_a_refresh() -> None:
    """The exclusion ends at the next section. A cut that ran to the end of the
    file would hide a rewritten first action, which is the refresh the check
    exists to see."""
    rewritten = IN_FLIGHT_HANDOFF.replace("Rebase onto main", "Open the PR")

    assert _session.handoff_digest(rewritten) != _session.handoff_digest(
        IN_FLIGHT_HANDOFF
    )


def test_start_still_warns_after_a_question_is_recorded(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The end-to-end case: a kept handoff, then a question written to In Flight
    before the next start. The warning has to survive the write."""
    stop = _stop_over(storyctl_dir, IN_FLIGHT_HANDOFF)
    _summary(storyctl_dir).write_text(_with_question(IN_FLIGHT_HANDOFF))

    assert _line(stop["ts"]) in _start(storyctl_dir)


def test_a_write_that_creates_the_in_flight_section_is_not_a_refresh() -> None:
    """A `worktree-handoff` document has no In Flight section, so the first
    question recorded adds the heading and the blank line before it."""
    created = HANDOFF + "\n## In Flight\n\n- Asked: run the review?\n"

    assert _session.handoff_digest(created) == _session.handoff_digest(HANDOFF)


def test_an_in_flight_entry_over_several_lines_is_not_a_refresh() -> None:
    """A quoted question runs over lines, and some of them hold `##` without
    being a section heading."""
    longer = IN_FLIGHT_HANDOFF.replace(
        "- Nothing; between tasks\n",
        "- Asked the maintainer:\n  ## In the reply, pick one\n\n  run it, or hold?\n",
    )

    assert _session.handoff_digest(longer) == _session.handoff_digest(
        IN_FLIGHT_HANDOFF
    )


def test_a_stop_recorded_before_the_in_flight_rule_still_warns(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A stop that an older wfctl recorded hashed In Flight in. Without a
    fallback, the first session after the upgrade loses the warning on every
    branch whose handoff was kept, which is the stale case #354 exists for."""
    stop = _stop_over(storyctl_dir, IN_FLIGHT_HANDOFF)
    events = _events(storyctl_dir)
    for e in events:
        if e is not None and e.get("event") == "end":
            e["summary_sha256"] = hashlib.sha256(
                IN_FLIGHT_HANDOFF.rstrip("\n").encode("utf-8")
            ).hexdigest()
    (storyctl_dir.agent_dir / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events)
    )

    assert _line(stop["ts"]) in _start(storyctl_dir)


# --- which stop is last ------------------------------------------------------


def test_the_last_stop_reader_agrees_with_last_stop(tmp_path: Path) -> None:
    """C16. `last_stop` routes start-session; the new reader picks the stop the
    check compares. Two scans of one log can disagree about which line is last,
    and then the warning describes a stop the routing never read."""
    lines = [
        json.dumps({"ts": "t1", "event": "end", "branch": BRANCH, "continued": True}),
        json.dumps({"ts": "t2", "event": "end", "continued": False}),
        json.dumps({"ts": "t3", "event": "end", "branch": "other", "continued": True}),
        '{"ts": "t4", "event": "end", "bra',
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(lines) + "\n")

    stop = evidence.last_stop_event(tmp_path, BRANCH)

    assert stop is not None and stop["ts"] == "t2"
    assert evidence.last_stop(tmp_path, BRANCH) == "wrapped"


def test_another_branchs_later_stop_is_not_this_branchs(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C12. A shared state folder can hold stops for several branches."""
    stop = _stop_over(storyctl_dir, HANDOFF)
    _append(storyctl_dir, {"ts": "2099-01-01T00:00:00Z", "event": "end",
                           "branch": "other", "summary_written": True})

    assert _session.stale_handoff_since(storyctl_dir.agent_dir, BRANCH) == stop["ts"]


# --- what `end` records ------------------------------------------------------


def test_end_records_whether_it_wrote_the_handoff_and_its_digest(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C10. The two facts `start` needs, taken at the only moment they can be."""
    wrote = _stop_over(storyctl_dir, None)
    assert wrote["summary_written"] is True
    assert wrote["summary_sha256"] == _session.handoff_digest(
        _summary(storyctl_dir).read_text()
    )

    _summary(storyctl_dir).write_text(HANDOFF)
    runner.invoke(app, ["end"])
    kept = _stops(storyctl_dir)[-1]
    assert kept["summary_written"] is False
    assert kept["summary_sha256"] == _session.handoff_digest(HANDOFF)


def test_an_unreadable_handoff_records_the_stop_without_a_digest(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C11. An operator may be stopping because they cannot write the handoff.
    The stop has to land whatever the file holds."""
    stop = _stop_over(storyctl_dir, b"\xff\xfe not utf-8\n")

    assert stop["summary_written"] is False
    assert "summary_sha256" not in stop


def test_ends_output_over_a_kept_handoff_is_unchanged(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C21. The new fields go on the event and nowhere else: `end-session`
    step 3 quotes this output, and a line added here would contradict it."""
    runner.invoke(app, ["start"])
    _summary(storyctl_dir).write_text(HANDOFF)

    result = runner.invoke(app, ["end"])

    lines = result.output.splitlines()
    assert len(lines) == 3, result.output
    assert lines[0].startswith("✓ Session closed — ")
    assert lines[1].startswith("  Summary: ")
    assert lines[2].startswith("  ⚠ kept — this session wrote nothing; last modified ")


# --- the warning -------------------------------------------------------------


def test_start_warns_when_the_kept_handoff_was_not_touched(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C1. The case #354 is about: a bare `end`, a skipped step 4, or a run cut
    off before it all leave this state."""
    stop = _stop_over(storyctl_dir, HANDOFF)

    assert _line(stop["ts"]) in _start(storyctl_dir)


def test_start_says_nothing_once_the_handoff_was_rewritten(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C2. The normal session: `end`, then step 4 rewrites the file."""
    _stop_over(storyctl_dir, HANDOFF)
    _summary(storyctl_dir).write_text(HANDOFF + "\n## Next Session TODO\n- [ ] ship it\n")

    assert STALE not in _start(storyctl_dir)


def test_the_restarts_note_is_not_a_refresh(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C3. The restart folds late events into the file just before it clears.
    That changes the bytes, and it is wfctl's note, not the session's handoff."""
    stop = _stop_over(storyctl_dir, HANDOFF)
    _append(storyctl_dir, {"ts": "2026-12-13T23:59:59Z", "event": "notify-action",
                           "action": "push"})
    events = _events(storyctl_dir)
    end_pos = max(i for i, e in enumerate(events) if e.get("event") == "end")
    _restart.amend_summary_for_late_events(storyctl_dir.agent_dir, events, end_pos)
    assert _session.RESTART_NOTE_HEADING in _summary(storyctl_dir).read_text()

    assert _line(stop["ts"]) in _start(storyctl_dir)


def test_the_warning_repeats_on_every_start(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C8. `/start-session` runs `start` on every handoff, and the line is still
    true until somebody changes the file."""
    stop = _stop_over(storyctl_dir, HANDOFF)

    assert _line(stop["ts"]) in _start(storyctl_dir)
    second = _start(storyctl_dir)
    assert "Already initialized" in second
    assert _line(stop["ts"]) in second


def test_the_line_reads_as_the_contract_and_follows_the_in_flight_line(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C18. One string per state, and it says only what was observed: the file
    is unchanged since a stop. Who wrote it is #239's unknowable question."""
    handoff = (
        f"{_session._TEMPLATE_MARK} 2026-12-12 — {BRANCH}\n\n"
        f"{_session.IN_FLIGHT}\n\n{_session.IN_FLIGHT_PLACEHOLDER}\n\n"
        f"{_session.NEXT_SESSION_TODO}\n\n- [ ] rebase onto main\n"
    )
    stop = _stop_over(storyctl_dir, handoff)

    out = _start(storyctl_dir)

    assert _line(stop["ts"]) in out
    assert out.index("in-flight section unfilled") < out.index(STALE)
    stale = next(line for line in out.splitlines() if STALE in line)
    assert "wrote" not in stale and "written by" not in stale


def test_only_the_last_stop_on_the_branch_counts(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C19. Stops pile up on a long-lived branch; the one before the last says
    nothing about the session that just ended."""
    _stop_over(storyctl_dir, HANDOFF)
    assert STALE in _start(storyctl_dir)
    _summary(storyctl_dir).write_text(HANDOFF + "- refreshed\n")
    assert STALE not in _start(storyctl_dir)

    runner.invoke(app, ["end"])
    second = _stops(storyctl_dir)[-1]

    assert _line(second["ts"]) in _start(storyctl_dir)


# --- the quiet states ------------------------------------------------------


def test_a_scaffold_nobody_filled_is_left_to_the_in_flight_line(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C4. An unfilled scaffold holds no old prose, and start-session asks
    rather than acts on it."""
    _stop_over(storyctl_dir, None)

    out = _start(storyctl_dir)

    assert "in-flight section unfilled" in out
    assert STALE not in out


def test_a_second_stop_over_an_unfilled_scaffold_stays_quiet(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C26. The second `end` keeps the scaffold, so it records it as kept. Its
    next-action section is still the placeholder, so there is nothing to act on."""
    _stop_over(storyctl_dir, None)
    runner.invoke(app, ["end"])
    assert _stops(storyctl_dir)[-1]["summary_written"] is False

    out = _start(storyctl_dir)

    assert "in-flight section unfilled" in out
    assert STALE not in out


def test_no_stop_on_the_branch_means_no_warning(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C5. A fresh worktree: `worktree-handoff` copied a handoff in, and no
    session has stopped yet."""
    _summary(storyctl_dir).write_text(HANDOFF)

    assert STALE not in _start(storyctl_dir)


def test_no_event_log_at_all_means_no_warning(tmp_path: Path) -> None:
    """C22."""
    (tmp_path / "session-summary.md").write_text(HANDOFF)

    assert _session.stale_handoff_since(tmp_path, BRANCH) is None


def test_a_stop_from_an_older_wfctl_reads_as_unknown(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C6. Every stop recorded before this change has no digest."""
    runner.invoke(app, ["start"])
    _summary(storyctl_dir).write_text(HANDOFF)
    _append(storyctl_dir, {"ts": "2026-12-13T19:00:00Z", "event": "end",
                           "branch": BRANCH, "continued": True})

    assert STALE not in _start(storyctl_dir)


def test_malformed_stop_fields_read_as_unknown(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C20. The log is a file a person can edit. A wrong type means unknown,
    never a crash in the command that opens every session."""
    runner.invoke(app, ["start"])
    _summary(storyctl_dir).write_text(HANDOFF)
    digest = _session.handoff_digest(HANDOFF)
    for fields in (
        {"summary_written": False, "summary_sha256": 12345},
        {"summary_sha256": digest},
        {"summary_written": "false", "summary_sha256": digest},
    ):
        _append(storyctl_dir, {"ts": "2026-12-13T19:00:00Z", "event": "end",
                               "branch": BRANCH, **fields})

        assert STALE not in _start(storyctl_dir), fields


def test_a_deleted_handoff_means_no_warning(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C7."""
    _stop_over(storyctl_dir, HANDOFF)
    _summary(storyctl_dir).unlink()

    assert STALE not in _start(storyctl_dir)


def test_an_unreadable_handoff_means_no_warning(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C23. Invalid UTF-8 raises `UnicodeDecodeError`, a `ValueError`."""
    _stop_over(storyctl_dir, HANDOFF)
    _summary(storyctl_dir).write_bytes(b"\xff\xfe" + HANDOFF.encode())

    assert STALE not in _start(storyctl_dir)


def test_an_empty_handoff_means_no_warning(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C25. Nothing in the file, so nothing for the next session to act on."""
    for handoff in ("", "\n\n\n"):
        _stop_over(storyctl_dir, handoff)

        assert STALE not in _start(storyctl_dir), repr(handoff)


def test_status_session_lists_the_stale_handoff_once_as_a_notice(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C15 said the line belongs to `start` alone. Since #434 the briefing is
    written from `status --session`, so the report lists the fact too, once, as
    a notice. `start`'s own sentence still prints only there."""
    stop = _stop_over(storyctl_dir, HANDOFF)
    runner.invoke(app, ["start"])

    result = runner.invoke(app, ["status", "--session"])

    assert result.output.count(f"  ⚠ {STALE} {stop['ts']}\n") == 1
    assert "so it may be from before that session" not in result.output


def test_a_timestamp_carrying_markup_prints_as_written(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The log is a file a person can edit, and the timestamp goes into a rich
    markup string. Unescaped, a `[/bold]` in it raised MarkupError and stopped
    the command that opens every session."""
    runner.invoke(app, ["start"])
    _summary(storyctl_dir).write_text(HANDOFF)
    _append(storyctl_dir, {"ts": "[/bold]2026", "event": "end", "branch": BRANCH,
                           "summary_written": False,
                           "summary_sha256": _session.handoff_digest(HANDOFF)})

    result = runner.invoke(app, ["start"])

    assert result.exit_code == 0, result.output
    assert _line("[/bold]2026") in result.output


def test_a_refresh_written_below_an_old_restart_note_counts(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """A restart note from an earlier session stays in the file until someone
    rewrites it. When the next session appends its refresh below that note, the
    digest cut everything from the first note heading on, so the refresh was
    invisible and `start` warned about a handoff that had changed."""
    old_note = (f"\n{_session.RESTART_NOTE_HEADING}\n\n"
                "- 2026-12-13T18:00:00Z — push\n")
    _stop_over(storyctl_dir, HANDOFF + old_note)
    assert STALE in _start(storyctl_dir)

    with _summary(storyctl_dir).open("a") as f:
        f.write("\n## Session 2\n\n- [ ] the new first action\n")

    assert STALE not in _start(storyctl_dir)


def test_the_restarts_note_is_ignored_after_several_amends() -> None:
    """Each restart appends another section under the same heading, and none of
    them is a refresh."""
    note = (f"\n{_session.RESTART_NOTE_HEADING}\n\n"
            "- 2026-12-13T18:00:00Z — push\n")
    once = _session.handoff_digest(HANDOFF + note)

    assert once == _session.handoff_digest(HANDOFF)
    assert _session.handoff_digest(HANDOFF + note + note) == once


def test_a_timestamp_with_a_line_break_stays_on_one_line(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The warning is one line. A hand-edited timestamp carrying a newline
    split it across two, so the second half read as a line of its own."""
    runner.invoke(app, ["start"])
    _summary(storyctl_dir).write_text(HANDOFF)
    _append(storyctl_dir, {"ts": "2026\nforged", "event": "end", "branch": BRANCH,
                           "summary_written": False,
                           "summary_sha256": _session.handoff_digest(HANDOFF)})

    out = _start(storyctl_dir)

    warning = [line for line in out.splitlines() if STALE in line]
    assert len(warning) == 1
    assert "forged" in warning[0]
    assert not any(line.startswith("forged") for line in out.splitlines())


def test_a_new_restart_note_below_an_old_one_and_a_refresh_is_no_refresh(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """The stop records a handoff holding an old note with a refresh below it,
    and the restart then appends a new note. A digest that cut at the first
    heading whenever the file ends in a note would drop the refresh too, so the
    two digests would differ and a restarted session would get no warning."""
    old_note = (f"\n{_session.RESTART_NOTE_HEADING}\n\n"
                "- 2026-12-13T18:00:00Z — push\n")
    refresh = "\n## Session 2\n\n- [ ] the new first action\n"
    _stop_over(storyctl_dir, HANDOFF + old_note + refresh)
    _append(storyctl_dir, {"ts": "2026-12-13T21:00:00Z",
                           "event": "notify-action", "action": "push"})
    events = _events(storyctl_dir)
    end_pos = max(i for i, e in enumerate(events) if e.get("event") == "end")
    _restart.amend_summary_for_late_events(storyctl_dir.agent_dir, events, end_pos)
    assert _summary(storyctl_dir).read_text().count(
        _session.RESTART_NOTE_HEADING) == 2

    assert STALE in _start(storyctl_dir)


def test_a_restart_note_with_a_multi_line_action_is_still_no_refresh(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """`report-action` takes free text, and the amend wrote it verbatim, so an
    action with a newline left a line the digest couldn't read as the note's.
    The note then counted as a refresh and the warning went quiet (code run
    002, c1, c2 and c3)."""
    stop = _stop_over(storyctl_dir, HANDOFF)
    _append(storyctl_dir, {"ts": "2026-12-13T23:59:59Z", "event": "notify-action",
                           "action": "push\nto origin"})
    events = _events(storyctl_dir)
    end_pos = max(i for i, e in enumerate(events) if e.get("event") == "end")
    _restart.amend_summary_for_late_events(storyctl_dir.agent_dir, events, end_pos)

    assert _line(stop["ts"]) in _start(storyctl_dir)


def test_the_amend_writes_each_entry_on_one_line() -> None:
    """The reader parses the note a line at a time, so the writer is the side
    that has to keep an entry on one line, whatever the action holds."""
    entry = _session.restart_note_entry("2026-12-13T23:59:59Z", "push\r\nto\x1borigin")
    assert "\n" not in entry and "\r" not in entry and "\x1b" not in entry
    assert _session._is_note_line(entry)
