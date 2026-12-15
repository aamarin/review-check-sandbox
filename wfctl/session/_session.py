"""The handoff a session leaves for the next one, and the caller's identity.

What a session file holds is what re-derivation cannot reach. Everything else —
the issue, the branch, the pipeline step, the next command, when it last moved —
is computed from artifacts on every read, so nothing here caches a conclusion
about it (`session-state-is-re-derived`).

The event log and the approval mode belong to evidence, which the domain page
gives them to, so who holds the branch, whether a session started, and the
blocks an agent reported are read from `wfctl.evidence`. What stays here is the
handoff, and which host variable carries the caller's identity.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from wfctl.core import append_event, write_atomic
from wfctl.evidence import identity, last_stop_event, read_events


class Observations(NamedTuple):
    """What `end` could see at the moment it ran. No conclusion among them.

    Each field is a reading, not a verdict: where the pipeline stands, whether
    the boundary question was answered, whether the tree has uncommitted work.
    "Complete" is not here because it is not observable — that is #70.
    """

    step: str
    boundary: str
    tree: str


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Each agent's own session variable, keyed by the name a developer puts in
# `WFCTL_AGENT` (`session-identity-from-named-agent`). An entry is added only once
# someone has measured what that host exports to a shell. A misspelled name only
# leaves the holder `unknown`, but a variable that holds something other than the
# conversation's id gives a wrong holder. Codex and Copilot are absent until
# someone repeats the 2026-09-13 measurement against a current release of each.
AGENT_SESSION_VARIABLES = {
    "claude": "CLAUDE_CODE_SESSION_ID",
}


def end_refuses(holder: str) -> bool:
    """Whether `wfctl end` refuses a caller in this holder relation.

    One answer for the two places that need it: `end` itself, and the session
    restart, which asks before it types `/end-session restart` so it never starts
    a sequence `end` will stop partway (#1107). Two copies of the rule would drift
    the first time `end` learned a new state, and the restart would go back to
    typing into a refusal it couldn't see coming.

    `"none"` and `"other"` refuse. `"unknown"` passes, so a host with no session
    variable keeps the behaviour it had before identities existed.
    """
    return holder in ("none", "other")


def presented_identity(
    presented: str | None, environ: Mapping[str, str]
) -> str | None:
    """The caller's identity: what it presented, else its agent's own variable.

    `presented` is `--session-id` or `WFCTL_SESSION_ID`, already merged by the
    caller, so the agent's variable is only ever the last resort. A blank value at
    either step reads as absent and falls through, for the reason `identity`
    gives. The agent comes from `WFCTL_AGENT` and from nowhere else: a nested
    agent carries its parent's variable beside its own, so checking which
    variables are set would let the lookup order pick the conversation.
    """
    caller = identity(presented)
    if caller is not None:
        return caller
    variable = AGENT_SESSION_VARIABLES.get(environ.get("WFCTL_AGENT", ""))
    return identity(environ.get(variable)) if variable else None


# The two halves of the handoff's next-action section, named once. `end`
# recognises an unfilled section by them and the template writes it from them,
# so the two cannot drift apart into a warning that never fires.
NEXT_SESSION_TODO = "## Next Session TODO"
NEXT_ACTION_PLACEHOLDER = "- [ ] (fill in)"

# The section holding what the session was in the middle of. It is rendered here
# rather than left to `end-session`'s prose because this is the file an
# unattended restart edits: a section already present as a placeholder is a slot,
# and an instruction to add one is a step that gets skipped under exactly the
# context pressure that fired the restart (#397).
#
# Above `NEXT_SESSION_TODO` for reading order and to match step 4's template: the
# request that was cut off is context for the instruction below it. Not for
# safety — `names_no_first_action` breaks on the first `## `, so this section
# could sit either side of that heading without reaching its scan.
IN_FLIGHT = "## In Flight"
IN_FLIGHT_PLACEHOLDER = "- (fill in)"
# What `end-session` writes when nothing was cut off. It's the section's
# ordinary answer, so the session report gives no notice for it (#434).
NOTHING_IN_FLIGHT = "Nothing; between tasks"
_LIST_MARKER = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+")


def in_flight_unfilled(summary: str) -> bool:
    """Was this handoff's in-flight section left as the template wrote it?

    `a-rule-is-expressed-as-a-check`: a violation of "fill this in" is visible in
    `session-summary.md`, which the work already produces, so the rule is a check
    over that artifact or it is the rule's absence documented. `end-session`'s
    prose states it; this is what observes it.

    **It cannot fire where the rule binds, and that is the point.** `end` writes
    the scaffold at step 3 and the agent fills it at step 4, so every reader
    inside `end` — the `--continued` warning included — sees the placeholder on
    every run by construction and can say nothing about what came after. The
    reader that runs on the far side is `wfctl start`, in the session the restart
    spawned, which is why the warning lands there and reads as a report on the
    session before rather than a nudge to the one being closed.

    So what this buys is not prevention. It is that a request dropped under
    context pressure stops being silent: today an agent that skips the section
    leaves nobody who knows it was ever asked, and `/start-session` suppresses
    the placeholder rather than reporting it as a request nobody made. Holding
    the restart until the section is filled would prevent it, and that is
    `_restart.py`'s to do (#425); the two compose, and this stops firing when it
    lands.

    `_TEMPLATE_MARK` first, for `names_no_first_action`'s reason: a `worktree-handoff`
    document uses its own shape and never carries this section, so a file `end`
    did not write is not judged at all rather than judged absent.
    """
    if _TEMPLATE_MARK not in summary or IN_FLIGHT not in summary:
        return False
    body = summary[summary.index(IN_FLIGHT) + len(IN_FLIGHT) :]
    # To the next heading, so a section someone filled in *below* this one does
    # not answer for it — the same bound `names_no_first_action` walks.
    for line in body.splitlines():
        if line.startswith("## "):
            break
        stripped = line.strip()
        if stripped and stripped != IN_FLIGHT_PLACEHOLDER:
            return False
    return True


def in_flight_entries(summary: str) -> int:
    """How many entries In Flight holds that the next session has to hear about.

    Zero for a section holding only `NOTHING_IN_FLIGHT`, the ordinary answer,
    with or without its list marker or a sentence after it, and zero for a
    section that is missing. Every handoff is read, not only one `end` wrote,
    since step 8 of `start-session` saves its question in whichever one the
    branch has.

    A line that isn't indented starts an entry when it's a list item or follows
    a blank line, and other lines belong to the entry above them. The ordinary
    answer has nothing to belong to it but the rest of its own sentence, so an
    indented list item or paragraph under it is an entry too. So is a line right
    under it that isn't indented, when the answer is a list item.
    """
    entries: list[str] = []
    inside = after_blank = ordinary = listed = False
    for line in summary.splitlines():
        if line.startswith("## "):
            inside = line.rstrip() == IN_FLIGHT
            continue
        if not inside or line.strip() == IN_FLIGHT_PLACEHOLDER:
            continue
        marker = _LIST_MARKER.match(line)
        text = line[marker.end():].strip() if marker else line.strip()
        if not text:
            after_blank = True
            continue
        separate = marker is not None or after_blank
        after_blank = False
        if not entries or not line[0].isspace():
            if not entries or separate or (ordinary and listed):
                entries.append(text)
                ordinary, listed = text.startswith(NOTHING_IN_FLIGHT), marker is not None
        elif ordinary and separate:
            entries.append(text)
    return sum(1 for entry in entries if not entry.startswith(NOTHING_IN_FLIGHT))


# The line that says `end` wrote this file: the title `_render_session_summary`
# opens with, which `end-session`'s own fill-in template repeats verbatim.
#
# Not `**Step**:`, which this was first and is too weak to carry it. That is an
# ordinary label, so a handoff reporting its own pipeline position under the same
# word reads as a summary `end` wrote — and since `worktree-handoff` forbids a
# `## Next Session TODO`, the false warning this mark exists to prevent comes
# straight back. A document has to title itself a session summary to collide
# with this one.
_TEMPLATE_MARK = "# Session Summary:"


def _render_session_summary(branch: str, observed: Observations) -> str:
    """The handoff, headed by what `end` could see rather than what it hoped.

    `**Status**: complete` used to sit here. Nothing observed it — `end` wrote
    the word on every run, including one that closed a session with half the
    tasks open and a dirty tree (#70). What replaces it is three facts and no
    conclusion drawn from them; the reader draws their own, which is the whole
    difference.

    Prose below stays as it is. A handoff whose sections were never filled in
    must read as unfilled, and nothing above them may claim otherwise.
    """
    now = _now_utc()
    return (
        f"# Session Summary: {now[:10]} — {branch}\n\n"
        f"**End**: {now}\n"
        f"**Step**: {observed.step}\n"
        f"**Boundary**: {observed.boundary}\n"
        f"**Tree**: {observed.tree}\n\n"
        f"## What We Accomplished\n\n"
        f"- (fill in)\n\n"
        f"{IN_FLIGHT}\n\n"
        f"{IN_FLIGHT_PLACEHOLDER}\n\n"
        f"{NEXT_SESSION_TODO}\n\n"
        f"{NEXT_ACTION_PLACEHOLDER}\n"
    )


def names_no_first_action(summary: str) -> bool:
    """Is this handoff's next-action section still the template's?

    Beside the renderer above and reading the same constants, because the only
    thing that can recognise the placeholder is whatever writes it. A copy of the
    literal in the command that prints the warning would go on matching the old
    text after the template moved on, and the warning would die with nothing
    going red.

    The question is narrow on purpose: whether the section was *ever filled in*,
    not whether what fills it names a usable first action. The second is step 8's
    judgment — its gate is quoting a literal sentence — and `end` has no way to
    reach it. Answering the narrow one is what lets `end` speak at the last
    moment the operator is still there to fix it (FR-013).

    **A file `end` did not write is not judged at all**, and a missing section is
    the case that turns on it. `worktree-handoff` tells handoff authors in as
    many words not to add a `Next Session TODO` — the sentence it can quote goes
    in that document's own shape — so reading "no section" as "no first action"
    warns on every fresh worktree, which is #352's own scenario and the one place
    the handoff is most likely to be complete. `_TEMPLATE_MARK` is the title
    `end` writes and `end-session` repeats, which no handoff carries by accident.
    """
    if _TEMPLATE_MARK not in summary:
        return False
    if NEXT_SESSION_TODO not in summary:
        return True
    body = summary[summary.index(NEXT_SESSION_TODO) + len(NEXT_SESSION_TODO) :]
    # To the next heading, so a section someone filled in *below* this one does
    # not answer for it.
    for line in body.splitlines():
        if line.startswith("## "):
            break
        stripped = line.strip()
        if stripped and stripped != NEXT_ACTION_PLACEHOLDER:
            return False
    return True


def end(
    agent_dir: Path, branch: str, observed: Observations, *, continued: bool
) -> tuple[Path, bool]:
    """Write session-summary.md if absent; return its path and whether it wrote.

    The observations are passed in rather than taken here: the caller has
    already built the report, and a second inference is a second chance to
    disagree with the line it is about to print.

    `continued` says whether the work carries on, and it is the caller's to
    declare — keyword-only and with no default, so a call site that has not
    thought about it does not compile rather than quietly recording a wrap-up.
    `end` cannot conclude it: `**Status**: complete` was written on every run
    including one that closed with half the tasks open, and #70 removed it
    because nothing observed the word. What `end` can observe is that it was
    told, and that is the whole of what goes in the log.

    Written once. A second `end` must not overwrite prose a human or agent
    filled in between the two.

    The flag is returned because only this function knows which of the two
    happened, and the caller reports it. Whether the file was written is not
    re-derivable afterwards: the kept file and a freshly written one are both
    just a `session-summary.md` sitting there, and the mtime cannot separate
    them either — `worktree-handoff` copies a handoff in after the branch's
    first `start` event, so "older than the session" classifies a handoff as
    stale (#239).
    """
    summary_file = agent_dir / "session-summary.md"
    written = not summary_file.exists()
    if written:
        write_atomic(summary_file, _render_session_summary(branch, observed))

    # What the file holds as the stop is recorded, so the next `start` can tell
    # whether anything touched it afterwards (#354). Taken here because nothing
    # later can: step 4 rewrites the file, and previous versions aren't kept.
    # Left off when the file won't read, which `start` treats as unknown, so a
    # stop is recorded whatever the handoff holds.
    digest = _read_digest(summary_file)
    stamp: dict[str, object] = {"summary_written": written}
    if digest is not None:
        stamp["summary_sha256"] = digest
    append_event(
        agent_dir, "end", branch=branch, step=observed.step, continued=continued,
        **stamp,
    )
    return summary_file, written


# The heading `_restart.amend_summary_for_late_events` opens its section with.
# Named here, beside the digest that has to skip it, so the two can't drift
# apart: a renamed heading would otherwise make every restart count as a
# refresh, and nothing would go red.
RESTART_NOTE_HEADING = "## Recorded After This Summary Was Written"


def _is_note_line(line: str) -> bool:
    """A line the restart's amend writes: its heading, a blank, or an entry."""
    return (line == RESTART_NOTE_HEADING or not line.strip()
            or _NOTE_ENTRY.match(line) is not None)


# The amend writes each entry as `- <ts> — <action>`.
_NOTE_ENTRY = re.compile(r"- \S+ — ")


def one_line(text: str) -> str:
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def restart_note_entry(ts: object, action: object) -> str:
    """One entry of the restart's note, as `_NOTE_ENTRY` reads it back.

    The digest reads the note a line at a time, and `report-action` takes free
    text, so a newline in an action would leave a line that isn't the note's
    and the note would count as a refresh. Control characters print escaped,
    and whitespace goes from the timestamp, whose slot `\\S+` matches.
    """
    stamp = "".join(one_line(str(ts)).split()) or "?"
    return f"- {stamp} — {one_line(str(action))}"


def _without_in_flight(lines: list[str]) -> list[str]:
    """The lines with every `## In Flight` section left out, up to the next
    `## ` heading.

    The agent writes a question it asks, or a decision it's given, to In Flight
    in the same turn (#434 FR-015). If that write counted, recording an open
    question would make an outdated handoff read as current, and the next
    session would quote its stale first action. The maintainer ruled that In
    Flight is left out of the check (#434 PR-041). A digest `end` recorded
    before this rule is matched by `legacy_handoff_digest` instead.
    """
    kept: list[str] = []
    skipping = False
    for line in lines:
        if line == IN_FLIGHT:
            skipping = True
            continue
        if skipping and line.startswith("## "):
            skipping = False
        if not skipping:
            kept.append(line)
    return kept


def _handoff_body(text: str, *, keep_in_flight: bool = False) -> str:
    """The handoff without the restart's notes or In Flight, and without
    trailing newlines. `keep_in_flight` gives the body an older wfctl hashed.

    Only the notes at the end of the file go, from the earliest heading that
    nothing but note lines follows. A note left by an earlier session stays put
    until someone rewrites the file, and a refresh appended below it has to
    change the digest. The trailing newlines go too because the amend rewrites
    them: it writes `body.rstrip("\\n") + "\\n"` before its section.
    """
    lines = text.splitlines()
    cut = len(lines)
    for i in range(len(lines) - 1, -1, -1):
        if not _is_note_line(lines[i]):
            break
        if lines[i] == RESTART_NOTE_HEADING:
            cut = i
    body = lines[:cut] if keep_in_flight else _without_in_flight(lines[:cut])
    return "\n".join(body).rstrip("\n")


def handoff_digest(text: str) -> str:
    """The digest `end` records and `start` compares, as SHA-256 hex.

    Over the text rather than the file's modification time, because the restart
    rewrites the file after the stop, and a time would read that as a refresh.
    The design record is `354-end-records-the-handoff-hash`.
    """
    return hashlib.sha256(_handoff_body(text).encode("utf-8")).hexdigest()


def legacy_handoff_digest(text: str) -> str:
    """The digest a stop recorded before In Flight was left out (#434).

    Without it, a stop recorded by an older wfctl matches no handoff, and the
    first session after the upgrade loses the stale warning on every branch
    whose handoff was kept. It matches only an unchanged file, so an In Flight
    edit after such a stop reads as a refresh, as it did before. The fallback
    stops mattering once every branch's last stop is newer, and can go then.
    """
    body = _handoff_body(text, keep_in_flight=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _read_handoff(summary_file: Path) -> str | None:
    """The handoff's text, or None when it is missing or isn't UTF-8.

    `ValueError` as well as `OSError`, since invalid UTF-8 raises
    `UnicodeDecodeError`, which is a `ValueError`. Decoding with `replace`
    instead would give two different unreadable files the same digest.
    """
    try:
        return summary_file.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _read_digest(summary_file: Path) -> str | None:
    text = _read_handoff(summary_file)
    return None if text is None else handoff_digest(text)


def stale_handoff_since(agent_dir: Path, branch: str) -> str | None:
    """When the branch's last stop was, if the handoff hasn't changed since.

    Returns the stop's timestamp when that stop kept an existing handoff and the
    handoff still matches the digest it recorded; None in every other case.
    None means "nothing to say", never "fresh": an older stop with no digest, a
    field of the wrong type, and an unreadable file are all unknown.

    Two states stay quiet although the file is unchanged, because the next
    session has no first action to quote from it: an empty handoff, and one
    whose `Next Session TODO` is still the placeholder. The second covers a
    second `end` over a scaffold nobody filled, and the In Flight check already
    reports that one.

    What this can't separate is a session that rewrote the handoff before
    running `end`. Its file is current and unchanged since the stop, which is
    why the warning says "may".
    """
    stop = last_stop_event(agent_dir, branch)
    if stop is None or stop.get("summary_written") is not False:
        return None
    recorded = stop.get("summary_sha256")
    if not isinstance(recorded, str):
        return None
    text = _read_handoff(agent_dir / "session-summary.md")
    if text is None or not _handoff_body(text).strip():
        return None
    if names_no_first_action(text):
        return None
    if recorded not in (handoff_digest(text), legacy_handoff_digest(text)):
        return None
    ts = stop.get("ts")
    return ts if isinstance(ts, str) else None


# The event kinds that show work a commit doesn't. `notify-action` is a push
# reported with `wfctl report-action`, and each tracker, change, or store write
# that landed.
_LOGGED_WORK = (
    "notify-action", "review-complete", "review-sign-off", "review-first-sign-off",
    "review-agent-sign-off", "sign-off",
)


def _readable_time(ts: object) -> bool:
    """Whether `ts` is a full date and time. git reads any other text as some
    time near now, which would leave a window that hides the commits in it."""
    if not isinstance(ts, str):
        return False
    try:
        return datetime.fromisoformat(ts).tzinfo is not None
    except ValueError:
        return False


def _window(agent_dir: Path, branch: str) -> tuple[str | None, list[dict]]:
    """The `ts` of the stop the window starts at, and the events after it.

    That stop is the latest `end` that recorded a different handoff from the one
    on disk, or that wrote the handoff. The session after it is the one that
    left the handoff unchanged, so its work is what the handoff may have missed.
    Both digests of the current handoff count as unchanged, since a stop an
    older wfctl recorded hashed In Flight in.

    With no such stop the start is None and every event on the branch is inside.
    A stop with no digest, or with a time git can't read, is passed over, which
    only makes the window longer.
    """
    events = [e for e in read_events(agent_dir) if e.get("branch") in (None, branch)]
    text = _read_handoff(agent_dir / "session-summary.md") or ""
    unchanged = (handoff_digest(text), legacy_handoff_digest(text))
    for i in range(len(events) - 1, -1, -1):
        event = events[i]
        digest = event.get("summary_sha256")
        if event.get("event") != "end" or not isinstance(digest, str):
            continue
        if digest in unchanged and event.get("summary_written") is not True:
            continue
        if _readable_time(event.get("ts")):
            return event["ts"], events[i + 1:]
    return None, events


def window_since(agent_dir: Path, branch: str) -> str | None:
    """When the session before the stale one ended, or None for the whole branch."""
    return _window(agent_dir, branch)[0]


def window_began(agent_dir: Path, branch: str) -> str | None:
    """`window_since`, or the branch's first event when the window has no start.
    None when the log holds no time git can read."""
    since, events = _window(agent_dir, branch)
    return since or next((e["ts"] for e in events if _readable_time(e.get("ts"))), None)


def window_actions(agent_dir: Path, branch: str) -> list[tuple[str, str]]:
    """`(ts, name)` for each piece of logged work in the window, newest first.

    The order is the log's, since its times are only exact to the second. An
    event in the same second as the stop belongs to the session that stopped.

    The review events carry no branch. When another branch writes to the same
    log, an entry with none could be that branch's, so its name says so and the
    agent can ask rather than take it as this branch's work.
    """
    since, events = _window(agent_dir, branch)
    shared = any(e.get("branch") not in (None, branch) for e in read_events(agent_dir))
    found = []
    for event in events:
        kind, ts = event.get("event"), event.get("ts")
        if kind not in _LOGGED_WORK or (since is not None and ts == since):
            continue
        if kind == "notify-action":
            name = str(event.get("action"))
        else:
            name = " ".join(str(part) for part in (kind, event.get("group")) if part)
        if shared and event.get("branch") is None:
            name += " (branch not recorded)"
        found.append((str(ts), name))
    return found[::-1]
