"""wfctl CLI — workflow state manager for agent sessions."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple, NoReturn

import typer
from rich.console import Console

from wfctl import install, tracker
from wfctl.core import MANIFEST_PATH as _MANIFEST_PATH
from wfctl.core import append_event
from wfctl.core import load_manifest as _load_manifest
from wfctl.core import save_manifest as _save_manifest
from wfctl.core import BASE_SKILL_ROOT as _BASE_SKILL_ROOT
from wfctl.core import SECURITY_FINDINGS_KEY as _SECURITY_FINDINGS_KEY
from wfctl.core import branch_id as _branch_id
from wfctl.core import (
    BranchIdError,
    SPEC_DIR_OVERRIDE,
    SAVED_WORK_DIR,
    SAVED_WORK_STAGING_DIR,
    arch_root,
    claim_conflicts,
    is_in_tree,
    extract_issue_key,
    worktree_branches,
    get_repo_root,
    is_detached,
    main_checkout,
    project_name,
    decided_on_this_branch,
    ensure_branch_id,
    non_record_subtrees,
    records_on_this_branch,
    resolve_agent_dir,
    resolve_branch,
    resolve_round_dir,
    resolve_spec_dir,
    spec_root,
    spec_root_declaration,
    touched_on_this_branch,
    trunk_branch,
    unattributed_state_dir,
)

if TYPE_CHECKING:
    from wfctl import session as _session
    from wfctl.arch import Predecessor, Record
    from wfctl._pipeline import PipelineReport, StepWarning
    from wfctl._review import CapPlace as _CapPlace
    from wfctl._review import RoundLedger as _RoundLedger
    from wfctl._review_config import Group as _ReviewGroup
    from wfctl.evidence import Issue as _Issue
    from wfctl._review_notes import Rerun as _ReviewRerun
    from wfctl.evidence import Request as _Request
    from wfctl.tracker import AttachResult as _AttachResult
    from wfctl.tracker import SearchResult as _SearchResult

# Typer can print every local variable after a crash, and the state store's hold
# remote addresses, so this doesn't depend on the installed Typer's default.
app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
# highlight=False: don't let rich auto-color numbers/paths — this output is parsed
# by agents and asserted on in tests. Explicit [green]/[cyan]/… markup still applies.
console = Console(highlight=False)

# Pipeline state name → (glyph, rich style). The only place a state is drawn.
# Inference carries names, so the drawing exists for exactly as long as one
# console line: a symbol cannot travel back up into `_pipeline` without being
# spelled here first, and a caller reading the report never sees one.
#
# `pending` and `skipped` share a style deliberately — the states differ, the
# emphasis does not, and colouring "passed by" differently from "not yet" would
# assert a judgement about which is worse.
_NO_SESSION = "[red]✗ No session found for this branch. Run `wfctl start` first.[/red]"

# The second refusal, and the reason there are two (FR-007). Both mean the caller
# has no session, and they mean it for reasons with different remedies: nothing
# has ever run here, versus something is running here and it is not you. One
# string covering both sends a reader of the second to look for a branch that was
# never the problem.
#
# It names the *conversation* where `_NO_SESSION` names the branch, because that
# is the only word that distinguishes them — the branch is fine in this state.
# `wfctl start` and not `--force`: taking the branch over is the ordinary move
# here, not an override.
_HELD_ELSEWHERE = (
    "[red]✗ No wfctl session for this conversation — this branch has no "
    "session open for it right now. Run `/start-session`.[/red]"
)

_STATE_GLYPH: dict[str, tuple[str, str]] = {
    "done":        ("●", "green"),
    "in_progress": ("▶", "yellow"),
    "pending":     ("○", "dim"),
    "skipped":     ("–", "dim"),
}

# The mark a problem found after a gate carries, in `status`'s table and in the
# lines `next` and `resume` print. One spelling, so a reader who learns it on one
# view recognises it on the others.
_WARNING_MARK = "[yellow]⚠[/yellow]"

# Fact value → (glyph, rich style). A sibling of the table above rather than a
# widening of it: the four step states and the three fact values are different
# closed sets, and one table over both would let a fact render as `▶`, a state it
# cannot hold. What the two share is the rule — a glyph exists for exactly one
# console line, and inference carries names.
#
# `unmet` is yellow and not dim. It names the thing the reader has to act on, and
# `pending`'s dim would file it beside "not yet". `n/a` borrows `skipped`'s glyph
# and style because it is the same kind of statement: this one was passed by.
_FACT_GLYPH: dict[str, tuple[str, str]] = {
    "met":   ("●", "green"),
    "unmet": ("○", "yellow"),
    "n/a":   ("–", "dim"),
}

# The width of the longest fact name, `architecture accepted`.
# A constant because the literal would otherwise sit inline in a loop that reads
# as a column, where a name longer than the reserved width shifts every row and
# nothing says what the number was for.
_FACT_NAME_WIDTH = 21


def _wfctl_version() -> str:
    """The running wfctl's version — the provenance half the manifest records.

    One function rather than four `pkg_version("wfctl")` calls because it is what
    `install-skills` writes, what `doctor` compares against, and what two
    messages print. Tests patch this instead of the metadata machinery, so a
    fixture can install "1.0.0" and read it back without a real distribution.
    """
    from importlib.metadata import version as pkg_version

    return pkg_version("wfctl")


def _version_callback(value: bool) -> None:
    """Print wfctl's installed version and exit, if --version was passed."""
    if value:
        console.print(f"wfctl {_wfctl_version()}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True,
        help="Show the wfctl version and exit.",
    )
) -> None:
    """wfctl — workflow state manager for agent sessions."""


def _remove_session_fossils(agent_dir: Path) -> None:
    """Delete `current.md` and `current.json` if this state dir still has them.

    Inert to this code, which reads neither. Not inert to an older `start-session`
    elsewhere on the machine: it reads `current.md`, whose resume point was
    written once at `wfctl start` and never again — the stale answer this feature
    exists to remove. A developer has tens of state directories and upgrades the
    tool once, so the fossils outlive the code that wrote them.

    Silent. The files are tool-written and never hand-edited, and a notice about
    a file the reader did not know existed is noise.
    """
    for name in ("current.md", "current.json"):
        (agent_dir / name).unlink(missing_ok=True)


def _get_repo_root_or_exit() -> Path:
    """`get_repo_root()`, printed and re-raised as a typer exit rather than a
    bare `SystemExit` — the one thing both of its callers need from it."""
    try:
        return get_repo_root()
    except SystemExit as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1)


def _resolve_context() -> tuple[Path, Path, str, str]:
    """Return (agent_dir, repo_root, branch, issue); exits on error."""
    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    # Default key shape is \d+ (GitHub); a tracker with non-numeric keys
    # (Jira/Linear/Shortcut) overrides it via key_pattern in its config.
    issue = extract_issue_key(branch, tracker.load_key_pattern(repo_root))
    agent_dir = resolve_agent_dir(repo_root, branch)
    _remove_session_fossils(agent_dir)
    return agent_dir, repo_root, branch, issue


# What an auto-approving run means, in the words `status` and `resume` both
# print. One string because a mode described two ways is a mode a reader has to
# reconcile, and the thing being described is where an approval happens.
#
# The review stops are named beside the design gates because the grant answers
# both. Since #501 that includes the stop before `tasks`, and a notice naming
# the gates alone told a reader the run would still wait there.
_AUTO_APPROVE_MEANING = (
    "design gates answered into the record, review stops run through, "
    "approval moves to the PR"
)
_AUTO_APPROVE_NOTICE = f"[yellow]auto-approve[/yellow] — {_AUTO_APPROVE_MEANING}"


# Keyed on nothing, because nothing changes it. Merging,
# force-pushing, closing an issue and deleting a branch or worktree reach
# history and work that is not this agent's, and the classes record puts them
# on the row that is "always the human. No switch, not configurable." Named in
# full (FR-004): the first wording covered two of the four and let a reader
# infer the other two were narrower than they are.
#
# "no setting changes it" is the load-bearing half. The line exists to end the
# search it would otherwise start.
#
# Naming all four pushes the sentence past one line, so it is authored as two —
# split at the clause boundary, each half under the 72-character budget
# `test_status_says_who_decides_and_what_is_never_taken` pins — rather than left
# as one string for `rich` to reflow. An automatic wrap breaks at
# whatever word the terminal width lands on, and the second half read alone is
# a fragment; an authored break always lands between "branch" and "or".
_IRREVERSIBLE_NOTICE = (
    "will never merge, force-push, close an issue, or delete a branch\n"
    "or worktree — those are yours, and no setting changes it"
)

# Printed unconditionally beside `_IRREVERSIBLE_NOTICE`. It says who decides
# whether a command runs, because nothing else on the screen does: wfctl keeps
# no rule of its own about that (#384), and a refusal a reader meets mid-run
# came from the agent's host. The first wording said the agent had rules "of its
# own", which read as a second set beside wfctl's once wfctl's were gone.
#
# Names no command on purpose. An agent needs `wfctl report-block` mid-run, long
# after it last read this block; naming it here would put the pointer in the
# one place the reader is guaranteed not to be looking when it matters. The
# instruction lives in the skills instead.
#
# Authored as two lines for the same reason as `_IRREVERSIBLE_NOTICE` above —
# the full sentence does not fit the single-line budget.
_HOST_AUTHORITY_NOTICE = (
    "your agent decides which commands may run — wfctl can't see\n"
    "its rules and says nothing about them"
)


def _caller_identity() -> str | None:
    """The calling conversation's identity, for the commands that only read it.

    `start` takes `--session-id` because it is the command that *records* one,
    and a person may want to type it. `status`, `resume` and `end` only ever
    compare, and contracts/cli.md gives them no flag — so the environment is
    their whole channel: `WFCTL_SESSION_ID`, then the session variable of the
    agent `WFCTL_AGENT` names (`session-identity-from-named-agent`).

    Read here rather than in `build_report` so the identity enters the pipeline
    the same way on every path: as an argument the caller supplies. wfctl reading
    its own environment *inside* the inference would mix the question of who is
    asking into the derivation of where the work stands.
    """
    from wfctl.session import presented_identity

    return presented_identity(os.environ.get("WFCTL_SESSION_ID"), os.environ)


def _identity_kwarg(caller: str | None) -> dict[str, str]:
    """The `session_id` key for a `start` event, or nothing at all.

    Omitted rather than written as `null` when no identity was presented
    (`data-model.md` § Start event). A reader cannot tell "this session had no
    identity" from "this line predates the feature", and does not need to — they
    are the same fact, so one representation serves both and the log gains no
    key that means nothing.
    """
    return {"session_id": caller} if caller is not None else {}


def _refuse_unless_the_issue_allows_a_session() -> None:
    """Print the issue check's verdict, and exit 1 when it refuses.

    First in `start`, ahead of `_resolve_context()`, which is not read-only: it
    creates the branch's state directory and deletes fossil files in it, so a
    refusal after it would leave a directory behind on a branch that never had a
    session. `get_repo_root` and `resolve_branch` are the two reads the check
    needs, and neither writes. Ahead of the mode writes and the
    "Already initialized" return for the same reason: a refusal holds on every
    run, and writes nothing on any of them.
    """
    from wfctl import session as _session

    repo_root = _get_repo_root_or_exit()
    verdict = _session.decide_issue_check(
        _session.gather_issue_facts(repo_root, resolve_branch(repo_root), _runner(repo_root))
    )
    style = {"refuse": "red", "warn": "yellow"}.get(verdict.action)
    for i, line in enumerate(verdict.lines):
        # soft_wrap: these lines are printed verbatim, remedy commands included,
        # and rich otherwise folds them at 80 columns whenever output isn't a
        # terminal — which is the case for /start-session and the restart hook.
        console.print(line, style=style if i == 0 else None, markup=False, soft_wrap=True)
    if verdict.action == "refuse":
        raise typer.Exit(1)


_AUTO_APPROVE_OFF_NOTICE = "auto-approve off — design gates and review stops wait for a human"


def _set_auto_approve(
    agent_dir: Path, on: bool, caller: str | None, repo_root: Path, branch: str,
) -> None:
    """Write the mode through the grant helper, and say that it took.

    `start --no-auto-approve` and `wfctl auto-approve` both land here, so the
    two can't drift apart in what they write or print. The notice prints whenever
    the mode is asked for, including an `on` the helper skipped because a grant
    already stands: a person who typed it on a feature already in the mode
    should read that the mode is on, not "Already initialized" and nothing else.

    A failed write exits 1 rather than raising, because the traceback names a
    file in the state dir and says nothing about what the person asked for.

    The branch's ID is saved under the lock the grant takes, and the lock is
    released before the grant takes it again. A second first approval then finds
    the ID rather than saving another (`approvals-need-branch-history`).
    """
    from rich.markup import escape

    from wfctl.evidence import grant_auto_approve, holding_mode

    try:
        own_id = None
        if on:
            with holding_mode(agent_dir):
                own_id = ensure_branch_id(repo_root, branch)
        grant_auto_approve(agent_dir, on, own_id, session=caller)
    except BranchIdError as exc:
        console.print(
            "[red]✗[/red] Couldn't turn auto-approve on: wfctl can't save this branch's ID "
            "in git's settings",
            soft_wrap=True,
        )
        for line in str(exc).splitlines():
            console.print(f"  {escape(line)}", soft_wrap=True)
        raise typer.Exit(1)
    except OSError as exc:
        console.print(
            f"[red]✗[/red] Couldn't record the auto-approve change: {escape(str(exc))}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    notice = _AUTO_APPROVE_NOTICE if on else _AUTO_APPROVE_OFF_NOTICE
    console.print(f"[green]✓[/green] {notice}")


def _refuse_a_flag_later_commands_cannot_present(caller: str | None) -> None:
    """Exit 1 when `start` would record an id its own conversation can't present.

    Only `start` takes `--session-id`. `resume`, `end` and the orchestrate gate
    read `_caller_identity()`, so a typed id that differs from it leaves the
    conversation that typed it reading `"other"` on its own branch, and every
    gate refuses it. Under Claude Code that reaches any pane where `WFCTL_AGENT`
    is set, since the host always exports its own id. When `_caller_identity()`
    is `None` there is nothing to disagree with, so a plain terminal keeps the
    flag. Ahead of `_resolve_context()` for the reason the issue check gives:
    a refusal writes nothing.
    """
    later = _caller_identity()
    if caller is None or later is None or caller == later:
        return
    console.print(
        "[red]✗[/red] --session-id doesn't match the session id that `wfctl "
        "resume`, `wfctl end` and the orchestrate gate will read, so they would "
        "refuse this conversation. Nothing was recorded.",
        soft_wrap=True,
    )
    console.print(
        f"  Drop the flag to record {later}, or run with "
        f"WFCTL_SESSION_ID={caller} exported so every command reads the same id.",
        markup=False, soft_wrap=True,
    )
    raise typer.Exit(1)


def _report_unfilled_in_flight(agent_dir: Path) -> None:
    """Say when the last handoff left `## In Flight` as the template wrote it.

    The check `a-rule-is-expressed-as-a-check` asks for over that section, and it
    runs here rather than in `end` because `end` writes the scaffold one step
    before the agent fills it and so can only ever see the placeholder.

    Not because nothing earlier could read it. `_restart.run_hook` already reads
    the summary at `amend_summary_for_late_events`, after step 4 and before it
    sends the `/clear` — the near side, where a check could hold the restart
    rather than report on it afterwards. What stands between that reader and a
    hold is an answer to what a refused restart does next, with the session
    already over threshold and nobody at the prompt to fill the section in. That
    question is #425's, and the hold belongs with it. This reports.

    Before the `session_started` guard below, not after: `start` returns early on
    an already-initialized branch, which is the path `/start-session` takes on
    every handoff after the first — the common case, and the one a restart
    produces.

    Read defensively for the reason the sibling read in `end` gives: invalid
    UTF-8 raises `UnicodeDecodeError`, a `ValueError` rather than an `OSError`.
    A handoff nobody can read must not stop a session from opening.
    """
    from wfctl.session import in_flight_unfilled

    summary = agent_dir / "session-summary.md"
    try:
        handoff = summary.read_text()
    except (OSError, ValueError):
        return
    if handoff and in_flight_unfilled(handoff):
        console.print(
            "  [yellow]⚠[/yellow] the last handoff left its in-flight section "
            "unfilled — whatever that session was in the middle of was not "
            "recorded, and is gone."
        )


# The names an older wfctl wrote at the top of a shared folder. The folder can
# also be a Git repository, and it holds each project's folder, so only these
# mean there's old state.
_OLD_STATE_NAMES = (
    "mode.json", "events.jsonl", "verify.json", "verify-light.json", "pre-open.json",
    "session-summary.md", "reviews", "rounds", "unsaved",
)


def _report_old_state() -> None:
    """Say that the shared folder holds state that names no branch, and that it
    grants nothing.

    After an upgrade, auto-approve reads off and a new branch can start past
    round 1, and this is where the user learns why. Never a finding: nothing in
    the repository is wrong, and wfctl leaves the files for the user to keep.
    """
    folder = unattributed_state_dir()
    if folder is None:
        return
    found = [
        f"{name}/" if (folder / name).is_dir() else name
        for name in _OLD_STATE_NAMES if (folder / name).exists()
    ]
    if not found:
        return
    _say(
        f"ℹ {folder} holds state from an older wfctl that names no branch: {', '.join(found)}"
    )
    _say("  It grants nothing, and wfctl won't change it. Its review rounds still count.")


def _report_stale_handoff(agent_dir: Path, branch: str) -> None:
    """Say when the last stop left the handoff exactly as it found it (#354).

    Here rather than in `end`, for the In Flight check's reason above: `end`
    runs one step before the agent rewrites the handoff, so an old handoff is
    what `end` sees on every session after a branch's first. `start` is the
    first reader on the far side of that rewrite.

    It says what was observed, that the file is unchanged since a stop, and not
    who wrote it, which #239 showed can't be recovered. "May", because a session
    that rewrote the handoff before running `end` leaves the same state.
    `soft_wrap`, so the timestamp and the sentence stay on one line.
    """
    from rich.markup import escape

    from wfctl.session import stale_handoff_since

    since = stale_handoff_since(agent_dir, branch)
    if since is not None:
        # The timestamp comes from a file a person can edit. An unmatched
        # closing tag in it would raise instead of printing, and a newline
        # would split the warning, so markup prints as literal text and a
        # control character prints escaped.
        shown = escape("".join(c if c.isprintable() else repr(c)[1:-1]
                               for c in since))
        console.print(
            f"  [yellow]⚠[/yellow] the handoff hasn't changed since the last stop "
            f"at {shown}, so it may be from before that session.",
            soft_wrap=True,
        )


@app.command("start")
def start_cmd(
    force: bool = typer.Option(False, "--force", help="Open a session even if one is recorded"),
    # Tri-state, and `None` is the value that matters: neither flag given means
    # leave the mode as it is. A plain `bool` would default to False and so
    # revoke the mode on every later `wfctl start` — which `/start-session` runs
    # on each handoff, silently ending an overnight run at its first one.
    auto_approve: bool | None = typer.Option(
        None, "--auto-approve/--no-auto-approve",
        help="--no-auto-approve hands this feature's design gates and review "
             "stops back to a human. --auto-approve is refused: use `wfctl "
             "auto-approve on`, which the agent's host asks you about first.",
    ),
    session_id: str | None = typer.Option(
        None, "--session-id", envvar="WFCTL_SESSION_ID",
        help="Opaque identity for the calling conversation. Recorded verbatim "
             "and never parsed; wfctl compares it and nothing else. Presenting "
             "an identity a branch does not already hold takes the branch over. "
             "Refused when it differs from the id the environment gives, since "
             "the commands after start read only that one. "
             "Omit it and wfctl uses the session id of the agent WFCTL_AGENT "
             "names, when it knows that agent's variable; with neither, every "
             "gate behaves exactly as it did before this existed.",
    ),
) -> None:
    """Initialize agent session context."""
    from wfctl.core import append_event
    from wfctl._evidence import task_counts
    from wfctl._pipeline import build_report
    from wfctl.evidence import last_session_id
    from wfctl.session import presented_identity

    # Refused before anything runs, so a script that relied on the flag stops
    # rather than carrying on with the mode off. The host's ask rules match
    # `wfctl auto-approve on` by its leading words, and a flag can sit anywhere
    # in `start`'s arguments, so no rule could ask about this form
    # (`auto-approve-grant-asks-first`).
    if auto_approve:
        console.print(
            "[red]✗[/red] `wfctl start --auto-approve` no longer turns auto-approve "
            "on, so the agent's host can ask you first.\n"
            "  Run `wfctl auto-approve on` instead.",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    _refuse_unless_the_issue_allows_a_session()
    _refuse_unprotected("wfctl start")
    # Resolved once, here, and passed down. The environment fallback lives on the
    # option rather than at each read, so a caller that exports the variable and
    # a caller that types the flag reach every branch below by the same path —
    # and there is one place where blank becomes absent rather than one per use.
    # The agent's own variable comes last, so either of those still overrides it.
    caller = presented_identity(session_id, os.environ)
    _refuse_a_flag_later_commands_cannot_present(caller)
    agent_dir, repo_root, branch, _ = _resolve_context()
    _report_unfilled_in_flight(agent_dir)
    _report_stale_handoff(agent_dir, branch)
    _report_old_state()
    spec_dir = resolve_spec_dir(branch, repo_root)

    # Before the early return, not after. `start` is idempotent about the session
    # and must not be about the flag: a revocation swallowed by the guard below
    # would print "Already initialized" over a flag that did nothing.
    if auto_approve is False:
        _set_auto_approve(agent_dir, False, caller, repo_root, branch)

    # After the revocation, because the mode decides where the run stands: a
    # pass that needs a person is skipped under auto-approve, so a report built
    # first would print and log the run as still past that pass.
    report = build_report(spec_dir, repo_root, agent_dir, caller)

    if report.session_started and not force:
        # Takeover (contracts/cli.md § `wfctl start`, FR-012). A caller for whom
        # this branch does not already read `"self"` — including a holder that
        # is absent, which every branch predating this feature has, and a holder
        # that matches but has an `end` since — gets the branch by appending a
        # new `start` line rather than by editing or deleting anything.
        # `report.session_holder` rather than a fresh identity comparison here:
        # it is the holder *relation* (`session_open_for`), which already folds
        # in `ended` — a raw `last_session_id(...) != caller` check does not, and
        # reads a caller's own wrapped-up session as still "self", so it neither
        # takes over nor appends anything and leaves the conversation locked out
        # of the branch it just ended (#200). `caller is not None` is what keeps
        # FR-006: an unwired caller presents nothing and can never trigger this,
        # whatever the holder is.
        if caller is not None and report.session_holder != "self":
            # Read before the append, which makes the caller the holder.
            displaced = last_session_id(agent_dir, branch)
            append_event(
                agent_dir, "start", branch=branch,
                step=report.current or "complete", session_id=caller,
                **task_counts(spec_dir),
            )
            # Only the last outcome names another conversation. `"unknown"` here
            # means the branch's last `start` recorded no id, which is the first
            # `start` on every branch begun before its agent's id reached wfctl,
            # and the caller is usually the same conversation that left the id
            # out. A displaced holder equal to the caller is that caller's own
            # session after an `end`, which the holder relation reads as
            # `"other"` on purpose and which is still nobody else.
            if report.session_holder == "unknown":
                outcome = "this conversation now holds the branch"
            elif displaced == caller:
                outcome = "this conversation holds the branch again"
            else:
                outcome = "took over from another conversation"
            console.print(f"[green]✓[/green] Session started — {outcome}")
            return

        # The sitting boundary, on the path that carries almost every sitting
        # after the first. `session_started` reads the *first* of these, so this
        # changes nothing it answers; what it records is that a new sitting opened
        # over work already done, which nothing else in the log says and #332's
        # bound cannot infer. Conditional, because `start` is idempotent in the
        # log on purpose — `/start-session` runs it on every handoff, and an
        # unconditional append would grow the file with lines repeating the
        # previous one. A sitting that ran nothing writes nothing.
        #
        # Not reached by a takeover: the append above already leaves a fresh
        # `start` line, which resets the same boundary this one exists to add —
        # a second line here would only duplicate it.
        from wfctl._stall import opens_a_new_sitting

        if opens_a_new_sitting(agent_dir, branch):
            # `caller` is `None` here whenever this call is unwired — not only
            # on a branch nobody ever identified. `_identity_kwarg(None)` writes
            # a `start` line with no `session_id`, and every reader of the log
            # treats that line as resetting the holder to absent
            # (`_holder_since_last_boundary`), so an unwired re-run would
            # silently drop a wired holder's identity mid-branch, which is the
            # failure FR-006 of #200 rules out. Carrying the existing holder
            # forward makes an unwired call a true no-op on identity.
            identity_to_record = (
                caller if caller is not None else last_session_id(agent_dir, branch)
            )
            append_event(
                agent_dir, "start", branch=branch, step=report.current or "complete",
                **_identity_kwarg(identity_to_record), **task_counts(spec_dir),
            )
        console.print("ℹ Already initialized (use --force to reset)")
        return

    step = report.current or "complete"
    append_event(
        agent_dir, "start", branch=branch, step=step,
        **_identity_kwarg(caller), **task_counts(spec_dir),
    )
    console.print(
        f"[green]✓[/green] Session started — step: {step}, "
        f"next: {report.next_command or '(none)'}"
    )


class _Switch(str, Enum):
    on = "on"
    off = "off"


@app.command("auto-approve")
def auto_approve_cmd(
    switch: _Switch | None = typer.Argument(
        None, metavar="[on|off]",
        help="on: answer this feature's design gates into the record and run "
             "through its review stops, with approval at the PR. off: hand both "
             "back to a human. With neither, print the mode and which session "
             "last changed it.",
    ),
) -> None:
    """Turn auto-approve on or off for this branch's feature, or show it."""
    if switch is None:
        _show_auto_approve()
        return

    from wfctl._pipeline import build_report

    caller = _caller_identity()
    if switch is _Switch.off:
        # No check at all. Turning the mode off raises the bar, and refusing it
        # for the holder or the issue would leave a run unattended that someone
        # is trying to stop.
        agent_dir, repo_root, branch, _ = _resolve_context()
        _set_auto_approve(agent_dir, False, caller, repo_root, branch)
        return

    _refuse_unprotected("wfctl auto-approve on")
    # The issue check first, before `_resolve_context()` creates the state dir,
    # for the reason `_refuse_unless_the_issue_allows_a_session` gives. It's
    # `start`'s own check, so the two can't drift apart in what they refuse.
    _refuse_unless_the_issue_allows_a_session()
    agent_dir, repo_root, branch, _ = _resolve_context()
    spec_dir = resolve_spec_dir(branch, repo_root)
    # The holder relation rather than a raw identity comparison, which would
    # let a conversation that ran `wfctl end` through (#200). `"other"` covers
    # both that and a different conversation holding the branch, so the message
    # is worded to be true of both, and `/start-session` fixes both. `"none"`
    # and `"unknown"` pass: the creation hook runs before any session exists,
    # and a caller with no identity behaves as it did before identities.
    if build_report(spec_dir, repo_root, agent_dir, caller).session_holder == "other":
        console.print(
            "[red]✗[/red] No session is open for this conversation on this branch, "
            "so it can't turn auto-approve on.",
            soft_wrap=True,
        )
        console.print("  Run /start-session first.")
        raise typer.Exit(1)
    _set_auto_approve(agent_dir, True, caller, repo_root, branch)


# "on" beside "off" and the revoked line, which the bare command prints in the
# same slot. The meaning is the notice's, so the two can't drift apart.
_AUTO_APPROVE_ON_LINE = f"[yellow]auto-approve on[/yellow] — {_AUTO_APPROVE_MEANING}"

# Why a saved approval doesn't count, by the reason the status payload gives.
_UNCOUNTED_GRANT = {
    "earlier-branch": "git doesn't show that this is the branch it was turned on for",
    "no-branch-id": "it was turned on before wfctl recorded which branch it was for",
}
_UNCOUNTED_SIGN_OFF = {
    "earlier-branch": "git doesn't show that this is the branch it was for",
    "no-branch-id": "it doesn't record which branch it was for",
}


def _print_uncounted_grant(reason: str) -> None:
    """Say why the saved grant is off here, and how to turn it on. `status` and
    the bare `auto-approve` both print this."""
    console.print(
        f"[yellow]auto-approve off[/yellow] — {_UNCOUNTED_GRANT[reason]}", soft_wrap=True,
    )
    console.print("  Run wfctl auto-approve on to turn it on for this branch.", soft_wrap=True)


def _show_auto_approve() -> None:
    """Print the mode, and the last change a person made when it explains it.

    Reads only. The state dir is looked up with `create=False` and the fossil
    cleanup `_resolve_context` runs is skipped, so a branch wfctl never used
    gets no directory from a person checking its mode.
    """
    from wfctl.evidence import (
        auto_approve, last_change, newest_is_grant, revoked, uncounted_grant,
    )

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    agent_dir = resolve_agent_dir(repo_root, branch, create=False)
    own_id = _branch_id(repo_root, branch)
    uncounted = uncounted_grant(agent_dir, own_id)
    if uncounted is not None:
        # Nothing about the last change. The log's newest grant belongs to
        # another branch, or names none, so it doesn't explain this one's mode.
        _print_uncounted_grant(uncounted)
        _note_missing_grant_line(repo_root)
        return
    on = auto_approve(agent_dir, own_id)
    reason = revoked(agent_dir)

    if on:
        console.print(_AUTO_APPROVE_ON_LINE, soft_wrap=True)
    elif reason:
        console.print(_revocation_line(reason), soft_wrap=True)
    else:
        console.print("[yellow]auto-approve off[/yellow]")

    change = last_change(agent_dir)
    # The change is shown only when it explains what `mode.json` holds now. An
    # older change beside a mode it didn't set would name a session for a mode
    # nobody in the log chose.
    if change is None or (on and not newest_is_grant(agent_dir, own_id)):
        console.print("  no grant on record")
    elif not on and not reason and change.on:
        console.print("  turned off outside wfctl")
    else:
        # After a revocation this is the grant the cap ended, which names the
        # session that turned the mode on.
        verb = "on" if change.on else "off"
        console.print(
            f"  turned {verb} {_utc_minute(change.ts)} by "
            f"{_session_relation(change.session, _caller_identity())}"
        )
    _note_missing_grant_line(repo_root)


def _note_missing_grant_line(repo_root: Path) -> None:
    """Print the `post_create` entry to add when `.workmux.yaml` has none.

    Here and not in `doctor`. The line is opt-in, so a repository that never
    uses auto-approve would see a `doctor` warning on every run, and the person
    checking the mode is the one who wants it. No `.workmux.yaml` gets no note,
    since a repo that doesn't use workmux has nowhere to put the line.
    """
    try:
        text = (repo_root / ".workmux.yaml").read_text()
    except (OSError, ValueError):
        return
    if install.post_create_grants(text):
        return
    console.print(
        "  [dim]ℹ[/dim] .workmux.yaml has no auto-approve line, so "
        "`WFCTL_AUTO_APPROVE=1 workmux add` won't start a worktree unattended.",
        soft_wrap=True,
    )
    console.print("    Add this entry to post_create:")
    # soft_wrap so the entry pastes into YAML unbroken at any width, and no
    # markup so rich prints `[ "$WFCTL_AUTO_APPROVE" = 1 ]` as written.
    console.print(f"      - {install.GRANT_LINE}", soft_wrap=True, markup=False)


def _utc_minute(ts: str) -> str:
    """`2026-11-19T14:02:00Z` as `2026-11-19 14:02 UTC`, or the value as written."""
    from datetime import datetime

    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return ts


def _session_relation(recorded: str | None, caller: str | None) -> str:
    """Which session made a change, relative to the caller, never the id itself.

    "an unknown session" when either side has no identity, since wfctl can't
    compare against one nobody presented, and "another session" would claim a
    difference it never observed. `status` words the holder the same way.
    """
    if recorded is None or caller is None:
        return "an unknown session"
    return "this session" if recorded == caller else "another session"


@app.command("report-action")
def report_action_cmd(
    action: str = typer.Argument(
        ..., help="What this run did — 'push', or 'issue-close' for a close a person "
                  "took by hand.",
    ),
) -> None:
    """Record an outward action this run took, after it succeeded.

    For what no wfctl verb performs — a push, most of all. `wfctl issue` records
    its own writes as `issue-<verb>`, so a comment, label, create, edit or close needs
    nothing from you unless a person took it outside wfctl.

    Recording an action lifts a hold `report-block` filed against the same name,
    and this says when it did. Checked before the write for the reason `blocked
    --clear` checked: a mistyped name would otherwise exit 0 over a hold still
    standing, and nothing on the screen would tell the two apart. Never refuses
    when nothing matched — a push with no hold is the ordinary case.
    """
    from rich.markup import escape

    from wfctl.evidence import record_outward_action, standing_blocks

    agent_dir, _, branch, _ = _resolve_context()
    held = {b.action: b for b in standing_blocks(agent_dir, branch)}.get(action)
    record_outward_action(agent_dir, branch, action)
    console.print(f"[green]✓[/green] recorded: {escape(action)}")
    if held is None:
        return
    if held.step:
        console.print(
            f"  lifted the hold on {held.step} — it reads from its own artifacts again"
        )
    else:
        console.print(f"  lifted the hold on {escape(action)}")


@app.command("report-block")
def report_block_cmd(
    action: str = typer.Argument(
        ..., help="What the host refused — 'issue-comment', 'issue-create', 'push'."
    ),
    reason: str = typer.Option(
        None, "--reason", help="What the host said, quoted as given."
    ),
) -> None:
    """Record that the agent's own host refused an outward action wfctl never ran.

    There is no spelling of this command that records a success. The agent may
    report a failure it alone witnessed; the release is `report-action`, a
    separate verb whose whole meaning is that the action was taken — so neither
    surface can be read as the other (`384-the-agent-reports-through-two-flat-verbs`).
    """
    from rich.markup import escape

    from wfctl._pipeline import build_report
    from wfctl.core import resolve_spec_dir
    from wfctl.evidence import record_blocked

    agent_dir, repo_root, branch, _ = _resolve_context()

    if not reason:
        console.print(
            "[red]✗ --reason is required — a block with no reason holds a "
            "step and says nothing[/red]"
        )
        raise typer.Exit(1)

    # The step comes from inference at call time, never from the caller
    # (FR-010): the agent supplies the two facts it alone witnessed — `action`
    # and `reason` — and does not get to say which step is held.
    #
    # `spec_dir is None` is checked directly rather than trusting
    # `report.current` on a report built from it (FR-008): with no spec dir,
    # `build_report` still names "brainstorm" current — correct for a feature
    # branch that has not started yet, wrong for a branch that names no
    # feature at all, which is what this branch is here.
    spec_dir = resolve_spec_dir(branch, repo_root)
    # `report.current` is `None` for two different reasons: no feature claims
    # this branch (`spec_dir is None`, handled above), or every step reads
    # `done`/`skipped` and the pipeline is `"complete"` — `next_step_content`
    # has no command for that sentinel, so `build_report` reports no current
    # step at all. A block filed in the second case (the end-session worked
    # example: `wfctl report-block issue-close` after implementation and
    # verification are both finished) still has to hold something, or the
    # promised "the next session reads it as unfinished rather than done"
    # never happens — so it falls back to `implement`, which `_apply_block_hold`
    # then reopens as `in_progress`. Named rather than taken as the table's
    # last row, since `review` follows it and a refused push or issue write is
    # implementation work, not review.
    step = None
    if spec_dir is not None:
        step = build_report(spec_dir, repo_root, agent_dir).current or "implement"
    record_blocked(agent_dir, branch, action, reason, step)

    if step:
        console.print(
            f"[green]✓[/green] recorded: {escape(action)} blocked — holding `{step}`"
        )
        console.print(
            "  Your host refused this, not wfctl. Re-running the step will be "
            "refused again."
        )
    else:
        console.print(
            f"[green]✓[/green] recorded: {escape(action)} blocked — no step is being held"
        )


@app.command("ask")
def ask_cmd(
    source: Path = typer.Option(
        ..., "--from", help="A file holding what you need the user to decide, in one sentence."
    ),
) -> None:
    """Record a question for the user, which holds an unattended run until they reply.

    The question comes only from a file. Typed into the command, the shell would
    run any command in backticks inside it, and the worktree guard would refuse
    one that names `gh pr create`.

    The auto-continue hook also finds a question by its question mark, but it
    misses a request worded as a statement. Nothing here closes a question: only
    the user's reply does (`question-holds-unattended-run`).
    """
    from rich.markup import escape

    from wfctl.evidence import WAITING, auto_approve, logs_replies
    from wfctl.session import QUESTION_MAX, question_line, record_question

    agent_dir, repo_root, branch, _ = _resolve_context()
    try:
        asked = question_line(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        console.print(f"[red]✗ can't read {escape(str(source))}: {escape(str(e))}[/red]")
        raise typer.Exit(1)
    if not asked:
        console.print("[red]✗ the question is empty, so nothing holds the run[/red]")
        raise typer.Exit(1)
    if len(asked) > QUESTION_MAX:
        # Refused rather than cut, since the question can be at either end.
        console.print(
            f"[red]✗ the question is {len(asked)} characters, and status shows at most "
            f"{QUESTION_MAX}[/red]"
        )
        console.print("  Nothing was recorded. Keep the question, and put its options in your reply.")
        raise typer.Exit(1)
    if not auto_approve(agent_dir, _branch_id(repo_root, branch)):
        console.print("auto-approve is off, so nothing was recorded. Ask the user in your reply.")
        return
    if not logs_replies(agent_dir, branch):
        console.print(
            "[red]✗ no hook has logged a reply on this branch, so nothing could close the "
            "question[/red]"
        )
        console.print("  Nothing was recorded. Ask the user in your reply, then stop.")
        raise typer.Exit(1)
    record_question(agent_dir, branch, _caller_identity() or "", asked)
    console.print(f'[green]✓[/green] {WAITING}"{escape(asked)}"', soft_wrap=True, emoji=False)
    console.print("  Ask it in your reply too, then stop. Only the user's reply closes it.")


@app.command("status")
def status_cmd(
    as_json: bool = typer.Option(False, "--json", help="Print the report as JSON"),
    show_all: bool = typer.Option(
        False, "--all", help="Show a settled-away pass too, with its reason"
    ),
    session: bool = typer.Option(
        False, "--session",
        help="Add the session-start report: handoff, commits, and the branch's issue",
    ),
) -> None:
    """Show pipeline progress."""
    from rich.markup import escape

    from wfctl._pipeline import (
        MANUAL_PASS_WHY,
        NO_SPEC_ANNOTATION,
        STATUS_PAYLOAD_VERSION,
        STORY_COMPLETE_CONSOLE,
        build_report,
        warnings_payload,
    )
    from wfctl.core import resolve_spec_dir
    from wfctl.evidence import WAITING, revoked as read_revoked

    agent_dir, repo_root, branch, issue = _resolve_context()
    spec_dir = resolve_spec_dir(branch, repo_root)
    report = build_report(spec_dir, repo_root, agent_dir, _caller_identity())

    if as_json:
        # The same object the console branch renders, in the other format. The
        # flag selects a rendering and never a second inference — two inference
        # paths is what `pipeline-state-is-one-payload` rejects, not two formats.
        # Without this an agent's only source of per-step state is the block
        # below, whose glyphs are lossy by construction.
        payload = {
            "version": STATUS_PAYLOAD_VERSION,
            "issue": issue,
            "branch": branch,
            # Which feature the steps below were counted from, null when none
            # resolved. Without it an unresolved branch and a finished story are
            # the same payload — every step `pending`/`done` with no way to ask
            # *whose* tasks.md said so, which is how #120 stayed quiet.
            "spec_dir": str(spec_dir) if spec_dir is not None else None,
            "session_started": report.session_started,
            # Beside `session_started`, never instead of it. A reader that knows
            # only the old key sees no change in any row of contracts/cli.md,
            # which is the whole of SC-006 and why the field was not repurposed.
            # Both always present: a consumer cannot tell an absent key from a
            # false one, or from a wfctl too old to know the question.
            "session_open": report.session_open,
            "session_holder": report.session_holder,
            "current": report.current,
            "next_command": report.next_command,
            "auto": report.auto,
            # Always present, in both modes. The console below prints a line only
            # when the mode is on, because absence is the default there and a
            # notice about the ordinary case is noise; a reader that branches on
            # a key cannot tell an absent key from a false one.
            "auto_approve": report.auto_approve,
            "steps": report.steps,
            # Always present, an empty list when nothing is wrong. A consumer
            # reading a missing key as "no warnings" cannot tell that from a
            # wfctl too old to say, and the orchestrate skill reads this to show
            # a problem found after a gate to a run nobody is watching.
            "warnings": warnings_payload(report.warnings),
            # Always three, always in order, never filtered. A consumer reading a
            # short list learns nothing; one reading no `facts` key at all learns
            # that this wfctl predates the question.
            "facts": [f._asdict() for f in report.facts],
            # Present and null while the run is progressing, never omitted: a
            # consumer reading a missing key as "not stalled" cannot tell that
            # from a wfctl too old to count.
            # `speckit-orchestrate` branches on this, so the distinction is the
            # difference between a loop that stops and one that never learns to.
            "stall": (
                None if report.stall is None
                else {
                    "step": report.stall.step,
                    "passes": report.stall.passes,
                    "unchanged": list(report.stall.unchanged),
                }
            ),
            # Present and null exactly like `stall` above, and for the same
            # reason: a consumer reading a missing key as "nothing wants a
            # person" cannot tell that from a wfctl too old to answer (FR-003).
            "attention": (
                None if report.attention is None
                else {
                    "kind": report.attention.kind,
                    "step": report.attention.step,
                    "detail": report.attention.detail,
                }
            ),
            # Present and null when no "no spec" is in effect, for `stall`'s
            # reason. The seven skipped rows carry only the annotation, and the
            # review panel reads the reason here (FR-010).
            "no_spec": (
                None if report.no_spec is None else report.no_spec._asdict()
            ),
            # Always present, and empty when every saved approval counts, so a
            # reader can tell that from a wfctl too old to say.
            "uncounted_approvals": [u._asdict() for u in report.uncounted_approvals],
        }
        if session:
            # Only behind the flag: plain `status` runs on every pipeline step
            # and in the supervisory screen, and must never reach the tracker
            # (`432-session-report-is-a-status-flag`).
            from wfctl import session as _session

            payload = _session.build_session_report(
                payload, _session.default_readers(repo_root, agent_dir, branch),
            )
        # Bytes, not `console.print_json`: `console` decides to style from the
        # terminal it believes it is attached to, and `FORCE_COLOR` or a real
        # pty settle that belief regardless of `NO_COLOR` — which suppresses
        # colour and not emphasis, the `\x1b[1m{` this corrupted every
        # machine-readable key with (FR-001, research.md § 1). `sys.stdout`
        # never makes that decision. `ensure_ascii=False` and the swallowed
        # `BrokenPipeError` are what `console.print_json` gave for free and a
        # bare `sys.stdout.write` does not: without the first, a non-ASCII
        # byte in any string field (an em dash in a `remedy`) round-trips as
        # `\uXXXX` instead of raw UTF-8; without the second, `wfctl status
        # --json | head -1` raises instead of exiting clean.
        try:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except BrokenPipeError:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            raise typer.Exit(code=0) from None
        return

    console.print(f"[bold]#{issue}  {branch}[/bold]")
    # Printed in every state of plain `status`. A reader wondering what this
    # agent may do goes looking for the switch that widens it, and there is
    # none, so the line says so rather than leaving the search to end in a wrong
    # guess. `--session` leaves both out: its reader is the agent at session
    # start, whose skills already carry the rule, and it reads them every time.
    if not session:
        console.print(_IRREVERSIBLE_NOTICE)
        # A reader who has just been told what this agent may never do is owed
        # who decides the rest.
        console.print(_HOST_AUTHORITY_NOTICE)
    # SC-005: a reader has to be able to tell a fresh branch from a held one
    # without opening the log. Only in this state, matching `auto_approve` two
    # lines down — the other three are the ordinary case, and a notice about the
    # ordinary case is noise. The identity never appears here, only whether it is
    # yours; `data-model.md` keeps it out of every surface but the event.
    if report.session_holder == "other":
        # Not "another conversation holds this branch": `"other"` is also state
        # C reached the second way — the caller's own session, wrapped up, with
        # no new `start` since (`data-model.md` § State transitions calls this
        # "not a state", the same string for both). Naming a party that may not
        # exist gives a false concurrency alarm to the ordinary case of checking
        # status right after ending your own session — `_HELD_ELSEWHERE` already
        # keeps the same neutral phrasing for the same reason.
        console.print(
            "[yellow]⚠[/yellow] this branch is not open for you — "
            "`/start-session` takes it over"
        )
    if report.auto_approve:
        console.print(_AUTO_APPROVE_NOTICE)
        # #127 scope item 5, and provisional by the issue's own instruction — it
        # names the PR body, a `doctor` check and this line as candidates and
        # says the choice wants one round of real use first. A run nobody watched
        # has to make what it decided hard to scroll past, and the records are
        # already in the branch diff; what is missing is anyone knowing to look.
        #
        # ponytail: names the records, checks nothing. The upgrade path is
        # `check-body`, which already reads a PR description before `gh pr
        # create` sees it and could refuse one that omits them — a rule expressed
        # as a check rather than as a line someone has to read.
        arch = arch_root(repo_root)
        # The non-record subtrees are excluded: this listing says what an
        # unattended run *decided*, and neither a scan file nor an implementation
        # note decides anything — one records what a review step covered, the
        # other why a mechanism was picked inside a settled boundary. Left in,
        # every branch that ran clarify reports two records that chose nothing, in
        # the one mode with no reader to catch it (#307).
        from wfctl import arch as _arch

        for slug in records_on_this_branch(
            repo_root, arch, exclude=non_record_subtrees(arch), skip=_arch.redraw_only
        ):
            console.print(f"[dim]  record:[/dim] {slug}")
    elif (revoked := read_revoked(agent_dir)) is not None:
        # In place of the notice above, since the mode it describes is off. A
        # person who granted it has to learn that the run stopped on its own
        # and why, or the attended status reads as if nobody ever granted it.
        console.print(_revocation_line(revoked), soft_wrap=True)
    for item in report.uncounted_approvals:
        if item.approval == "auto-approve":
            _print_uncounted_grant(item.reason)
        else:
            console.print(
                "The last sign-off covers its commits but opens no more review rounds, since "
                f"{_UNCOUNTED_SIGN_OFF[item.reason]}.",
                soft_wrap=True,
            )
    console.print("[dim]" + "─" * 36 + "[/dim]")
    if spec_dir is None:
        console.print("[dim](no spec dir found)[/dim]")

    steps = report.steps
    # Which rows carry a problem found after their gate, keyed as the report
    # lists them. Read from the report and never worked out here from state and
    # reason: the rule lives in `collect_warnings`, and a view that re-derived
    # it would drift from the list `next` and `resume` print.
    warned = {(w.step, w.pass_name): w for w in report.warnings}
    # Sized to the longest pass name in the payload rather than fixed. A fixed
    # width fits the built-in names of the day and no more: `plan-walkthrough`
    # met its glyph at 16, and a repository can declare a longer name than any
    # built-in. Hidden passes count too, so `--all` doesn't move the column.
    pass_width = 2 + max(
        (len(sub["name"]) for step in steps for sub in step["sub_steps"]), default=0
    ) + 2
    # A recorded "no spec" skips seven consecutive rows, and printing all seven
    # buries `implement` and `review`, the two that matter on that branch. One
    # line names the first and last; `--json` still carries every row (FR-010).
    no_spec_rows = [
        s["name"] for s in steps
        if s["state"] == "skipped" and s["annotation"] == NO_SPEC_ANNOTATION
    ]
    for step in steps:
        if step["name"] in no_spec_rows:
            if step["name"] == no_spec_rows[0]:
                glyph, color = _STATE_GLYPH["skipped"]
                span = f"{no_spec_rows[0]} … {no_spec_rows[-1]}"
                console.print(f"{span}  [{color}]{glyph}[/{color}]  [dim]skipped: no spec[/dim]")
            continue
        name = step["name"].ljust(12)
        name_fmt = f"[bold]{name}[/bold]" if step["is_current"] else name
        glyph, color = _STATE_GLYPH[step["state"]]
        sym_fmt = f"[{color}]{glyph}[/{color}]"
        # Suppressed when a pass is what is holding the step: the payload still
        # carries the same annotation it always did (`speckit-orchestrate` and
        # `--json` see no change), but the console would otherwise print it
        # twice — once here and again on the outstanding pass's own row below,
        # which is where contracts/cli.md's example puts the detail. Equality,
        # not just `is_current`: `_apply_block_hold` runs after the roll-up and
        # overwrites the step's own annotation with a host-block message
        # without touching `sub_steps`, so a stale outstanding pass can still
        # be `is_current` while carrying a different, no-longer-true reason —
        # `is_current` alone would suppress the block message it should defer to.
        held_by_pass = any(
            sub["is_current"] and sub["annotation"] == step["annotation"]
            for sub in step["sub_steps"]
        )
        step_warning = warned.get((step["name"], None))
        mark = f"{_WARNING_MARK} " if step_warning is not None else ""
        ann = (
            f"  {mark}[dim]{escape(step['annotation'])}[/dim]"
            if step["annotation"] and not held_by_pass else ""
        )
        marker = "  [cyan]← current[/cyan]" if step["is_current"] else ""
        console.print(f"{name_fmt} {sym_fmt}{ann}{marker}")
        if step_warning is not None:
            _print_warning_remedy(step_warning)

        for sub in step["sub_steps"]:
            # A settled-away pass is hidden by default (FR-018) — `--all`
            # brings it back, carrying its claim if it has one. The pass
            # holding the pipeline is never `skipped`, so this filter alone
            # never hides the row a reader most needs (contracts/cli.md).
            pass_warning = warned.get((step["name"], sub["name"]))
            # Settled is not the same as fine. A skipped pass still carrying a
            # problem is shown, since hiding a settled pass is the point of the
            # filter and hiding a problem is not.
            if sub["state"] == "skipped" and not show_all and pass_warning is None:
                continue
            sub_glyph, sub_color = _STATE_GLYPH[sub["state"]]
            sub_sym = f"[{sub_color}]{sub_glyph}[/{sub_color}]"
            sub_name = f"  {sub['name']}".ljust(pass_width)
            if sub["claimed"]:
                detail = f"  [dim]claimed: {escape(sub['claimed'])}[/dim]"
            elif sub["annotation"]:
                # The pass's own reason, where it has one — `brainstorm`'s
                # architecture pass carries `no architecture record for this
                # change` exactly where the old single-reader arm did.
                mark = f"{_WARNING_MARK} " if pass_warning is not None else ""
                detail = f"  {mark}[dim]{escape(sub['annotation'])}[/dim]"
            elif sub["is_current"]:
                # No reason of its own: the command that clears it, or the
                # by-hand sentence for a manual pass, beside the outstanding
                # row (T024) — `design-doc` in contracts/cli.md's own example.
                what = sub["command"] or MANUAL_PASS_WHY
                detail = f"  [dim]{escape(what)}[/dim]"
            else:
                detail = ""
            # Unwrapped: a done pass lists each per-context "no" and its reason on
            # this row, which can pass the console width, and a line rich wraps
            # breaks under the step table and reads as a new row. The reasons
            # can't move off the row, because it and the JSON `annotation` are
            # the same field (`contracts/cli.md`, `wfctl status`).
            console.print(f"{sub_name}{sub_sym}{detail}", soft_wrap=True)
            if pass_warning is not None:
                _print_warning_remedy(pass_warning)

    # Between the step table and `next:`, and printed in every state including
    # the one where every fact is met. Rendering it only when something is unmet
    # would make its *absence* carry meaning, which a reader cannot tell from a
    # wfctl too old to know the question.
    #
    # `escape()` for the reason the remedy below is escaped: a record slug and a
    # repo-declared path both reach these strings, and `[wip]` is legal in both.
    if report.facts:
        console.print("[dim]" + "─" * 36 + "[/dim]")
        for fact in report.facts:
            glyph, color = _FACT_GLYPH[fact.value]
            label = fact.name.ljust(_FACT_NAME_WIDTH)
            console.print(
                f"{label} [{color}]{glyph}[/{color}]  [dim]{escape(fact.detail)}[/dim]"
            )

    # The completion sentence rather than a second spelling of it: `_pipeline`
    # owns both forms so the file an agent reads and the line a human reads
    # cannot drift apart.
    # Above `next:` rather than below it, because it changes what that line
    # means: the command is still what would run, and this says running it again
    # is what has already failed three times. A stopped run that renders as an
    # ordinary "next" is the silent halt #332's definition of done rules out.
    if report.stall is not None:
        console.print(
            f"[yellow]⊘[/yellow] {report.stall.step} was attempted "
            f"{report.stall.passes} times and changed nothing"
        )
        if report.stall.unchanged:
            # "outside quoted blocks" because the digest reads the same blanked
            # text every predicate does: an edit confined to a fenced block moves
            # no predicate's verdict either, and a bare "unchanged" would be a
            # claim about the file that the comparison never made.
            console.print(
                f"  [dim]unchanged (outside quoted blocks): "
                f"{', '.join(report.stall.unchanged)}[/dim]"
            )
        console.print(
            "  [dim]this needs a person — re-running it has not moved the work[/dim]"
        )
    # Printed here because a new session reads this view, and a question asked
    # before a restart is nowhere else on its screen (#1104). One line however
    # long, so the next reader copies the question as it was asked.
    held = report.attention
    if held is not None and held.kind == "approval" and held.detail.startswith(WAITING):
        console.print(escape(held.detail), soft_wrap=True, emoji=False)
    console.print(f"[dim]next:[/dim] {report.next_command or STORY_COMPLETE_CONSOLE}")

    # Rendered from the payload, not composed here. The console used to resolve
    # the arch root and build both branches of this remedy itself, so the JSON
    # view carried the reason and not the fix — and the consumer that acts on
    # it reads JSON. `escape()` because the resolved path is repo-supplied and
    # `[wip]` is a legal directory name.
    remedy = next((step["remedy"] for step in steps if step["is_current"]), None)
    if remedy:
        console.print(escape(remedy))

    if session:
        from wfctl import session as _session

        base = {
            "issue": issue, "branch": branch, "session_holder": report.session_holder,
            "next_command": report.next_command,
        }
        _session.render_session_report(
            console,
            _session.build_session_report(
                base, _session.default_readers(repo_root, agent_dir, branch),
            ),
            trunk=_session.trunk_label(repo_root),
        )


@app.command("verify")
def verify_cmd(
    light: bool = typer.Option(
        False, "--light",
        help="Run the `verify_light` list instead of `verify`, the check to run "
        "after each review fix.",
    ),
) -> None:
    """Run this repository's definition of done and record the outcome."""
    from wfctl import _verify

    agent_dir, repo_root, branch, _ = _resolve_context()
    raise typer.Exit(_verify.perform(agent_dir, repo_root, branch, light=light))


@app.command("pre-open")
def pre_open_cmd() -> None:
    """Run the checks that need the final branch, and record what they found.

    The pre-open step reads the recorded result rather than the agent's
    report, so this command is the only way to finish the step
    (`pre-open-is-pipeline-step.md`). It has no completion command.

    The mode is read once, here, and decides two things together: the line
    under the problems that need a person, and the exit code. Once `review` is
    done, `status` runs `git rev-parse HEAD` and `git status` twice, once for
    the verification record and once for this step's result. The two calls run
    a moment apart on the same tree, and that cost is accepted for now.
    """
    from wfctl.evidence import auto_approve, run_checks, write_result

    agent_dir, repo_root, branch, _ = _resolve_context()
    granted = auto_approve(agent_dir, _branch_id(repo_root, branch))
    result = run_checks(repo_root, branch)
    write_result(agent_dir, result)
    lines, code = _pre_open_report(result, granted)
    for line in lines:
        # Plain, since a line can name a path to `rm` that a person copies.
        console.print(line, markup=False, highlight=False, soft_wrap=True)
    _collect_measurement(repo_root, branch)
    raise typer.Exit(code)


def _pre_open_report(result: dict, granted: bool) -> tuple[list[str], int]:
    """The lines `wfctl pre-open` prints for `result`, and its exit code.

    Problems to fix print first, since the agent acts on them, then the
    problems that need a person. Each problem's lines print once, indented
    under its group. A problem that needs a person exits 0 only under
    auto-approve, where it goes in the PR body instead of stopping the run. A
    result from a dirty tree exits 1, since the step reads it as stale.
    """
    if "error" in result:
        return [f"✗ the pre-open checks couldn't finish: {result['error']}"], 1
    sha = result["sha"][:7]
    problems = result["problems"]
    if not problems and result["dirty"]:
        # The step reads a result from a dirty tree as stale, so a green line
        # here would send an agent that reported it straight back.
        return [
            f"⚠ pre-open: nothing found at {sha}, but the tree has uncommitted changes, "
            "so the step reads this result as stale; commit and run it again"
        ], 1
    if not problems:
        return [f"✓ pre-open: nothing found at {sha}, recorded"], 0
    fix = [p for p in problems if p["kind"] == "fix"]
    person = [p for p in problems if p["kind"] == "person"]
    lines: list[str] = []
    if fix:
        lines.append("✗ to fix")
        lines += [f"  {line}" for p in fix for line in p["lines"]]
    if person:
        lines.append("⚠ needs a person")
        lines += [f"  {line}" for p in person for line in p["lines"]]
        if granted:
            lines.append("  auto-approve is on, so this goes in the PR body")
        else:
            lines.append("  ask the user about each one")
            lines.append("  ask the user before opening the PR")
    n = len(problems)
    lines.append(f"{n} problem{'' if n == 1 else 's'} at {sha}, recorded")
    if result["dirty"]:
        lines.append(
            "⚠ the tree has uncommitted changes, so the step reads this result as stale; "
            "commit and run it again"
        )
    return lines, 1 if fix or (person and not granted) or result["dirty"] else 0


@app.command("next")
def next_cmd() -> None:
    """Write next actionable step to next-step.md."""
    from rich.markup import escape

    from wfctl._pipeline import (
        STORY_COMPLETE_CONSOLE,
        _apply_block_hold,
        _current_step_name,
        _infer_steps,
        _outstanding_pass,
        collect_warnings,
        manual_pass_reason,
        next_step_content,
        next_step_file,
        stale_no_spec_warning,
        verify_command_for,
        story_complete_file,
    )
    from wfctl._evidence import build_evidence
    from wfctl.core import append_event
    from wfctl.evidence import auto_approve as read_auto_approve

    agent_dir, repo_root, branch, _ = _resolve_context()
    spec_dir = resolve_spec_dir(branch, repo_root)
    # Built once and threaded into `_infer_steps` rather than left for it to
    # build internally: `next_step_content` below needs `ev.tasks_open` too,
    # and a second `build_evidence` call here would be the same duplicate read
    # this function's own comment two lines down warns against. `agent_dir`
    # because this is the file an agent acts on, and without it a signed-off
    # plan reads stale here while `status` reads it done.
    ev = None if spec_dir is None else build_evidence(spec_dir, repo_root, agent_dir)
    # Read once, before inference, for `build_report`'s reason: a pass that
    # needs a person is skipped under this mode, so inference and routing
    # below have to see the same value or this file names the pass `status`
    # has just passed by.
    granted = read_auto_approve(agent_dir, _branch_id(repo_root, branch))
    steps = _infer_steps(spec_dir, repo_root, ev, auto_approve=granted)
    # Same hold `build_report` applies for `status`/`resume` (FR-010, FR-011):
    # without it, a step a host block is holding reads here as whatever its own
    # artifacts say, and this is the file an agent actually acts on — `status`
    # showing the hold while `next` sends the agent to re-run the refused step
    # is the disagreement FR-016's asymmetry depends on not existing.
    steps, by_step = _apply_block_hold(steps, agent_dir, branch)
    step_name = _current_step_name(steps)
    # After the hold, for `build_report`'s reason: a step a host block holds has
    # not passed, and this file must list what `status --json` lists.
    warnings = collect_warnings(steps) + stale_no_spec_warning(ev, spec_dir)

    # Handed the verdict `_infer_steps` already reached, not asked to find it
    # again. Recomputing runs the gate's git and verify work a second time on
    # every `next`, and re-reads artifacts an implementing agent may be rewriting
    # — two reads of the same question that can disagree, which is the window
    # `build_report` was changed to close and this path was left outside of.
    blocked = next((s.reason for s in steps if s.name == step_name), None)
    # The remedy travels with the reason, for the reason the reason travels with
    # the command: this is the file an agent acts on, and a step whose only
    # stated fix lives in `status` is one the agent cannot clear.
    remedy = next((s.remedy for s in steps if s.name == step_name), None)
    # Same routing `build_report` applies for `status`: a step whose own
    # reading is `done` with an outstanding pass names that pass's command
    # here too, or this file sends the agent back to a step that has already
    # finished its own half.
    outstanding = _outstanding_pass(next((s for s in steps if s.name == step_name), None))

    # No special case for a missing spec dir. It used to force `/speckit.specify`,
    # from when an absent design read as "skipped" and specify was the honest
    # first step. Inference now says `brainstorm` for a feature nothing has
    # happened to, whether or not the directory exists, and `status` prints that
    # — a `next-step.md` naming a different step would be the drift this file is
    # the single writer of.
    # The block's action, for the one block that routes to a pass rather than
    # past it (research R15). Passed here as `build_report` passes it, or
    # `status` would name `/store-specs` while this file, the one an agent acts
    # on, still said `wfctl verify`.
    block = by_step.get(step_name)
    command, auto = next_step_content(
        step_name, blocked, tasks_open=bool(ev and ev.tasks_open),
        outstanding=outstanding, auto_approve=granted,
        block_action=block.action if block is not None else None,
        verify_command=verify_command_for(ev),
    )

    # Shared with `build_report`, which applies it to the same step's `reason`
    # for `resume` and `status`. Inline here once, and `resume` wrote
    # "run this command to continue" over a pass no command runs.
    why = manual_pass_reason(blocked, outstanding)

    next_step_md = agent_dir / "next-step.md"
    if command:
        auto_str = "true" if auto else "false"
        # The reason and the remedy travel with the command. Without them this
        # file says "run this to continue" over a step that is blocked, and the
        # one view that carried why — `status` — is not the view an agent reads.
        content = next_step_file(command, auto, why, remedy, warnings=warnings)
    else:
        content = story_complete_file(warnings=warnings)

    # Composed, written, then printed. `blocked` is repo-supplied text — a verify
    # command carrying `[unit]` is legal — so rendering it can raise, and with the
    # print first that left `next-step.md` holding a previous run's answer behind
    # a command that reported failure. The deleted refusal path was ordered this
    # way for the same reason.
    next_step_md.write_text(content)

    if command:
        console.print(f"→ Next step: {command} (auto: {auto_str})")
        if why:
            console.print(f"  [dim]{escape(why)}[/dim]")
    else:
        console.print(STORY_COMPLETE_CONSOLE)
    _print_warnings(warnings)
    append_event(agent_dir, "next", command=command or "complete", auto=auto, step=step_name)


def _print_warnings(warnings: "tuple[StepWarning, ...]") -> None:
    """One line per problem a check found after its gate, with its remedy under
    it — the console half of what `next-step.md` carries, shared by `next` and
    `resume` so the two cannot print it differently (`check-rework-loop`).

    Printed and never acted on. A warning changes no step and no route, which
    is the whole of what separates it from the held step's reason above it.
    `escape()` because a reason is repo-supplied text and `[wip]` is legal.
    """
    from rich.markup import escape

    for w in warnings:
        console.print(f"  {_WARNING_MARK} {escape(w.where)}: {escape(w.reason)}")
        _print_warning_remedy(w)


def _print_warning_remedy(warning: "StepWarning") -> None:
    """A warning's fix, dim and nested under wherever the warning printed —
    `status`'s row or `next`'s line alike."""
    from rich.markup import escape

    if warning.nested_remedy:
        console.print(f"[dim]{escape(warning.nested_remedy)}[/dim]")


def _revocation_line(reason: str) -> str:
    """What `status` and `resume` print in place of the auto-approve notice
    once the review cap has turned the mode off (contracts/cli.md).

    The reason is wfctl's own sentence, stored in the mode file when the cap
    fired, so the line names the count as it stood at that moment.
    """
    from rich.markup import escape

    return f"[yellow]auto-approve off[/yellow] — {escape(reason)}"


def _apply_review_cap(
    agent_dir: Path,
    repo_root: Path,
    branch: str,
    spec_dir: Path | None,
    report: "PipelineReport",
    pending: str | None,
) -> tuple["PipelineReport", str | None]:
    """Turn auto-approve off when the plan was reviewed or signed off
    `REVIEW_CAP` times under the grant and the pass is still outstanding
    (FR-022, research R9).

    Returns the report to act on, and the reason when the cap fired. When it
    fires the report is built again, so the `auto` a caller writes into
    `next-step.md` is the revoked mode's and the agent reading that file stops
    on this lap rather than the next.

    `pending` is the report hash the calling `resume` is about to record, and
    None for a caller whose own event is already in the log.

    A pass that reads `done` does not revoke, since a clean review leaves
    nothing for a person to decide. Neither does a pass a person claimed with
    `step none`, which reads `skipped` and has nothing outstanding either.
    """
    from wfctl import _plan_review, evidence
    from wfctl._pipeline import build_report

    if not report.auto_approve:
        return report, None
    count = _plan_review.review_count(agent_dir, branch, pending)
    if count < _plan_review.REVIEW_CAP:
        return report, None
    plan = next((s for s in report.steps if s["name"] == "plan"), None)
    state = next(
        (p["state"] for p in (plan or {}).get("sub_steps", []) if p["name"] == "plan-review"),
        None,
    )
    if state in ("done", "skipped"):
        return report, None
    reason = f"wfctl turned it off after {count} plan reviews or sign-offs since it was granted"
    evidence.revoke_auto_approve(agent_dir, reason)
    return build_report(spec_dir, repo_root, agent_dir, _caller_identity()), reason


def _print_scope_change(repo_root: Path, branch: str, command: str | None) -> None:
    """Print a change to the issue that nobody has settled, before the next step.

    `speckit-orchestrate` runs `resume` before each step, so this is where an
    agent sees a requirement added since the last one. A branch that saved no
    scope prints nothing, and the tracker isn't asked.
    """
    from wfctl.evidence import scope_lines, scope_state

    found = scope_state(repo_root, branch)
    if found.state not in ("changed", "unknown"):
        return
    _print_plain(scope_lines(found))
    if found.state == "changed" and command:
        _print_plain([f"  settle this before {command}"])


@app.command("resume")
def resume_cmd() -> None:
    """Re-infer pipeline step, write next-step.md, and print current state."""
    from rich.markup import escape

    from wfctl._evidence import task_counts
    from wfctl._pipeline import build_report, next_step_file, story_complete_file
    from wfctl.evidence import session_started
    from wfctl.core import append_event

    agent_dir, repo_root, branch, _ = _resolve_context()

    if not session_started(agent_dir, branch):
        console.print(_NO_SESSION)
        raise typer.Exit(1)

    spec_dir = resolve_spec_dir(branch, repo_root)
    caller = _caller_identity()
    report = build_report(spec_dir, repo_root, agent_dir, caller)
    # Its own guard rather than `speckit-orchestrate`'s. That skill gates at step
    # 0 and calls `wfctl resume` at step 3, so both fire on one pipeline run and
    # this looks redundant — but `resume` is also typed by hand, and that path
    # reaches this and no gate at all. Orchestrate does not replace `resume`; it
    # calls it.
    if report.session_holder == "other":
        console.print(_HELD_ELSEWHERE)
        raise typer.Exit(1)

    # The report's hash, recorded on this lap's event so the review cap can
    # count the laps on which it changed. Taken here, before the cap, which has
    # to count this lap's own review before the event is written.
    from wfctl._plan_review import REPORT_NAME
    from wfctl._plan_review import identity as blob_identity
    from wfctl.evidence import revoked

    review_path = None if spec_dir is None else spec_dir / REPORT_NAME
    review = (
        blob_identity(review_path)
        if review_path is not None and review_path.is_file() else None
    )
    report, _ = _apply_review_cap(agent_dir, repo_root, branch, spec_dir, report, review)

    step_name = report.current or "complete"

    command, auto = report.next_command, report.auto

    blocked = next(
        (s["reason"] for s in report.steps if s["name"] == step_name), None
    )
    remedy = next(
        (s["remedy"] for s in report.steps if s["name"] == step_name), None
    )

    next_step_md = agent_dir / "next-step.md"
    if command:
        auto_str = "true" if auto else "false"
        # The same writer `next` uses, not the same shape written twice: this is
        # the file an agent reads, and a field added to one composition and not
        # the other is a blocked step that says what is wrong under one command
        # and not under the other.
        # `bool(auto)`: `PipelineReport.__post_init__` pairs `auto` with
        # `next_command`, so inside this branch it is not None — an invariant
        # mypy cannot read off the dataclass.
        next_step_md.write_text(
            next_step_file(command, bool(auto), blocked, remedy, warnings=report.warnings)
        )
        console.print(f"[green]↺[/green] Resumed — step: {step_name}, next: {command} (auto: {auto_str})")
        if blocked:
            console.print(f"  [dim]{escape(blocked)}[/dim]")
    else:
        next_step_md.write_text(story_complete_file(warnings=report.warnings))
        console.print(f"[green]↺[/green] Resumed — step: {step_name} — story complete.")
    _print_scope_change(repo_root, branch, command)
    # Under the step line and above the mode notice: the warnings are facts
    # about the pipeline, like the line they follow, and the notice is about
    # the session.
    _print_warnings(report.warnings)

    # Its own line, never a second item inside `(auto: …)`. The two answer
    # different questions — `auto` is whether this step advances unprompted,
    # `auto-approve` is whether the design gates and review stops need a human — and #127 says
    # they will be read as one axis unless the difference is what the output
    # shows.
    if report.auto_approve:
        console.print(_AUTO_APPROVE_NOTICE)
    elif (reason := revoked(agent_dir)) is not None:
        console.print(_revocation_line(reason), soft_wrap=True)

    # `bool` because the log has carried a Boolean here since `next` wrote the
    # first one, and `auto` is None at story complete. Two shapes for one
    # situation is drift in a record nothing can migrate afterwards.
    # `digest` is what makes two passes comparable (#332). Omitted rather than
    # written null where there is no feature directory: `find_stall` compares
    # only passes that recorded one, and a null would have to be special-cased
    # by every reader to mean the same thing absence already means.
    mark = report.evidence_digest
    append_event(
        agent_dir, "resume", branch=branch, step=step_name,
        command=command or "complete", auto=bool(auto),
        **({"digest": mark} if mark else {}),
        **({"review": review} if review else {}),
        **task_counts(spec_dir),
    )


# Whether the boundary question was answered, as a word. Three readings rather
# than two: git cannot always tell, and `end` reports what it saw — calling a
# missing answer "answered" is the kind of claim #70 is about.
_BOUNDARY = {True: "answered", False: "unanswered", None: "unknown"}


def _observe(
    repo_root: Path, report: "PipelineReport", spec_dir: Path | None
) -> "_session.Observations":
    """Read the three facts `end` reports, at the moment it is asked.

    Position comes off the report the caller already built, so the summary file
    and the printed line cannot name different steps.

    The boundary counts a boundary exception as answered, under the same rule as
    the brainstorm gate (FR-014), but not the gate's `spec.md` escape: the line
    records whether the question was answered, not whether the gate is still up,
    and with the escape it would read "answered" on every branch past specify.
    """
    from wfctl import _design_exceptions, _evidence
    from wfctl import session as _session
    from wfctl import _verify

    current = next((s for s in report.steps if s["is_current"]), None)
    if current is None:
        # Not "complete". `_current_step_name` calls the terminal position that,
        # and it is accurate about the pipeline — but on a handoff line it reads
        # as a verdict on the session, which is the word #70 removed. This names
        # the artifacts instead, and leaves the judgement to whoever reads it.
        step = "every step done"
    else:
        step = f"{current['name']} {current['annotation']}" if current["annotation"] \
            else current["name"]

    _, dirty = _verify.code_identity(repo_root)
    boundary: str
    if spec_dir is not None and _evidence.checks_contexts(spec_dir, arch_root(repo_root)):
        # Asked of the function `status` asks, so the line can't say "unanswered"
        # for a branch whose every context has a per-context "no" (#652). It
        # reports and doesn't gate, so it reads the gap without `context_hold`:
        # a gap git couldn't check is "unknown", not a hold.
        gap = _evidence.context_gap(
            repo_root, arch_root(repo_root), spec_dir, _design_exceptions.ARCHITECTURE
        )
        boundary = _BOUNDARY[True if gap is None else None if gap.git_silent else False]
    elif spec_dir is not None and _design_exceptions.boundary(spec_dir) is not None:
        boundary = _BOUNDARY[True]
    else:
        # `scans/` excluded for the reason the listing above excludes it, met
        # here as a sharper failure: clarify and analyze run on nearly every
        # branch, so a scan file counted here makes `boundary` constant-true and
        # the observation stops carrying anything (#307). The pre-existing
        # question of whether a level-3 record under `design/` should count here
        # — `design_block` excludes it and this call does not — is older than
        # this change and is left where it was found.
        from wfctl import arch as _arch

        # A redraw decides nothing, so a branch whose only change is one reads
        # as unanswered (FR-026).
        boundary = _BOUNDARY[
            decided_on_this_branch(
                repo_root,
                arch_root(repo_root),
                non_record_subtrees(arch_root(repo_root)),
                _arch.redraw_only,
            )
        ]
    return _session.Observations(
        step=step,
        boundary=boundary,
        tree="dirty" if dirty else "clean",
    )


def _collect_measurement(repo_root: Path, branch: str) -> None:
    """Measure a labelled issue's delivery, and say so only when it fails."""
    from wfctl import evidence

    warning = evidence.collect_if_enrolled(repo_root, branch)
    if warning:
        typer.echo(f"⚠ {warning}")


@app.command("measure")
def measure_cmd(
    branch: str = typer.Argument(None, help="The branch to measure. Defaults to the current one."),
    as_json: bool = typer.Option(False, "--json", help="Print the summary instead of the compact lines."),
    recover: tuple[str, str] | None = typer.Option(
        None, "--recover", metavar="START END",
        help="Measure a range nobody enrolled, as two ISO 8601 times in UTC."),
) -> None:
    """Measure what a branch's delivery cost and how each review ran."""
    from wfctl import evidence

    _, repo_root, current, _ = _resolve_context()
    try:
        collected = evidence.collect(repo_root, branch or current, recover=recover)
    except (evidence.UnknownFormat, OSError, ValueError) as e:
        console.print(f"✗ nothing written: {e}", markup=False, highlight=False)
        raise typer.Exit(1)
    for warning in collected.warnings:
        typer.echo(f"⚠ {warning}", err=as_json)
    if as_json:
        typer.echo((collected.folder / "measurement.json").read_text(encoding="utf-8"))
    else:
        typer.echo(evidence.compact(collected.summary, str(collected.folder)))


@app.command("end")
def end_cmd(
    continued: bool = typer.Option(
        False, "--continued", help="The work carries on — the next session picks it up"
    ),
) -> None:
    """End the current session."""
    from datetime import datetime, timezone

    from rich.markup import escape

    from wfctl import evidence
    from wfctl import session as _session
    from wfctl._pipeline import build_report

    agent_dir, repo_root, branch, _ = _resolve_context()

    if not evidence.session_started(agent_dir, branch):
        console.print(_NO_SESSION)
        raise typer.Exit(1)

    spec_dir = resolve_spec_dir(branch, repo_root)
    report = build_report(spec_dir, repo_root, agent_dir, _caller_identity())
    # Refused rather than taken over, which is where `end` parts company with
    # `start`. Taking a branch over is reversible — the displaced conversation
    # runs `/start-session` and takes it back. Ending a session someone else
    # opened writes *their* handoff, and `end` writes `session-summary.md` once
    # and never again, so the prose they would have written has nowhere to go.
    #
    # Through `end_refuses` because the session restart asks the same question
    # before it types `/end-session restart` (#1107). `"none"` was answered by
    # `session_started` above, with its own message, so what reaches here is
    # `"other"`.
    if _session.end_refuses(report.session_holder):
        console.print(_HELD_ELSEWHERE)
        raise typer.Exit(1)

    observed = _observe(repo_root, report, spec_dir)
    summary_path, summary_written = _session.end_session(
        agent_dir, branch, observed, continued=continued
    )

    # "closed", not "ended and complete". Every clause names something read a
    # moment ago; none of them concludes the work is done, because `end` has no
    # way to observe that (#70).
    # escape(): `observed.step` carries the current step's annotation, and
    # `implement`'s embeds the definition-of-done commands that failed — repo
    # text, so `[unit]` is legal and `[/x]` raises. The write above has already
    # happened, which is the ordering `next` was corrected for.
    # The first clause is the only thing the flag changes, and it says what was
    # *recorded* rather than what is true of the work — `end` was told the work
    # continues, which is a different claim from having observed it unfinished.
    # Everything after the dash is the three readings, identical under both, so
    # a reader comparing two stops on one branch is comparing the same sentence.
    opening = "Session stopped, not finished" if continued else "Session closed"
    console.print(
        f"[green]✓[/green] {opening} — {escape(observed.step)}, "
        f"boundary {observed.boundary}, tree {observed.tree}."
    )
    # soft_wrap: the path is read by an agent, and rich folds a long one at the
    # console width — which turns the only machine-readable thing `end` prints
    # into two lines that no longer name a file.
    console.print(f"  Summary: {summary_path}", soft_wrap=True)
    if not summary_written:
        # A second line rather than a suffix on the one above: that line is the
        # only path `end` prints, and anything appended after it lands inside
        # what a reader takes to be the path.
        #
        # Says only what is observable — a file was here, this run left it
        # alone, it last changed then. Not who wrote it or why: a pre-existing
        # summary is as often a handoff written *for* the branch as a stale one
        # left by an earlier session, and nothing here can tell them apart.
        # UTC, and marked as such, because the reader compares it against the
        # `# Session Summary: {date}` header inside the file it names — and that
        # header is UTC. Rendered local, the two disagree by the offset, and west
        # of UTC an evening write prints a date a full day behind the one in the
        # file: the "headed with the previous day's date" confusion this line
        # exists to end.
        mtime = datetime.fromtimestamp(summary_path.stat().st_mtime, timezone.utc)
        console.print(
            f"  [yellow]⚠[/yellow] kept — this session wrote nothing; "
            f"last modified {mtime:%Y-%m-%dT%H:%M:%SZ}."
        )

    # FR-013. Only under `--continued`, because only then is anyone expected to
    # read the handoff without being asked first — a wrapped-up stop routes to a
    # question whatever the file says, so the warning would be noise.
    #
    # Not a refusal, and the ordering is the reason: the stop is already
    # recorded above. An operator leaving mid-run may be leaving *because* they
    # cannot finish the sentence, and a refusal there turns a stop that degrades
    # to "the next session asks" into one that does not happen at all.
    if continued:
        # Read defensively, and the shape is the one that bites: an invalid UTF-8
        # byte raises `UnicodeDecodeError`, which is a `ValueError` and not an
        # `OSError` — the same pair `auto_approve` catches for the same reason.
        # The stop is already appended above, so an uncaught raise here fails a
        # stop that *happened*, and the operator is left unable to tell whether
        # it was recorded.
        try:
            handoff = summary_path.read_text()
        except (OSError, ValueError):
            handoff = ""
        if handoff and _session.names_no_first_action(handoff):
            console.print(
                "  [yellow]⚠[/yellow] the handoff's next-action section is still "
                "the template's — fill it in, or the next session will ask."
            )

    _collect_measurement(repo_root, branch)


@app.command("log")
def log_cmd() -> None:
    """Print the event log for the current session."""
    from rich.markup import escape

    agent_dir, _, _, _ = _resolve_context()
    events_file = agent_dir / "events.jsonl"

    if not events_file.exists():
        console.print("[dim]No events logged yet.[/dim]")
        return

    _STYLES = {
        "start": "green",
        "end": "red",
        "resume": "cyan",
        "next": "yellow",
        "issue": "green",
        # The one line here whose whole purpose is being noticed: a grant of
        # autonomy, which nothing prevents and only this log records. Rendering
        # it in the default colour puts it below every routine event beside it.
        "mode": "magenta",
    }

    import json as _json
    for line in events_file.read_text().splitlines():
        try:
            e = _json.loads(line)
        except _json.JSONDecodeError:
            continue
        ts = e.get("ts", "")[:16].replace("T", " ")
        event = e.get("event", "?")
        color = _STYLES.get(event, "white")
        extras = {k: v for k, v in e.items() if k not in ("ts", "event")}
        # A field can hold text an agent wrote, such as a question, and rich
        # raises on a stray `[/b]`.
        detail = escape("  ".join(f"{k}={v}" for k, v in extras.items()))
        console.print(
            f"[dim]{ts}[/dim]  [{color}]{event:<10}[/{color}]  [dim]{detail}[/dim]",
            emoji=False,
        )


@app.command("state-dir")
def state_dir_cmd(
    branch: str = typer.Option(
        None, "--branch", help="Another branch's state dir, instead of the active one."
    ),
) -> None:
    """Print a state directory path — the active branch's, or --branch's."""
    import subprocess as sp

    # This command's whole contract is that stdout is a path — `cd "$(wfctl
    # state-dir)"`, and the handoff writer, which copies to the path `wfctl
    # state-dir --branch X` prints. The module console is stdout-bound, so a
    # refusal printed through it becomes the destination the caller copies to.
    err = Console(stderr=True, highlight=False)

    agent_dir, repo_root, active_branch, _ = _resolve_context()

    # `--branch` exists so a session can write into a branch it is not on — a
    # worktree handoff, written before the child branch has ever been checked
    # out. The layout stays here rather than being reconstructed by the caller:
    # `resolve_agent_dir` has always taken a branch, only the CLI surface didn't.
    if branch and branch != active_branch:
        # A branch name reaching this flag came from an argument, not from git,
        # and it is about to become a path component. git's own parser is the
        # authority on what a ref may contain — it rejects `..` and the rest
        # without a second rule set here to keep in step.
        #
        # The one thing it does not reject is a leading `-`: `check-ref-format
        # refs/heads/-x` exits 0. That name is a legal ref and an illegal
        # argument — the caller's next line is `wm add <branch>`, where `-x`
        # parses as flags. Refused here rather than left for workmux to
        # misread, which is the only rule this needs beyond git's.
        ref_ok = sp.run(
            ["git", "check-ref-format", f"refs/heads/{branch}"], capture_output=True
        )
        if ref_ok.returncode != 0 or branch.startswith("-"):
            err.print(f"[red]✗ not a valid branch name: {branch}[/red]")
            raise typer.Exit(1)
        agent_dir = resolve_agent_dir(repo_root, branch)

    # Plain print: output is consumed by $(wfctl state-dir); rich wraps at
    # terminal width and would inject a newline mid-path.
    print(agent_dir)


archive_app = typer.Typer(
    no_args_is_help=True, help="Keep work that a worktree removal would delete."
)
app.add_typer(archive_app, name="archive")


def _print_removal_stop(
    worktree: Path,
    branch: str,
    groups: list[tuple[str, list[str]]],
    keep_route: str | None = None,
) -> None:
    """Print why a removal stopped, every finding at once, then the way through.

    All findings go in one block because a person who fixes the first and reruns
    to meet the second has been walked through the same refusal twice.

    Paths and routes are printed with `markup=False` and `soft_wrap=True`. A `[`
    is legal in a path and rich would read it as a style tag and drop it, and a
    route wrapped at the terminal width can't be pasted (research R13).
    """
    console.print("[red]✗[/red] removal stopped — this worktree holds work saved nowhere else")
    for title, lines in groups:
        console.print(f"  {title}", markup=False, soft_wrap=True)
        for line in lines:
            console.print(f"    {line}", markup=False, soft_wrap=True)
    console.print()
    _print_manual_route(worktree, branch, keep_route)


def _print_manual_route(
    worktree: Path, branch: str, keep_route: str | None = None, note: bool = True
) -> None:
    """Print the way through a stopped removal: the commands a person runs by hand.

    `git worktree remove` refuses on untracked files without `--force`, so the
    route carries it. It doesn't close the tmux window workmux would have, and
    saying so keeps a leftover window from reading as a failed removal.
    """
    import shlex

    keep_label = "Keep the worktree's spec files:"
    label_width = len(keep_label)
    if keep_route:
        console.print(f"  {keep_label} {keep_route}", markup=False, soft_wrap=True)
    route = (
        f"git worktree remove --force {shlex.quote(str(worktree))}"
        f" && git branch -D {shlex.quote(branch)}"
    )
    console.print(f"  {'Remove anyway:':<{label_width}} {route}", markup=False, soft_wrap=True)
    if note:
        console.print(
            f"  {'':<{label_width}} (leaves the tmux window workmux would have closed)",
            markup=False, soft_wrap=True,
        )


@archive_app.command("unsaved")
def archive_unsaved_cmd(
    worktree: str = typer.Argument(
        None, help="Worktree to check. Defaults to $WM_WORKTREE_PATH, then the current repo."
    ),
) -> None:
    """Stop a removal that would lose work, and save the untracked files it would delete.

    Refuses when the worktree has uncommitted edits or commits that are on no
    remote and not merged into trunk. Otherwise copies untracked files, and the
    files and folders `wfctl.json` lists under `save_on_remove`, to `unsaved/`
    in the branch's state dir.
    """
    import os

    from rich.markup import escape

    from wfctl import session as _session

    root = worktree or os.environ.get("WM_WORKTREE_PATH")
    repo_root = Path(root).resolve() if root else get_repo_root()
    if not repo_root.is_dir():
        console.print(
            f"[yellow]⚠[/yellow] no worktree at '{escape(str(repo_root))}' — nothing checked",
            soft_wrap=True,
        )
        return

    branch = resolve_branch(repo_root)
    found = _session.check_unsaved(repo_root, resolve_spec_dir(branch, repo_root))
    for warning in found.warnings:
        console.print(f"[yellow]⚠[/yellow] {escape(warning)}", soft_wrap=True)
    if found.refuses:
        groups: list[tuple[str, list[str]]] = []
        if found.edits:
            groups.append(("uncommitted edits:", found.edits))
        if found.unmerged:
            groups.append(
                (f"commits on no remote that aren't merged into {found.trunk}:", found.unmerged)
            )
        if found.listing_error:
            groups.append(("couldn't list untracked files:", [found.listing_error]))
        _print_removal_stop(repo_root, branch, groups)
        raise typer.Exit(1)

    _save_unsaved(repo_root, branch, found, [])


def _save_unsaved(
    repo_root: Path, branch: str, found: "_session.UnsavedCheck", extra: list[Path]
) -> None:
    """Copy what `found` lists into `unsaved/` and report it, or stop the removal.

    Shared by `archive unsaved` and the removal hook so the two print the same
    lines and stop the same way.
    """
    from rich.markup import escape

    from wfctl import session as _session

    # The state dir is made inside the `try` too: an error creating it would
    # otherwise reach the hook's catch-all, which lets the removal go ahead with
    # the untracked files unsaved.
    try:
        saved = _session.save_unsaved(found, resolve_agent_dir(repo_root, branch), extra)
    except (_session.SaveFailed, OSError) as exc:
        console.print(
            f"[red]✗[/red] couldn't save unsaved files ({escape(str(exc))}) — "
            "removal stopped, nothing lost",
            soft_wrap=True,
        )
        _print_manual_route(repo_root, branch, note=False)
        raise typer.Exit(1) from exc
    if saved is None:
        console.print("ℹ no unsaved files to keep")
        return
    console.print(
        f"[green]✓[/green] saved {len(saved.files)} "
        f"{'file' if len(saved.files) == 1 else 'files'} → {escape(str(saved.dest))}",
        soft_wrap=True,
    )
    entries, limit = saved.shown, 20
    for rel in entries[:limit]:
        console.print(f"    {rel}", markup=False, soft_wrap=True)
    if len(entries) > limit:
        console.print(f"    and {len(entries) - limit} more")



# `archive-specs` and `archive-story` are what `.workmux.yaml` files written before
# `wfctl hook worktree-remove` existed still call. The file is repo-local, so those
# copies persist indefinitely, and a failing `pre_remove` hook aborts the removal.
# Without the aliases those repositories would hit an unknown command and find
# their worktrees unremovable. Both are hidden so neither reads as a supported
# spelling, and `archive-story` says so when it runs.
# ponytail: transition-only. Delete the aliases and the notice together once the
# notice has stopped appearing during teardowns on every machine. That silence is
# the end condition, and it is why the notice exists.
_FORMER_REMOVE_COMMAND = "archive-story"


def _remove_stop_groups(
    found: "_session.UnsavedCheck",
    planned: "_session.CopyResult | None",
) -> list[tuple[str, list[str]]]:
    """Every reason the removal stops, in the order the stop block prints them."""
    groups: list[tuple[str, list[str]]] = []
    if found.edits:
        groups.append(("uncommitted edits:", found.edits))
    if found.unmerged:
        groups.append(
            (f"commits on no remote that aren't merged into {found.trunk}:", found.unmerged)
        )
    if found.listing_error:
        groups.append(("couldn't list untracked files:", [found.listing_error]))
    if planned is not None and planned.stops_removal:
        if planned.outcome == "differs":
            from wfctl.session import difference_rows

            groups.append(
                (f"{planned.dest} holds different spec files:", difference_rows(planned.different))
            )
        else:
            groups.append((planned.lines[0].removeprefix("✗ "), []))
    return groups


def _plain_spec_dir_backup(
    spec_dir: Path, repo_root: Path, branch: str
) -> tuple[str, list[Path], bool]:
    """The line removal prints for a spec dir in a plain folder, what it saves,
    and whether the removal stops.

    The folder survives the removal, but no other copy of it exists, so it is
    saved into `unsaved/` with the untracked files. The copy keeps the folder's
    structure, so you can copy it back as it is. The path is made absolute
    first, because `WFCTL_SPEC_DIR` is used as written, and `save` reads a
    relative path as one inside the worktree.

    A spec dir that overlaps the state dir is not copied, because a state dir
    under the spec dir would be copied into itself. One under `unsaved.staging/`
    or `unsaved/` also stops the removal. The save clears the first and moves
    the second aside before it copies, and it still runs for the worktree's
    untracked files, so leaving the spec dir out of it would not keep the spec
    dir from being deleted or moved.
    """
    from wfctl import session as _session

    source = spec_dir.absolute()
    # Any error here falls back to copying. The save then meets the same path
    # inside the `try` that turns a failure into a stopped removal, whereas an
    # error raised here would reach the hook's catch-all and let the removal go
    # ahead with nothing saved. `resolve()` raises RuntimeError on a symlink
    # loop before Python 3.13, and OSError from then on.
    try:
        state = resolve_agent_dir(repo_root, branch, create=False)
        overlaps = _session.is_inside(state, source) or _session.is_inside(source, state)
        in_save = any(
            _session.is_inside(state / name, source)
            for name in (SAVED_WORK_DIR, SAVED_WORK_STAGING_DIR)
        )
    except (OSError, RuntimeError):
        overlaps = in_save = False
    if in_save:
        return (
            f"✗ {spec_dir} is inside the folder wfctl saves into, and saving the"
            " worktree's files would delete or move it — removal stopped",
            [],
            True,
        )
    if overlaps:
        return (
            f"⚠ {spec_dir} is not backed up anywhere, and no copy is saved"
            f" because it overlaps the state dir {state}",
            [],
            False,
        )
    return (
        f"ℹ {spec_dir} is not in a spec store — copying it with the unsaved work",
        [source],
        False,
    )


def _record_span(repo_root: Path | None, branch: str | None) -> None:
    """Write the removal's `worktree-span` event, and never change what the hook does.

    Both values are `None` until the hook has resolved them, so an error before
    that point writes nothing and raises nothing. A failure here warns and
    returns, since the removal has already been allowed and a bug in recording
    its length can't be the reason a worktree is stranded (FR-010).
    """
    if repo_root is None or branch is None:
        return
    from rich.markup import escape

    try:
        from wfctl.evidence import record_worktree_span

        record_worktree_span(resolve_agent_dir(repo_root, branch), repo_root, branch)
    except Exception as exc:  # noqa: BLE001
        console.print(
            f"[yellow]⚠[/yellow] couldn't record this worktree's lifetime "
            f"({escape(str(exc))})",
            soft_wrap=True,
        )


def _keep_review_heads(repo_root: Path | None, branch: str | None) -> None:
    """Save the review commits the branch dropped, and never change what the
    hook does (`review-commits-kept-in-bundle`).

    It runs before `_store_state_at_removal`, so the list of what was kept goes
    out with the rest of the state dir.
    """
    if repo_root is None or branch is None:
        return
    from rich.markup import escape

    try:
        from wfctl.evidence import keep_review_heads, kept_heads_lines

        result = keep_review_heads(repo_root, resolve_agent_dir(repo_root, branch), branch)
        if result is not None:
            _print_plain(kept_heads_lines(result))
    except Exception as exc:  # noqa: BLE001
        console.print(
            f"[yellow]⚠[/yellow] couldn't keep the review commits ({escape(str(exc))})",
            soft_wrap=True,
        )


def _store_state_at_removal(repo_root: Path | None, branch: str | None) -> None:
    """Commit and push the state dir, as the removal's last step, and never
    change what the hook does (FR-009).

    It runs after `_record_span`, the hook's last write to the state dir, so
    the span event goes out with everything else. Claude's `SessionEnd` push
    can't be relied on here, because `workmux remove` can end the session
    before that hook runs.

    It catches `Exception` and not `BaseException`. The store never calls
    `sys.exit`, so `Exception` covers every failure it raises, and Ctrl-C still
    stops the hook. The test suite's guard fails a test with a `BaseException`,
    so a test that reaches a real state repository fails instead of printing a
    warning (research R5).
    """
    from rich.markup import escape

    from wfctl import session as _session

    try:
        result = _session.store_state(repo_root, branch)
    except Exception as exc:  # noqa: BLE001
        console.print(
            f"[yellow]⚠[/yellow] couldn't store the state dir ({escape(str(exc))})",
            soft_wrap=True,
        )
        return
    _print_plain(_session.report_line(result))


@app.command("archive-specs", hidden=True)
@app.command(_FORMER_REMOVE_COMMAND, hidden=True)
def worktree_remove_cmd(
    ctx: typer.Context,
    worktree: str = typer.Argument(
        None, help="Worktree being removed. Defaults to $WM_WORKTREE_PATH, then the current repo."
    ),
    handle: str = typer.Argument(
        None, help="Worktree handle. Defaults to $WM_HANDLE, then the branch."
    ),
) -> None:
    """Keep what a worktree removal would delete, or stop the removal.

    Wired into workmux's `pre_remove`. Runs every check first and writes nothing
    until none of them refuses: uncommitted edits, commits on no remote that a merge
    into trunk would change, and spec files in the main checkout that differ from
    the worktree's. Then it copies the spec files out and saves the untracked files
    to `unsaved/`.

    A spec dir outside the worktree is committed and pushed in its spec store
    instead of copied. This push runs in your own shell, where no agent
    permission layer sees it. A failed push warns and lets the removal go ahead,
    since the commit stays in the spec store on disk. A spec dir in a plain folder
    that git does not track has no store to commit in, so it is copied into
    `unsaved/` with the untracked files, and a failed copy stops the removal.

    Exits 1 only to stop the removal, since a failing `pre_remove` hook is what
    aborts it. Any other failure warns and exits 0, so a bug here can't strand a
    worktree. The `except` catches SystemExit as well, because `get_repo_root`
    raises that rather than an Exception.

    Once the removal is allowed, it also writes one `worktree-span` event with the
    worktree's creation time from git and the removal time, for `wfctl timings`.
    A refused removal writes none. It then saves the review commits the branch
    dropped in a bundle that stays on the machine, with a list of them in the
    state dir. Last, it commits and pushes the state dir
    when you've made it a Git repository, as `wfctl store state` does, and no
    outcome of that step changes the exit code.
    """
    repo_root: Path | None = None
    branch: str | None = None
    try:
        # Inside the `try` on purpose: an import that raises here would exit
        # non-zero and strand the worktree.
        import os
        import shlex

        from rich.markup import escape

        from wfctl import _spec_store
        from wfctl import session as _session
        from wfctl.core import without_git_location

        if ctx.info_name == _FORMER_REMOVE_COMMAND:
            console.print(
                f"[yellow]⚠[/yellow] invoked as `{_FORMER_REMOVE_COMMAND}`; the removal hook "
                "is now `wfctl hook worktree-remove`.\n"
                "  Edit pre_remove in .workmux.yaml to call it.\n"
                "  The alias is retired once this line stops appearing.",
                soft_wrap=True,
            )

        root = worktree or os.environ.get("WM_WORKTREE_PATH")
        repo_root = Path(root).resolve() if root else get_repo_root()
        if not repo_root.is_dir():
            console.print(
                f"[yellow]⚠[/yellow] no worktree at '{escape(str(repo_root))}' — nothing checked",
                soft_wrap=True,
            )
            return

        # A Git hook exports `GIT_DIR`, and it can name another clone. Every step
        # below asks about this worktree, so none of them may read that clone. A
        # folder with no `.git` is left alone, since the variable may be the only
        # way to find its repository. With no path given, the worktree is the one
        # Git itself calls current, so `GIT_WORK_TREE` can still choose it.
        if (repo_root / ".git").exists():
            for name in os.environ.keys() - without_git_location(os.environ).keys():
                del os.environ[name]

        branch = resolve_branch(repo_root)
        story = handle or os.environ.get("WM_HANDLE") or branch
        # An explicit handle wins, because the caller knows which worktree is being
        # removed better than HEAD does.
        # The lookup reads the manifest, which raises on one that won't parse. That
        # must not skip the checks below: they don't need the spec dir, and a
        # worktree with an uncommitted edit would then be removed unchecked.
        try:
            spec_dir = resolve_spec_dir(story, repo_root)
            if spec_dir is None and story != branch:
                spec_dir = resolve_spec_dir(branch, repo_root)
        except (OSError, ValueError) as exc:
            spec_dir = None
            console.print(
                f"[yellow]⚠[/yellow] couldn't find the spec dir ({escape(str(exc))}) — "
                "its spec files were not checked",
                soft_wrap=True,
            )

        found = _session.check_unsaved(repo_root, spec_dir)
        for warning in found.warnings:
            console.print(f"[yellow]⚠[/yellow] {escape(warning)}", soft_wrap=True)
        # A failed comparison is a stop reason of its own. Letting it reach the
        # catch-all would throw away the refusals `found` already holds.
        planned: "_session.CopyResult | None" = None
        compare_error = None
        try:
            planned = _session.copy_out(spec_dir, branch, repo_root, dry_run=True)
        except Exception as exc:  # noqa: BLE001
            compare_error = str(exc)
        groups = _remove_stop_groups(found, planned)
        if compare_error is not None:
            groups.append(("couldn't compare spec files:", [compare_error]))
        if groups:
            console.print(
                "[red]✗[/red] removal stopped — this worktree holds work saved nowhere else"
            )
            for title, lines in groups:
                console.print(f"  {title}", markup=False, soft_wrap=True)
                for line in lines:
                    console.print(f"    {line}", markup=False, soft_wrap=True)
            console.print()
            keep = None
            if planned is not None and planned.outcome == "differs":
                keep = f"cd {shlex.quote(str(repo_root))} && wfctl store specs --overwrite"
            _print_manual_route(repo_root, branch, keep)
            raise typer.Exit(1)

        copied = _session.copy_out(spec_dir, branch, repo_root)
        stops = copied.stops_removal
        extra = [spec_dir] if copied.outcome == "to_unsaved" and spec_dir else []
        if spec_dir is not None and copied.outcome == "not_applicable":
            # A spec dir outside the worktree survives the removal, but it still
            # holds whatever the branch wrote after its last store, such as a
            # review report. So it is committed and pushed here, and the store's
            # own lines say where the files went. A failed push warns and lets the
            # removal go ahead, since the commit stays in the spec store on disk.
            # The hook reads `stops_removal` and never the exit code, which is 1
            # for that failed push (research R6).
            #
            # The store runs git and the network before `_save_unsaved`, so an
            # exception it does not catch would reach the catch-all and skip the
            # save, and workmux would then delete the untracked files. The spec
            # dir survives the removal either way, so a store that raises warns
            # and the save still runs.
            try:
                stored = _spec_store.store(spec_dir, branch, repo_root)
            except Exception as exc:  # noqa: BLE001
                console.print(
                    f"[yellow]⚠[/yellow] couldn't store {escape(str(spec_dir))} "
                    f"({escape(str(exc))}) — its files are still there",
                    soft_wrap=True,
                )
            else:
                lines = _spec_store.report_lines(stored)
                stops = stored.stops_removal
                if stored.layout is not None and stored.layout.kind == "unmanaged":
                    # The backup's line replaces "is not backed up anywhere",
                    # which is the first line `report_lines` gives this layout.
                    note, extra, in_save = _plain_spec_dir_backup(spec_dir, repo_root, branch)
                    lines = [note, *lines[1:]]
                    stops = stops or in_save
                _print_plain(lines)
        else:
            _print_plain(copied.lines)
        if stops:
            console.print()
            _print_manual_route(repo_root, branch)
            raise typer.Exit(1)

        _save_unsaved(repo_root, branch, found, extra)
        _record_span(repo_root, branch)
        _keep_review_heads(repo_root, branch)
        _store_state_at_removal(repo_root, branch)
    except typer.Exit:
        raise
    except (Exception, SystemExit) as e:  # noqa: BLE001 — see the docstring
        from rich.markup import escape

        console.print(
            f"[yellow]⚠[/yellow] worktree-remove failed ({escape(str(e))}) — "
            "continuing so the removal is not blocked",
            soft_wrap=True,
        )
        _record_span(repo_root, branch)
        _keep_review_heads(repo_root, branch)
        _store_state_at_removal(repo_root, branch)


def _parse_window(since: str) -> int | None:
    """`--since` as a number of days, `None` for `all`, or a printed refusal."""
    import re

    if since == "all":
        return None
    match = re.fullmatch(r"([0-9]+)d", since)
    try:
        # Past 4,300 digits, Python refuses to convert a digit string to an int.
        days = int(match.group(1)) if match else 0
    except ValueError:
        days = 0
    if days >= 1:
        return days
    console.print("[red]✗ --since takes a number of days, such as 90d, or all[/red]")
    raise typer.Exit(1)


@app.command("timings")
def timings_cmd(
    since: str = typer.Option(
        "30d", "--since", help="How far back to count: a number of days such as 90d, or all."
    ),
) -> None:
    """Print how long features keep a worktree open and what each verify command costs.

    Reads every branch's event log and git's worktree folder across the project,
    and prints the spread of feature time and of each verify command's duration.
    It computes every figure on each run and stores nothing.
    """
    from datetime import datetime, timezone

    from wfctl import core
    from wfctl.evidence import (
        compute_summary,
        load_branch_events,
        main_checkout_branch,
        read_open_worktrees,
        render_summary,
    )

    window = _parse_window(since)
    repo_root = _get_repo_root_or_exit()
    root = core.state_root(repo_root)
    events = load_branch_events(root, unattributed=core.unattributed_state_dir())
    # An open worktree comes from git, not a log, so a project whose first
    # feature is still open has something to report before any log exists.
    open_worktrees = read_open_worktrees(repo_root)
    if not events and not open_worktrees:
        console.print(
            f"Nothing to summarize — no event logs under {root}, and no open worktrees.",
            markup=False, soft_wrap=True,
        )
        return
    summary = compute_summary(
        events, open_worktrees, trunk_branch(repo_root), window,
        datetime.now(timezone.utc),
        main_branch=main_checkout_branch(repo_root),
    )
    for line in render_summary(summary):
        console.print(line, markup=False, soft_wrap=True)


@app.command("feature-paths")
def feature_paths_cmd() -> None:
    """Print the active feature's paths as eval-able shell assignments.

    The single source of truth for branch → spec-dir resolution: `resolve_spec_dir`
    honors the active tracker's key_pattern and an exact `specs/<branch>` match.
    The installed speckit runtime (`.specify/scripts/bash/common.sh`) sources this
    instead of re-deriving paths with a numeric-only regex, so non-numeric issue
    keys (e.g. PFHB-123) resolve correctly. Consumed via `eval`, so values are
    single-quoted.
    """
    _, repo_root, branch, _ = _resolve_context()
    from wfctl import core

    # No spec folder yet → the path setup-plan.sh will `mkdir -p`.
    feature_dir = core.feature_dir(branch, repo_root)
    fields = [
        ("REPO_ROOT", repo_root),
        ("CURRENT_BRANCH", branch),
        ("HAS_GIT", "true"),  # _resolve_context already required a git repo
        ("FEATURE_DIR", feature_dir),
        ("FEATURE_SPEC", feature_dir / "spec.md"),
        ("IMPL_PLAN", feature_dir / "plan.md"),
        ("TASKS", feature_dir / "tasks.md"),
        ("RESEARCH", feature_dir / "research.md"),
        ("DATA_MODEL", feature_dir / "data-model.md"),
        ("QUICKSTART", feature_dir / "quickstart.md"),
        ("CONTRACTS_DIR", feature_dir / "contracts"),
    ]
    # Plain print: output is eval'd by shell; rich would wrap/inject ANSI.
    for name, val in fields:
        print(f"{name}='{val}'")


def _plan_corrections_or_exit(finding: str) -> None:
    """Print the count for a plan review finding. Exits 1 when it's unknown."""
    from wfctl import core, evidence

    repo_root = _get_repo_root_or_exit()
    try:
        found = evidence.count_plan_corrections(core.feature_dir(resolve_branch(repo_root), repo_root), finding)
    except evidence.PlanNotRecorded:
        _say(f"✗ {finding}: the current plan-review.md has no saved round")
        _say("  record it first, with every decision already made on it: "
             "wfctl review findings --report plan-review --file <table>")
        raise typer.Exit(1)
    except evidence.FindingsRefused as e:
        for problem in e.problems:
            _say(f"✗ {_one_line(problem)}")
        if e.hint:
            _say(f"  {e.hint}")
        raise typer.Exit(1)

    since = f" since the round {found.baseline.round:03d} reassessment" if (
        found.baseline and found.baseline.round is not None) else ""
    if found.missing:
        _say(f"✗ {finding}: the count is unknown, at least {found.count}{since}. Don't read it as zero.")
    else:
        noun = "correction" if found.count == 1 else "corrections"
        total = f", {'' if found.total_known else 'at least '}{found.total} in all" if since else ""
        _say(f"{'⚠' if found.due else '✓'} {finding}: {found.count} earlier {noun} of this rule{since}{total}")
    for made in found.corrections:
        _say(f"  round {made.round:03d}  {made.finding}  {made.disposition or 'fixed'}")
    if found.missing:
        for gap in found.missing:
            _say(f"  {_one_line(gap.text)}")
        # A lost round stays lost, so the same answer keeps applying to it.
        _say("  reuse the maintainer's answer if it covers this, or ask before another fix"
             if all(gap.lost for gap in found.missing)
             else "  recover the round, or ask the maintainer before another fix")
        if found.round_line:
            _say(f"  once they answer, the reassessment carries: {found.round_line}")
        raise typer.Exit(1)
    if found.due:
        _say("  reassess before the next fix: references/reassessment.md in resolving-engineering-findings")
        _say(f"  the reassessment carries: {found.round_line}")


@app.command("corrections")
def corrections_cmd(
    rule: str = typer.Argument(None, help="The rule the next fix changes, as `<component>/<rule>`."),
    plan: str = typer.Option(
        None, "--plan", help="Count a plan review finding's rule instead, such as `PR-003`.",
    ),
    name: list[str] = typer.Option(
        [], "--name", help="An earlier name of the same rule. Repeat for each.",
    ),
    counted: list[str] = typer.Option(
        [], "--counted",
        help="Your judgment of the commits listed as waiting: each one that "
             "corrected the rule, or `none`.",
    ),
) -> None:
    """Count this branch's earlier corrections of one rule, before you fix it.

    Reads the `Corrects`, `Reassessed`, and `Counted` trailers git parses
    from each commit the branch adds to the trunk. Two earlier corrections
    mean the approach is reassessed before a third
    (`resolving-engineering-findings` step 4).

    Exits 0 with the count, 1 when there is no count, and 3 when commits
    still wait on your judgment. There is no count when git can't show the
    whole history, or when the command refuses a rule name or a `--counted`
    answer, and the `✗` line says which. The commits that wait are every
    commit with no `Corrects` trailer, merged in or not, so a fix from before
    the branch adopted the trailers, or one that left its trailer off, is
    read once. Then run the command again with `--counted`. Exit 2 is a
    mistyped option, as for every command.

    With `--plan`, it counts the earlier fixes of a plan review finding's rule
    from the rounds `wfctl review findings` saved. It exits 0 with the count,
    or 1 when some of that history is missing, with each missing item by name.
    """
    from wfctl import evidence

    problem = None
    if plan is None and rule is None:
        problem = "name a rule, or give --plan and a plan review finding such as PR-003"
    elif plan is not None and rule is not None:
        problem = "give a rule or --plan, not both"
    elif plan is not None and (name or counted):
        problem = f"{'--name' if name else '--counted'} is for a rule counted from commits, not for --plan"
    elif plan is not None and not evidence.PLAN_FINDING.fullmatch(plan):
        problem = f"--plan takes a plan review finding such as PR-003, not {_one_line(plan)}"
    if problem:
        _say(f"✗ {problem}")
        raise typer.Exit(2)
    if plan is not None:
        _plan_corrections_or_exit(plan)
        return

    _, repo_root, _, _ = _resolve_context()
    # A `Counted` line is read back as two words, the name and the commit, so
    # a name with a space in it is a judgment no later count can find.
    if any(not n or any(ch.isspace() for ch in n) for n in (rule, *name)):
        print("✗ a rule name has no spaces, such as `guard/notes-write`")
        raise typer.Exit(1)
    if counted and ("none" in counted and len(counted) > 1):
        print("✗ --counted takes commits or `none`, not both")
        raise typer.Exit(1)
    try:
        found = evidence.count_corrections(repo_root, rule, name, counted or None)
    except evidence.CountNotRun as e:
        print(f"✗ the count has not run: {e.reason}. Don't read it as zero.")
        if e.remedy:
            print(f"  run: {e.remedy}, then count again")
        raise typer.Exit(1)
    except evidence.BadJudgment as e:
        print(f"✗ {e}")
        raise typer.Exit(1)

    names = " or ".join(found.names)
    if found.pending:
        if found.stale:
            print(f"… the judgment in {found.stale.short} names a commit this branch no longer "
                  "has, such as after a rebase, so judge these again")
        plural = "commit" if len(found.pending) == 1 else "commits"
        verb = "waits" if len(found.pending) == 1 else "wait"
        print(f"… {len(found.pending)} {plural} with no `Corrects` trailer {verb} on your judgment "
              f"of {names}, once for this rule. Read each with `git log -1 -p <sha>`:")
        for c in found.pending:
            print(f"  {c.short} {c.subject}")
        print("  then run this again with `--counted <sha>` for each one that corrected the rule, "
              "or `--counted none`")
        if found.tagged:
            print(f"  {len(found.tagged)} tagged so far:")
            for c in found.tagged:
                print(f"  {c.short} {c.subject}")
        raise typer.Exit(3)

    since = f" since {found.reassessed_at.short} reassessed it" if found.reassessed_at else ""
    noun = "correction" if found.total == 1 else "corrections"
    mark = "⚠" if found.due else "✓"
    print(f"{mark} {names}: {found.total} earlier {noun}{since}")
    for c in found.tagged:
        print(f"  {c.short} {c.subject}")
    for c in found.judged:
        judge = found.judged_by.get(c.sha)
        where = f", judged in {judge.short}" if judge else ""
        print(f"  {c.short} {c.subject} (no trailer{where})")
    if found.due:
        print("  reassess before the next correction: references/reassessment.md in "
              "resolving-engineering-findings")
    trailers = [f"Corrects: {n}" for n in found.names] + found.counted_trailers()
    print("  the fix commit carries:")
    for line in trailers:
        print(f"    {line}")


arch_app = typer.Typer(no_args_is_help=True, help="Architecture decision records.")
# A group, not `arch-context`/`arch-none`: `arch-root` is named for `spec-root`,
# which it mirrors, and renaming it into the group would break the one command
# here that already ships.
app.add_typer(arch_app, name="arch")


def _arch_location(root: Path, repo_root: Path) -> str:
    """`core.arch_location`, escaped for the console.

    Escaped here rather than at each print, because one caller forgetting is
    silent: a path containing `[wip]` is legal on every platform and rich reads
    it as a style tag, so the message names a directory that does not exist —
    and `[/y]` raises `MarkupError` instead, killing the message entirely. The
    same hazard `arch-root` documents, in the one place every console caller
    shares.

    A wrapper rather than the function itself since the same path became
    payload: `status --json` carrying rich's `\\[wip]` would be this module's
    rendering leaking into a view that has no rich to undo it.
    """
    from rich.markup import escape

    from wfctl.core import arch_location

    return escape(arch_location(root, repo_root))


@arch_app.command("context")
def arch_context_cmd(
    every: bool = typer.Option(
        False,
        "--all",
        help="Print every accepted record and component view, whatever the branch lists.",
    ),
    index: bool = typer.Option(
        False,
        "--index",
        help=(
            "Print the decision of each record that binds every change, and one "
            "entry with the slug, contexts and title for every other record."
        ),
    ),
) -> None:
    """Print the architectural decisions currently in force.

    Accepted records only. What is proposed, superseded, rejected or retired
    stays on disk for people and is counted here, never listed — a superseded
    record read as live is the confusion `status` exists to prevent.

    Only the accepted records that bind the branch print, chosen by
    `_evidence.records_for_branch` from the `Contexts` line in its design.md.
    The footer counts what was left out and names `--all`. `--all` passes the
    selection no name list rather than an empty `Contexts` line, so printing
    every record never depends on what the domain page says.

    This command reports what is in force; it does not judge whether the set is
    correct, and an empty or unreadable set is not an error.

    `--index` is what a session start loads (`session-start-loads-record-index`).
    It prints the same selection, so a record is never left out of it, and only
    splits it: a record `binds_every_change` keeps its decision, and every other
    one prints its slug, its contexts and its title. The steps that apply records
    read the decisions with the default form when their work starts. The name
    list comes from the domain page here rather than from the selection, since
    `--all` selects with no names and every record would then print in full.
    With no index entry to print, neither lead line prints and the output is the
    default form's, so a repo with no name list sees no difference.

    Falsification test (`plan.md`): this exists instead of a seeded
    `grep -l "^status: accepted"` because `install-config` is seed-once, so a
    fix to a seeded hook reaches only repos seeded afterwards. If in a year this
    command is still equivalent to that grep — no ordering, no exclusion
    counts, no unreadable-record reporting that the grep lacks — it did not need
    to exist, and retiring it is the right call rather than inheriting it.
    """
    from rich.markup import escape

    from wfctl import _evidence
    from wfctl import arch as _arch

    _, repo_root, branch, _ = _resolve_context()
    root = arch_root(repo_root)
    location = _arch_location(root, repo_root)

    records = _arch.load_records(root)
    if every:
        selection = _arch.select(None, None, _arch.in_force(records))
    else:
        selection = _evidence.records_for_branch(repo_root, branch)
    total = selection.total

    # Checked before the empty-set branch below: a selection can leave out
    # every record, and "no accepted decisions" over a non-empty set would hide
    # that `--all` prints them.
    if selection.narrowed:
        kept = len(selection.records)
        verb = "applies" if kept == 1 else "apply"
        console.print(
            f"# Architectural contract — {kept} of {total} accepted decisions "
            f"{verb} to this branch",
            soft_wrap=True,
        )
        console.print(f"Contexts: {', '.join(selection.contexts)}\n", soft_wrap=True)
    elif total:
        plural = "" if total == 1 else "s"
        console.print(
            f"# Architectural contract — {total} accepted decision{plural}\n"
        )
    else:
        console.print("# Architectural contract — no accepted decisions\n")
        if not records:
            console.print(f"{location}/ holds no records yet.")
    full = list(selection.records)
    entries: list[Record] = []
    if index:
        names = _arch.names(root)
        full = [r for r in selection.records if _arch.binds_every_change(names, r)]
        entries = [r for r in selection.records if not _arch.binds_every_change(names, r)]
    if entries and full:
        console.print("Every record that binds every change prints in full:\n")
    for record in full:
        _print_decision(record)
    if entries:
        # Under `--all` the entries include records for contexts the branch
        # doesn't list, which the narrowed form leaves out, so the command the
        # line names has to be the one that prints them.
        full_form = "wfctl arch context --all" if every else "wfctl arch context"
        console.print(
            "Every other record that applies prints as an index entry. Before work "
            f"in a context, run `{full_form}` and read the decision of each "
            "entry naming that context:\n",
            soft_wrap=True, markup=False,
        )
        for record in entries:
            console.print(
                escape(f"{record.slug} ({', '.join(record.governs)})"), soft_wrap=True
            )
            title = _arch.title(record)
            if title:
                console.print(escape(f"  {title}"), soft_wrap=True)
        console.print()

    if selection.narrowed:
        one = selection.left_out == 1
        console.print(
            f"{selection.left_out} accepted record{'' if one else 's'} "
            f"govern{'s' if one else ''} only other contexts — "
            "`wfctl arch context --all` prints them",
            soft_wrap=True, markup=False,
        )
    elif selection.unlisted:
        console.print(
            "Every accepted record is printed, since design.md lists no contexts "
            "for this branch yet.",
            soft_wrap=True,
        )
    elif selection.unknown is not None:
        # Escaped because the name comes from design.md, where a bracket would
        # read as rich markup.
        console.print(
            "[yellow]⚠[/yellow] Every accepted record is printed, since design.md "
            f"lists {escape(selection.unknown)}, which isn't on the domain page.",
            soft_wrap=True,
        )

    # `excluded` counts the unreadable under "" as well; they get their own
    # sentence below, so both readers filter rather than one popping the key out
    # of a Counter the other still needs.
    excluded = _arch.excluded_by_status(records)
    unreadable = [r.path.name for r in records if not r.status]

    hidden = sum(n for status, n in excluded.items() if status)
    if hidden:
        breakdown = ", ".join(
            f"{n} {status}" for status, n in sorted(excluded.items()) if status
        )
        plural = "" if hidden == 1 else "s"
        console.print(
            f"{hidden} record{plural} not shown ({breakdown}) — {location}/",
            soft_wrap=True,
        )

    if unreadable:
        one = len(unreadable) == 1
        console.print(
            f"[yellow]⚠[/yellow] {len(unreadable)} record{'' if one else 's'} "
            f"{'has' if one else 'have'} no readable status and "
            f"{'was' if one else 'were'} excluded: {escape(', '.join(unreadable))}",
            soft_wrap=True,
        )

    _print_views(repo_root, branch, root, every)


def _print_decision(record: "Record") -> None:
    """One record as `arch context` prints it in full: the slug, then the
    decision indented below it, then a blank line. Both forms of the command
    print a full entry through here, so `--index` can't drift from the
    default form for the records it keeps whole."""
    import textwrap

    from rich.markup import escape

    from wfctl import arch as _arch

    console.print(escape(record.slug))
    decision = _arch.decision_text(record)
    if decision:
        paragraph, _, block = decision.partition("\n\n")
        # Wrapped here rather than left to rich, which re-wraps at the
        # terminal edge and drops the indent on continuation lines — the
        # second line of one decision then lines up with the next slug.
        # break_on_hyphens=False keeps "re-derivation" in one piece.
        console.print(escape(textwrap.fill(
            paragraph, 74, initial_indent="  ", subsequent_indent="  ",
            break_on_hyphens=False,
        )))
        if block:
            # What a dangling colon points at is a drawing or a table
            # (#226), and reflowing it loses the alignment that is its
            # content. soft_wrap is the half that is easy to miss: the
            # paragraph above dodges rich by arriving pre-filled, and
            # without this the block is re-wrapped at the terminal edge
            # instead — below about 78 columns, which is one tmux split.
            console.print()
            console.print(escape(textwrap.indent(block, "  ")), soft_wrap=True)
    console.print()


def _print_views(repo_root: Path, branch: str, root: Path, every: bool) -> None:
    """The `Views` block that ends `arch context`: each required view the branch
    is shown, as a plain path when it's current, with a mark when it's stale or
    unchecked, and as `missing:` when it doesn't exist.

    Last, after every line about records, because the records bind the work and
    the views only describe the system (R-009). It never changes the exit code:
    a missing or stale view is a reminder to draw or update it, never a
    refusal (FR-007). Freshness is read here and not inside `required_views`,
    so a reader that only wants the list doesn't pay for the `git` calls,
    which grow with every path a view's `covers` line names.
    """
    from rich.markup import escape

    from wfctl import _evidence
    from wfctl import arch as _arch

    listed = _evidence.listed_for_branch(repo_root, branch)
    views = _arch.for_branch(
        _arch.required_views(root), _arch.contexts(root), listed, every
    )
    console.print("\nViews")
    for view in views:
        path = _arch_location(root / view.path, repo_root)
        if not view.present:
            console.print(f"  missing: {path}", soft_wrap=True)
            continue
        fresh = _arch.freshness(view, root, repo_root)
        if fresh.state == "current":
            console.print(f"  {path}", soft_wrap=True)
        else:
            detail = escape(fresh.detail)
            console.print(f"  {fresh.state}: {path} ({detail})", soft_wrap=True)


def _context_refusal(context: str | None, bare_command: str, repo_root: Path) -> str | None:
    """The refusal for a `--context` that doesn't fit the repo, or None.

    With a name list a bare "no" is refused, because a branch-wide answer would
    leave every listed context looking answered and none of them checked
    (FR-011). With `--context` the name has to be on the list, since it becomes
    a folder name and a typo would write a "no" no check reads. Without a list
    there is nothing to compare a name against, so `--context` is refused and the
    bare form is as before.
    """
    from rich.markup import escape

    from wfctl import core
    from wfctl import arch as _arch

    arch = core.arch_root(repo_root)
    names = _arch.names(arch)
    if context is None:
        if names is None:
            return None
        return (
            "[red]✗[/red] This repo checks each context separately, so a branch-wide "
            "\"no\" doesn't answer any of them.\n  Run it once per context instead:\n"
            f'      {bare_command} --context <name> --reason "<why>"'
        )
    if names is None:
        where = _arch_location(arch / core.DOMAIN_DIR, repo_root)
        return (
            "[red]✗[/red] --context needs a name list on the domain page, and "
            f"{escape(where)}/ has none."
        )
    if context not in names:
        return (
            f"[red]✗[/red] {escape(context)} is not on the domain page. It lists: "
            f"{escape(', '.join(sorted(names)))}"
        )
    return None


# An example's `<why>`, pasted back as the reason.
_PLACEHOLDER = re.compile(r"<[^>]*>")


def _refuse_an_empty_reason(reason: str, empty: str, placeholder: str) -> None:
    """Exit 1 on an empty reason or a placeholder such as `<why>`, the shared
    refusal of every command that records a "no" with a reason.

    The declaration exists to be a claim a reviewer can disagree with, and an
    empty one is the silent omission the check was built to stop. A placeholder
    is an empty reason that got past that check by having characters in it.
    `<why>` is the shape that matters, because it is the one documentation and
    error messages write: a reader who pastes the example back gets a recorded
    answer whose body is `<why>`, a green ✓, and a permanently answered gate.
    `empty` and `placeholder` finish each refusal with what the command wants
    said instead.
    """
    from rich.markup import escape

    if not reason.strip():
        console.print(f"[red]✗[/red] --reason cannot be empty: {empty}.")
        raise typer.Exit(1)
    if _PLACEHOLDER.fullmatch(reason.strip()):
        console.print(
            f'[red]✗[/red] "{escape(reason.strip())}" is a placeholder, not a reason — '
            f"{placeholder}."
        )
        raise typer.Exit(1)


@arch_app.command("none")
def arch_none_cmd(
    reason: str = typer.Option(..., "--reason", help="Why this change draws no boundary."),
    context: str | None = typer.Option(
        None, "--context",
        help="The context this answers. Required when the domain page lists contexts.",
    ),
) -> None:
    """Declare that this change draws no new architectural boundary.

    The exception goes in the branch's spec folder, under exceptions/, and the
    brainstorm step reads it there. Put the same reason in the PR body, since
    the reviewer reads it there. wfctl doesn't verify the claim, because whether
    a change draws a boundary is a judgment with no objective test.

    When the domain page lists contexts, a "no" answers one context, so run this
    once per context with --context.
    """
    from rich.markup import escape

    from wfctl import core, _design_exceptions

    _, repo_root, branch, _ = _resolve_context()

    _refuse_an_empty_reason(
        reason, "say why no boundary changed", "say what changed, or why nothing did",
    )

    refusal = _context_refusal(context, "wfctl arch none", repo_root)
    if refusal is not None:
        console.print(refusal, soft_wrap=True)
        raise typer.Exit(1)

    # Overwritten, not appended: one change makes one claim, and a branch that
    # declares twice has changed its mind rather than declared again. The spec
    # folder is never in the diff, so there is no visibility check here: the
    # reviewer's copy is the PR body, and `check-body` compares the two.
    _design_exceptions.write(
        core.feature_dir(branch, repo_root), _design_exceptions.BOUNDARY, reason,
        context=context,
    )
    what = "no boundary changed" if context is None else f"{escape(context)} needs no new boundary"
    console.print(f'[green]✓[/green] Recorded: {what} — "{escape(reason)}"', soft_wrap=True)
    console.print("  Put the reason in the PR body.")


spec_app = typer.Typer(no_args_is_help=True, help="Record whether this change needs a spec.")
app.add_typer(spec_app, name="spec")


@spec_app.command("none")
def spec_none_cmd(
    reason: str = typer.Option(
        ..., "--reason",
        help="Why this change needs no spec, answering each of the three spec questions.",
    ),
) -> None:
    """Record that this change needs no spec, before any code is written.

    The answer goes in the branch's spec folder, under exceptions/. The pipeline
    then skips brainstorm through decompose, judges implement by `wfctl verify`
    alone, and goes on to review. Put the same reason in the PR body, since the
    reviewer reads it there. wfctl doesn't verify the claim, because whether a
    change needs a spec is a judgment with no objective test.

    Refused once the branch has any of design.md, spec.md, plan.md, or tasks.md,
    since the change already has a spec.
    """
    from rich.markup import escape

    from wfctl import core, _design_exceptions

    _, repo_root, branch, _ = _resolve_context()

    _refuse_an_empty_reason(
        reason, "answer each of the three spec questions",
        "answer each of the three spec questions",
    )

    # Any spec artifact outranks the answer, so writing one beside it would be
    # a "no" the pipeline ignores the moment it's recorded.
    feature_dir = core.feature_dir(branch, repo_root)
    found = _design_exceptions.spec_artifact(feature_dir)
    if found is not None:
        console.print(
            f"[red]✗[/red] {found} exists in this branch's spec folder, so the change already "
            "has a spec. Delete it first if the change needs none.",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    # Overwritten, not appended, for `arch none`'s reason: a second answer is a
    # change of mind.
    written = _design_exceptions.write(feature_dir, _design_exceptions.SPEC, reason)
    console.print(f'[green]✓[/green] Recorded: no spec needed — "{escape(reason)}"', soft_wrap=True)
    console.print(f"  {escape(str(written))}", soft_wrap=True)
    console.print("  Put the reason in the PR body.")


step_app = typer.Typer(
    no_args_is_help=True,
    help=(
        "Declare a pipeline pass inapplicable, sign off the plan without a review, or "
        "record implement complete."
    ),
)
app.add_typer(step_app, name="step")


def _refuse_unseen(action: str, noun: str, path: Path, repo_root: Path) -> NoReturn:
    """Refuse a claim whose file the change under review would not carry.

    Used by `step sign-off`, which writes into the arch root for a reviewer and
    fails two ways: a root outside the working tree, and a root git ignores.
    Either way no reviewer sees the file, so the caller has already removed
    what it wrote, and this says that nothing was.
    """
    console.print(
        f"[yellow]⚠[/yellow] Did not {action}: "
        f"{_arch_location(path, repo_root)} would not be\n  part of the change under "
        "review — the root is outside the working tree,\n  or git is ignoring it. No "
        f"reviewer would see the {noun}, so nothing\n  was written.",
        soft_wrap=True,
    )
    raise typer.Exit(1)


@step_app.command("none")
def step_none_cmd(
    qualified: str = typer.Argument(
        ..., help="<step>.<name>, or a bare <name> when it names exactly one pass"
    ),
    reason: str = typer.Option(..., "--reason", help="Why this pass does not apply."),
    context: str | None = typer.Option(
        None, "--context",
        help="The context this answers. Only brainstorm.software-design takes one.",
    ),
) -> None:
    """Declare that one pipeline pass does not apply to the change under review.

    The exception goes in the branch's spec folder, under exceptions/, beside
    the boundary exception from `wfctl arch none`. Each pass gets its own file,
    so a second pass doesn't replace the first. Put the same reason in the PR
    body, since the reviewer reads it there.

    A bare <name> works only when exactly one declared pass has that name. It
    never falls back to the current step, since the current step changes as
    other work lands.
    """
    from rich.markup import escape

    from wfctl import core, _declared, _design_exceptions

    _, repo_root, branch, _ = _resolve_context()

    _refuse_an_empty_reason(
        reason, "say why this pass does not apply", "say why this pass does not apply",
    )

    passes, _ = _declared.load(repo_root)

    if "." in qualified:
        step, _, name = qualified.partition(".")
        match = next((s for s in passes.get(step, []) if s.name == name), None)
        if match is None:
            names = ", ".join(s.name for s in passes.get(step, [])) or "(none)"
            console.print(
                f"[red]✗[/red] {escape(qualified)} is not a declared pass. "
                f"Under {escape(step)}: {escape(names)}"
            )
            raise typer.Exit(1)
    else:
        name = qualified
        matches = [step for step, subs in passes.items() if any(s.name == name for s in subs)]
        if not matches:
            console.print(f"[red]✗[/red] '{escape(name)}' is not a declared pass")
            raise typer.Exit(1)
        if len(matches) > 1:
            console.print(
                f"[red]✗[/red] '{escape(name)}' is declared under "
                f"{' and '.join(matches)} — qualify it"
            )
            raise typer.Exit(1)
        step = matches[0]

    qualified_name = f"{step}.{name}"

    # Only the passes the context check reads care about a context. The
    # architecture pass is answered per context by `arch none --context`, so a
    # branch-wide claim on it would skip the pass and every listed context with it.
    if context is not None and qualified_name != "brainstorm.software-design":
        console.print(
            "[red]✗[/red] --context applies only to brainstorm.software-design, "
            "the one pass the context check reads."
        )
        raise typer.Exit(1)
    bare_command = {
        "brainstorm.architecture": "wfctl arch none",
        "brainstorm.software-design": "wfctl step none brainstorm.software-design",
    }.get(qualified_name)
    if bare_command is not None:
        refusal = _context_refusal(context, bare_command, repo_root)
        if refusal is not None:
            console.print(refusal, soft_wrap=True)
            raise typer.Exit(1)

    # One file per pass: a second claim on a *different* pass must not destroy
    # the first (FR-015, SC-005). A second claim on *this* pass replaces exactly
    # itself, the same overwrite-not-append rule `arch none` follows.
    _design_exceptions.write(
        core.feature_dir(branch, repo_root), qualified_name, reason, context=context
    )
    what = f"{qualified_name} does not apply" + (f" to {escape(context)}" if context else "")
    console.print(f'[green]✓[/green] Recorded: {what} — "{escape(reason)}"', soft_wrap=True)
    console.print("  Put the reason in the PR body.")


@step_app.command("sign-off")
def step_sign_off_cmd(
    qualified: str = typer.Argument(
        ..., help="The pass to sign off. Only plan.plan-review binds a plan identity."
    ),
    reason: str = typer.Option(..., "--reason", help="Why this edit needs no review."),
) -> None:
    """Accept the plan as it is now without a review (FR-023).

    For an edit too small to be worth a review, such as a typo. The command
    shows the change since the review, appends a `## Sign-off` section to the
    scan file in the spec folder, and appends a `sign-off` event, which is what
    reads the pass done (research R8). The sign-off covers the plan identity it
    recorded and nothing after it, so the next edit reads stale again.

    Since #598 the scan file isn't in the PR, so nothing here asks git about
    it. The reason reaches a person through the PR body instead, where
    `check-body` asks for it (`_exception_findings`). Each sign-off counts
    toward the review cap exactly as a review does, so an agent under
    auto-approve cannot sign off its way past the cap by repeating one — the
    cap still fires on the third. It clears an open BLOCKER on the plan it
    covers in one call, whatever the count; the reader checks a sign-off
    before it checks the BLOCKER count (`_evidence.plan_review`, row 3), and
    FR-026's edge case names sign-off as one of the ways an open BLOCKER is
    resolved. Whether that should need a person's judgment rather than an
    agent's is the waiver-authority question #100 owns.
    """
    import difflib

    from rich.markup import escape

    from wfctl import _plan_review
    from wfctl.core import append_event
    from wfctl._pipeline import build_report
    from wfctl.core import spec_scan

    agent_dir, repo_root, branch, issue = _resolve_context()

    # The guards `step none` uses, for its reason: the sign-off exists to be a
    # sentence a reviewer can disagree with.
    _refuse_an_empty_reason(
        reason, "say why this edit needs no review", "say why this edit needs no review",
    )
    # One line in the scan section, whatever was typed, so a reason carrying a
    # newline cannot start a line the section's shape does not have.
    reason = " ".join(reason.split())

    if qualified != "plan.plan-review":
        console.print(
            f"[red]✗[/red] {escape(qualified)} binds no identity; "
            "only plan.plan-review can be signed off",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    spec_dir = resolve_spec_dir(branch, repo_root)
    report_path = None if spec_dir is None else spec_dir / _plan_review.REPORT_NAME
    if spec_dir is None or report_path is None or not report_path.is_file():
        console.print(
            "[red]✗[/red] nothing was reviewed to sign off. For a pass that does not "
            'apply: wfctl step none plan.plan-review --reason "…"',
            soft_wrap=True,
        )
        raise typer.Exit(1)
    plan = spec_dir / "plan.md"
    if not plan.is_file():
        console.print("[red]✗[/red] there is no plan.md to sign off")
        raise typer.Exit(1)

    scan = spec_scan(spec_dir, "plan-review")
    now = _plan_review.identity(plan)
    # A copy is usable only when it is the plan the review recorded (FR-025). A
    # diff against any other copy shows a change nobody made since the review.
    recorded = _plan_review.read_report(report_path).plan_identity
    if recorded is None:
        # `_evidence.plan_review` reads this same report the same way and
        # refuses it ("the review records no plan.md identity") rather than
        # calling it done — a report written while plan.md was missing
        # (`## A review that could not run`, report-format.md) never named a
        # plan to accept. A sign-off has nothing to bind to either, so it is
        # refused the same way instead of recording `now` as if it had been.
        console.print(
            "[red]✗[/red] the review recorded no plan.md identity to sign off; "
            "run /plan-review",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    copy = spec_dir / _plan_review.COPY_NAME
    compared = copy.is_file() and _plan_review.identity(copy) == recorded

    # Printed before anything is written, since FR-023 has the person see the
    # change before the sign-off records it.
    if compared:
        console.print("plan.md since the review:")
        for line in difflib.unified_diff(
            copy.read_text(errors="replace").splitlines(),
            plan.read_text(errors="replace").splitlines(),
            fromfile=_plan_review.COPY_NAME, tofile="plan.md", lineterm="",
        ):
            console.print(line, markup=False, highlight=False, soft_wrap=True)
    else:
        console.print(
            "plan.md since the review: no reviewed copy to compare against "
            "(missing, or not the plan the review recorded)",
            soft_wrap=True,
        )
    console.print()

    _plan_review.append_sign_off(scan, now, reason, compared, issue)
    append_event(agent_dir, "sign-off", branch=branch, plan=now, reason=reason)

    console.print(f'[green]✓[/green] Signed off plan.md {now[:7]} — "{escape(reason)}"', soft_wrap=True)
    console.print(f"  Written to {escape(str(scan))}", soft_wrap=True)
    console.print("  Put the reason in the PR body.")

    # The sign-off reads the pass done, so in practice the cap fires on the
    # next `resume` after an edit rather than here. It is still asked, since a
    # count is only as good as its every writer applying it.
    report = build_report(spec_dir, repo_root, agent_dir, _caller_identity())
    _, fired = _apply_review_cap(agent_dir, repo_root, branch, spec_dir, report, None)
    if fired is not None:
        console.print(_revocation_line(fired), soft_wrap=True)


@step_app.command("complete")
def step_complete_cmd(
    step: str = typer.Argument(..., help="The step to record complete. Only implement."),
) -> None:
    """Record the implement step complete, with a copy of tasks.md (#264).

    The copy is what lets a task added later reopen the step, and it is only
    worth anything if it is taken when the step finishes, since previous
    versions of `tasks.md` are not preserved. So wfctl writes the record, and
    the implement command runs this where the derived skill's step 9b writes
    the file by hand (`264-the-completion-command-is-a-step-verb`).

    It refuses while a step before `implement` is current, so a record cannot
    be written before the pipeline routes to implementation. Once `implement`
    is current it runs whatever the boxes say, since work done outside the
    skill leaves them unticked. The incomplete count it prints is the agent's
    check on that. It runs once the story reads complete too, which is where a
    finish with every box ticked and no definition of done sits.
    """
    from datetime import date

    from rich.markup import escape

    from wfctl import _completion
    from wfctl._evidence import task_tally
    from wfctl.core import write_atomic
    from wfctl._pipeline import build_report

    if step != "implement":
        console.print(f"[red]✗[/red] step complete records only implement, not {escape(step)}")
        raise typer.Exit(1)

    agent_dir, repo_root, branch, _ = _resolve_context()
    spec_dir = resolve_spec_dir(branch, repo_root)
    if spec_dir is None:
        console.print(
            "[red]✗[/red] No feature directory for this branch, so there is no tasks.md to record"
        )
        raise typer.Exit(1)
    tasks_md = spec_dir / "tasks.md"
    if not tasks_md.is_file():
        console.print(
            f"[red]✗[/red] No tasks.md in {escape(str(spec_dir))}, so there is nothing to record",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    # The one inference every view renders, and it writes nothing, so asking
    # it from a writer has no side effect. `None` is the story complete, and
    # `review` and `pre-open` follow `implement`, so a re-record after the
    # tasks closed is accepted there too (FR-013).
    current = build_report(spec_dir, repo_root, agent_dir, _caller_identity()).current
    if current not in ("implement", "review", "pre-open", None):
        console.print(
            f"[red]✗[/red] implement is not reached yet: {current} is the current step"
        )
        raise typer.Exit(1)

    # One read for the copy and the tally, so the counts printed are the counts
    # of the copy written, even while an agent is still editing the file.
    tasks_text = tasks_md.read_text()
    record = spec_dir / _completion.RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(record, _completion.render(tasks_text, date.today()))

    done, total = task_tally(tasks_text)
    plural = "" if total == 1 else "s"
    console.print(
        "[green]✓[/green] Recorded implement complete, with a copy of tasks.md "
        f"({total} task{plural}, {total - done} incomplete)"
    )


# Keyed by kind rather than paired positionally with `_arch.DIAGRAM_KINDS`: a
# `zip` of two parallel sequences silently drops or mispairs a row the moment
# the two drift out of length, with no test to catch it. Keying means a kind
# missing its blurb raises `KeyError` instead — loud at the one call site that
# reads it, in `test_a_drawing_with_no_declared_kind_names_every_kinds_blurb`.
_DIAGRAM_KIND_BLURBS: dict[str, str] = {
    "data-flow": "a value moving between two sides",
    "component": "a line between components",
    "state": "the states one thing passes through",
    "sequence": "a request crossing several actors past a wait",
}


@arch_app.command("accept")
def arch_accept_cmd(
    slugs: list[str] = typer.Argument(
        None, metavar="[RECORD]...",
        help="The records to accept. Omit them to list what could be accepted.",
    ),
    yes: bool = typer.Option(
        False, "--yes",
        help="Confirm that you agree to every record named. Optional when Claude "
        "Code asked you before the command ran.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="Say what accepting would refuse, and write nothing. --yes is optional.",
    ),
) -> None:
    """Accept records: mark each one in force, and record how you agreed.

    Any number of records go in one command, so one approval covers them. Every
    record is checked before any is written. If one fails its check, none is
    accepted, since the user approved the set they named. The last line counts
    the accepted records, so a run that stopped partway is easy to tell from
    one that finished (#756).

    The transition `a-human-accepts-a-decision` gives a human. This command
    writes it down; it never decides that an agreement happened. Nothing wfctl
    can compute is evidence of one — a merge, a passing step and a shipped
    command all say the decision was *implemented*, and a record promoted on its
    own implementation can never disagree with the implementation.

    `--yes` is how the user agrees at their own terminal, where nothing else
    asked them. Under a host that asked before the command ran, the yes at that
    prompt is the agreement, so the flag is optional there. With neither a
    terminal nor such a host, the accept refuses whatever flags it's given,
    since an agent can type `--yes` too (`prompt-approves-person-commands`).
    The `Log` line says which of the two it was, and wfctl writes both wordings
    itself, so nobody types one (#756).

    `--dry-run` rehearses all of this and stops before the write. It is the fix
    line the design gate prints for a drawing this command would refuse, so it
    runs before anyone has agreed to anything, and a missing `--yes` is the one
    refusal it skips. It walks this function rather than a helper that prints
    the blockers, because every refusal added here later is then one the
    rehearsal makes too, and a rehearsal that passes where the real run refuses
    is worse than none.

    Accepting a record also signs off its SVG drawings: the Log line ends with
    each SVG's fingerprint. When an accepted record's SVG has changed since,
    running this again reruns every check and appends a `redrawn` line in place
    of a second `accepted` one (FR-022). When the record has an `amended` Log
    line with no `accepted` line after it, running this again appends another
    `accepted` line, since the user hasn't agreed to the amended text yet
    (#838, #255).

    A record with a threat model and an SVG drawing is refused while the codes
    that start its list items don't match the markers on its drawing, on the
    first accept, a redraw, and a re-accept alike (#947). Once they match, the
    command prints a note naming each drawing, since wfctl doesn't check which
    flow a marker sits on and the user should look.

    When the record's `supersedes` names an accepted record, accepting it also
    sets that older record's status to `superseded` and appends a Log line
    naming this one, so one run writes two files. The dry run names the older
    record it would mark. A redraw marks nothing (#891). The write needs a
    person at a terminal or a host that asks first, and the dry run needs
    neither (FR-024).
    """
    _accept_records(slugs or [], yes, dry_run)


@dataclass(frozen=True)
class _CheckedAccept:
    """A record that passed every check the accept makes, and what its write needs.

    `redraw` and `reaccept` say which of the accept's three cases applies: a
    changed drawing, an amendment, or, with both false, a proposed record.
    `drawings` holds the fingerprints the checks ran against, so the write can
    tell whether a drawing changed since.
    """

    record: Record
    redraw: bool
    reaccept: bool
    predecessor: Predecessor | None
    note: str | None
    drawings: str


class _AcceptResult(NamedTuple):
    """What one record's write came to.

    `done` and `unmarked` both mean the record is accepted. `unmarked` says
    its older record couldn't be marked superseded, which comes after the
    record's own write. Every other kind means nothing was written to it, and
    each command picks its own words for why:

    - `unreadable`: the record couldn't be read again before the write.
    - `changed`: the record or a drawing isn't what the check read.
    - `refused`: the older record can no longer be marked.
    - `failed`: the write raised, with `detail` saying why when it refused.

    `cause` is what the system said when a file couldn't be read or written.
    Only the user's accept prints it. The agent's has its own sentence for
    that, which says what to do next.
    """

    kind: Literal["done", "unmarked", "unreadable", "changed", "refused", "failed"]
    detail: str = ""
    cause: str = ""


def _accept_records(names: list[str], yes: bool, dry_run: bool) -> None:
    """The user's accept and its dry run, for every record `names` gives.

    One body for the two, so the rehearsal makes every refusal the accept
    makes. A refusal added later reaches both, and the agent's accept, as long
    as it goes in `_check_accept` and not in `_write_accept`.
    `arch_accept_cmd`'s docstring explains each check.
    """
    from wfctl import arch as _arch
    from wfctl.evidence import prompted_host

    # Before anything is read, so no other refusal hides that nothing would
    # have asked the user.
    if not dry_run:
        _refuse_unprotected("wfctl arch accept")
    _, repo_root, branch, _ = _resolve_context()
    records = _arch.load_records(arch_root(repo_root))

    # A name typed twice counts once, where it was first typed. Left in, the
    # second one would fail its check, since the first accepted the record.
    slugs = list(dict.fromkeys(name.strip() for name in names))
    if not any(slugs):
        console.print("[red]✗[/red] Name the record to accept.")
        _list_promotable(records, repo_root, agent=False)
        raise typer.Exit(1)
    # Before any check, so a run that was never going to write doesn't print a
    # full set of results first. With no terminal, the flag isn't what's
    # missing, so that run goes on to the refusal below that says what is.
    at_terminal = _at_terminal()
    if not dry_run and at_terminal and not yes:
        console.print("[red]✗[/red] Add --yes to accept:")
        _say(f"  {_accept_command(slugs)}")
        raise typer.Exit(1)

    passed = _check_every_accept(slugs, records, repo_root, branch, dry_run=dry_run)
    if len(passed) < len(slugs):
        if not dry_run:
            console.print("Nothing was accepted.")
        raise typer.Exit(1)
    if dry_run:
        return

    # After every refusal above, because a dry run has to make each refusal the
    # real run makes, and a dry run never reaches this line. The guard lets the
    # agent's plain accept reach Claude Code's prompt, and this check refuses
    # a host that shows none, such as one wfctl doesn't support (FR-024). It
    # reads the variable Claude Code sets, which an agent could set by hand,
    # so it stops a mistake rather than a deliberate bypass. A pseudo-terminal,
    # such as one `script` provides, passes it too (research R-013).
    if not at_terminal and not prompted_host():
        console.print(
            "[red]✗[/red] wfctl arch accept needs a person at an interactive terminal.\n"
            "  An agent can check a record with wfctl arch check-accept.",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    # The Log line claims only what wfctl saw. A terminal comes first, since
    # the user's own terminal can carry Claude Code's variable and no prompt
    # appeared there.
    citation = (
        "confirmed with --yes at a terminal" if at_terminal
        else "approved at the permission prompt"
    )
    _write_every_accept(passed, citation, repo_root)


def _write_every_accept(
    passed: list[_CheckedAccept], citation: str, repo_root: Path
) -> None:
    """Write each checked record in order, and end with the count.

    Stops at the first one that doesn't finish, and exits 1. The user may have
    a line to add by hand by then, and a later record could depend on this one.
    """
    slugs = [checked.record.slug for checked in passed]
    for position, checked in enumerate(passed):
        result = _write_accept(checked, citation, repo_root, agent=False)
        if result.kind == "done":
            continue
        accepted = position
        if result.kind == "unmarked":
            accepted += 1
        else:
            _say_not_written(checked.record.slug, result)
        _say_partly_accepted(slugs, accepted)
        raise typer.Exit(1)
    console.print(f"{len(slugs)} of {len(slugs)} accepted")


def _say_not_written(slug: str, result: _AcceptResult) -> None:
    """Say why the user's accept wrote nothing to `slug`.

    None of these says to run the command again, since the summary below them
    prints the command that works now.
    """
    from rich.markup import escape

    why = {
        "changed": f"{slug} changed after wfctl checked it, so it wasn't accepted.",
        "refused": f"{slug} cannot be accepted yet.\n    {result.detail}",
    }.get(
        result.kind,
        f"wfctl couldn't write {slug}.\n    {result.detail or result.cause}",
    )
    console.print(f"[red]✗[/red] {escape(why)}", soft_wrap=True)


def _system_reason(error: OSError | UnicodeDecodeError) -> str:
    """Why a file couldn't be read or written, such as `No space left on device`.

    Without the path an `OSError` adds, since that can be the temporary file an
    atomic write uses. Each caller names the record or its file.
    """
    return (error.strerror if isinstance(error, OSError) else None) or str(error)


def _say_partly_accepted(slugs: list[str], accepted: int) -> None:
    """The count and both lists, for a run that stopped after `accepted` records.

    The records are written in the order named, so the ones accepted are
    always the first ones.
    """
    done, left = slugs[:accepted], slugs[accepted:]
    _say(f"{len(done)} of {len(slugs)} accepted")
    _say(f"  Accepted:    {', '.join(done) or 'none'}")
    _say(f"  Outstanding: {', '.join(left) or 'none'}")
    if left:
        _say(f"  To accept the rest: {_accept_command(left)}")


def _check_every_accept(
    slugs: list[str],
    records: list[Record],
    repo_root: Path,
    branch: str,
    *,
    dry_run: bool,
) -> list[_CheckedAccept]:
    """Check each named record in order, and return the ones that passed.

    Goes on after a failure, so one run shows the user every problem. Each
    check reads the records as the names before it would leave them, so a
    record and its successor get the answer two separate accepts would give.
    A dry run prints each record that would be accepted as it goes.
    """
    from datetime import datetime, timezone

    from rich.markup import escape

    from wfctl import arch as _arch

    named = {r.slug: r for r in records}
    after = list(records)
    successors: dict[str, str] = {}
    passed = []
    unlisted = False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for slug in slugs:
        record = named.get(slug)
        if record is None:
            unlisted |= not _suggest_record(slug, records)
            continue
        # Only a record that could be accepted on its own. One that's already
        # accepted with nothing new to accept gets that answer from its check.
        if slug in successors and (_arch.needs_reaccept(record) or _arch.needs_redraw(record)):
            console.print(
                f"[red]✗[/red] {escape(slug)} would already be superseded by "
                f"{escape(successors[slug])}, which you named first.\n"
                f"  Name {escape(slug)} before it, or leave it out.",
                soft_wrap=True,
            )
            continue
        checked = _check_accept(record, after, repo_root, branch, agent=False)
        if checked is None:
            continue
        passed.append(checked)
        if dry_run:
            _say_would_accept(checked)
        left = {slug: replace(record, status=_arch.IN_FORCE)}
        pred = checked.predecessor
        if pred is not None and pred.kind == "mark" and pred.record is not None:
            left[pred.slug] = _arch.as_superseded(pred.record, today, f"by {slug}")
            successors[pred.slug] = slug
        after = [left.get(r.slug, r) for r in after]
    if unlisted:
        _list_promotable(records, repo_root, agent=False)
    return passed


def _agent_accept_record(slug: str) -> None:
    """The agent's accept of one record, with the checks the user's accept makes.

    `arch_agent_accept_cmd`'s docstring says what this path adds and skips.
    """
    from wfctl import arch as _arch

    # The agent's accept asks nobody and still runs this check, since a repo
    # missing the `ask` rule for `wfctl auto-approve on` would let the agent
    # grant itself the mode this accept trusts.
    _refuse_unprotected("wfctl arch agent-accept")
    agent_dir, repo_root, branch, _ = _resolve_context()
    records = _arch.load_records(arch_root(repo_root))

    slug = slug.strip()
    if not slug:
        console.print("[red]✗[/red] Name the record to accept.")
        _list_promotable(records, repo_root, agent=True)
        raise typer.Exit(1)
    record = next((r for r in records if r.slug == slug), None)
    if record is None:
        if not _suggest_record(slug, records):
            _list_promotable(records, repo_root, agent=True)
        raise typer.Exit(1)
    _refuse_without_grant(agent_dir, record.slug, _branch_id(repo_root, branch))
    checked = _check_accept(record, records, repo_root, branch, agent=True)
    if checked is None:
        raise typer.Exit(1)
    result = _write_accept(checked, _arch.AGENT_ACCEPT, repo_root, agent=True)
    if result.kind not in ("done", "unmarked"):
        _say_agent_wrote_nothing(record.slug, result)
    if result.kind != "done":
        raise typer.Exit(1)


def _say_agent_wrote_nothing(slug: str, result: _AcceptResult) -> None:
    """Say why the agent's accept wrote nothing, and how it can try again."""
    from rich.markup import escape

    again = "Restore the record or finish saving it, then run wfctl arch agent-accept again."
    why = result.detail or {
        "unreadable": f"wfctl couldn't read {slug} again before writing, so nothing was "
        f"written.\n  {again}",
        "changed": f"{slug} changed while wfctl was checking it, so nothing was written.\n"
        "  Run wfctl arch agent-accept again to check the record as it is now.",
    }.get(
        result.kind,
        f"wfctl couldn't read {slug} while writing, so nothing was written.\n  {again}",
    )
    console.print(f"[red]✗[/red] {escape(why)}", soft_wrap=True)


def _accept_command(slugs: list[str]) -> str:
    """The accept for `slugs`, as a line the user can paste into a shell.

    A record's name is a file name, so it can hold a space or start with `-`.
    Each name is quoted, and they go after `--` when one could read as a flag.
    """
    import shlex

    names = " ".join(shlex.quote(slug) for slug in slugs)
    if any(slug.startswith("-") for slug in slugs):
        return f"wfctl arch accept --yes -- {names}"
    return f"wfctl arch accept {names} --yes"


def _list_promotable(records: list[Record], repo_root: Path, *, agent: bool) -> None:
    """Print what could be accepted, below the caller's own `✗` line.

    Two callers reach it, no name at all and a name close to nothing, and each
    owns its own first line. A shared headline was the first shape and it
    printed two `✗` markers for one refusal, which reads as two failures.

    Every caller exits 1, the empty backlog included. A caller that asked to
    accept and accepted nothing has failed whatever the reason, and reporting
    an empty backlog as success is green over a no-op, the reading `doctor`,
    `verify` and `arch none` each refuse in their own way.
    """
    from rich.markup import escape

    from wfctl import arch as _arch
    from wfctl import core

    promotable = [r for r in records if _arch.acceptable(r, records)]
    if agent:
        # Only what the agent's accept could take, so the listing doesn't
        # offer a record the command then refuses. Records the trunk had are
        # left out when the listing prints, since that takes git.
        successors = _successors(records)
        promotable = [
            r for r in promotable
            if not r.slug.startswith(_arch.POLICY_PREFIX)
            and not _arch.has_threat_model(r.body, any_case=True)
            and not _arch.person_accepted(r)
            and r.slug not in successors
        ]
    shown = promotable
    unread = False
    if agent:
        base = _agent_trunk_base(repo_root)
        names = core.names_in_tree(repo_root, base) if base else None
        unread = names is None
        # A record outside the repository is one the trunk check can't
        # place, so the command refuses it and the listing leaves it out.
        inside = [r for r in promotable if r.path.resolve().is_relative_to(repo_root.resolve())]
        shown = [r for r in inside if names is None or r.path.name not in names]
    if not shown and agent and any(_arch.acceptable(r, records) for r in records):
        # Proposed records are there, and each one waits on the user, so
        # "nothing is promotable" would tell an unattended run nothing waits.
        console.print(
            "  No record this branch adds is waiting for the agent's accept. The "
            "proposed records here were on the trunk, or are ones the agent's accept "
            "refuses, so the user accepts them.",
            soft_wrap=True,
        )
        return
    if not shown:
        console.print("  Every record is already accepted or ended — nothing is promotable.")
        return
    console.print("\n  [dim]Proposed, and promotable:[/dim]")
    if unread:
        console.print(
            "  [dim]wfctl couldn't read the trunk, so this lists records it had too.[/dim]"
        )
    for r in shown:
        console.print(f"    {escape(r.slug)}")
    console.print(
        "\n  wfctl arch agent-accept <slug>" if agent
        else "\n  wfctl arch accept <slug>... --yes"
    )


def _suggest_record(slug: str, records: list[Record]) -> bool:
    """Say no record is named `slug`, and suggest the closest ones.

    False when no record is close, so the caller lists what could be accepted.
    """
    import difflib

    from rich.markup import escape

    # A slug is a sentence with hyphens, so difflib's default ratio separates
    # these well: a genuine typo scores high against one record and an
    # unrelated slug scores low against all of them. The cutoff is written out
    # rather than left implicit because it is the number this behaviour turns
    # on, and with no match above it the promotable listing is a better answer
    # than "no such record" alone.
    near = difflib.get_close_matches(slug, [r.slug for r in records], n=3, cutoff=0.6)
    if not near:
        console.print(f"[red]✗[/red] No record '{escape(slug)}'.")
        return False
    console.print(f"[red]✗[/red] No record '{escape(slug)}' — did you mean one of these?")
    for candidate in near:
        console.print(f"    {escape(candidate)}")
    return True


def _check_accept(
    record: Record,
    records: list[Record],
    repo_root: Path,
    branch: str,
    *,
    agent: bool,
) -> _CheckedAccept | None:
    """Run every check the accept makes on `record`, printing what's wrong.

    Writes nothing. Returns what `_write_accept` needs, or None when the record
    can't be accepted. The agent's own checks exit instead, since the agent
    names one record and has no other to go on to.
    """
    import textwrap

    from rich.markup import escape

    from wfctl import arch as _arch

    # Taken before any check, and compared again just before the write.
    drawings = _arch.drawing_fingerprints(record)
    # An accepted record whose SVG changed takes the redraw path, which reruns
    # every check below and signs off the new drawing with a `redrawn` Log line
    # (FR-022). Every other record that isn't proposed is refused as before.
    # An accepted record amended since its last agreement is accepted again
    # (#838). That `accepted` line carries the drawing fingerprints too, so it
    # signs off a changed drawing as well, and the redraw path isn't needed.
    reaccept = _arch.needs_reaccept(record)
    redraw = not reaccept and _arch.needs_redraw(record)
    if record.status != "proposed" and not (redraw or reaccept):
        console.print(_not_promotable(record))
        return None
    if agent:
        # The testing-policy check reads only the slug, so it comes before the
        # trunk check that reads git, as it always has. The rest follow it.
        blocker = _arch.agent_accept_blocker(record, records)
        if blocker == "testing-policy":
            _refuse_agent_blocker(record.slug, blocker)
        _refuse_trunk_record(repo_root, branch, record.slug, record.path)
        if blocker:
            _refuse_agent_blocker(record.slug, blocker)

    # Checked here, before the write, so the reader never gets a traceback out
    # of `_set_status` for a gap this command can see in advance — and so the
    # wording is chosen by the console, per R-002, since three kinds of gap
    # need three different sentences and only the console knows which ones.
    blockers = _arch.accept_blockers(record)
    refusals = _arch.kind_refusals(record)
    # A redraw signs off a drawing the user already accepted the decision
    # behind, so the older record was handled when that decision was accepted.
    # A refusal joins the blockers because the revision's `accepted` line
    # can't be taken back once it's written, so a mark that would fail has to
    # stop the run before either write (#891).
    pred = None if redraw else _arch.predecessor_outcome(record, records)
    if pred is not None and pred.kind == "refuse":
        blockers.append(pred.message)
    if blockers:
        console.print(f"[red]✗[/red] {escape(record.slug)} cannot be accepted yet.")
        for blocker in blockers:
            console.print(f"    {escape(blocker)}", soft_wrap=True)
        if any(b.startswith("no declared kind") for b in blockers):
            # Only here, not for an invalid-but-present kind: that refusal
            # already names every kind in its own sentence, and a second
            # listing of them right below would repeat rather than inform. An
            # author who has never seen the vocabulary before is the one this
            # table is for.
            console.print()
            width = max(len(k) for k in _arch.DIAGRAM_KINDS)
            for kind in _arch.DIAGRAM_KINDS:
                console.print(f"  {kind:<{width}}  {_DIAGRAM_KIND_BLURBS[kind]}")
    # After the block, so a record that never declared a list prints exactly
    # what it printed before (R-013). Each refusal names the record itself,
    # since there's no shared header line above it to do so. Wrapped here
    # rather than by rich, which leaves a trailing space on each line it breaks
    # and doesn't indent the lines after the first.
    # Never at a hyphen or inside a word, so a slug or `data-flow` stays whole.
    problem_lines = textwrap.TextWrapper(
        console.width, break_on_hyphens=False, break_long_words=False
    )
    fix_lines = textwrap.TextWrapper(
        console.width, initial_indent="  ", subsequent_indent="  ",
        break_on_hyphens=False, break_long_words=False,
    )
    for refusal in refusals:
        head, *rest = problem_lines.wrap(f"✗ {record.slug} {refusal.problem}.")
        console.print(f"[red]✗[/red]{escape(head[1:])}", soft_wrap=True)
        for line in [*rest, *fix_lines.wrap(f"Fix: {refusal.fix}")]:
            console.print(escape(line), soft_wrap=True)
    if blockers or refusals:
        console.print(f"\n  {_arch_location(record.path, repo_root)}", soft_wrap=True)
        return None

    # Printed after the record's refusals, so a refused record shows its
    # refusal alone: before the dry run returns, so `check-accept` puts the
    # note in front of the user before they're asked, and after the terminal
    # check on a real accept (#947).
    note = _arch.placement_note(record, repo_root)
    return _CheckedAccept(record, redraw, reaccept, pred, note, drawings)


def _say_would_accept(checked: _CheckedAccept) -> None:
    """Print a dry run's lines for a record that passed every check."""
    from rich.markup import escape

    record, pred = checked.record, checked.predecessor
    redraw, reaccept = checked.redraw, checked.reaccept
    if checked.note:
        console.print(f"ℹ {escape(checked.note)}", soft_wrap=True)
    outcome = (
        "drawing would be signed off" if redraw
        else "amendment would be accepted" if reaccept
        else "would be accepted"
    )
    sep = ":" if redraw or reaccept else ""
    console.print(
        f"[green]✓[/green] {escape(record.slug)}{sep} {outcome} — dry run, nothing written."
    )
    if pred is not None and pred.kind == "mark":
        console.print(f"  {escape(pred.message)}", soft_wrap=True)
    elif pred is not None:
        console.print(f"ℹ {escape(pred.message)}", soft_wrap=True)


def _write_accept(
    checked: _CheckedAccept, citation: str, repo_root: Path, *, agent: bool
) -> _AcceptResult:
    """Accept a record `_check_accept` passed, and mark the one it supersedes.

    Prints what it wrote. When it writes nothing it returns why, and the
    command says so in its own words. A new refusal belongs in
    `_check_accept`, since the dry run never gets this far.
    """
    from datetime import datetime, timezone

    from rich.markup import escape

    from wfctl import arch as _arch
    from wfctl.core import arch_location

    record, pred = checked.record, checked.predecessor
    redraw, reaccept = checked.redraw, checked.reaccept
    if checked.note:
        console.print(f"ℹ {escape(checked.note)}", soft_wrap=True)
    # UTC, like every other timestamp wfctl writes (`session/_session.py`,
    # `_verify.py`, `_io.py`, `session/_archive.py`). The cost is named rather than hidden: a maintainer
    # west of UTC accepting late in the evening records tomorrow's date. A column
    # that is local for one contributor and UTC for another is not orderable,
    # which is the larger of the two costs.
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # wfctl accepts only the version it checked. The checks ran on the record
    # and its drawings as they were loaded, and either can be saved again
    # before this write, so both are compared here.
    try:
        with record.path.open(newline="") as f:
            checked_text = f.read()
        drawings = _arch.drawing_fingerprints(record)
    except (OSError, UnicodeDecodeError) as e:
        return _AcceptResult("unreadable", cause=_system_reason(e))
    # One read for both comparisons: `checked_text` is what the write is told
    # to expect, so the text compared here is the text that goes in force.
    # `record.body` was read with universal newlines, so CRLF is folded first.
    if (
        checked_text.replace("\r\n", "\n").replace("\r", "\n") != record.body
        or drawings != checked.drawings
    ):
        return _AcceptResult("changed")
    # Read again, since an earlier write in this run can have changed the older
    # record, and so can anyone else. The record's `accepted` line can't be
    # taken back, so an older record that can't be marked stops the run here.
    # The agent's accept refuses a record that supersedes another, and a
    # drawing sign-off never marks one, so both have nothing to read.
    if pred is not None:
        pred = _arch.predecessor_outcome(record, _arch.load_records(record.path.parent))
        if pred is not None and pred.kind == "refuse":
            return _AcceptResult("refused", pred.message)
    try:
        # The write compares the record again in its own read, so an edit
        # saved since the comparison above is refused too. The agent's accept
        # doesn't pass the drawings yet (#925).
        entry = (_arch.redraw if redraw else _arch.accept)(
            record, date, citation,
            expect=checked_text, expect_drawings=None if agent else checked.drawings,
        )
    except ValueError as e:
        # The refusals only the write can discover, such as an edit saved just
        # before it. Uncaught they arrive as a traceback, which is the one
        # output shape that tells a reader nothing about what to do next. A
        # file that stopped decoding arrives here too, since
        # `UnicodeDecodeError` is a `ValueError`.
        # The path is shortened the way every other line this command prints
        # shows one. `_arch` raises with the absolute path because it has no
        # repo to be relative to.
        detail = str(e).replace(
            str(record.path), arch_location(record.path, repo_root)
        )
        kind: Literal["changed", "failed"] = (
            "changed" if isinstance(e, _arch.RecordChanged) else "failed"
        )
        return _AcceptResult(kind, detail)
    except OSError as e:
        # The file moved, or its replacement couldn't be written. The write is
        # atomic, so the record is as it was.
        return _AcceptResult("failed", cause=_system_reason(e))

    done = (
        "drawing signed off" if redraw
        else f"amendment accepted — {escape(citation)}" if reaccept
        else f"is accepted — {escape(citation)}"
    )
    sep = ":" if redraw or reaccept else ""
    console.print(f"[green]✓[/green] {escape(record.slug)}{sep} {done}", soft_wrap=True)
    # The line the write returned, not a second spelling of it. That line is the
    # entire artifact of this command, and composing it again here from the same
    # parts is two renderings of one string — which is exactly what
    # `_LOG_STATUS_WIDTH` was named to stop, at the caller that would have got it
    # wrong first.
    console.print(f"  [dim]Logged:[/dim] {escape(entry)}", soft_wrap=True)

    if pred is None:
        return _AcceptResult("done")
    if pred.kind == "leave" or pred.record is None:
        console.print(f"ℹ {escape(pred.message)}", soft_wrap=True)
        return _AcceptResult("done")
    old = pred.record
    note = f"by {record.slug}"
    try:
        old_entry = _arch.supersede(old, date, note)
    except (ValueError, OSError) as e:
        # The revision is accepted by now, and that write stays. What the user
        # needs is the one line that brings the older record into agreement,
        # built by the same formatter the write would have used, so pasting it
        # gives the record the line wfctl would have written.
        where = arch_location(old.path, repo_root)
        detail = (
            f"{where}: {_system_reason(e)}" if isinstance(e, OSError)
            else str(e).replace(str(old.path), where)
        )
        console.print(
            f"[red]✗[/red] {escape(old.slug)} could not be marked superseded: "
            f"{escape(detail)}",
            soft_wrap=True,
        )
        console.print(
            "  Add this line to its ## Log and set its status to superseded:",
            soft_wrap=True,
        )
        console.print(
            f"  {escape(_arch.format_log_line(date, 'superseded', note))}", soft_wrap=True
        )
        return _AcceptResult("unmarked")
    console.print(
        f"[green]✓[/green] {escape(old.slug)} is superseded by {escape(record.slug)}",
        soft_wrap=True,
    )
    console.print(f"  [dim]Logged:[/dim] {escape(old_entry)}", soft_wrap=True)
    return _AcceptResult("done")


@arch_app.command("check-accept")
def arch_check_accept_cmd(
    slugs: list[str] = typer.Argument(
        None, metavar="[RECORD]...", help="The records to check."
    ),
) -> None:
    """Say what accepting these records would refuse, and write nothing.

    Runs exactly what `wfctl arch accept --dry-run` runs. It's a command of its
    own because Claude Code's `ask` rule for the accept matches the dry run too,
    so an unattended run that checks a drawing would wait on a prompt nobody
    answers. This spelling sits outside every rule, so it never asks.
    """
    _accept_records(slugs or [], False, True)


@arch_app.command("agent-accept")
def arch_agent_accept_cmd(
    slug: str = typer.Argument(
        "", help="The record to accept. Omit to list what could be accepted."
    ),
) -> None:
    """Accept a record this branch adds, as the agent, while auto-approve is on.

    The agent's way to put its own decision in force during an unattended run,
    so the steps after brainstorm read the record as binding
    (`agent-accepts-own-records`). The user still reviews it at the PR, where
    the record's `Log` line says the agent accepted it and nobody was asked.

    A command of its own because Claude Code's `ask` rule for `wfctl arch
    accept` lives in `.claude/settings.json` and doesn't change with wfctl's
    mode. No rule names this one, so the checks that keep the user's records
    the user's are here, in the command:

    1. Auto-approve is on, and the newest mode event is a grant.
    2. The trunk's tree didn't have the record where this branch left it, and
       wfctl could read that trunk from the default branch to say so.
    3. No person accepted any version of the record, since an amendment would
       change a decision they agreed to.
    4. The record has no heading whose letters spell "threat model", however
       it's written.
    5. The record isn't a testing policy, which the maintainer accepts.
    6. The record supersedes no other record.
    7. Every check `wfctl arch accept` runs before its write.

    It needs no terminal and no `--yes`, since nobody is asked. Every
    refusal writes nothing and names `wfctl arch accept` as the user's way to
    accept the record.
    """
    _agent_accept_record(slug)


def _refuse_without_grant(agent_dir: Path, slug: str, branch_id: str | None) -> None:
    """Exit 1 unless auto-approve is on with a grant behind it.

    Both halves, because `mode.json` is one value an edit can set, and the
    event log is where the grant and the review cap's revocation are recorded.
    `auto_approve` reads a missing or malformed file as off, so a state dir
    that lost it falls back to the user.
    """
    from rich.markup import escape

    from wfctl.evidence import auto_approve, newest_is_grant, revoked

    ask = f"Ask the user to accept it with wfctl arch accept {escape(slug)}."
    if not auto_approve(agent_dir, branch_id):
        reason = revoked(agent_dir)
        why = f"wfctl turned it off: {escape(reason)}" if reason else "it's off"
        console.print(
            f"[red]✗[/red] wfctl arch agent-accept runs only while auto-approve is on, "
            f"and {why}.\n  {ask}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if not newest_is_grant(agent_dir, branch_id):
        console.print(
            "[red]✗[/red] wfctl arch agent-accept found auto-approve on with no grant "
            "behind it in the event log.\n"
            "  Ask the user to run wfctl auto-approve on, or to accept it with "
            f"wfctl arch accept {escape(slug)}.",
            soft_wrap=True,
        )
        raise typer.Exit(1)


def _refuse_trunk_record(repo_root: Path, branch: str, slug: str, path: Path) -> None:
    """Exit 1 when the trunk had the record where this branch left it, or when
    wfctl can't tell.

    The trunk is the one reviews measure against, read from the default
    branch's `wfctl.json`, because the agent can edit the branch's own and an
    older trunk there would make a trunk record read as new. When the clone
    has no default branch to trust, `review_trunk` falls back to the working
    tree's trunk and says so with a `source` of None, and that is refused too.
    "Can't tell" is a refusal, never "new".
    """
    from rich.markup import escape

    from wfctl import _review, core

    ask = f"Ask the user to accept it with wfctl arch accept {escape(slug)}."
    # A record outside the repository has no Log line the PR diff can show,
    # and the trunk check can't place it, so it waits for the user for that
    # reason rather than a git failure.
    if not path.resolve().is_relative_to(repo_root.resolve()):
        console.print(
            f"[red]✗[/red] {escape(slug)} is outside the repository, so the PR can't show "
            f"the agent's Log line.\n  {ask}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    # The git calls that name the trunk keep the environment they inherit, so
    # a variable pointing git at another clone could name a trunk that moves
    # the branch point back. The tree read strips them, and this refuses
    # before the name is read.
    inherited = core.inherited_git_location()
    if inherited:
        console.print(
            f"[red]✗[/red] {inherited} is set, so git could read another repository and "
            f"wfctl can't tell whether {escape(slug)} is new on this branch.\n"
            f"  Unset {inherited} and run the command again, or {ask[0].lower()}{ask[1:]}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    try:
        resolved = _review.review_trunk(repo_root, branch=branch)
    except _review.ReviewError as e:
        console.print(
            "[red]✗[/red] wfctl couldn't find the trunk branch, so it can't tell whether "
            f"{escape(slug)} is new on this branch.\n  {escape(str(e))}\n  {ask}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if resolved.source is None:
        console.print(
            "[red]✗[/red] wfctl couldn't confirm the trunk from the default branch, so it "
            f"can't tell whether {escape(slug)} is new on this branch.\n"
            "  This clone has no origin/HEAD, or origin doesn't fetch every branch, so the "
            "trunk would come from this branch's own wfctl.json. Running git remote "
            f"set-head origin --auto sets origin/HEAD.\n  {ask}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    trunk = resolved.name
    shown = escape(trunk.removeprefix("origin/"))
    on_trunk = core.on_trunk_at_base(repo_root, path, trunk)
    if on_trunk is None:
        console.print(
            f"[red]✗[/red] wfctl couldn't read {shown}, so it can't tell whether "
            f"{escape(slug)} is new on this branch.\n  {ask}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if on_trunk:
        console.print(
            f"[red]✗[/red] {escape(slug)} was on {shown} before this branch, so the user "
            "accepts it.\n  The agent accepts only records this branch adds. Ask the user "
            f"to run wfctl arch accept {escape(slug)}.",
            soft_wrap=True,
        )
        raise typer.Exit(1)


def _successors(records: "list[Record]") -> set[str]:
    from wfctl import arch as _arch

    return _arch.successors(records)


# The sentence for each `agent_accept_blocker` answer, saying who accepts the
# record instead:
# - A testing policy is the bar the agent's own work is judged against, and
#   the `testing-strategy` skill drafts it for the maintainer, who accepts it.
# - A person's agreement covers the text they read, and an amendment can be
#   the one that removes the threat model the last check reads.
# - A successor replaces a decision someone else accepted, so the agent
#   accepting it would overrule that decision with nobody asked.
# - The user accepts every threat model (`security-change-needs-threat-model`),
#   so the check reads any heading whose letters spell "threat model", where
#   `wfctl status` reads only `## Threat model`.
_AGENT_BLOCKER_TEXT = {
    "testing-policy": "{slug} is a testing policy, so the maintainer accepts it.",
    "person-accepted": "{slug} was accepted by a person, so the user accepts its amendments.",
    "supersedes": "{slug} supersedes another record, so the user accepts it.",
    "threat-model": "{slug} has a threat model, so the user accepts it.",
}


def _refuse_agent_blocker(slug: str, blocker: str) -> NoReturn:
    """Exit 1 with the sentence for the check `agent_accept_blocker` named."""
    from rich.markup import escape

    shown = escape(slug)
    console.print(
        f"[red]✗[/red] {_AGENT_BLOCKER_TEXT[blocker].format(slug=shown)}\n"
        f"  Ask the user to run wfctl arch accept {shown}.",
        soft_wrap=True,
    )
    raise typer.Exit(1)


def _not_promotable(record: "Record") -> str:
    """Why this record cannot be accepted, in the words its own status calls for.

    Three sentences and not one, because the reader's next action differs by
    status: an accepted record needs nothing, an ended one needs a new record,
    and an unreadable one needs its frontmatter fixed before anything overwrites
    it. Collapsed into "not proposed" all three read as the same dead end.
    """
    from rich.markup import escape

    from wfctl import arch as _arch

    slug = escape(record.slug)
    if record.status == _arch.IN_FORCE:
        # Read off the record rather than from git. The `Log` is the durable
        # answer this whole transition exists to create, so a date taken from
        # anywhere else would make this message assert what the file does not
        # say.
        #
        # Every record accepted by hand before this command existed happens to
        # carry the line anyway, so the empty branch below fires for nothing in
        # this repository today. It is not dead: `_set_status` requires a `## Log`
        # section and not an `accepted` entry within it, so a record whose status
        # was edited without one reaches here. Answering the question is what
        # keeps that case legible — a silently shortened sentence leaves a reader
        # unsure whether the date was missing or the record was accepted today.
        when = _arch.accepted_on(record)
        detail = when if when else "no acceptance logged"
        return f"[red]✗[/red] {slug} is already accepted ({detail}). Nothing to do."
    if record.status:
        return (
            f"[red]✗[/red] {slug} is {record.status}, not proposed. A decision that "
            "is\n  binding again is a new record, not a reopened one."
        )
    return (
        f"[red]✗[/red] {slug} has no readable status. Fix its frontmatter first —\n"
        "  accepting it would overwrite whatever it says."
    )


@arch_app.command("approve-imports")
def arch_approve_imports_cmd(
    named_head: str = typer.Option(
        None, "--head",
        help="The sha of the commit you're approving. Required when the agent "
        "runs it under Claude Code.",
    ),
) -> None:
    """Approve what this branch adds to the import check, as a person at a
    terminal or through the agent after you approve it at Claude Code's prompt.

    Runs the default branch's copy of the check to list each added baseline
    line, map arrow, shared package, context-to-package pair, and changed
    trusted file, then asks you to type their digest. With no terminal under
    Claude Code, it skips that question, since you already approved the
    command at the prompt, and `--head` is required there so the prompt names
    the commit. Run the installed wfctl, never `uv run wfctl` in a worktree.
    The worktree guard refuses any form of this command Claude Code wouldn't
    ask about.
    """
    from wfctl import _review_notes
    from wfctl.evidence import prompted_host

    # A second obstacle behind the guard, as for the review command a person
    # runs. A pseudo-terminal satisfies it, and so does `CLAUDECODE` set by
    # hand.
    if not _at_terminal() and not prompted_host():
        _say("✗ wfctl arch approve-imports needs a person at an interactive terminal")
        raise typer.Exit(1)
    _refuse_unprotected("wfctl arch approve-imports")
    code = _review_notes.run_approve_imports(_get_repo_root_or_exit(), named_head)
    if code:
        raise typer.Exit(code)


@arch_app.command("check")
def arch_check_cmd(
    record: Path = typer.Argument(..., help="Path to the record to check."),
) -> None:
    """Will a reviewer opening this branch read this record?

    The one question a level-3 record's format depends on and cannot ask for
    itself. `arch_root` is overridable, so a record can be written where the
    branch does not carry it, and every way that fails is silent: the file is on
    disk, the session reports success, and the reviewer is shown nothing.

    A command rather than a line of git in the skill, because a skill's reader is
    an agent and the near-misses read as equivalent to the real thing. Three of
    them have already been written here and each was wrong in its own direction:
    `git ls-files --error-unmatch` answers about the index, so a staged record
    passes; `git cat-file -e HEAD:<path>` answers about the path, so a record
    committed once and edited since passes; and both exit 128 for a path outside
    the repository and for no repository at all alike, which is a failure and its
    own exemption sharing one code.

    Two questions, in the order a reviewer meets them. Is the file committed and
    unmodified in this working tree — the property itself, and the only one this
    command refuses on. That is two git calls and not one, because `diff` omits
    untracked files and HEAD holding a path says nothing about what the tree
    holds: either alone passes a record no reviewer would read. Then, for the report rather than the verdict, does the
    change under review add it: `touched_on_this_branch`, three states honoured
    as three, per the rule `blocks` now states — block only on
    evidence. A branch that is itself the trunk, and a repo whose trunk git
    cannot find, both answer "no" to a question that had no answer, and neither
    is a record written wrong.
    """
    import subprocess

    probe = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if probe.returncode != 0:
        # Classified, never collapsed. `get_repo_root` raises one SystemExit for
        # every failure of this command, and catching that is how the exemption
        # below came to cover a bare repo, a `.git` file pointing nowhere, and
        # `safe.directory` refusing the tree — each of them a real repository
        # where the check would silently become a no-op. Only git saying there is
        # no repository is the exemption; anything else it says is repeated and
        # refused.
        # The parenthetical, not the sentence it sits in. `not a git repository`
        # alone also matches `fatal: not a git repository: /nonexistent` — a
        # `.git` file pointing at a gitdir that is gone, which is a broken
        # repository and not the absence of one. Git prints the walk it did
        # only when it really walked to the root and found nothing, and words it
        # two ways: `(or any of the parent directories)` when the walk reached
        # `/`, and `(or any parent up to mount point /)` when it stopped at a
        # filesystem boundary. The shared prefix `(or any` is the load-bearing
        # part, since matching either full phrase alone misses the other. English,
        # and knowingly: an unrecognised message is refused rather than
        # exempted, so a translated git costs a false refusal and never a
        # false pass.
        if "(or any" in probe.stderr:
            console.print(
                "[yellow]ℹ[/yellow] No git repository here, so no change carries "
                "this record and no\n  reviewer is waiting for it. Not a failure.",
                soft_wrap=True,
            )
            return
        console.print(
            "[yellow]⚠[/yellow] git cannot read this tree, so whether a reviewer "
            f"would see the\n  record is unknown:\n\n  {probe.stderr.strip()}",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    repo_root = Path(probe.stdout.strip())
    record = record.resolve()
    location = _arch_location(record, repo_root)

    if not is_in_tree(record, repo_root):
        console.print(
            f"[yellow]⚠[/yellow] {location} is outside this working tree. A second "
            "checkout of\n  this same repository is the case that looks most like a "
            "pass and is not one:\n  its own commits reach no branch this change is "
            "opened from.",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    relative = record.relative_to(repo_root.resolve())
    if not record.exists():
        console.print(f"[yellow]⚠[/yellow] {location} does not exist.")
        raise typer.Exit(1)
    # Both halves, because each is blind where the other sees. `diff` omits
    # untracked files entirely, so a record written and never staged compares
    # equal to nothing and exits 0 — the original failure, straight through. And
    # HEAD holding the path says nothing about what the tree holds, so a record
    # edited after its commit exits 0 there. Only together do they mean "a
    # reviewer reads what is on disk here".
    in_head = subprocess.run(
        ["git", "cat-file", "-e", f"HEAD:{relative}"], cwd=repo_root, capture_output=True
    ).returncode == 0
    if not in_head:
        console.print(
            f"[yellow]⚠[/yellow] {location} has never been committed. `git push` "
            "moves commits,\n  so the change would open without it — staging it is "
            "not committing it.",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if subprocess.run(
        ["git", "diff", "--quiet", "HEAD", "--", str(relative)], cwd=repo_root
    ).returncode != 0:
        console.print(
            f"[yellow]⚠[/yellow] {location} has been written to since its commit. A "
            "reviewer would\n  read the committed version, not what is on disk here.",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    landed = touched_on_this_branch(repo_root, record)
    if landed is True:
        console.print(f"[green]✓[/green] {location} is committed, and this change adds it")
        return
    console.print(
        f"[green]✓[/green] {location} is committed and a reviewer of this branch "
        "reads it.\n  Git cannot place it in a change under review — this branch may "
        "be the trunk,\n  or the record may predate it.",
        soft_wrap=True,
    )


@app.command("arch-root")
def arch_root_cmd() -> None:
    """Show where this repo's architecture records live.

    Read-only, unlike `spec-root`. The root is declared as `arch_root` in
    `.wf-skills-manifest.json`, and the default needs no command to reach it —
    a repo that wants the records beside its code already has them there.

    Neither creates the root nor requires it to exist: a repo has no records
    until it writes its first one, and reporting "not found" for that state
    would describe a normal repo as broken.
    """
    from rich.markup import escape

    repo_root = get_repo_root()
    root = arch_root(repo_root)
    # escape(): this command's whole job is to name a location, and a path
    # containing `[…]` — legal on every platform — would otherwise be parsed as
    # a style tag and dropped, naming a directory that does not exist.
    console.print(escape(str(root)), soft_wrap=True)

    if not is_in_tree(root, repo_root):
        # A warning, not a finding: this is a configured choice, so the exit code
        # stays 0. What it costs is not obvious from the path alone, which is why
        # the consequence is spelled out rather than labelled "out of tree".
        # soft_wrap: the break is placed here, so rich must not re-place it. Left
        # to wrap, a narrow terminal splits the second line mid-sentence and the
        # hanging indent stops lining up.
        console.print(
            "[yellow]⚠[/yellow] Root is outside the working tree. Records will not "
            "share a commit with the\n  code implementing them, and will not reach "
            "anyone who clones this repo.",
            soft_wrap=True,
        )


@app.command("spec-root")
def spec_root_cmd(
    path: str | None = typer.Argument(
        None, help="Directory to write spec dirs under. Omit to show the current root."
    ),
    unset: bool = typer.Option(False, "--unset", help="Remove the recorded root."),
) -> None:
    """Show, set, or clear where this repo's spec dirs live.

    Stored as `spec_root` in `.wf-skills-manifest.json`. The path is kept exactly
    as typed — `~` is expanded when read, not when written, so the manifest stays
    portable — and is neither created nor checked for existence.

    Writes the main checkout's manifest when there is one, and says so: the
    manifest is gitignored and a worktree's copy dies with the worktree, so
    recording it there would set a value that silently evaporates.
    """
    import os

    if path is not None and unset:
        console.print("[red]✗[/red] give a path or --unset, not both")
        raise typer.Exit(2)

    repo_root = get_repo_root()

    if path is None and not unset:
        if os.environ.get(SPEC_DIR_OVERRIDE):
            source = SPEC_DIR_OVERRIDE
        else:
            found = spec_root_declaration(repo_root)
            source = (
                str(found[1] / _MANIFEST_PATH)
                if found is not None
                else "default (no spec_root recorded)"
            )
        console.print(f"spec root: {spec_root(repo_root)}", soft_wrap=True)
        console.print(f"source:    {source}", soft_wrap=True)
        return

    target = main_checkout(repo_root) or repo_root
    manifest = _load_manifest(target)
    if unset:
        manifest.pop("spec_root", None)
    else:
        manifest["spec_root"] = path
    _save_manifest(target, manifest)

    # `_save_manifest` deletes a manifest that has become empty, so `--unset` on a
    # repo that recorded nothing writes no file — claiming otherwise sends the
    # user looking for a path that isn't there.
    manifest_file = target / _MANIFEST_PATH
    if not manifest_file.exists():
        console.print("nothing to unset — no spec_root was recorded")
        return

    # soft_wrap: these paths are the point of the lines; rich would wrap mid-path.
    console.print(f"[green]✓[/green] wrote {manifest_file}", soft_wrap=True)
    if _ensure_gitignored(target, _MANIFEST_PATH):
        # Tracked in most repos, and `target` may not be where the user is
        # standing — an unannounced edit here lands in someone's next commit.
        console.print(f"[green]✓[/green] gitignored it in {target / '.gitignore'}", soft_wrap=True)


# The verbs that default their id to the branch's issue. Deliberately not every
# verb taking `{id}`: `view` and `close` are typed by a person who means a
# specific issue, and silently substituting the branch's would close the wrong
# one.
_BRANCH_SCOPED_VERBS = ("start", "stop")

# The verbs that publish text the skill wrote, each with the word its refusal
# uses. A finding found by a search is commented on, and a `Changes since
# filing` entry is an edit, so all three reach the tracker the same way a new
# issue does (`security-findings-filing-opt-in`, I5).
_SECURITY_VERBS = {
    "create": "not filed", "comment": "not commented", "edit": "not edited",
    "attach": "not attached",
}
_SECURITY_SETTING_LINE = (
    "  Security findings are filed only where the trunk's wfctl.json sets "
    '"file_security_findings": true.'
)
# A tracker read's budget, given to each git call the check makes, since the
# check stands in front of one.
_SECURITY_TIMEOUT = 15


def _refuse_security_finding(repo_root: Path, verb: str) -> None:
    """Exit 1 before any tracker call unless the trunk allows security findings.

    One call stands in front of every field an `edit` writes, so a refusal
    leaves the issue unchanged rather than half edited.
    """
    from rich.markup import escape

    from wfctl import _review

    found = _review.trunk_security_findings(repo_root, _SECURITY_TIMEOUT)
    if found.allowed:
        return
    console.print(
        f"[red]✗[/red] {_SECURITY_VERBS[verb]}: {escape(found.reason or '')}", soft_wrap=True,
    )
    console.print(escape(_SECURITY_SETTING_LINE), soft_wrap=True)
    raise typer.Exit(1)


def _issue_worked_elsewhere(repo_root: Path, branch: str, issue: str) -> bool:
    """Is `issue` checked out in some worktree other than `branch`'s?

    Read under the tracker's own key shape, so two handles for one issue —
    `175-fix-a` and `175-fix-b` — resolve to the same key and count as one piece
    of work in two places.
    """
    from wfctl import tracker

    pattern = tracker.load_key_pattern(repo_root)
    return any(
        other != branch and extract_issue_key(other, pattern) == issue
        for other in worktree_branches(repo_root)
    )


@app.command("issue")
def issue_cmd(
    verb: str = typer.Argument(
        ...,
        help="list | view | content | close | comment | create | label | edit | start | stop"
        " | search | attach",
    ),
    issue_id: str = typer.Argument(
        None,
        help="Issue ID (view / content / close / comment / label / edit / start / stop /"
        " attach), or the words to search for (search)",
    ),
    file: str = typer.Argument(None, help="The drawing to attach (attach)"),
    comment: str = typer.Option(None, "--comment", help="Comment text (close)"),
    body: str = typer.Option(None, "--body", help="Body text (comment / create / edit)"),
    body_file: str = typer.Option(
        None, "--body-file", help="Read the body from this file (create / edit / attach; edit --attach needs it)",
    ),
    attach: str = typer.Option(
        None, "--attach", help="A drawing the body references, to upload (create / edit)",
    ),
    alt: str = typer.Option(None, "--alt", help="The drawing's alt text (create / edit / attach)"),
    title: str = typer.Option(None, "--title", help="Title (create / edit)"),
    label: str = typer.Option(None, "--label", help="Label name (label)"),
    action: str = typer.Option(None, "--action", help="add | remove (label)"),
    limit: str = typer.Option(None, "--limit", help="Most matches to return (search), default 10"),
    security: bool = typer.Option(
        False, "--security",
        help="The text is a security finding (create / comment / edit / attach). Filed only "
        "where the trunk's wfctl.json sets file_security_findings to true",
    ),
) -> None:
    """Run the active issue tracker's command for a standard verb.

    The backend is chosen at install time (`wfctl install-skills --tracker <name>`).
    `github` is built into wfctl, and any other backend is defined by
    `.agents/trackers/<name>.json`. Each verb and its arguments:

    \b
      list                                          list open issues
      view    <id>                                  show one issue
      content <id>                                  print its title and body
      close   <id> --comment TEXT                   close with a comment
      comment <id> --body TEXT                      add a comment
      create       --title T --body TEXT            open a new issue
      label   <id> --action add|remove --label NAME add/remove a label
      edit    <id> --title T --body TEXT            change title or body
      attach  <id> FILE --alt TEXT                  upload a drawing the body references
      start   [id]                                  work on it has begun
      stop    [id]                                  work on it has stopped
      state   <id>                                  open, closed, or missing
      search  "<words>" [--limit N]                 find open and closed issues

    \b
    Examples:
      wfctl issue list
      wfctl issue view 71
      wfctl issue close 71 --comment "Done in abc123"
      wfctl issue label 71 --action add --label in-progress
      wfctl issue edit 71 --body "New body"
      wfctl issue start          # the branch's issue
      wfctl issue search "budget cents" --limit 25
      wfctl issue create --title T --body-file body.md --attach flow.svg --alt "Flow"

    `start` and `stop` report an event, not a value to write: a backend with a
    board moves a column, and one without simply does not declare the verb. They
    are wired into worktree creation and removal, so what they must never do is
    fail loudly enough to matter — see the hooks in `.workmux.yaml`. Both take
    the branch's issue key when no id is given.

    `search` ends on one `search:` line naming how it ended, and exits 0 when
    the search ran and 1 when it didn't, so "found nothing" never looks like
    "couldn't search". Every other verb degrades gracefully (exit 0) when no
    tracker is configured or the active backend does not implement the verb.

    `--security` marks the text as a security finding. `create`, `comment`, and
    `edit` then run only if `file_security_findings` is `true` in `wfctl.json`
    on the trunk, and the branch's own copy doesn't count. Otherwise they exit 1
    without calling the tracker.

    `--attach` uploads an SVG, PNG, GIF, or JPEG file that the body references
    in a Markdown image, after `create` or `edit` writes the body, and `attach`
    does the same for an issue that exists. Each ends on one `attach:` line
    saying whether the drawing shows, and exits 0 only when it does. Without
    `--body-file`, `attach` uploads against the issue's current body.
    """
    from wfctl import tracker

    usage = _attach_usage(verb, issue_id, file, body, body_file, attach, alt)
    if usage is not None:
        console.print(f"[red]✗ {usage}[/red]")
        raise typer.Exit(2)
    if body_file is not None:
        body = _read_body_file(body_file)
    if security and verb not in _SECURITY_VERBS:
        console.print(
            f"[red]✗[/red] --security applies to create, comment, edit, and attach, not '{verb}'"
        )
        raise typer.Exit(2)
    agent_dir, repo_root, branch, issue = _resolve_context()
    if security:
        _refuse_security_finding(repo_root, verb)
    if verb == "search":
        raise typer.Exit(_issue_search(repo_root, issue_id, limit))
    # `start`/`stop` are wired into worktree create and remove, where the issue
    # is always the branch's. Taking it from there rather than from the caller
    # keeps the hook out of the business of parsing a branch name: the key shape
    # is the tracker's (`key_pattern`), and a hook that re-derives it with its
    # own regex is a second, hardcoded copy that only a GitHub-shaped repo gets
    # right. `extract_issue_key` reports a branch carrying no key as "unknown" —
    # a worktree made outside the naming rule — and there is nothing to report
    # about an issue that isn't one.
    if verb in _BRANCH_SCOPED_VERBS and issue_id is None:
        if issue == "unknown":
            console.print(f"ℹ No issue key in branch '{branch}' — skipping '{verb}'")
            raise typer.Exit(0)
        # These verbs report a fact about the *issue*, so wfctl owes the backend
        # a fact that is true of the issue rather than of whoever called. One
        # worktree stopping is not the issue stopping while another is still
        # checked out on it, and a backend told otherwise has no way to know —
        # it is handed an issue key and nothing about the tree it came from.
        #
        # Only on the branch-derived path. `wfctl issue stop 175` typed by hand
        # is a person asserting the thing directly, and second-guessing that
        # would make the explicit form the unreliable one.
        if verb == "stop" and _issue_worked_elsewhere(repo_root, branch, issue):
            console.print(
                f"ℹ #{issue} is still checked out in another worktree — "
                "leaving its status alone"
            )
            raise typer.Exit(0)
        issue_id = issue
    if verb == "edit":
        # Checked here, before any tracker call, so a usage error sends nothing.
        # `edit` isn't branch-scoped: an id left off by mistake would otherwise
        # rewrite the branch's own issue. `is None` because `--title ""` is a
        # value the tracker gets to accept or refuse.
        if issue_id is None:
            console.print("[red]✗ 'edit' requires an issue id[/red]")
            raise typer.Exit(2)
        if title is None and body is None:
            console.print("[red]✗ 'edit' needs --title, --body, or both[/red]")
            raise typer.Exit(2)
        if attach is not None:
            raise typer.Exit(_edit_and_attach(
                agent_dir, repo_root, branch, issue_id, title, body or "", body_file,
                attach, alt, security,
            ))
        raise typer.Exit(
            tracker.edit(
                agent_dir, repo_root, issue_id, title, body,
                wrote=_issue_write_recorder(agent_dir, branch),
            )
        )
    if verb == "attach":
        raise typer.Exit(_attach_existing(
            agent_dir, repo_root, branch, "issue", issue_id, file, alt, body, body_file,
            security,
        ))
    params = {
        "id": issue_id, "comment": comment, "body": body,
        "title": title, "label": label, "action": action,
    }
    params = {k: v for k, v in params.items() if v is not None}
    if verb == "create" and attach is not None:
        raise typer.Exit(_create_and_attach(
            agent_dir, repo_root, branch, params, body_file, attach, alt, security,
        ))
    raise typer.Exit(tracker.dispatch(
        agent_dir, repo_root, verb, params, wrote=_issue_write_recorder(agent_dir, branch),
    ))


def _attach_usage(
    verb: str, item: str | None, file: str | None, body: str | None,
    body_file: str | None, attach: str | None, alt: str | None,
) -> str | None:
    """Why the attach options don't fit together, or None when they do.

    Checked before any tracker call, so a usage error sends nothing and exits
    2, as the other usage errors do.
    """
    if body is not None and body_file is not None:
        return "--body and --body-file can't be used together"
    if body_file is not None and verb not in ("create", "edit", "attach"):
        return "--body-file applies to create, edit, and attach"
    if verb == "attach":
        if attach is not None or body is not None:
            return "'attach' takes the drawing as an argument and the body as --body-file"
        if item is None or file is None or alt is None:
            return "'attach' needs an id, a file, and --alt"
        return None
    if file is not None:
        return f"'{verb}' takes no file argument"
    if alt is not None and attach is None:
        return "--alt needs a drawing to describe, given with --attach or the 'attach' verb"
    if attach is not None and alt is None:
        return "--attach needs --alt, the drawing's alt text"
    if attach is not None and verb not in ("create", "edit"):
        return "--attach applies to create and edit"
    if attach is not None and verb == "edit" and body_file is None:
        return ("'edit --attach' needs --body-file, since the body references the drawing, "
                "and a failed edit's retry sends that file again")
    return None


def _read_body_file(path: str) -> str:
    """The body in a `--body-file`, or exit 2 when it can't be read."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        console.print(f"✗ can't read --body-file {path}: {error}", style="red", markup=False)
        raise typer.Exit(2) from error


def _body_dir(body_file: str | None) -> Path:
    """The folder a relative drawing reference in the body resolves against."""
    return Path(os.path.abspath(body_file)).parent if body_file else Path.cwd()


def _report_attach(
    result: "_AttachResult", group: str, file: str, alt: str, body_file: str | None,
    security: bool = False, retry: list[str] | None = None,
) -> int:
    """Print how an attach ended, as an agent reads it, and return the exit code.

    The last line is always `attach: <code>`. When the item exists and the
    drawing doesn't show, a `retry:` line before it gives the command that
    tries the upload again, with absolute paths so it runs from any folder.
    Without a body file, the retry finds the drawing in the tracker's body by
    its file name, which is all the body `create` and `edit` sent names. A
    security finding's retry keeps `--security`, so it meets the trunk check
    again. A caller whose retry has to do more than upload passes it as
    `retry`.
    `print` rather than `console.print`, so rich neither wraps the line nor
    reads a bracket in the detail as markup.
    """
    import shlex

    if result.item is not None and result.code != "shown":
        if retry is None:
            retry = ["wfctl", group, "attach", result.item,
                     os.path.abspath(os.path.expanduser(file)), "--alt", alt]
            if body_file is not None:
                retry += ["--body-file", os.path.abspath(body_file)]
            if security:
                retry.append("--security")
        print(f"retry: {shlex.join(retry)}")
    line = f"attach: {result.code}"
    if result.item is not None:
        line += f" {result.item}"
    if result.detail:
        line += f" — {result.detail}"
    print(line)
    return 0 if result.code == "shown" else 1


def _create_and_attach(
    agent_dir: Path, repo_root: Path, branch: str, params: dict,
    body_file: str | None, attach: str, alt: str, security: bool = False,
) -> int:
    """`wfctl issue create --attach`: check, file the issue, then attach to it.

    The issue is the first non-blank line `create` prints (research R4). A
    `create` that exits non-zero after printing that line may still have filed
    the issue (research R9), so it gets a `retry:` line and no upload.
    """
    from wfctl import tracker

    body = params.get("body", "")
    stopped = tracker.preflight(repo_root, "verbs", ("create",))
    if stopped is not None:
        return _report_attach(stopped, "issue", attach, alt, body_file, security)
    checked = tracker.prepare(repo_root, "verbs", attach, alt, body, _body_dir(body_file))
    if isinstance(checked, tracker.AttachResult):
        return _report_attach(checked, "issue", attach, alt, body_file, security)
    recorder = _issue_write_recorder(agent_dir, branch)
    params = {**params, "body": tracker.placeholder(checked, body)}
    code, out = tracker.dispatch_output(agent_dir, repo_root, "create", params, wrote=recorder)
    item = next((line.strip() for line in out.splitlines() if line.strip()), None)
    if code != 0:
        if item is None:
            return code
        stopped = tracker.AttachResult(
            "failed", item, f"'create' exited {code}, so the issue may have been filed",
        )
        _report_attach(stopped, "issue", attach, alt, body_file, security)
        return code
    if item is None:
        return _report_attach(
            tracker.AttachResult(
                "failed",
                detail="'create' printed no issue reference, so the issue may have been filed; "
                "check the tracker before filing it again",
            ),
            "issue", attach, alt, body_file,
        )
    result = tracker.attach(
        repo_root, "verbs", item, checked, body, _body_dir(body_file), wrote=recorder,
    )
    return _report_attach(result, "issue", attach, alt, body_file, security)


def _edit_and_attach(
    agent_dir: Path, repo_root: Path, branch: str, issue_id: str, title: str | None,
    body: str, body_file: str | None, attach: str, alt: str, security: bool = False,
) -> int:
    """`wfctl issue edit --attach`: check, write the body, then attach to the same issue.

    A failed `edit` prints the same `failed` and `retry:` lines as a failed
    `create` (PR-028). The tracker never got the body that references the
    drawing, so that retry runs the whole edit again rather than only the
    upload. The body comes from `--body-file`, which keeps the retry on one
    line.
    """
    from wfctl import tracker

    checked = tracker.prepare(repo_root, "verbs", attach, alt, body, _body_dir(body_file))
    if isinstance(checked, tracker.AttachResult):
        return _report_attach(checked, "issue", attach, alt, body_file, security)
    recorder = _issue_write_recorder(agent_dir, branch)
    code = tracker.edit(
        agent_dir, repo_root, issue_id, title, tracker.placeholder(checked, body), wrote=recorder,
    )
    if code != 0:
        stopped = tracker.AttachResult("failed", issue_id, f"'edit' exited {code}")
        again = ["wfctl", "issue", "edit", issue_id]
        if title is not None:
            again += ["--title", title]
        if body_file is not None:
            again += ["--body-file", os.path.abspath(body_file)]
        again += ["--attach", str(checked.path), "--alt", alt]
        if security:
            again.append("--security")
        _report_attach(stopped, "issue", attach, alt, body_file, security, retry=again)
        return code
    result = tracker.attach(
        repo_root, "verbs", issue_id, checked, body, _body_dir(body_file), wrote=recorder,
    )
    return _report_attach(result, "issue", attach, alt, body_file, security)


def _attach_existing(
    agent_dir: Path, repo_root: Path, branch: str, group: str,
    item: str, file: str, alt: str, body: str | None, body_file: str | None,
    security: bool = False,
) -> int:
    """`wfctl issue attach` and `wfctl change attach`: upload to an item that exists."""
    from wfctl import tracker
    from wfctl.evidence import record_outward_action

    def wrote(verb: str) -> None:
        record_outward_action(agent_dir, branch, f"{group}-{verb}")

    section = "verbs" if group == "issue" else "changes"
    result = tracker.attach_to(
        repo_root, section, item, file, alt, body, _body_dir(body_file), wrote=wrote,
    )
    return _report_attach(result, group, file, alt, body_file, security)


def _issue_search(repo_root: Path, words: str | None, limit: str | None) -> int:
    """`wfctl issue search`: print each match, then one `search:` line.

    An agent reads the last line, so the outcome sits in one fixed place
    whatever the backend printed (research R4). The exit status says whether
    the search ran: 0 for `matches`, `none`, and `incomplete`, since the
    matches an incomplete search printed are real answers, 1 for the five
    codes where it didn't, and 2 for a usage error, which runs nothing.

    `print` rather than `console.print`, so rich neither wraps a long match
    line nor reads a bracket in an issue title as markup.
    """
    from wfctl import tracker

    if words is None or not words.strip():
        console.print("[red]✗ 'search' needs the words to search for[/red]")
        return 2
    # One line, since a backend may read only its first line, and the
    # `search:` line has to stay the last line the agent reads.
    words = " ".join(words.split())
    count = 10
    if limit is not None:
        # Parsed here rather than typed as an int, so every malformed value
        # gets the contract's one message instead of click's usage block.
        # `isascii` because `isdigit` accepts digits such as `²` that `int`
        # refuses.
        if not (limit.isascii() and limit.isdigit()) or int(limit) < 1:
            console.print("[red]✗ --limit must be a whole number of 1 or more[/red]")
            return 2
        count = int(limit)

    result = tracker.search(repo_root, words, count)
    for line in result.lines:
        print(line)
    if result.code == "matches":
        print(f'search: matches ({len(result.lines)}) for "{words}"')
    elif result.code == "none":
        print(f'search: none for "{words}"')
    elif result.code == "incomplete":
        print(f'search: incomplete ({len(result.lines)} shown) for "{words}"')
    else:
        print(f"search: {result.code} — {_search_failure(repo_root, result)}")
        return 1
    return 0


def _search_failure(repo_root: Path, result: "_SearchResult") -> str:
    """Why a search didn't run, and the command that fixes it where there is one."""
    name = result.tracker
    # The running wfctl, since a bare `wfctl` from a working copy is the
    # release on PATH, which may not ship the search verb at all.
    program = _runner(repo_root)
    if result.code == "no-tracker":
        return "this repository has no tracker configured"
    if result.code == "unsupported":
        # Never `github`: that backend runs from wfctl's own package, which
        # ships the verb, so only a repository's own backend can lack it.
        return f"tracker '{name}' has no search verb; add one with /scaffold-tracker"
    if result.code == "bad-config":
        return (
            f"{result.detail or f'tracker {name!r} config is missing or invalid'}; "
            f"run {program} tracker-check {name}"
        )
    if result.code == "failed":
        return (
            result.detail.splitlines()[0] if result.detail
            else "the backend exited non-zero with no message"
        )
    return "the backend gave no answer in 15 seconds"


def _issue_write_recorder(agent_dir: Path, branch: str) -> Callable[[str], None]:
    """Record each tracker write that landed as the outward action `issue-<verb>`.

    A restarted session reads these lines to know what was already posted, and
    a hold a session filed with `wfctl report-block issue-<verb>` lifts once
    the same name is recorded. The tracker reports each write and the command
    records it, because the tracker is a shared package and may not import the
    event log, which belongs to evidence.

    `branch` is the one the caller already resolved, so the record names the
    same branch the matching hold was filed under.
    """
    from wfctl.evidence import record_outward_action

    def wrote(verb: str) -> None:
        record_outward_action(agent_dir, branch, f"issue-{verb}")

    return wrote


def _render_change_check(
    repo_root: Path, issue: str, change_id: str
) -> int:
    """`wfctl change check` — the composition, and the only impure half.

    `_change.compare` decides what a blank field means and stays pure;
    `tracker.read_fields` fetches; this reads the repository and renders. The
    same split `check-body` uses, and for the same reason its
    `_verification_finding` gives: the state lives in the command's own module,
    so neither of the other two learns what a repository is.

    Three markers, three meanings. `⚠` is a verdict that found something, `✓` a
    verdict that did not, and `ℹ` **no verdict at all** — nothing was expected,
    or the backend declined to answer. A run that checked nothing must never look
    like a run that passed, which is the failure this whole command exists to
    correct, and printing `✓` on an empty check would reproduce it here.

    Everything interpolated is escaped. Backend stderr is the reason: a hand
    authored backend that prefixes its errors `[error]` has that prefix eaten by
    rich's markup parser, and one whose output carries a closing tag takes the
    command down with a `MarkupError` — destroying the only diagnostic on the
    one path that has nothing else to say. `tracker.dispatch` answers the same
    question with `markup=False`; these lines carry a marker of their own, so
    they escape instead.
    """
    from rich.markup import escape

    from wfctl import _change, tracker

    required, errs = _change.load_required(repo_root)
    if errs:
        for err in errs:
            console.print(f"[yellow]⚠[/yellow] {escape(err)}")
        return 1

    change_fields, detail = tracker.read_fields(repo_root, "changes", change_id)
    if change_fields is None:
        if detail is None:
            console.print(
                f"ℹ No `fields` verb for changes — skipping check of "
                f"{escape(change_id)}.\n"
                "  On GitHub, upgrade wfctl. On a custom backend, add the verb to "
                f"its config and run `{escape(_runner(repo_root))} tracker-check <name>`."
            )
            return 0
        console.print(f"[red]✗[/red] could not read {escape(change_id)}: {escape(detail)}")
        return 1

    # Three states, not two, and the difference is what the reader does next. A
    # branch with no key has no issue; a backend that declines `fields` has one
    # nobody can read; an issue that answered may simply carry nothing. Telling
    # them apart is the distinction `_read_verb` exists to preserve, and
    # collapsing it here would undo that one layer up.
    issue_fields: dict | None = None
    issue_detail: str | None = None
    if issue == "unknown":
        # Nothing to read, so nothing was missed. What the repository requires is
        # the whole of what there was to check, and the verdict below is complete.
        unread = False
        no_issue = "the branch carries no issue key"
    else:
        issue_fields, issue_detail = tracker.read_fields(repo_root, "verbs", issue)
        unread = issue_fields is None
        no_issue = (
            "the tracker reports no fields for issues" if unread
            else "the issue has none set"
        )

    rows = _change.compare(required, issue_fields, change_fields)
    findings = [r for r in rows if not r.satisfied]

    if issue_detail is not None:
        # Reported, and still fatal, and the checkable half still printed below.
        # A read that was attempted and failed is not a source that had nothing
        # to say: collapsing the two lets a run that saw half of what it needed
        # exit like a clean one.
        console.print(
            f"[red]✗[/red] could not read #{escape(issue)}: {escape(issue_detail)}"
        )
    elif unread and rows:
        # The same invariant, met from the side that has something to print. A
        # declined `verbs.fields` is not a failure and does not change the exit
        # code — but the `✓` lines below cover only what `wfctl.json` asked for,
        # and without this line a run that never opened the issue is a screen of
        # green ticks indistinguishable from one that did.
        console.print(
            f"ℹ #{escape(issue)} was not read — {no_issue}. What follows covers "
            f"{_change.CONFIG_PATH} only."
        )

    # Widened to the longest key rather than fixed, because a fixed 14 ran flush
    # against `reviewRequests` — which is exactly 14 characters and ships in the
    # default payload, so the shipped config produced `reviewRequestsempty; …`.
    width = max((len(r.key) for r in rows), default=0) + 2
    for row in findings:
        console.print(
            f"[yellow]⚠[/yellow] {escape(row.key):<{width}}{escape(_change.describe(row))}"
        )
    for row in rows:
        if row.satisfied:
            console.print(
                f"[green]✓[/green] {escape(row.key):<{width}}{escape(_change.describe(row))}"
            )

    if issue_detail is not None:
        return 1
    if not rows:
        console.print(
            f"ℹ {escape(change_id)}: nothing to check — {_change.CONFIG_PATH} "
            f"requires no fields, and {no_issue}"
        )
        return 0
    return 1 if findings else 0


@app.command("change")
def change_cmd(
    verb: str = typer.Argument(..., help="list | view | check | attach"),
    change_id: str = typer.Argument(None, help="Change / PR ID (view, check, attach)"),
    file: str = typer.Argument(None, help="The drawing to attach (attach)"),
    alt: str = typer.Option(None, "--alt", help="The drawing's alt text (attach)"),
    body_file: str = typer.Option(
        None, "--body-file", help="The body to write with the drawing (attach)",
    ),
) -> None:
    """List, view, or check code changes — GitHub PRs, Gerrit patchsets, etc.

    The changes backend is defined by the `changes` section of the active
    tracker config. `github` is built into wfctl, and any other backend's
    `changes` section is in `.agents/trackers/<name>.json`, parallel to `issue`'s
    `verbs`. A `{me}` in a command is filled from the config's `identity`, so
    `list` can be scoped to you:

    \b
      list        list your open changes
      view  <id>  show one change
      check <id>  report the fields something expected and the change lacks
      attach <id> FILE --alt TEXT [--body-file PATH]
                  upload a drawing the body references

    \b
    Examples:
      wfctl change list
      wfctl change view 128
      wfctl change check 128
      wfctl change attach 128 flow.svg --alt "Flow" --body-file pr-body.md

    `check` is wfctl's own verb, not one the backend implements — it composes
    the backend's `fields` reads with a comparison wfctl owns. `ALLOWED_CHANGES`
    rejects a config that declares `check`, so the two can never collide.

    Degrades gracefully (exit 0) when no backend is configured or the active
    one does not implement the verb.
    """
    from wfctl import tracker

    usage = _attach_usage(verb, change_id, file, None, body_file, None, alt)
    if usage is not None:
        console.print(f"[red]✗ {usage}[/red]")
        raise typer.Exit(2)
    agent_dir, repo_root, branch, issue = _resolve_context()

    if verb == "attach":
        body = _read_body_file(body_file) if body_file is not None else None
        raise typer.Exit(_attach_existing(
            agent_dir, repo_root, branch, "change", change_id, file, alt, body, body_file,
        ))

    if verb == "check":
        if change_id is None:
            console.print("[red]✗ change check needs a change id[/red]")
            raise typer.Exit(1)
        raise typer.Exit(_render_change_check(repo_root, issue, change_id))

    params = {"id": change_id} if change_id is not None else {}
    raise typer.Exit(
        tracker.dispatch(
            agent_dir, repo_root, verb, params, section="changes", event="change",
            # The tracker reports only issue writes, so this is never called.
            wrote=lambda verb: None,
        )
    )


# The canonical, agent-agnostic layer. Always installed, whatever --agent says:
# wf-skills authors one copy of each skill and command wrapper, and this is where
# that copy lives. Agent layers below are derived views of it. Its destination,
# `_BASE_SKILL_ROOT`, is imported from `_manifest` rather than defined here, since
# `session/_issue_check.py` needs the same path to tell a recorded install from
# one actually on disk.
#
# Every pair here and below is (source, destination). Sources are relative to
# `install.BUNDLE_ROOT` and carry no leading dot — inside the installed package
# these are ordinary data directories, not a project's hidden config. The dot
# belongs to the destination alone, which is a real `.agents/` in the user's
# repo. The two halves are no longer the same string even where they name the
# same subtree, so neither is derivable from the other.
_BASE_TARGETS = [
    ("agents/skills", _BASE_SKILL_ROOT),
    ("agents/commands", ".agents/commands"),
]

# Added on top of the base layer when --agent names one. Every entry owns a
# unique root, and no entry may claim a destination the base layer already owns.
# That disjointness is the whole mechanism behind backup attribution: a layer can
# only ever encounter its own files or the user's, never another layer's. It is
# enforced by test_layer_destinations_are_disjoint, not by this comment, because
# a new agent added here would otherwise reintroduce the collision silently.
_AGENT_TARGETS = {
    "none": [],
    # The rules file only. Codex reads skills from `.agents/` and AGENTS.md, which
    # the base layer installs, and reads prompts from `~/.codex/prompts`, which no
    # repo shares. The rules file asks before the agent turns auto-approve on
    # (`auto-approve-grant-asks-first`), and it goes in by name so a rules file the
    # project wrote beside it is left alone.
    "codex": [("agents/codex/rules", ".codex/rules")],
    "claude": [("agents/commands", ".claude/commands")],
    # Skills only. Bob Shell reads skills from `.bob/skills/` and reads no
    # command directory itself. When it starts, it copies command files from
    # `.bob/`, `.agents/` and `.claude/` into its skills folder, skipping any name
    # that already has a skill. The base layer's `.agents/commands/` already
    # carries every wrapper, so a `.bob/commands/` copy added nothing (#552).
    "bob": [("agents/skills", ".bob/skills")],
    # `agents/skills/<name>/SKILL.md` is already the shape Copilot's skills
    # layout expects, so this is a plain copy — no frontmatter transform, no
    # rename. See specs/…/research.md for why the skills layout was chosen over
    # `.github/agents/*.agent.md`, which upstream is deprecating.
    "copilot": [("agents/skills", ".github/skills")],
}

# Destinations an earlier wfctl installed into and this one no longer does. A
# path recorded under one is still wfctl's output, so doctor judges it like a
# path in a planned directory and points at the prune that removes it. Without
# the entry, doctor skips a recorded path outside every planned directory, and
# the old files stay on disk with nothing reporting them.
_RETIRED_DIRS = frozenset({".bob/commands"})

# What an install for an agent can't do on its own, printed with the install.
# Codex reads the project's `.codex/rules/` only once the person has trusted the
# project, so the rules file can be on disk and still ask nothing.
_AGENT_NOTICES = {
    "codex": (
        "Codex reads skills from .agents/ and AGENTS.md, and wfctl adds one rules "
        "file to .codex/rules/.\nCodex loads that file only in a project you have "
        "trusted, and only when it starts, so trust this project in Codex and "
        "restart Codex for it to ask before the agent turns auto-approve on."
    ),
}

# The speckit skills shell out to `.specify/scripts/*.sh` and read
# `.specify/templates/*`. That runtime is repo-level (not per-agent) and
# version-locked to the skills, so it installs alongside them from the same
# bundle — a managed mirror, same (src, dst) copy machinery as above.
#
# The scripts target names `bash/` and not its parent. The install records a
# directory it finds in a source as one entry, and the comparison between two
# installs cannot see inside an entry, so a script wfctl stopped shipping would
# stay on disk with nothing reporting it. Naming `bash/` makes the record one
# entry per script, as it already is for the templates. A source must therefore
# hold only files; `test_every_runtime_source_holds_only_files` fails when it
# does not.
_RUNTIME_TARGETS = [
    ("specify/scripts/bash", ".specify/scripts/bash"),
    ("specify/templates", ".specify/templates"),
]

# Repo-level config files wfctl can seed from wf-skills. Unlike skills (a
# managed mirror), these are seed-once: the copied file becomes the repo's own,
# committed and owned — so install-config keeps no manifest/backup/uninstall
# bookkeeping. Positional config name → source dir in the bundle whose contents
# copy to the repo root.
#
# A source may nest: `github/` holds `.github/pull_request_template.md`, so the
# directory structure under the source is the structure that lands in the repo.
_CONFIG_SOURCES = {
    "workmux": "agents/configs/workmux",
    "github": "agents/configs/github",
}

# The merge install mode's one target — see `docs/architecture/install-modes.md`
# for why merge exists and why it is claude-only.
#
# Repo-local `.claude/settings.json`, not the user-global one: the hook reads the
# skills *this repo* installed, so a global entry would fire in every checkout on
# the machine, including ones that never ran `install-skills`.
#
# The command is a fixed string, not derived from which skills are installed —
# per `research.md`'s command-name decision, a new digest-bearing skill reaches
# a consumer's next session with no re-install, and `doctor`'s "behind" check
# narrows to real drift (wfctl renamed the subcommand) rather than firing every
# time any skill gains a digest.
SETTINGS_PATH = ".claude/settings.json"
SETTINGS_EVENT = "UserPromptSubmit"
STOP_EVENT = "Stop"
PRETOOL_EVENT = "PreToolUse"

# The hooks `wfctl hook` can run. These names are an interface: they are what a
# consumer's settings.json invokes, so renaming one breaks every settings file
# already pointing at it. Beside `HOOK_COMMAND` rather than beside the sub-app
# that answers them, because the installed command and the name it dispatches
# on are the same fact, and 1200 lines apart they drift.
_USER_PROMPT = "user-prompt"
_WORKTREE_GUARD = "worktree-guard"
_SESSION_RESTART = "session-restart"
_AUTO_CONTINUE = "auto-continue"

HOOK_COMMAND = f"{install.MANAGED_PREFIX}{_USER_PROMPT}"
# `|| true`, unlike the `UserPromptSubmit` entry above: the events differ in
# what a non-zero exit means. On `Stop` it *blocks the stop*, so a wfctl that
# cannot run this — one older than the settings file, or uninstalled from PATH
# without `uninstall-skills` — would turn a usage banner into a loop at the end
# of every turn instead of a no-op. This hook also types into the pane, so a
# loop it caused would be one it could also feed. It exits 0 on every path of
# its own; this covers the wfctl that cannot run.
RESTART_HOOK_COMMAND = (
    f"{install.MANAGED_PREFIX}{_SESSION_RESTART} 2>/dev/null || true"
)
# `|| true` for the restart hook's reason: a wfctl too old to know the
# subcommand would otherwise block every stop with its usage banner.
AUTO_CONTINUE_HOOK_COMMAND = (
    f"{install.MANAGED_PREFIX}{_AUTO_CONTINUE} 2>/dev/null || true"
)
# No `|| true` here, unlike `Stop`. A non-zero exit on `PreToolUse` is the guard
# refusing the call, which is the entire feature; swallowing it would install a
# hook that reports and never blocks.
GUARD_HOOK_COMMAND = f"{install.MANAGED_PREFIX}{_WORKTREE_GUARD}"

# `(event, command)` for every hook this wfctl installs. One table rather than
# constants because three separate places have to agree on it: the merge, the
# uninstall record it writes, and `doctor`'s freshness check. `PreToolUse` is
# the cross-worktree guard, and the only one of the three that blocks rather
# than reports.
#
# Pairs rather than an event-keyed map because an event can carry more than one
# wfctl feature, and a row is identified by its event and subcommand together
# (`a-managed-hook-is-owned-by-its-subcommand`) — `Stop` held a second one, the
# reply-shape checker, until it was retired for costing more than it returned
# (#476; `a-rule-is-expressed-as-a-check`'s response-style instance reverted).
MANAGED_HOOKS: tuple[tuple[str, str], ...] = (
    (SETTINGS_EVENT, HOOK_COMMAND),
    (STOP_EVENT, RESTART_HOOK_COMMAND),
    (STOP_EVENT, AUTO_CONTINUE_HOOK_COMMAND),
    (PRETOOL_EVENT, GUARD_HOOK_COMMAND),
)
# The hooks only Claude Code gets. The auto-continue block is Claude Code's
# output format, and nobody has checked how Bob Shell reads a Stop hook's
# output, so one that read it differently could loop (research R6 for #1009).
_CLAUDE_ONLY_HOOKS = frozenset({_AUTO_CONTINUE})


def _shipped_subcommands(event: str) -> set[str]:
    """The subcommands this wfctl installs on `event` — what a prune keeps."""
    return {
        install.subcommand_of(command) or ""
        for e, command in MANAGED_HOOKS
        if e == event
    }


BOB_SETTINGS_PATH = ".bob/settings.json"

# The group matcher an event needs, per agent, for the events that have one.
# Its own map rather than widening `MANAGED_HOOKS`' entries to a triple: every
# call site reads them as event and command, and a third field there would touch
# all of them to serve the one event that has a matcher. `.get` returning None
# is what tells `merge_hook` to leave a group's matcher alone.
_HOOK_MATCHERS: dict[str, dict[str, str]] = {
    "claude": {PRETOOL_EVENT: "Bash"},
    "bob": {PRETOOL_EVENT: "^(execute_command|run_shell_command)$"},
}


def _hook_matcher(rel_or_agent: str, event: str) -> str | None:
    """The group matcher `event` needs for `rel_or_agent`, or None if matcher-less."""
    agent_key = "bob" if rel_or_agent in ("bob", BOB_SETTINGS_PATH) else "claude"
    return _HOOK_MATCHERS.get(agent_key, {}).get(event)

# The blunt companion to the guard, and the first entry wfctl installs that
# cannot say whose it is. `MANAGED_PREFIX` has no equivalent here: the agent
# matches a deny rule by exact text, so any marker changes what it denies.
# Ownership moves to the manifest — see
# `docs/architecture/the-manifest-owns-what-carries-no-marker.md`.
#
# It exists because the guard reads the command as text and a relative path
# carries no worktree root, so `cd ../sibling` is invisible to it. `cd` is not an
# allowlisted read verb, so denying the verb closes the case the guard cannot see.
DENY_RULE = "Bash(cd:*)"

# Claude Code asks the person before it runs a command matching an ask rule, in
# every permission mode, auto mode and `bypassPermissions` included. These
# put that prompt in front of the agent turning auto-approve on, which wfctl
# itself can't tell apart from a person doing it
# (`auto-approve-grant-asks-first`). One per form, because the matcher reads
# the command as typed: this repo runs wfctl as `uv run wfctl`, and wfctl's own
# remedy lines print `uv run --project <dir> wfctl`, so an agent copies that.
#
# The `--project` form ends in `on*`, not `on:*`. When a rule ends in `:*`,
# Claude Code reads any other `*` in it literally, and warns at every session
# start. 0.31.0 shipped the rule as `on:*`, so it matched no command with a
# real `--project` path (#859). Claude Code's docs don't say whether a trailing
# `*` after a word also matches nothing, so the bare command keeps its own rule.
ASK_RULES = (
    "Bash(wfctl auto-approve on:*)",
    "Bash(uv run wfctl auto-approve on:*)",
    "Bash(uv run --project * wfctl auto-approve on*)",
    "Bash(uv run --project * wfctl auto-approve on)",
)


class _ManagedRule(NamedTuple):
    """One permission rule wfctl installs, and what losing it costs.

    `kind` is the settings list it goes in, `deny` or `ask`. `cost` is the line
    `doctor` prints under a rule that's gone, so each rule explains itself
    rather than every rule borrowing the `cd` rule's reason.
    """

    path: str
    rule: str
    kind: str
    cost: str

# What `doctor` says a missing entry costs. Per subcommand, because each loses
# something different and "the managed hook is gone" names none of them — and
# two wfctl features sharing one event, as `Stop` did until #476, would lose
# different things.
_HOOK_GONE = {
    _USER_PROMPT: "is gone — the skills it re-anchors decay again mid-session",
    _SESSION_RESTART: "is gone — a full window is compacted or cleared with no handoff written first",
    _AUTO_CONTINUE: "is gone — an unattended run stops between steps until someone asks",
    _WORKTREE_GUARD: "is gone — nothing stops a Bash call reaching into a sibling worktree",
}
# `_merge_hooks` indexes this by subcommand for every hook it adds or updates;
# a fourth managed hook added without a matching line here would turn the
# settings question into a KeyError instead of a list.
assert {install.subcommand_of(command) or "" for _, command in MANAGED_HOOKS} == set(_HOOK_GONE)
# The settings question prints a hook's cost on a line of its own, where "is
# gone" has no hook name before it to read after, so it trims this prefix.
_HOOK_GONE_PREFIX = "is gone — "
# The reason printed under a hook install updates in place.
_HOOK_OUTDATED = "the hook is there, but differs from the one this wfctl ships"
# The reason printed under every entry install removes from a settings file.
_NO_LONGER_SHIPPED = "wfctl no longer ships this"

_BACKUP_DIR = ".wf-skills-backup"
# Where the vendored `threat-model` skill writes its per-stage checkpoints, in
# the working directory. wfctl doesn't install the folder, so no install record
# adds the ignore entry, and install-skills adds it beside the manifest's.
_THREAT_MODEL_STATE_DIR = ".threat-model-state/"


def _free_backup_path(backup: Path) -> Path:
    """The first of `backup`, `backup.2`, `backup.3`, ... that nothing occupies.

    A path is backed up again when the manifest has lost its record of an
    earlier install while that install's backups are still on disk. The earlier
    copy may be the only original left, so it is never overwritten, and the
    new copy goes beside it under the next free number.
    """
    n = 1
    candidate = backup
    while os.path.lexists(candidate):
        n += 1
        candidate = backup.with_name(f"{backup.name}.{n}")
    return candidate


# Every version of each GitHub backend file wfctl ever committed at
# `wfctl/agents/trackers/`, as git blob ids, which is the only place install ever
# copied them from. The retirement step deletes a recorded copy whose bytes match
# one of these and backs up any other as the repository's edit. The manifest kept
# no hash of what wfctl wrote, and three of the files changed in the release that
# moved them, so comparing against the current copy would back up wfctl's own
# stale files on every upgrade. The set never grows, since nothing copies these
# files any more. A test rebuilds it from `git log` and fails if a version is
# missing (`docs/architecture/design/266-github-copies-retired.md`).
_GITHUB_SHIPPED_BLOBS: dict[str, frozenset[str]] = {
    "github.json": frozenset({
        "10f1c45ad3a359e5079a366802cd079e86b4f123",
        "13fba131717e7e4d75b2a2cd6dcd62101cc894fb",
        "2c956fee40a2222fb135fb53411837efbf751e3c",
        "2d476816408fc3a726fada68e8ab23b1960f8304",
        "34d60ced5a0101e8df13dd51b53a6f46c1f55d35",
        "4d88272110d474f0bd5f2a64bc013be5b3a5e27a",
        "4f90950aeeda26fde734a23769ce2f38e39ca26e",
        "6b2e3b1e0a68985c607e7a833ffb03ca57543f81",
        "6d53ffc0f047499365a8f8fd673ecbabbb89da78",
        "8bf56dfc9ab23ae593e855f8182f931d98818c71",
        "9fa54afd89257fd46fa7f82d89140dfd5a59a88d",
        "c557c306e0bca6b8046d30cc84337b64758107d6",
        "d4e1ab5e44b60f6429e71cd35e6e58691f6e4221",
        "e8f149beb002cbef4dc68c4da2ef6c03f2fbb8a6",
    }),
    "github-board.sh": frozenset({
        "29eb8c8347d5e0d6669969dc073632654d2ac832",
        "30613c49dfd47b2967d5649e49d765207a6ab9bb",
        "3587cc3daae9ee95c2aef6c9c0baec31582a20b6",
        "3cb598e31bb11d9a538bdd9ff956e8a2a0de509e",
        "59898cd48672865b5eb12fb833316021d5ed9bdb",
    }),
    "github-issue-create.sh": frozenset({
        "9d73a9efa7a668136892c03f8aeab7615102e88e",
        "e7ed369e8262b0af560d2dc7c35bb594249cccbc",
    }),
    "github-issue-state.sh": frozenset({
        "4f88f6e46616623cbb4ad0605eb30680c24973a9",
        "e44438bef5b91c4dd07a7cd5ff94f9f11ae120e1",
    }),
    "github-issue-parent.sh": frozenset({
        "c09fc186f568ed5b3a3687c949683763d241e551",
    }),
    "github-change-branch.sh": frozenset({
        "4b645852e365151e5c5b499ba64300e719d8dabc",
        "dc1286119dcfef5c7cad18f57a20c9b40d721fca",
    }),
    "github-issue-search.sh": frozenset({
        "2075034fa36fb5c524d91b9b415cd3da45a2817a",
        "742e13d6fd4cee1fed1d410fb79e43f9f4e8e523",
        "c885139d310b06c34c6e84a02dd19217c5c0bb56",
        "db99de89c1745192f20231d0e56b8ec895c20194",
        "e33cebdeecd499a4044b164b2202d6ed3e1c18b3",
    }),
}

# The files an older `--tracker github` copied into `.agents/trackers/`. Nothing
# copies them now, since the backend runs from the `tracker` package, so the
# names remain only for the retirement step, which removes the copies an older
# install recorded.
_GITHUB_TRACKER_FILES = tuple(_GITHUB_SHIPPED_BLOBS)


_BASE_LAYER = "base"
# `tracker` and `spec_root` are bare strings, not installed layers — they hold
# the repo's tracker choice and its spec root alongside the layer entries, and
# must be skipped by anything iterating them: `_layer_keys` feeds callers that
# do `manifest[key].get("items", [])`, which raises AttributeError on a string.
# `base` IS a layer (it has items and a content hash, so `doctor` checks it for
# drift), it is just not an *agent* — see _agent_keys.
# `_NON_LAYER_KEYS` names the known scalars. A manifest written by another
# version can carry one it doesn't list, so `_layer_keys` also skips any
# non-dict value: a layer entry is always a dict.
_NON_LAYER_KEYS = frozenset({"tracker", "spec_root", "spec_root_asked"})


def _layer_keys(manifest: dict) -> list[str]:
    """Manifest keys that name an installed layer, base included."""
    return [k for k in manifest if k not in _NON_LAYER_KEYS and isinstance(manifest[k], dict)]


def _runner(repo_root: Path) -> str:
    """How a printed remedy starts the wfctl running now; see `install.runner`."""
    return install.runner(install.read(), repo_root)


def _agent_flag(layer: str) -> str:
    """The `--agent` a repair command needs to reach this layer, or nothing.

    The base layer is what `install-skills` writes with no flag, so naming it
    would print an agent that `_AGENT_TARGETS` does not have. Every other layer
    is only rewritten when it is asked for by name.
    """
    return "" if layer == _BASE_LAYER else f" --agent {layer}"


def _recorded_path(repo_root: Path, rel: str) -> Path | None:
    """Join a manifest-recorded path onto the repo, refusing one that escapes it.

    Every path wfctl writes is recorded as `dest.relative_to(repo_root)`, so a
    rejection here means a hand-edited or corrupted manifest rather than anything
    wfctl produced. It is checked because it guards a delete: `Path` joining
    silently discards the left operand when the right is absolute, so a single
    bad row would have `remove` reach outside the project entirely.

    Lexical rather than resolved. Resolving would follow a symlinked install path
    through to its target, which is the one thing removal must not do — see
    `_remove_recorded`.
    """
    path = Path(rel)
    if path.is_absolute() or ".." in path.parts:
        return None
    return repo_root / rel


def _below_a_link(repo_root: Path, path: Path) -> bool:
    """Whether a recorded path sits under a symlinked directory inside the repo.

    Linking `.specify/scripts/bash` in from a main checkout is the layout
    `_remove_recorded` protects. Recording the scripts one file per entry puts the
    link above the recorded paths, so `unlink` on `bash/common.sh` follows it and
    deletes the file in the checkout the link points at. The link itself is not
    named by any entry, so the files below it are left for whoever owns the target.
    """
    return _link_above(repo_root, path) is not None


def _link_above(repo_root: Path, path: Path) -> Path | None:
    """The outermost symlinked directory between the repo and a path, if any.

    Separate from `_below_a_link` so a warning can name the link a user has
    to look at, rather than the file below it.
    """
    return next(
        (
            parent for parent in reversed(path.parents)
            if repo_root in parent.parents and parent.is_symlink()
        ),
        None,
    )

def _unsafe_backup(repo_root: Path, backup_rel: object) -> str | None:
    """Why a recorded backup may not be moved back into place, or None.

    A repository can commit a manifest, so the `backup` it names is checked
    before anything moves it. Every backup wfctl makes is under the backup
    folder, so one anywhere else would move a file of the repository's own over
    an installed path. A symlinked folder on the way takes a file from outside
    the repository and deletes it there. Every restore asks this, so the three
    of them refuse the same records. A value that isn't a path, or a path with
    no first folder such as `.`, is refused the same way rather than raising
    partway through an unattended install. So is the backup folder itself,
    which would move every backup in it onto one installed path.
    """
    if not isinstance(backup_rel, str) or len(Path(backup_rel).parts) < 2:
        return f"its recorded backup {backup_rel!r} is not a path in {_BACKUP_DIR}"
    backup = _recorded_path(repo_root, backup_rel)
    if backup is None or Path(backup_rel).parts[0] != _BACKUP_DIR:
        return f"its recorded backup {backup_rel} is outside {_BACKUP_DIR}"
    link = _link_above(repo_root, backup)
    if link is not None:
        return f"{link.relative_to(repo_root)} is a symlink"
    return None


def _remove_recorded(path: Path) -> None:
    """Remove a path wfctl recorded, whatever kind it turns out to be.

    `is_dir()` follows a symlink and `shutil.rmtree` refuses one, so the obvious
    directory-or-file branch does not merely mis-handle a linked path — it raises
    partway through and takes the whole command down with it. Linking installed
    paths in from a main checkout is a real layout: #38's evidence found twelve
    worktrees doing exactly that.

    The link is what the record names, so the link is what goes; whatever it
    points at belongs to whoever made it and is never wfctl's to delete. Tested
    before `is_file`/`is_dir` because both follow the link, and before any
    `exists()` check because a dangling link is invisible to it and still ours to
    clear.
    """
    import shutil

    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _git_blob_id(data: bytes) -> str:
    """The id git gives a file with these bytes, without asking git."""
    import hashlib

    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _retire_github_copies(
    repo_root: Path, prior: list[dict],
) -> tuple[list[dict], list[dict], int, int]:
    """Remove the GitHub backend copies an older install recorded in `prior`.

    Returns `(rest, keep, removed, backed_up)`. `rest` is every item this step
    doesn't handle, for the orphan diff. `keep` is what goes back on record: a
    `retired` item for each edited copy it backed up, every `retired` item
    already there, and any item it left alone. `removed` counts the paths it
    deleted, backed up, or unlinked, and `backed_up` the edited copies among
    them.

    It runs on every install, with or without `--prune`, because these paths
    have one fate. The orphan diff would delete an edited copy with no backup
    under `--prune` and mark every copy `orphaned` without it
    (`docs/architecture/design/266-github-copies-retired.md`).
    """
    import shutil

    from rich.markup import escape

    rest: list[dict] = []
    keep: list[dict] = []
    removed = backed_up = 0
    for item in prior:
        rel = item["path"]
        folder, _, name = rel.rpartition("/")
        if folder != _TRACKER_DIR or name not in _GITHUB_TRACKER_FILES:
            rest.append(item)
            continue
        # The record of a backup this step made on an earlier run. Nothing at
        # its path is wfctl's, so it's carried as it is, only for uninstall.
        if item.get("retired"):
            keep.append(item)
            continue
        path = repo_root / rel
        shipped = (
            path.is_file() and not path.is_symlink()
            and _git_blob_id(path.read_bytes()) in _GITHUB_SHIPPED_BLOBS.get(name, ())
        )
        # A folder at a recorded path isn't wfctl's, since wfctl recorded a
        # file there, so it is backed up like an edited copy.
        edited = os.path.lexists(path) and not path.is_symlink() and not shipped

        # The copy's own path and its new backup are checked here, and the
        # earlier backup by `_unsafe_backup`. A move through a symlinked folder
        # takes a file out of the repository, or brings one in and deletes it
        # where it was. The backup folder is checked only for an edited copy,
        # the one move that goes into it.
        earlier_rel = item.get("backup")
        reason = _unsafe_backup(repo_root, earlier_rel) if earlier_rel else None
        earlier = _recorded_path(repo_root, earlier_rel) if earlier_rel and reason is None else None
        if reason is None:
            link = _link_above(repo_root, path)
            if link is None and edited:
                link = _link_above(repo_root, repo_root / _BACKUP_DIR / rel)
            if link is not None:
                reason = f"{link.relative_to(repo_root)} is a symlink"
        if reason is not None:
            # Kept on record without `orphaned`, so the next install tries
            # again and `doctor` doesn't report it as dropped.
            console.print(
                f"[yellow]⚠[/yellow] {escape(reason)}, so {escape(rel)} was left alone",
                soft_wrap=True,
            )
            keep.append({k: v for k, v in item.items() if k != "orphaned"})
            continue

        new_backup: Path | None = None
        if os.path.lexists(path):
            if edited:
                new_backup = _free_backup_path(repo_root / _BACKUP_DIR / rel)
                new_backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(new_backup))
                backed_up += 1
            elif path.is_symlink():
                _remove_recorded(path)
            else:
                path.unlink()
            removed += 1

        # The repository's own file from before an older install wrote over
        # this path. Dropping the item without putting it back would leave it in
        # the backup folder with nothing that restores it, the same reason
        # `--prune` restores one. It goes back even when the copy was already
        # missing, since the path is empty either way.
        if earlier is not None and earlier.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(earlier), str(path))

        if new_backup is not None:
            keep.append({
                "path": rel,
                "backup": str(new_backup.relative_to(repo_root)),
                "retired": True,
            })
    return rest, keep, removed, backed_up


def _recorded_items(manifest: dict) -> list[dict]:
    """Every `items` entry across every layer, flattened.

    Both callers want the same traversal and neither wants the layer it came
    from: `install-skills` keys them by path for backup bookkeeping, `doctor`
    keeps only the paths. Written out twice, the two drift the moment an entry
    grows a field or a layer needs filtering.
    """
    return [i for key in _layer_keys(manifest) for i in manifest[key].get("items", [])]


def _agent_keys(manifest: dict) -> list[str]:
    """Manifest keys that name an agent with paths of its own.

    Layers minus the base, minus any agent that installs nothing. `none`
    writes no entry now, but a manifest from before the layer split can
    still carry a `none` key — and treating that as a chosen agent seeds a
    literal `agent: none` into the committed .workmux.yaml.
    """
    return [
        k
        for k in _layer_keys(manifest)
        if k != _BASE_LAYER and _AGENT_TARGETS.get(k)
    ]


def _restore_hint(layers: Iterable[str]) -> str:
    """The uninstall command(s) that actually restore a set of backups.

    Backups belong to the layer that took them, not to whatever `--agent` was
    asked for: a bare install backs up under `base`, and `--agent none` — the
    obvious guess — matches no entry and silently does nothing.
    """
    names = sorted(set(layers))
    return " and ".join(f"`wfctl uninstall-skills --agent {n}`" for n in names)


# The skills Claude discovers natively, declared here rather than marked in each
# SKILL.md. A file-level mark cannot cover a vendored skill — the next upstream
# pull drops whatever we added — and it put authority over a layer's contents in
# the files instead of the installer that owns them (`layer-model`).
#
# A name here also suppresses `<name>.md` from the *mirroring layer's* command
# directory — see `_mirror_supersedes_wrapper`. The wrapper still ships, and
# every other layer still gets it.
_MIRRORED_SKILLS = frozenset({
    # Not a skill: upstream's helper script, which `threat-model` runs by the
    # path `python3 .claude/skills/_lib/checkpoint.py`. The mirror copies any
    # directory it's given, so the entry puts the script where that path points.
    # `tests/test_claude_skill_paths.py` fails when a shipped file names a
    # `.claude/skills/` path this set doesn't mirror.
    "_lib",
    # Same case as `software-design-decisions` below, and it earns the entry for
    # `start-session`'s reason rather than #124's. The level-2 gate names this
    # skill by path, and an agent that read that pointer and reached for
    # `Skill(architecture-design)` is refused without membership. Mirroring does
    # not make a refused route work; it removes the fork, so the outcome stops
    # depending on which way the agent reached.
    #
    # #373 shipped it a wrapper and that ground is untouched: the wrapper is
    # suppressed on precisely the layer this entry is about, so what it bought is
    # the `.agents/` copy, which is not a discovery path. A reader weighing this
    # entry reads the fork, not the wrapper's existence.
    #
    # It does not reach an agent mid-implementation, and must not be defended on
    # that: the skill's `description` scopes both its triggers to level 2, and
    # `speckit.implement`'s ceiling grants none of the commands its Authority
    # section needs.
    #
    # #150 held it out because level 2 could not route here and the current-state
    # view did not exist. #149 built the view and the gate now names the skill,
    # so both grounds expired — neither was overruled, and removing this entry
    # does not restore them.
    "architecture-design",
    "architecture-decisions",
    # `pattern-selection`'s case at two levels rather than one:
    # `design-levels` names this skill by path at level 3 and again at level 4,
    # and an agent that read either pointer and reached for `Skill(clean-code)`
    # is refused without membership. The mirror does not make a refused route
    # work — it removes the fork, so the outcome stops depending on which way
    # the agent reached.
    #
    # Defended on reaching an agent mid-implementation, like
    # `pattern-selection` below and unlike `architecture-design`'s, so
    # `speckit.implement`'s ceiling has to
    # grant what its Authority section names. It grants `Read`, `Glob` and
    # `Bash(wfctl arch context*)`, which is all of it; nothing widens here. The
    # git reads the after-implementation pass needs are that wrapper's own
    # grant, pinned by `test_implement_allows_the_commands_the_refactor_pass_needs`.
    "clean-code",
    "design-levels",
    # `worktree-handoff`'s route line and the "Not for" lines in the design skills
    # name this skill by path, and an agent that read one of those pointers and
    # reached for `Skill(design-passes)` is refused without membership. It ships
    # no command wrapper on purpose, so this entry is the only way to reach it by
    # name. The mirror removes the fork between the two routes.
    "design-passes",
    "fanning-out-code-review",
    # `speckit-orchestrate`'s case, below, for the brainstorm step's last
    # hand-off. `speckit-brainstorm` says "invoke the `idea-refine` skill" once
    # the design is approved, and `brainstorming` hands its design to the same
    # name. Without this entry the only thing answering to that name on the
    # Claude layer is the wrapper, and its `disable-model-invocation` refuses
    # the agent, so an unattended run stops with the design approved and no
    # `design.md` written (#829).
    #
    # The rule against mirroring step skills (#398) doesn't reach it.
    # `idea-refine` isn't a step skill, and the agent reaches it from inside
    # `speckit-brainstorm`, after the brainstorm wrapper has run. Its own
    # wrapper is a pointer with no grant, so suppressing it drops nothing.
    #
    # Its description can now start it in any session, on phrases such as
    # "ideate" or "stress-test my plan", where before only a person typing
    # `/idea-refine` could. Accepted: outside brainstorm's unattended mode the
    # skill asks before it saves `design.md`, so a stray start costs a
    # conversation and writes nothing.
    "idea-refine",
    # `architecture-design`'s case, and the second method at the same gate:
    # `design-levels` level 2 names this skill by path beside that one, and an
    # agent that read the pointer and reached for `Skill(model-the-domain)` is
    # refused without membership. The mirror removes the fork; it does not make
    # a refused route work.
    #
    # It does not reach an agent mid-implementation, and must not be defended on
    # that: the skill's `description` scopes it to level 2, and defending it on
    # implementation reach would oblige `speckit.implement`'s ceiling to grant
    # what its Authority section names — a widening nobody asked for. Evidence
    # found during implementation reopens level 2 through `design-levels`; it
    # does not bring this skill into the implement step.
    "model-the-domain",
    # Removing this entry restores #124 rather than trimming a list: the skill
    # still ships and still installs, its wrapper un-suppresses on the same run,
    # and the only remaining way to reach it is a human typing that wrapper —
    # which is the failure it was written for. Nothing else in the tree says the
    # skill has to be discoverable.
    "opening-a-change",
    # Fires *during* implementation, which is what makes the mirror necessary
    # rather than convenient. `clean-code` above and `python-package-layout`
    # below do too.
    # `software-design-decisions` below is reachable by an agent reading
    # `design-levels` as text; this one fires at the moment a mechanism is
    # picked, and no agent is reading a skill at that moment. `design-levels` §4 names it by path so the pointer exists,
    # and this entry is what makes the pointer resolvable — the pair is #150's
    # fix applied one level down. One entry covers every language since #416,
    # because the language references ride inside the skill's own directory.
    #
    # Unlike `architecture-design`, it *is* defended on reaching an agent
    # mid-implementation, so `speckit.implement`'s ceiling has to grant the two
    # commands its Authority section names. It does.
    "pattern-selection",
    # `pattern-selection`'s case, above, for the package around the
    # module: it fires when an implementer creates a package or changes its
    # exports, a moment nobody types a command, and `design-levels` §4 and
    # `design-passes` step 5 name it by path. Its Authority section names
    # `wfctl arch context` and `wfctl arch-root`, both already in
    # `speckit.implement`'s ceiling, so nothing widens.
    "python-package-layout",
    # Its description triggers on feedback arriving or a check failing, which
    # nobody types a command for. Its count is `wfctl corrections`, and
    # `speckit.implement`'s ceiling grants it, along with the two commands
    # that recover the history it needs (`git fetch --unshallow` and `git
    # remote set-head origin --auto`), `git interpret-trailers --parse` to
    # check a commit's trailers, `wfctl state-dir` for the handoff, and `git
    # hash-object` for a plan's identity. All of them read, or write only
    # local refs.
    "resolving-engineering-findings",
    # Its description triggers on a structural choice just settled in
    # conversation — a moment nobody types a command, the same reason
    # `fanning-out-code-review` is here (#124). So a typed route is not what
    # this entry buys and #373's wrapper does not supply it: without membership
    # the skill waits for an agent already reading `design-levels` as text,
    # which is the shape of #198 one hop down the pointer chain that issue was
    # filed to build.
    "software-design-decisions",
    # No pipeline step's skill is in this set. An agent reaches a step through
    # the dotted wrapper `EXECUTE_COMMAND` names, which carries no
    # `disable-model-invocation` for that reason. A mirror would let the agent
    # skip the wrapper, and the wrapper holds wfctl's additions to a derived
    # skill, such as `speckit.analyze.md`'s scan file and `plan` and `tasks`
    # reading the design records. The step would then report done without them
    # (#398). `speckit-brainstorm` was mirrored from #361, when the step
    # wrappers still carried that flag. #473 removed the flag, so the mirror only
    # listed the step a second time, and #698 took it out.
    #
    # The step skills' shared exit. Every one of them, or its wrapper, ends
    # "invoke `speckit-orchestrate`", and that is a skill name: its wrapper is
    # `speckit.orchestrate`, a dot away, so without this entry the lookup finds
    # nothing and an unattended run stops at the boundary between two steps with
    # the first one's work done (#473). It is wfctl's own skill, not derived, so
    # unlike the step skills nothing of wfctl's is carried only on its wrapper,
    # and skipping that wrapper loses nothing.
    #
    # The wrapper's `allowed-tools:` is copied onto the SKILL.md, so a
    # model-initiated turn may now spend it too. It is `wfctl status`, `wfctl
    # resume` and `gh pr list`: two reads and the one write that records the
    # advance, which is the whole of what a step's last instruction asks for. A
    # grant narrower than the wrapper's would leave the two entrances
    # disagreeing about what the same workflow may do.
    #
    # Its description can now fire it with no step just finished, and each run
    # records a pass through `wfctl resume`. `wfctl-counts-the-passes` cannot
    # tell such a run from a step that re-entered and changed nothing, so one
    # stray invocation brings a stall a pass closer. Accepted: the description
    # names the moment after a step completes, and a stall only ever stops the
    # loop for a person, which is the failure it is there to report.
    "speckit-orchestrate",
    # The one gate `speckit-orchestrate` opens with names `/start-session` as
    # its remedy, and the flag on that wrapper governs the Skill tool rather
    # than the filesystem: an agent reaching for `Skill(start-session)` is
    # refused, an agent that reads the wrapper's body follows its pointer and
    # runs the workflow whole. Both happened on 2026-09-06 (#204). Mirroring
    # does not make a refused route work — it removes the fork, so the outcome
    # stops depending on which way the agent reached.
    #
    # Its `allowed-tools:` sits on the SKILL.md rather than the wrapper, because
    # suppression drops the wrapper whole for Claude — the mirror replaces it
    # outright, taking any grant the wrapper carried with it. On a skill the
    # same grant reaches a model-initiated invocation, `Bash(wfctl
    # install-skills*)` included — sanctioned by the Safety section of this
    # repo's AGENTS.md, which already has `/start-session` refreshing a stale
    # mirror unattended.
    "start-session",
    # The `threat-baseline` pass routes to `/threat-baseline`. Upstream's
    # `threat-model` is deliberately absent: its `allowed-tools` grants
    # `Bash(git:*)` and `Bash(gh api:*)`, which Claude Code honors only on a
    # skill it discovers, and those approve a push or a GitHub write while the
    # skill reads untrusted commit text. `threat-baseline` reads upstream's
    # files from `.agents/skills/threat-model/` instead, where a grant is inert.
    # Narrowing a vendored skill's grants instead of dropping them is #854.
    "threat-baseline",
    "worktree-handoff",
})


# The destination the mirror below owns — shared with Claude Code itself, with
# its plugins, and with whatever the user keeps there. Named here, beside the
# mirror, because the abandoned-entry scan has to look in this directory and a
# root produced inline is a root nothing else can ask about. The alternative was
# widening the extras hook to return its root alongside the path; that grows a
# contract to serve its single implementation.
_CLAUDE_NATIVE_SKILL_ROOT = ".claude/skills"


def _claude_native_skill_mirror(
    repo_root: Path, item: Path
) -> tuple[str, Path, Path] | None:
    """Claude extra: a skill under .agents/skills named in `_MIRRORED_SKILLS` also
    mirrors to .claude/skills/<name> (Claude's native discovery path), on top of
    the .agents/skills reference copy every agent gets. None if it doesn't apply."""
    if not item.is_dir() or item.name not in _MIRRORED_SKILLS:
        return None
    dest = repo_root / _CLAUDE_NATIVE_SKILL_ROOT / item.name
    return str(dest.relative_to(repo_root)), dest, item


# Per-agent hook for extra mirrors beyond the plain (src, dst) copy in
# _AGENT_TARGETS, keyed the same way — dispatch by agent, not by growing
# `if agent == "..."` branches. Called once per item under .agents/skills;
# returning None means "nothing extra for this item".
#
# ponytail: a table with one entry, kept as a table. The ceiling is one entry,
# and what pays for it is `_mirror_supersedes_wrapper`, which asks whether this
# agent got a mirror by testing membership here rather than by naming claude —
# the one thing an inlined call would take away. Collapse it to a direct call if
# a second agent never needs a mirror.
_AGENT_SKILL_EXTRAS = {
    "claude": _claude_native_skill_mirror,
}


def _mirror_supersedes_wrapper(layer: str, agent: str, src_rel: str, item: Path) -> bool:
    """Whether this agent's own command layer should skip `item`, because the
    mirror already put the same name on its native discovery path.

    `layer` is a parameter rather than a caller-side guard because the per-layer
    scope below is the entire correctness argument, and a contract stated in a
    docstring while enforced at one call site is a contract the next call site
    does not get.

    Both files claim one `/name`. Claude Code documents the skill as winning that
    tie; a session on 2026-09-04 got the wrapper instead, and its
    `disable-model-invocation` refused the Skill tool for the very skill the
    wrapper points at — while another session the same day, same machine, got the
    skill and ran it (#170). Which one wins is not wfctl's to set, so the fix is
    to stop shipping the tie into the layer that has both.

    Suppressed per layer, never from the bundle, and that distinction is the
    whole correctness of this function. The wrapper is one file whose body is
    "read the sibling skill", and the base layer's `.agents/commands/` still
    installs it for every agent. `wfctl check config` reads that directory to
    decide whether a declared pass's command is installed (`_is_installed`), so
    deleting the wrapper from the bundle would report a pass naming `/design-levels`
    as uninstalled in every repo. Deleting it was first rejected for bob, which
    had no mirror; bob no longer installs commands at all (#552).

    Keyed on `_AGENT_SKILL_EXTRAS` rather than on `agent == "claude"`, because
    what makes a wrapper redundant is that this agent got the mirror, not its
    name. An agent added to that table later inherits the suppression with it.
    """
    return (
        layer == agent
        and src_rel == "agents/commands"
        and agent in _AGENT_SKILL_EXTRAS
        and item.stem in _MIRRORED_SKILLS
    )


def _layered_targets(agent: str) -> list[tuple[str, str, str, str]]:
    """Every (layer, kind, source, destination) an install for `agent` copies.

    Base first, then the agent's own layer, then the repo-level runtime. An agent
    install is additive — it never replaces the base — and the runtime is
    agent-independent, so it belongs to base too. Shared by `install-skills` and by
    `doctor`'s dropped-path check, so what doctor calls shipped is read from the
    list the installer walks and not from a second copy of it.
    """
    return [
        *((_BASE_LAYER, _kind_of(s), s, d) for s, d in _BASE_TARGETS),
        *((agent, _kind_of(s), s, d) for s, d in _AGENT_TARGETS.get(agent, [])),
        *((_BASE_LAYER, "runtime", s, d) for s, d in _RUNTIME_TARGETS),
    ]


def _plan_source(
    repo_root: Path, layer: str, agent: str, src_rel: str, dst_rel: str, src: Path
) -> list[tuple[str, str, str, Path, Path]]:
    """What one source directory contributes to an install for `agent`, as
    `(layer, kind, rel_dest, dest, item)` rows.

    The decisions the filesystem does not record live here: a wrapper the agent's
    mirror supersedes is left out, and a mirrored skill adds a second row under the
    agent's native path. `doctor` asks this function whether a recorded path would
    still be written, because the bundle holding the source file says nothing about
    either rule, and neither is covered by the bundle hash.
    """
    rows: list[tuple[str, str, str, Path, Path]] = []
    for item in src.iterdir():
        if _mirror_supersedes_wrapper(layer, agent, src_rel, item):
            continue
        dest = repo_root / dst_rel / item.name
        rows.append(
            (layer, _kind_of(src_rel, item), str(dest.relative_to(repo_root)), dest, item)
        )
        if src_rel == "agents/skills":
            extra_fn = _AGENT_SKILL_EXTRAS.get(agent)
            extra = extra_fn(repo_root, item) if extra_fn else None
            if extra:
                # An extra mirror is the agent's own, even though its source is
                # a base-layer path.
                extra_rel, extra_dest, extra_item = extra
                rows.append((agent, "skill", extra_rel, extra_dest, extra_item))
    return rows


_TRACKER_DIR = ".agents/trackers"


def _planned_dirs() -> set[str]:
    """Every directory an install plan writes directly into, the Claude skill
    mirror included, which no `_AGENT_TARGETS` pair produces."""
    return {
        _CLAUDE_NATIVE_SKILL_ROOT,
        *(dst for agent in _AGENT_TARGETS for _, _, _, dst in _layered_targets(agent)),
    }


def _installer_destinations(repo_root: Path, manifest: dict) -> dict[str, set[str]]:
    """Per recorded layer, the paths an install run today would write, read from
    the installer's own planning and not from the bundle's file listing.

    One plan per recorded agent plus one for base alone, since a layer's rows
    depend on which agent the run names (the mirror and its suppression rule are
    per agent). No tracker file is among them, since install copies none.
    """
    bundle_root = install.BUNDLE_ROOT
    agents = [k for k in _layer_keys(manifest) if k != _BASE_LAYER and k in _AGENT_TARGETS]
    out: dict[str, set[str]] = {}
    for agent in ("none", *agents):
        for layer, _kind, src_rel, dst_rel in _layered_targets(agent):
            src = bundle_root / src_rel
            if not src.is_dir():
                continue
            for row_layer, _k, rel_dest, _dest, _item in _plan_source(
                repo_root, layer, agent, src_rel, dst_rel, src
            ):
                out.setdefault(row_layer, set()).add(rel_dest)
    return out


def _read_settings(path: Path) -> tuple[dict | None, str | None]:
    """Parse a consumer-owned settings file. `(settings, problem)`.

    `settings` and `problem` are mutually exclusive.

    A missing file is `({}, None)` — not an error, and the case the acceptance
    criterion calls out: a consumer who has never written one gets a valid file
    created underneath their install.

    A file that exists and cannot be parsed is a refusal, never a fresh `{}`.
    Defaulting there would let one stray comma cost the consumer every permission
    and hook they had, which is the exact damage this whole mode exists to avoid.

    Decoded as `utf-8-sig` so a leading BOM is consumed rather than reported: an
    editor that writes one is not a broken file, but it made the merge refuse
    every time and named no way out of it.
    """
    if not path.exists():
        return {}, None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, str(exc)
    return _parse_settings(raw)


def _parse_settings(raw: bytes) -> tuple[dict | None, str | None]:
    """Parse a settings file's bytes. `(settings, problem)`, as `_read_settings`."""
    try:
        settings = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, str(exc)
    if not isinstance(settings, dict):
        return None, "top level is not an object"
    return settings, None


def _write_settings(path: Path, settings: dict) -> None:
    """Write a consumer-owned settings file back, disturbing it as little as
    a JSON round-trip allows.

    Rewriting parsed JSON reflows the file — key order and array layout are gone
    the moment it round-trips, and no amount of care here brings them back short
    of a format-preserving parser, which is a runtime dependency for one file.
    Indent is Claude Code's own two spaces; sniffing the consumer's width bought
    half a guarantee at the cost of threading the source text through every
    caller, while key order went anyway.

    `ensure_ascii=False` because this file is committed and read by a person:
    escaping every accented character in a path they typed is churn in the diff,
    not safety. `write_atomic` with the text already serialised, only for the
    trailing newline every other text file in their repo ends with.

    Resolved first, because `os.replace` installs a fresh inode: onto a symlink
    it swaps the consumer's link for a regular file and leaves the file they
    actually read untouched. `write_atomic` carries the mode over itself,
    before the replace, so a mode failure leaves the file unchanged.
    """
    from wfctl.core import write_atomic

    write_atomic(
        path.resolve(), json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    )


class _SettingsChange(NamedTuple):
    """One edit a pass made to a settings copy, as the user is asked about it.

    `why` is never empty: the user is deciding whether to let wfctl change a
    file they own, and an entry with no reason gives them nothing to decide on.
    """

    sign: str  # "+" added, "~" updated, "-" removed
    kind: str  # "hook", "ask rule", "deny rule", or "tool approval"
    entry: str
    why: str


@dataclass
class _SettingsCopy:
    """One settings file, read once and edited in memory by every pass.

    The passes edit `settings` and append to `changes`, and only
    `_save_settings` writes the file (`design/settings-changes-ask-once.md`).
    That is what lets install ask once per file instead of once per entry.

    `parsed` is false for a file read as `{}` because it held nothing but
    whitespace. Such a file is still asked about, but a rule missing from it
    isn't one the user removed, so `_rule_removed` reads it as not parsed.
    """

    rel: str
    existed: bool
    settings: dict | None
    problem: str | None
    read_bytes: bytes | None
    parsed: bool
    changes: list[_SettingsChange] = field(default_factory=list)


def _load_settings(repo_root: Path, rel: str) -> _SettingsCopy:
    """Read `rel` into a copy the passes can edit.

    `existed` counts a symlink whose target is missing, for the reason
    `_merge_hooks` gives: the link is the user's, and writing through it is a
    change to a file they placed, not a new file wfctl creates.
    """
    path = repo_root / rel
    existed = path.exists() or path.is_symlink()
    if not path.exists():
        return _SettingsCopy(rel, existed, {}, None, None, False)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return _SettingsCopy(rel, existed, None, str(exc), None, False)
    if not raw.strip():
        return _SettingsCopy(rel, existed, {}, None, raw, False)
    settings, problem = _parse_settings(raw)
    return _SettingsCopy(rel, existed, settings, problem, raw, settings is not None)


def _rule_removed(
    repo_root: Path, copy: _SettingsCopy, receipts: list[dict], rule: str, kind: str
) -> bool:
    """Whether the user removed a managed rule wfctl has a receipt for.

    One test for the install refusal, the install merge, and `doctor`, so the
    three can't disagree about which rules the user took out. A receipt with
    `added` false counts too: wfctl recorded the rule as the user's, and the
    user is as entitled to delete that one.

    A file that isn't there, or one `_parse_settings` didn't parse, is not a
    removal. A fresh clone has every receipt from a committed manifest and no
    settings file yet, and refusing it would stop the install `post_create`
    runs with nobody watching.
    """
    return (
        bool(receipts)
        and (repo_root / copy.rel).exists()
        and copy.parsed
        and copy.settings is not None
        and not install.permission_present(copy.settings, rule, kind)
    )


def _merge_hooks(
    repo_root: Path, agent: str, prior: dict[tuple[str, str, str], dict],
    copies: dict[str, _SettingsCopy],
) -> tuple[list[dict], list[str]]:
    """Install `agent`'s managed hooks into `copies`. `(records, problems)`.

    `records` is what the manifest stores so uninstall can find these entries
    again; it is recorded even when nothing changed, because an entry already
    correct is still one wfctl owns and must remove on the way out.

    Records a change only when `merge_hook` or `prune_unshipped` reports one,
    so a re-install that changes nothing leaves the copy unchanged and
    `_save_settings` never opens the file. A rewrite reflows the user's file,
    so it is reflowed once, on the install that first adds the entry.
    """
    records: list[dict] = []
    problems: list[str] = []
    targets = (
        [(SETTINGS_PATH, e, c) for e, c in MANAGED_HOOKS]
        if agent == "claude"
        else [
            (BOB_SETTINGS_PATH, e, c) for e, c in MANAGED_HOOKS
            if install.subcommand_of(c) not in _CLAUDE_ONLY_HOOKS
        ]
        if agent == "bob"
        else []
    )
    # `or is_symlink`, because `exists()` follows the link: a symlink whose
    # target does not exist yet read as "nothing here", and wfctl recorded a
    # file it had created. Uninstall deletes what it created — which would be
    # the consumer's symlink, not the settings inside it.
    #
    # Per file, not per target, and taken from any prior record for that file
    # before the disk is consulted. `created` answers "did wfctl bring this file
    # into existence", which is a fact about the file; two events share one, and
    # uninstall unlinks only when the record that empties the file says `created`.
    # Sampling it per target gets that record wrong twice — within one pass, where
    # the second event sees the file the first just made, and across an upgrade,
    # where a repo installed when wfctl managed one event records `created: False`
    # on the second. Either way uninstall leaves an empty `{}` behind.
    created = {
        rel: next(
            # `.get`, not `[...]`: the manifest is on disk, gitignored and
            # hand-editable, and an install that raises on a record missing a key
            # is a crash where the honest answer is "then wfctl did not create
            # this file". False is also the safe side of the guess — it costs an
            # empty `{}` left behind, where True costs a consumer's file.
            (p.get("created", False) for (path_, *_), p in prior.items() if path_ == rel),
            not copies[rel].existed,
        )
        for rel, _, _ in targets
    }
    for rel, event, command in targets:
        copy = copies[rel]
        subcommand = install.subcommand_of(command) or ""
        # A pass that cannot finish must still hand back the record it was given.
        # The manifest layer is rewritten whole on every install, so a record not
        # re-emitted here is not stale — it is gone, and with it wfctl's claim on
        # an entry still sitting in the consumer's file for uninstall to remove.
        keep = prior.get((rel, event, subcommand))
        # No problem line: the file's parse error is the save step's to report,
        # once, rather than once per pass and entry.
        if copy.settings is None:
            records.extend([keep] if keep else [])
            continue
        settings = copy.settings
        before = install.managed_command(settings, event, subcommand)
        # A hook scoped to the wrong tool never fires, so it loses what a
        # missing one does, and the question gives it the same cost line.
        firing = before is not None and install.managed_matcher(
            settings, event, subcommand
        ) == _hook_matcher(rel, event)
        shipped = _shipped_subcommands(event)
        stale = [
            install.managed_command(settings, event, s) or f"{install.MANAGED_PREFIX}{s}"
            for s in install.managed_subcommands(settings, event)
            if s not in shipped
        ]
        try:
            changed = install.merge_hook(
                settings, event, command, _hook_matcher(rel, event)
            )
            # After the merge, so a renamed subcommand's successor is already in
            # the file when its predecessor leaves — the order that never has the
            # event running neither.
            pruned = install.prune_unshipped(settings, event, shipped)
        except ValueError as exc:
            problems.append(f"{rel}: {exc}")
            records.extend([keep] if keep else [])
            continue
        if changed:
            # A hook that doesn't fire gets the cost line `doctor` prints after
            # the hook's name, minus the "is gone — " that only reads right
            # there. One that still fires loses nothing while it waits.
            why = (
                _HOOK_OUTDATED
                if firing
                else _HOOK_GONE[subcommand].removeprefix(_HOOK_GONE_PREFIX)
            )
            copy.changes.append(_SettingsChange(
                "+" if before is None else "~", "hook", f"{event} {command}", why
            ))
        if pruned:
            copy.changes.extend(
                _SettingsChange("-", "hook", f"{event} {old}", _NO_LONGER_SHIPPED)
                for old in dict.fromkeys(stale)
            )
        # `created` is what lets uninstall leave no trace: a file wfctl brought
        # into existence and then emptied is deleted, while one the consumer
        # already had keeps whatever else is in it. Derived above, per file.
        records.append(
            {"path": rel, "event": event, "command": command,
             "created": created[rel]}
        )
    return records, problems


def _managed_permissions(agent: str) -> list[_ManagedRule]:
    """Every permission rule `agent` manages, with its list and its cost.

    Claude-only for the same reason the hooks are: `permissions` is Claude Code's
    schema, and the base layer is agent-agnostic. A list rather than a constant
    because install, uninstall and `doctor` all have to agree on the set, and a
    second copy of it is the drift this collapses.
    """
    if agent != "claude":
        return []
    ask_cost = "without it, the agent can turn auto-approve on without Claude Code asking you"
    return [
        _ManagedRule(
            SETTINGS_PATH, DENY_RULE, "deny",
            "the guard reads a command as text, so `cd ../sibling` is invisible "
            "to it without this",
        ),
        *(_ManagedRule(SETTINGS_PATH, rule, "ask", ask_cost) for rule in ASK_RULES),
        *_prompted_rules(),
    ]


def _prompted_rules() -> list[_ManagedRule]:
    """One `ask` rule per spelling in `PROMPTED`, so Claude Code asks the user
    before the agent runs a command only a person may agree to.

    Built from the table rather than written out, because the worktree guard
    lets through exactly the spellings the table lists, and a rule missing
    for one of them would leave the agent refused with no prompt to answer
    (`design/prompted-spellings-one-table.md`).
    """
    from wfctl.evidence import PROMPTED

    return [
        _ManagedRule(
            SETTINGS_PATH, f"Bash({entry.text}:*)", "ask",
            f"without it, the guard refuses wfctl {entry.command} from the agent, "
            "since Claude Code wouldn't ask you first",
        )
        for entry in PROMPTED
    ]


def _receipt_kind(record: dict) -> str:
    """The list a receipt's rule went into. A receipt with none is `deny`.

    Every receipt written before #407 has no `kind`, and the only rule wfctl
    managed then was the deny rule. Reading a missing kind as anything else
    would have every existing install report its `cd` rule gone.
    """
    kind = record.get("kind")
    return kind if kind in ("deny", "ask") else "deny"


# What the refusal and uninstall call a related rule, by the list it sits in.
_KIND_VERB = {"deny": "denies", "ask": "asks for"}


def _permission_drift(
    repo_root: Path, agent: str, manifest: dict
) -> tuple[str, str, list[str], bool, str] | None:
    """The first managed rule a receipt claims and the file no longer carries.

    `(path, rule, related, added, kind)`, where `related` is whatever else in the
    rule's own list matches the same command — usually the edited form of the rule, and empty
    when the rule was simply deleted — and `added` is the receipt's own answer to
    who put the rule there.

    `added` does not decide whether to stop: a receipt is wfctl's record that it
    looked at this entry, and the repo is equally entitled to delete a rule wfctl
    installed and one it merely noticed. It decides what the refusal may *say*.
    Telling someone who wrote the rule themselves that wfctl installed it is
    precisely the claim `added` exists to deny.

    None when there is nothing to stop for, which includes every case wfctl
    cannot be sure about. A file it cannot parse is one of those: drift is not
    established by failing to read, and install already reports that file as
    one it can't read and lets the rest of the install land. Refusing on it instead
    would hold the whole skills tree hostage to a stray comma.
    """
    copies: dict[str, _SettingsCopy] = {}
    for rel, rule, kind, _ in _managed_permissions(agent):
        # No receipt is not drift. wfctl has never looked at this entry, so the
        # install adds it and records what it found — the ordinary path.
        receipts = [
            record
            for layer in _layer_keys(manifest)
            for record in manifest[layer].get("permissions", [])
            if record.get("path") == rel and record.get("rule") == rule
        ]
        if not receipts:
            continue
        if rel not in copies:
            copies[rel] = _load_settings(repo_root, rel)
        copy = copies[rel]
        if not _rule_removed(repo_root, copy, receipts, rule, kind):
            continue
        assert copy.settings is not None  # `_rule_removed` is false without one
        return (
            rel,
            rule,
            install.related_rules(copy.settings, rule, kind),
            bool(receipts[0].get("added", False)),
            kind,
        )
    return None


def _merge_permissions(
    repo_root: Path, agent: str, prior: dict[tuple[str, str], dict],
    own: list[dict], copies: dict[str, _SettingsCopy], *, force: bool = False,
) -> tuple[list[dict], list[str]]:
    """Install `agent`'s managed permission rules into `copies`, and retire the
    ones it no longer ships. `(records, problems)`.

    The retire pass runs over `own`, the receipts in `agent`'s own manifest
    entry.

    A rule the user removed is skipped unless `force` is set. Install never
    reaches this without `force` when one is removed, since
    `_permission_drift` refuses first, but `doctor` does. The skip is what
    keeps a removed rule out of the pending changes `doctor` lists.

    Shaped after `_merge_hooks` and reached the same way, but kept beside it
    rather than folded into it: that loop is over `(path, event, command)`
    targets, and an entry with no event rides in only as a special case of a
    tuple it does not fit.
    """
    records: list[dict] = []
    problems: list[str] = []
    for managed in _managed_permissions(agent):
        rel, rule, kind, cost = managed
        copy = copies[rel]
        keep = prior.get((rel, rule))
        if copy.settings is None:
            records.extend([keep] if keep else [])
            continue
        if not force and _rule_removed(repo_root, copy, [keep] if keep else [], rule, kind):
            records.extend([keep] if keep else [])
            continue
        try:
            added = install.merge_permission(copy.settings, rule, kind)
        except ValueError as exc:
            problems.append(f"{rel}: {exc}")
            records.extend([keep] if keep else [])
            continue
        if added:
            copy.changes.append(_SettingsChange("+", f"{kind} rule", rule, cost))
        records.append({
            "path": rel,
            "rule": rule,
            "kind": kind,
            # `added or the prior answer`, never re-observed from the file: after
            # the first install the rule is present whoever put it there, so
            # asking again answers a different question. The `added` half is what
            # makes `--force` honest — a run that re-asserted the rule did add it.
            "added": added or bool(keep and keep.get("added", False)),
        })
    records.extend(_retire_permissions(repo_root, agent, own, copies))
    return records, problems


def _retire_permissions(
    repo_root: Path, agent: str, own: list[dict], copies: dict[str, _SettingsCopy]
) -> list[dict]:
    """Remove the rules an earlier install added that this wfctl no longer ships.

    Returns the receipts to carry forward because their file couldn't be read,
    so the next install tries again. A removed rule's receipt is dropped; if
    the user then declines the change, install writes the prior receipts for
    the whole file back.

    Without this, a rule wfctl renames stays in the file under its old text,
    and its receipt is dropped with the rest of the old manifest entry, so no
    later uninstall or `doctor` run finds it. The test is the one uninstall
    applies: remove the rule only when its receipt says wfctl added it.

    `own` is the receipts in `agent`'s own manifest entry, never every layer's.
    Only `claude` ships permission rules, so to any other agent every Claude
    rule looks unshipped, and `install-skills --agent codex` would strip them.

    The receipt's path has to be one wfctl ships rules into, spelled as wfctl
    records it, and not a symlink. The manifest can be committed or
    hand-edited, and this runs unattended from `post_create` and
    `/start-session`. Without the check, a receipt naming the user's own
    `~/.claude/settings.json` would have that install delete a rule the user
    wrote there, and `./.claude/settings.json` would remove a shipped rule
    the same run had just written. A receipt that fails the check is
    dropped, since wfctl never wrote it.
    """
    managed = _managed_permissions(agent)
    shipped = {(m.path, m.rule) for m in managed}
    paths = {m.path for m in managed}
    kept: list[dict] = []
    for record in own:
        if not _receipt_names_rule(record):
            continue
        rel, rule = record["path"], record["rule"]
        if (rel, rule) in shipped or not record.get("added", False):
            continue
        if rel not in paths:
            continue
        kind = _receipt_kind(record)
        path = repo_root / rel
        if path.is_symlink() or _below_a_link(repo_root, path):
            continue
        copy = copies[rel]
        # No problem line when the file can't be read. The save step names it
        # once, and the kept receipt has `doctor` report the rule until a later
        # install removes it.
        if copy.settings is None:
            kept.append(record)
            continue
        if install.remove_permission(copy.settings, rule, kind):
            copy.changes.append(
                _SettingsChange("-", f"{kind} rule", rule, _NO_LONGER_SHIPPED)
            )
    return kept


def _touched_created(entry: dict, touched: set[str]) -> set[str]:
    """Of the settings files this uninstall changed, those wfctl brought into
    existence — the only ones it may delete rather than leave empty.

    Read from the hook records, which are the ones that carry `created`. A
    permission record does not: the flag answers "did wfctl create this file",
    which is one fact per file, and recording it twice invites the two copies to
    disagree after an upgrade that added an entry to a file already there.
    """
    created = {r["path"] for r in entry.get("merged", []) if r.get("created")}
    return touched & created


def _unmerge_permissions(
    repo_root: Path, records: Iterable[dict]
) -> tuple[set[str], list[tuple[str, str, list[str], str]], list[str]]:
    """Remove the managed rules `records` describes.

    `(files changed, declined, problems)`. A `declined` entry is
    `(path, rule, related, kind)` — a rule wfctl installed whose text no longer
    matches, left in place because a project that edited it meant to.

    Returns the changed files as a set, not a count. Both this and `_unmerge_hooks`
    touch `.claude/settings.json`, and a caller that added their counts would
    report two files where there is one.
    """
    changed: set[str] = set()
    declined: list[tuple[str, str, list[str], str]] = []
    problems: list[str] = []
    for record in records:
        rel, rule = record.get("path"), record.get("rule")
        kind = _receipt_kind(record)
        # The manifest is gitignored and hand-editable, and `added` is already
        # read with `.get` for that reason. A record missing the fields naming
        # what to remove says nothing about the consumer's file, and raising
        # there fails an uninstall over wfctl's own bookkeeping.
        if not rel or not rule:
            continue
        if not record.get("added", False):
            # Recorded as theirs at install time. wfctl never owned it, so
            # uninstall has nothing to remove and nothing to report — including
            # about a file it cannot parse, which is why this precedes the read.
            continue
        path = repo_root / rel
        if not path.exists():
            continue
        settings, problem = _read_settings(path)
        if settings is None:
            problems.append(f"{rel}: {problem}")
            continue
        if not install.remove_permission(settings, rule, kind):
            related = install.related_rules(settings, rule, kind)
            # Nothing of wfctl's is in the file and nothing resembling it either,
            # so there is nothing to have declined. FR-020 is about a rule left in
            # place because it was edited; saying "left in place" about a rule
            # someone deleted is false twice over, and `doctor` already reports
            # the absence.
            if related:
                declined.append((rel, rule, related, kind))
            continue
        _write_settings(path, settings)
        changed.add(rel)
    return changed, declined, problems


def _unmerge_bob_tool_allows(
    repo_root: Path, records: Iterable[dict], copies: dict[str, _SettingsCopy]
) -> tuple[set[str], list[dict], list[str]]:
    """Remove the `tools.allowed` entries an older wfctl merged into Bob Shell's
    settings, from `copies`. `(files changed, kept, left alone)`.

    A recorded path with no copy yet is loaded into `copies`, so the caller
    saves it with the rest. Install asks before saving it, and uninstall
    saves it directly (FR-012).

    Shaped after `_unmerge_permissions`, minus `declined`: nothing here has a
    "related" form to show for one, so a changed entry is simply not reported
    as removed.

    `kept` holds the receipts for a file that would not parse. Install writes
    them back to the manifest, so the next run tries again once the file is
    fixed. Without them the entries would stay in the file with nothing left
    to say they were wfctl's, and from then on they would read as the user's.
    The parse error is the caller's to report, from the copy, once per file.

    `left alone` holds one message per recorded path that was not touched: one
    that leaves the repo, and one that is a symlink or sits below one. Writing
    through a link edits the file it points at, which can be the user's global
    settings or another checkout's. Install runs this unattended from
    `/start-session`, which is why a hand-edited or committed manifest must not
    be able to aim it at a JSON file elsewhere on disk. The receipt is dropped
    rather than kept, since a retry would reach the same file.

    wfctl never records a path outside the repo, so nothing it added is there.
    A link is different: an older wfctl wrote through it, so its entries may
    still be in the target once the receipts are gone. The message names them,
    because it is the last place anything says they were wfctl's.
    """
    changed: set[str] = set()
    kept: list[dict] = []
    outside: list[str] = []
    linked: dict[str, list[str]] = {}
    for record in records:
        rel, entry = record.get("path"), record.get("entry")
        if not rel or not entry:
            continue
        if not record.get("added", False):
            continue
        path = _recorded_path(repo_root, rel)
        if path is None:
            if rel not in outside:
                outside.append(rel)
            continue
        if path.is_symlink() or _below_a_link(repo_root, path):
            linked.setdefault(rel, []).append(entry)
            continue
        if not path.exists():
            continue
        # Keyed on the normalized path: `./.bob/settings.json` and
        # `.bob/settings.json` are one file, and two copies of it would each
        # save over the other's removal.
        key = path.relative_to(repo_root).as_posix()
        if key not in copies:
            copies[key] = _load_settings(repo_root, key)
        copy = copies[key]
        if copy.settings is None:
            kept.append(record)
            continue
        if not install.remove_tool_allow(copy.settings, entry):
            continue
        copy.changes.append(
            _SettingsChange("-", "tool approval", entry, _NO_LONGER_SHIPPED)
        )
        changed.add(key)
    left_alone = [
        f"{rel} is recorded as a path outside this repo — left alone"
        for rel in outside
    ] + [
        f"{rel} is a symlink or below one — left alone. The file it points at may "
        "still hold these tool approvals an older wfctl added, and wfctl no longer "
        f"tracks them: {', '.join(entries)}"
        for rel, entries in linked.items()
    ]
    return changed, kept, left_alone


def _settings_paths(agent: str) -> list[str]:
    """The settings files `agent`'s passes edit. Empty for an agent with none."""
    return {"claude": [SETTINGS_PATH], "bob": [BOB_SETTINGS_PATH]}.get(agent, [])


class _PassResult(NamedTuple):
    """What the four settings passes hand back, beside the changes in the copies."""

    merged: list[dict]
    permissions: list[dict]
    tools_kept: list[dict]
    problems: list[tuple[str, str]]  # (problem, what it cost), one per pass failure
    left_alone: list[str]
    tools_removed: set[str]


def _prior_receipts(
    manifest: dict,
) -> tuple[dict[tuple[str, str, str], dict], dict[tuple[str, str], dict]]:
    """Every layer's hook and permission receipts, keyed as the passes look them up.

    Hooks are keyed by path, event, and subcommand: two features on one event
    are two records, and a key on the event alone would hand each the other's.

    A receipt missing a key is skipped rather than raised on. A hand-edited
    manifest shouldn't stop `doctor`, and the passes skip the same receipt.
    """
    prior_merged = {
        (m["path"], m["event"], install.subcommand_of(m.get("command") or "") or ""): m
        for key in _layer_keys(manifest)
        for m in manifest[key].get("merged", [])
        if m.get("path") and m.get("event")
    }
    prior_permissions = {
        (r["path"], r["rule"]): r
        for key in _layer_keys(manifest)
        for r in manifest[key].get("permissions", [])
        if _receipt_names_rule(r)
    }
    return prior_merged, prior_permissions


def _receipt_names_rule(record: dict) -> bool:
    """Whether a permission receipt's `path` and `rule` are non-empty strings.

    Both become a dict key, and a hand-edited receipt holding a list there
    raised `TypeError` while the key was hashed, which stopped `doctor`
    before the checks after it.
    """
    path, rule = record.get("path"), record.get("rule")
    return isinstance(path, str) and isinstance(rule, str) and bool(path and rule)


def _run_settings_passes(
    repo_root: Path, agent: str, manifest: dict, copies: dict[str, _SettingsCopy],
    *, force: bool,
) -> _PassResult:
    """Run the hooks, ask rules, retire, and Bob Shell passes over `copies`, in
    that order, and save nothing.

    Install and `doctor` both call this, so the changes `doctor` lists as
    pending are the ones install would ask about.
    """
    prior_merged, prior_permissions = _prior_receipts(manifest)
    own = manifest.get(agent, {})
    merged, hook_problems = _merge_hooks(repo_root, agent, prior_merged, copies)
    permissions, perm_problems = _merge_permissions(
        repo_root, agent, prior_permissions, own.get("permissions", []), copies,
        force=force,
    )
    # An older wfctl merged a starter allow-list into `.bob/settings.json`,
    # which Bob Shell 2.0.6 never reads approvals from. Removed on the next
    # install of the layer that recorded them, because the layer's manifest
    # entry is replaced afterwards and the receipts saying which entries were
    # wfctl's would go with it. This can go once no bob install still carries
    # `tools` receipts.
    tools_removed, tools_kept, left_alone = _unmerge_bob_tool_allows(
        repo_root, own.get("tools", []), copies
    )
    # Two sentences rather than one, because the passes fail independently: a
    # malformed `hooks` key stops one while the other still edits the file.
    problems = [(p, "the managed hook was not added or updated") for p in hook_problems] + [
        (p, "the managed permission rule was not added") for p in perm_problems
    ]
    return _PassResult(merged, permissions, tools_kept, problems, left_alone, tools_removed)


def _print_settings_changes(copy: _SettingsCopy, heading: str) -> None:
    """Print a copy's changes under `heading`, in the settings question's layout.

    Every `entry` and `why` is escaped, because a removed entry's text comes
    from manifest receipts a person can edit, and rich would read a bracket in
    one as markup.
    """
    from rich.markup import escape

    console.print(heading, soft_wrap=True)
    width = max(len(c.kind) for c in copy.changes)
    indent = " " * (width + 6)
    for change in copy.changes:
        console.print(
            f"  {change.sign} {escape(change.kind.ljust(width))}  {escape(change.entry)}",
            soft_wrap=True,
        )
        console.print(f"{indent}{escape(change.why)}", soft_wrap=True)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _save_settings(
    repo_root: Path, copies: dict[str, _SettingsCopy], *, ask: bool
) -> dict[str, str]:
    """Save each changed copy, asking first for a file that already exists.

    Returns each changed file's outcome: `created`, `saved`, `declined`,
    `skipped`, or `failed`. A copy with no changes, or one that didn't parse,
    gets none.

    The user decides whether a settings file they have changes, so an
    existing file is saved only after a yes at a terminal
    (`settings-edit-asks-first.md`). `ask` is whether a terminal is attached,
    never `--yes`: the agent passes `--yes` itself, so it can't stand for the
    user's answer.
    """
    from rich.markup import escape

    outcomes: dict[str, str] = {}
    for rel, copy in copies.items():
        if not copy.changes or copy.settings is None:
            continue
        path = repo_root / rel
        if not copy.existed:
            # Checked again because the passes and the skill copy ran since the
            # load. A file that appeared meanwhile is someone's, and creating
            # ours would replace it with no question asked.
            if path.exists() or path.is_symlink():
                console.print(
                    f"[yellow]⚠[/yellow] {escape(rel)} appeared while install ran, "
                    "so wfctl didn't save over it.",
                    soft_wrap=True,
                )
                outcomes[rel] = "failed"
                continue
            outcomes[rel] = "created" if _write_copy(path, copy) else "failed"
            continue
        if not ask:
            outcomes[rel] = "skipped"
            continue
        _print_settings_changes(copy, f"{escape(rel)} needs these changes:")
        try:
            yes = typer.confirm("Apply them?", default=False)
        except (typer.Abort, EOFError, KeyboardInterrupt):
            # Declined rather than raised. The skills are copied by now, and the
            # manifest write after this step is what records them.
            console.print()
            yes = False
        if not yes:
            outcomes[rel] = "declined"
            continue
        # The user may have edited the file while the question waited, through
        # Claude Code's `/permissions` for one. Saving the older copy over it
        # would discard their edit.
        try:
            current = path.read_bytes() if path.exists() else None
        except OSError:
            current = None
        if current != copy.read_bytes:
            console.print(
                f"[yellow]⚠[/yellow] {escape(rel)} changed while the question was "
                "open, so wfctl didn't save over it.",
                soft_wrap=True,
            )
            outcomes[rel] = "failed"
            continue
        outcomes[rel] = "saved" if _write_copy(path, copy) else "failed"
    return outcomes


def _write_copy(path: Path, copy: _SettingsCopy) -> bool:
    """Write `copy` to `path`. False, with the error printed, when it can't."""
    from rich.markup import escape

    assert copy.settings is not None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_settings(path, copy.settings)
    except OSError as exc:
        console.print(f"[yellow]⚠[/yellow] {escape(copy.rel)}: {escape(str(exc))}", soft_wrap=True)
        return False
    return True


def _report_settings_outcomes(
    copies: dict[str, _SettingsCopy], outcomes: dict[str, str], command: str
) -> None:
    """Say what happened to each changed settings file.

    A created file wasn't asked about, so its change list prints here, which
    keeps each entry's reason, the `cd` deny rule's included, in front of the
    user. A file left unchanged names the command that applies its changes.
    """
    from rich.markup import escape

    for rel, outcome in outcomes.items():
        copy = copies[rel]
        n = _count(len(copy.changes), "change")
        if outcome == "created":
            console.print()
            _print_settings_changes(copy, f"{escape(rel)} needs these changes:")
            console.print(f"[green]✓[/green] {escape(rel)} created ({n})", soft_wrap=True)
        elif outcome == "saved":
            console.print(f"[green]✓[/green] {escape(rel)} updated ({n})", soft_wrap=True)
        elif outcome == "failed":
            # The user may have said yes already, so the line doesn't ask
            # for it. The reason printed when the save stopped.
            console.print(
                f"[yellow]⚠[/yellow] {escape(rel)} left unchanged: {n} not saved.\n"
                f"  Run in your terminal: {escape(command)}",
                soft_wrap=True,
            )
        else:
            verb = "needs" if len(copy.changes) == 1 else "need"
            console.print(
                f"[yellow]⚠[/yellow] {escape(rel)} left unchanged: {n} {verb} your yes.\n"
                f"  Run in your terminal: {escape(command)}",
                soft_wrap=True,
            )


def _unmerge_hooks(
    repo_root: Path, records: Iterable[dict]
) -> tuple[set[str], list[str]]:
    """Remove the managed hooks `records` describes. `(files changed, problems)`.

    The files are a set rather than a count because the permission pass returns
    one too, and the summary counts files across both. Adding two counts reports
    two files where `.claude/settings.json` is the only one either touched.

    A file that has gone needs no action — uninstall's job is to leave nothing of
    wfctl's behind, and there is nothing there. A file that has stopped *parsing*
    is different: one stray comma still leaves wfctl's entry sitting in it, and
    the record naming it is deleted moments later. Reported rather than raised,
    so a broken settings file cannot block the rest of the uninstall.
    """
    changed: set[str] = set()
    problems: list[str] = []
    for record in records:
        path = repo_root / record["path"]
        if not path.exists():
            continue
        settings, problem = _read_settings(path)
        if settings is None:
            problems.append(f"{record['path']}: {problem}")
            continue
        if not install.remove_hooks(settings, record["event"]):
            continue
        # Writes even when the result is `{}`. Whether a file wfctl created and
        # has now emptied should be deleted is one question about the file, and
        # the permission pass removes entries from the same one — a pass that
        # answered it alone would either unlink out from under the other or, as
        # here first, leave an empty `{}` because the entries it could not see
        # were still in the file when it looked. The caller asks once, after both.
        _write_settings(path, settings)
        # By file, not by record — `_merge_hooks` counts `written` the same way
        # and for the same reason: two managed events share one settings file,
        # and the summary this feeds says "settings file(s)".
        changed.add(record["path"])
    return changed, problems


def _kind_of(src_rel: str, item: Path | None = None) -> str:
    """What an item is, for the install summary — 'skill', 'command', 'runtime'.

    Derived from the source directory, so a new target picks up a sensible label
    without a second lookup table to keep in sync.

    A skill is a directory. `agents/skills` also holds `NOTICES.md`, which has to
    sit beside the skills it covers to reach an installed project at all — and
    counting it as one made a bare install report 34 skills over 33 directories
    (#216). It counts as a `notice` rather than falling through to `runtime`,
    which is the specify tree's label and would have moved the miscount rather
    than fixed it. What is installed does not change; only the line that counts it.
    """
    label = {"skills": "skill", "commands": "command"}.get(src_rel.rsplit("/", 1)[-1], "runtime")
    if label == "skill" and item is not None and not item.is_dir():
        return "notice"
    return label


def _format_summary(summary: dict[str, dict[str, int]]) -> list[str]:
    """Render per-layer, per-kind counts — one line per layer that installed
    something.

    A single total would read as a skill count when it is mostly the same skills
    counted once per layer plus runtime files. Layers and kinds with nothing in
    them are omitted rather than shown as `0`.
    """
    # 'runtime' and 'tracker' are mass nouns here — "8 runtimes" reads as eight
    # separate runtimes rather than eight files of one.
    countable = {"skill", "command"}
    width = max((len(layer) for layer in summary), default=0)
    lines = []
    for layer, kinds in summary.items():
        parts = [
            f"{n} {kind}{'s' if n != 1 and kind in countable else ''}"
            for kind, n in kinds.items()
            if n
        ]
        if parts:
            lines.append(f"  {layer.ljust(width)}  {' · '.join(parts)}")
    return lines


# What `.gitignore` reads as syntax rather than as characters in a name. A
# directory containing any of them cannot be named by a literal pattern: git
# takes `trees[1]/` as the character class `[1]`, so it ignores `trees1/` and
# leaves the real `trees[1]/` tracked — the exact failure of writing a rule that
# matches nothing, arrived at through the pattern language instead of through
# the path.
#
# Escaping them instead was the alternative. Rejected: it is another encoder in
# a change whose defects have all been encoders, and it would still leave the
# leading `!` and `#` cases, which are position-dependent rather than
# character-dependent.
_GITIGNORE_METACHARACTERS = "*?[]\\"


def _ignore_pattern(value: str) -> str | None:
    """The `.gitignore` line that ignores `value`, or None when there is none.

    Deciding and writing are one step here, and that is the point. They were two
    before — a predicate that said "no syntax in this" and a caller that wrote
    `f"{value}/"` — and every spelling git treats differently from a path
    library fell through the gap between them. `./wt` passed the check and then
    matched nothing, because gitignore compares patterns literally and
    normalises none of them: no `.` segments collapsed, no doubled separators
    folded. `wt//x` and `wt/./x` are the same hole. A canonical form computed
    once, used both to judge and to write, has no gap to fall through.

    Two ways a value has no pattern. It can name somewhere the file cannot
    reach: workmux documents `worktree_dir` as taking an absolute path, `~`, or
    a `{project}` token it expands itself, and none survives — `~/x/` matches
    nothing, a leading `/` is re-anchored to the repo root and silently means a
    different directory, and gitignore has no brace expansion. `spec-root`
    already refuses an absolute path one screen up for the same reason. `..`
    leaves the checkout, and unlike `.` it cannot be folded away without
    resolving against the filesystem.

    Or it can be a name the pattern language reads as a pattern: the
    metacharacters above, plus `!` and `#`, which are syntax only in the first
    column, plus a trailing space, which git strips unless it is escaped. Those
    are judged against the canonical form rather than the input, since that is
    the string that would actually be written.
    """
    if value.startswith(("/", "~")) or "{" in value:
        return None

    # `.` segments and empty ones (a doubled or trailing separator) carry no
    # meaning in a path and none in a pattern either — git simply fails to match
    # rather than folding them, so they are folded here.
    parts = [seg for seg in value.split("/") if seg not in ("", ".")]
    if not parts or ".." in parts:
        return None

    pattern = "/".join(parts)
    if (
        pattern.startswith(("!", "#"))
        or pattern != pattern.rstrip()
        or any(c in pattern for c in _GITIGNORE_METACHARACTERS)
    ):
        return None
    return f"{pattern}/"


def _ensure_gitignored(repo_root: Path, line: str) -> bool:
    """Ignore `line` via .gitignore unless git already ignores it.

    Coverage is git's own verdict, so a broader pattern already matching the path
    suppresses the write — a literal comparison cannot see that, and enumerating
    every path under an existing `.agents/` is what #11 was.

    Returns whether it wrote. `spec-root` announces the edit, since `.gitignore`
    is tracked and `repo_root` may not be where the user is standing;
    `install-skills` counts the Falses to report how many it skipped. A path
    below a symlinked directory also returns False, with no pattern behind it.
    """
    import subprocess as sp

    # Git never tracks a path through a symlinked directory, so a line for one
    # cannot affect it. `check-ignore` exits 128 for such a path, the same code it
    # uses outside a repo, so the exit code cannot tell the two apart and the
    # check has to be made on disk. Without it, every install in a worktree that
    # links `.specify/scripts/bash` in appends the same lines again (#574).
    if _below_a_link(repo_root, repo_root / line):
        return False

    # ponytail: one process per path, ~7ms each (~600ms per install) against a
    # ~15s clone. Batch via `check-ignore --stdin` over gitignore_targets if #1
    # lands and the clone stops dominating.
    #
    # Every argument below is load-bearing; each has a test that fails without it.
    #   --no-index  a tracked path reports "not ignored" even when a pattern
    #               matches, so we would write a line that cannot affect it
    #   --          a leading dash otherwise parses as an option (`-Z` exits 129)
    #   capture_output  git writes `fatal:` to stderr outside a repo
    #
    # Non-zero means "not covered", which is also the safe fallback: when the
    # check cannot run at all, write the line.
    if sp.run(
        ["git", "check-ignore", "-q", "--no-index", "--", line],
        cwd=repo_root,
        capture_output=True,
    ).returncode == 0:
        return False

    gi = repo_root / ".gitignore"
    text = gi.read_text() if gi.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    gi.write_text(text + f"{line}\n")
    return True


def _interactive() -> bool:
    """Is there a human to prompt? Seam so tests can exercise both paths."""
    return sys.stdin.isatty()


def _security_findings_unset(repo_root: Path) -> bool:
    """Has this repository never answered the security findings question?

    A file that won't parse counts as answered, since the answer couldn't be
    written there anyway.
    """
    path = repo_root / "wfctl.json"
    if not path.exists():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and _SECURITY_FINDINGS_KEY not in data


def _with_security_findings(text: str, value: bool) -> tuple[str | None, str | None]:
    """`text` with the setting written in, or why it can't be.

    An edit to the text rather than `json.dumps`, because a repository's
    `wfctl.json` is often formatted by hand, and a rewrite would change every
    line and hide the one that matters in the diff. A key already holding a
    boolean has its value replaced. A missing key goes before the closing
    brace, indented like the file's first key.
    """
    key = _SECURITY_FINDINGS_KEY
    literal = "true" if value else "false"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"it isn't valid JSON ({e.msg} at line {e.lineno})"
    if not isinstance(data, dict):
        return None, "its top level isn't an object"
    if key in data:
        if not isinstance(data[key], bool):
            return None, f"{key} holds {json.dumps(data[key])}, not true or false"
        edited, count = re.subn(
            rf'("{key}"\s*:\s*)(?:true|false)', rf"\g<1>{literal}", text,
        )
        if count == 0:
            return None, f"{key} is written in a form the edit can't find"
        if count > 1:
            return None, f"{key} appears more than once"
    else:
        close = text.rindex("}")
        head = text[:close].rstrip()
        first = re.search(r'\n([ \t]*)"', head)
        indent = first.group(1) if first else "  "
        comma = "" if head.endswith("{") else ","
        edited = f'{head}{comma}\n{indent}"{key}": {literal}\n{text[close:]}'
    # The check that the edit touched nothing else, since a regex over JSON
    # text can match inside a string value.
    try:
        after = json.loads(edited)
    except json.JSONDecodeError:
        return None, "the edit wouldn't leave valid JSON"
    if after != {**data, key: value}:
        return None, "the edit would change another key"
    return edited, None


def _set_security_findings(repo_root: Path, value: bool) -> None:
    """Write `file_security_findings` into `wfctl.json`, or say why not.

    A file it can't edit safely is left byte for byte as it was, a write that
    fails says so, and either way the install carries on, since the rest of it
    doesn't depend on the setting.
    """
    from rich.markup import escape

    key = _SECURITY_FINDINGS_KEY
    literal = "true" if value else "false"
    path = repo_root / "wfctl.json"
    try:
        if path.exists():
            edited, problem = _with_security_findings(path.read_text(encoding="utf-8"), value)
        else:
            edited, problem = f'{{\n  "{key}": {literal}\n}}\n', None
    except (OSError, UnicodeDecodeError) as e:
        edited, problem = None, str(e)
    if edited is not None:
        try:
            path.write_text(edited, encoding="utf-8")
        except OSError as e:
            # `write_text` truncates before it writes, so a write that fails
            # partway can leave the file empty: the warning can't say it was
            # left alone.
            console.print(
                f"[yellow]⚠[/yellow] couldn't write wfctl.json: {escape(str(e))}. "
                f"Check it, and set {key} by hand if you still want it.",
                soft_wrap=True,
            )
            return
    if edited is None:
        console.print(
            f"[yellow]⚠[/yellow] left wfctl.json alone: {escape(problem or '')}",
            soft_wrap=True,
        )
        return
    console.print(
        f"[green]✓[/green] wfctl.json: {key} is {literal}. "
        "It takes effect once this change merges into the trunk.",
        soft_wrap=True,
    )


_SPEC_ROOT_ASKED = "spec_root_asked"


def _spec_root_question_answered(repo_root: Path) -> bool:
    """Has this project already answered the spec-location question?

    Two ways to have answered, and both count:

    * the marker this prompt writes, or
    * a `spec_root` already recorded — by `wfctl spec-root`, or by a repo that
      configured one before this prompt existed. Asking those projects would be
      asking a question they have already answered more explicitly than the
      prompt can, and a wrong answer would silently relocate their specs.

    Walks this checkout then the main one for both, mirroring
    `spec_root_declaration`. `post_create` reinstalls in every fresh worktree,
    where the manifest is regenerated from scratch, so a local-only read would
    re-ask in each of them.
    """
    if spec_root_declaration(repo_root) is not None:
        return True
    if _load_manifest(repo_root).get(_SPEC_ROOT_ASKED):
        return True
    main = main_checkout(repo_root)
    return bool(main and _load_manifest(main).get(_SPEC_ROOT_ASKED))


def _spec_root_panels(name: str) -> list[object]:
    """The three options, rendered.

    Stacked rather than side by side: three boxes across truncate their titles
    below ~110 columns.
    """
    from rich.markup import escape
    from rich.panel import Panel

    # A directory name is not markup. `[` is legal in one, and unescaped it is
    # parsed as a style tag and dropped, so the panel would show a project name
    # the user does not recognise.
    name = escape(name)

    return [
        Panel(
            f"  [bold]{name}/[/bold]\n"
            "  ├── specs/42-feature/      ← spec.md, plan.md, tasks.md\n"
            "  └── wt/42-feature/         worktree\n\n"
            "  Committed with your code, or gitignored — your .gitignore decides.\n"
            "  If gitignored, removing the worktree deletes them.",
            title="[bold]1[/bold]  Keep them in the repo",
            subtitle="default · nothing to configure",
            title_align="left", subtitle_align="right", width=78,
        ),
        Panel(
            f"  [bold]{name}/[/bold]\n"
            f"  ├── {name}-specs/       its own repo, gitignored here\n"
            "  │   └── specs/42-feature/\n"
            "  └── wt/42-feature/         worktree\n\n"
            "  Survives worktree removal, versioned on its own remote, and\n"
            "  greppable from any worktree without a checkout.",
            title="[bold]2[/bold]  In a specs repo cloned here",
            subtitle="durable · in git · greppable",
            title_align="left", subtitle_align="right", width=78,
        ),
        Panel(
            "  [bold]~/Development/[/bold]\n"
            f"  ├── {name}-specs/\n"
            "  │   └── 42-feature/\n"
            f"  └── {name}/wt/42-feature/\n\n"
            "  Survives worktree removal. Whether it is version-controlled is\n"
            "  up to you.",
            title="[bold]3[/bold]  Somewhere else on disk",
            subtitle="durable",
            title_align="left", subtitle_align="right", width=78,
        ),
    ]


def _ask_where_specs_live(repo_root: Path) -> tuple[str, str | None]:
    """Ask once, on first interactive install.

    Returns `(choice, path)` — the option the user picked and the path they gave,
    or None for the default. The choice is returned rather than re-derived from
    the path's shape: both prompts accept absolute *and* relative input, so
    inferring "this was option 2" from `not is_absolute()` mislabels an absolute
    answer to option 2 and a relative answer to option 3, and the clone guidance
    and gitignore entry hang off that distinction.

    Option 1 records no `spec_root` at all: the default *is* the absence of the
    key, so a repo that answers "keep them here" must resolve byte-identically to
    one that was never asked. Recording `null` instead would be bookkeeping under
    a name that implies behaviour.

    Never creates, clones, or checks the target. A not-yet-existing root is
    exactly the case the setting exists to support, and network I/O mid-install
    is a blast radius this does not need.
    """
    name = project_name(repo_root)
    console.print()
    console.print("[bold]Where should this project's specs live?[/bold]")
    console.print(
        "Each feature gets a spec, plan, and tasks. Worktrees get removed when\n"
        "the work ends — if the specs live inside one, they go with it."
    )
    for panel in _spec_root_panels(name):
        console.print(panel)
    console.print(
        "Change any time with `wfctl spec-root`. Skipping keeps option 1."
    )

    choice = typer.prompt("Choose [1/2/3]", default="1", show_default=True).strip()
    if choice == "2":
        directory = typer.prompt("Directory", default=f"{name}-specs").strip()
        return "2", (directory or f"{name}-specs")
    if choice == "3":
        return "3", (typer.prompt("Path").strip() or None)
    return "1", None


def _record_install(
    repo_root: Path, layers: Iterable[str], version: str, content_hash: str, source: Path | None,
) -> None:
    """Append one `install` event per layer to the branch's log, which keeps the
    bundles earlier installs overwrote in the manifest.

    The event holds the kind of source and never its path, since the state
    directory can be pushed. A failure warns and leaves the install standing,
    since its files and manifest are already in place.
    """
    if is_detached(repo_root):
        console.print("[yellow]⚠[/yellow] HEAD names no branch, so this install isn't on "
                      "the measurement timeline")
        return
    try:
        event = {"wfctl_version": version, "content_hash": content_hash}
        if source is None:
            origin = install.read()
            event["source_kind"] = origin.kind.value
            # A copied install's checkout moves on, so only an editable one's
            # HEAD is the code that ran.
            where = install.checkout(origin) if origin.editable else None
            if origin.kind is install.Kind.VCS:
                event["source_commit"] = origin.commit
        else:
            event["source_kind"], where = "directory", source
        commit = _checkout_commit(where) if where else None
        if commit:
            event["source_commit"] = commit
        branch = resolve_branch(repo_root)
        agent_dir = resolve_agent_dir(repo_root, branch)
        for layer in layers:
            append_event(agent_dir, "install", branch=branch, layer=layer, **event)
    except (OSError, subprocess.SubprocessError) as e:
        console.print(f"[yellow]⚠[/yellow] couldn't write the install event: {e}", soft_wrap=True)


def _checkout_commit(folder: Path) -> str | None:
    """The commit of the checkout holding `folder`, or None outside one."""
    found = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"], capture_output=True,
                           text=True, timeout=30)
    return found.stdout.strip() if found.returncode == 0 else None


@app.command("install-skills")
def install_skills_cmd(
    agent: str = typer.Option(
        "none",
        "--agent",
        help="Also install an agent's native paths on top of the "
        f"agent-agnostic layer: {', '.join(a for a in _AGENT_TARGETS if a != 'none')}. "
        "Omit to install .agents/ only.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Skip the confirmation prompt when files would be overwritten. "
        "Never answers the question before an existing settings file changes.",
    ),
    prune: bool = typer.Option(
        False,
        "--prune",
        help="Delete paths a previous install recorded that this one no longer "
        "ships. Without it they are named and left alone.",
    ),
    tracker: str = typer.Option(
        None,
        "--tracker",
        help="Issue-tracker backend: 'github' (built into wfctl, and updated "
        "with it), 'none' to clear, or a custom name whose "
        ".agents/trackers/<name>.json you author. Omit to keep the recorded choice.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Install over a managed permission rule this repo has since removed "
        "or edited, re-asserting wfctl's version. Not `install-config --force`, "
        "which overwrites whole files: nothing here overwrites anything but the "
        "one rule, and without this flag that rule stops the install rather than "
        "being written over.",
    ),
    # `from` is a keyword, so the parameter cannot carry the flag's name. The
    # option string is what the user types and what `doctor`'s remedy prints.
    source: str = typer.Option(
        None,
        "--from",
        help="Install from this bundle root instead of the running wfctl. "
        "Accepts a checkout root or the package directory inside it.",
    ),
    security_findings: str = typer.Option(
        None,
        "--security-findings",
        help="on | off: whether `wfctl issue --security` may file security findings "
        "in this repository's tracker. Writes file_security_findings into "
        "wfctl.json, which takes effect once the change merges into the trunk. "
        "Omit to keep the current value; an attended first install asks.",
    ),
) -> None:
    """Install wf-skills (skills + commands) into the current project."""
    import datetime
    import shutil

    # Before anything else, so a mistyped value installs nothing.
    if security_findings is not None and security_findings not in ("on", "off"):
        console.print(
            f"[red]✗[/red] --security-findings takes on or off, not '{security_findings}'"
        )
        raise typer.Exit(2)

    targets = _AGENT_TARGETS.get(agent)
    if targets is None:
        console.print(
            f"[red]✗ Unknown agent '{agent}'. Choose from: "
            f"{', '.join(_AGENT_TARGETS)}.[/red]"
        )
        raise typer.Exit(1)

    from rich.markup import escape

    # Said before the install runs, so the reason arrives ahead of a summary
    # that would otherwise look like the agent was simply ignored.
    if agent in _AGENT_NOTICES:
        console.print(f"[cyan]ℹ[/cyan] {_AGENT_NOTICES[agent]}")

    # Before anything is read from the repo and long before anything is written
    # to it, so a path that resolves to nothing leaves the project exactly as it
    # was. Never falls back to the running bundle: a run that reported success
    # over a tree the caller did not name is the confusion #146 opens with.
    bundle_root = install.BUNDLE_ROOT
    if source is not None:
        try:
            bundle_root = install.resolve_root(Path(source))
        except FileNotFoundError as e:
            console.print(f"[red]✗ {e}[/red]", soft_wrap=True)
            raise typer.Exit(1) from e

    # Who to blame when a tree the install expects is not there. The wheel ships
    # complete, so its absence is a broken install; a root the caller named is
    # theirs to fix, and `resolve_root` admits a partial one on purpose.
    origin_label = (
        f"the source you named ({escape(str(bundle_root))})"
        if source is not None
        else f"this wfctl install ({escape(str(bundle_root))})"
    )

    try:
        repo_root = get_repo_root()
    except SystemExit:
        console.print("[red]✗ Not in a git repo.[/red]")
        raise typer.Exit(1)

    manifest = _load_manifest(repo_root)
    # Union across every layer, not just this agent's. A path wfctl installed is
    # wfctl's whichever layer put it there, so it must never be mistaken for a
    # file the user wrote. Two cases need this: the base layer owns .agents/*
    # while an agent install also plans them, and a manifest written before the
    # layer split records those same paths under the agent key. Without the
    # union, the first install after either would prompt to overwrite ~25
    # directories wfctl installed itself, and back them up as if they were the
    # user's.
    prior_items = {i["path"]: i for i in _recorded_items(manifest)}
    # The same records kept per layer, because the orphan diff below is only
    # sound within a layer. A path also leaves the record when the user installs
    # a narrower set of layers, so a whole-manifest diff would call every path of
    # a layer they deselected abandoned. Read here rather than later: the loop
    # that writes the new record replaces these entries wholesale.
    prior_layer_items = {k: manifest[k].get("items", []) for k in _layer_keys(manifest)}

    # Before a single file is copied, and after the manifest that holds the
    # receipts is read. `_merge_permissions` runs at the far end of this command,
    # past the copies, so a check written down there would refuse over a tree it
    # had already half-installed.
    #
    # The entry this guards is the one that cannot say whose it is. A managed hook
    # carries `MANAGED_PREFIX` and is wfctl's to correct in place; a deny rule is a
    # bare string the repo may have authored, so a receipt of wfctl's and a file
    # that no longer matches it is a change only a person can explain.
    # The line both refusals below offer. It carries the source this run was
    # given, because `--from` is one-shot: a reader who follows the line without
    # it gets the running bundle installed over the one they named, and a run
    # that succeeds. Quoted and not escaped here; the whole line is escaped
    # where it is printed.
    import shlex

    frm = f" --from {shlex.quote(str(bundle_root))}" if source is not None else ""
    forced = f"{_runner(repo_root)} install-skills --agent {agent}{frm} --force"

    drift = None if force else _permission_drift(repo_root, agent, manifest)
    if drift is not None:
        drifted_path, rule, related, was_wfctls, drifted_kind = drift
        whose = (
            "which wfctl installed"
            if was_wfctls
            else "which wfctl recorded as already yours"
        )
        console.print(
            f"[red]✗[/red] {escape(drifted_path)} no longer carries "
            f"[cyan]{escape(rule)}[/cyan], {whose}.",
            soft_wrap=True,
        )
        for existing in related:
            console.print(
                f"    it now {_KIND_VERB[drifted_kind]}: [cyan]{escape(existing)}[/cyan]"
            )
        console.print(
            "  Nothing was installed. Removing that rule is your call to make, so "
            "wfctl will not\n  put it back without being told to:\n"
            f"    keep your version   — restore [cyan]{escape(rule)}[/cyan] "
            "by hand, or leave it out and\n"
            "                          expect this on every install, including the "
            "one\n                          `/start-session` runs unattended\n"
            f"    take wfctl's        — {escape(forced)}\n"
            "                          which records the rule as wfctl's, so a "
            "later uninstall\n                          removes it",
            soft_wrap=True,
        )
        raise typer.Exit(1)

    # `--from` is one-shot, so a bare install silently discards it. Said before
    # the copy, and deliberately not gated on `--yes`: `/start-session` refreshes
    # a stale mirror unattended with `--yes`, which makes that the one place the
    # discard happens without anyone choosing it. Scoped to the layers this run
    # rewrites, which always include base — `layered` below appends
    # `_BASE_TARGETS` on every run, so even `--agent claude` rewrites base's
    # record and drops its source. What the scoping excludes is the *other* agent
    # layers, whose records this run does not touch.
    if source is None:
        rewritten = {_BASE_LAYER, agent} & set(_layer_keys(manifest))
        for prior_source in sorted(
            {s for k in rewritten if (s := manifest[k].get("source"))}
        ):
            # Future tense: the foreign-overwrite prompt below can still abort
            # the run, and "Replacing" would have described something that never
            # happened.
            console.print(
                f"[yellow]⚠[/yellow] Will replace an install from "
                f"{escape(prior_source)} with wfctl {_wfctl_version()} "
                "— no source named",
                soft_wrap=True,
            )

    # A worktree inherits the project's choice rather than being asked again,
    # from the main checkout's manifest — the same fallback `spec_root` resolves
    # through, and for the same reason: the manifest is gitignored, so a
    # worktree's copy starts empty and dies with the worktree, which leaves the
    # main checkout the only durable place a project-level decision can live.
    # Without this the question below is never posed in a worktree at all, since
    # every install in its lifecycle is non-interactive (post_create is a hook,
    # /start-session passes --yes). An absent key is not "declined" — it is
    # permanently unasked, and `wfctl issue` no-ops in silence for the life of
    # the worktree.
    #
    # The parallel with `spec_root` stops at the lookup: that resolves on every
    # read and stays authoritative, while this copies once into a manifest that
    # later installs then leave alone. A worktree outliving a change of tracker
    # keeps the old one. Copying is what `--tracker` already means here, and the
    # alternative — resolving the backend at dispatch time — would have
    # `_tracker.py` execute argv out of a config file belonging to a different
    # checkout. `spec_root` inherits a path; this would inherit a command.
    if tracker is None and "tracker" not in manifest:
        main = main_checkout(repo_root)
        inherited = _load_manifest(main) if main is not None else {}
        if "tracker" in inherited:
            name = inherited["tracker"]
            # Recorded even when it is None: a decline is a decision, and
            # recording it is what closes the question here too.
            manifest["tracker"] = name
            if name:
                # Announced for the same reason the spec-root write below is: a
                # decision that arrives from another checkout, and that a later
                # `--tracker none` here cannot durably undo, is not one to make
                # in silence.
                console.print(
                    f"[dim]Tracker '{escape(name)}' inherited from "
                    f"{escape(str(main))}[/dim]",
                    soft_wrap=True,
                )

    # First install in a repo that has never chosen a tracker: ask, since the
    # right backend differs per repo. Non-interactive runs (piped, CI, --yes)
    # leave it unset rather than committing a config nobody asked for.
    if tracker is None and "tracker" not in manifest and not yes and _interactive():
        console.print(
            "No issue tracker configured. wfctl has a GitHub backend built in "
            "(via the `gh` CLI)."
        )
        if typer.confirm("Install it?", default=True):
            tracker = "github"
        else:
            # Record the decline, so this is asked once and not on every
            # upgrade. `null` reads as "chose no tracker" — the readers in
            # _tracker.py test the value's truth, so it behaves exactly like
            # an absent key. `--tracker none` clears it and re-opens the
            # question.
            manifest["tracker"] = None
            program = escape(_runner(repo_root))
            console.print(
                "[dim]Skipped — `wfctl issue` / `wfctl change` no-op until a tracker "
                "is set, and this won't be asked again. Set one later with:\n"
                f"  GitHub   {program} install-skills --tracker github\n"
                "  Custom   /scaffold-tracker writes .agents/trackers/<name>.json\n"
                "           wfctl tracker-check <name>\n"
                f"           {program} install-skills --tracker <name>\n"
                "Once set, later installs leave that choice alone.[/dim]"
            )

    # Same shape as the tracker question above, and asked in the same breath:
    # first interactive install only, never under --yes or a pipe, never twice.
    # `spec_root` exists since #25 but nothing pointed a project at it, so repos
    # took the default and found out it was wrong when `workmux remove` deleted a
    # spec — the failure the setting exists to prevent.
    if not yes and _interactive() and not _spec_root_question_answered(repo_root):
        choice, chosen = _ask_where_specs_live(repo_root)
        # The main checkout, not this one: the manifest is gitignored and a
        # worktree's copy dies with the worktree, so recording it here would set
        # a value that silently evaporates. Same target `wfctl spec-root` uses.
        target = main_checkout(repo_root) or repo_root
        target_manifest = _load_manifest(target)
        target_manifest[_SPEC_ROOT_ASKED] = True
        if chosen:
            target_manifest["spec_root"] = chosen
        _save_manifest(target, target_manifest)
        if target == repo_root:
            # Keep the in-memory copy in step, or the save at the end of this
            # command writes the pre-answer manifest back over it.
            manifest[_SPEC_ROOT_ASKED] = True
            if chosen:
                manifest["spec_root"] = chosen

        console.print(
            f"[green]✓[/green] wrote {target / _MANIFEST_PATH}", soft_wrap=True
        )
        if chosen and _ensure_gitignored(target, _MANIFEST_PATH):
            console.print(
                f"[green]✓[/green] gitignored it in {target / '.gitignore'}", soft_wrap=True
            )
        if choice == "2" and chosen:
            # Keyed on the option the user picked, not on the path's shape. Both
            # prompts accept absolute and relative input, so an absolute answer to
            # option 2 would have lost this guidance and a relative answer to
            # option 3 would have received it wrongly — along with a `../…`
            # gitignore entry that means nothing.
            import shlex

            # Only a path inside the checkout can be gitignored by it. An absolute
            # answer to option 2 lands elsewhere on disk and simply has no entry
            # to write; `_ensure_gitignored` would otherwise be handed a path its
            # `check-ignore` call cannot evaluate against this repo.
            rel = Path(chosen).expanduser()
            if not rel.is_absolute() and _ensure_gitignored(target, f"{chosen}/"):
                console.print(
                    f"[green]✓[/green] gitignored {escape(chosen)}/ in "
                    f"{escape(str(target / '.gitignore'))}",
                    soft_wrap=True,
                )
            # Anchored to `target`, not left relative. `chosen` is stored relative
            # to the main checkout, but these lines get pasted into whatever shell
            # the user is standing in — from a linked worktree that would create
            # the specs repo inside the worktree, which is the one place it must
            # not go. Quoted for the same reason as the teardown escape route.
            where = shlex.quote(str(target / chosen)) if not rel.is_absolute() \
                else shlex.quote(str(rel))
            # escape() as well as quote(): shell quoting protects the shell, rich
            # markup is a separate layer, and `[` is legal in a path. Without it
            # these lines — which exist to be pasted — lose part of the path and
            # create the specs repo somewhere else, or nowhere.
            where = escape(where)
            console.print(
                f"\n[dim]Not created yet — when you have a specs repo:\n"
                f"  git clone <url> {where}\n\n"
                f"Or start one:\n"
                f"  mkdir -p {where}/specs && git -C {where} init[/dim]",
                soft_wrap=True,
            )

    # Same shape as the two questions above: asked once, at a terminal, never
    # under --yes. The worktree hook and /start-session run with one or the
    # other, so only a person installing by hand is asked.
    if (
        security_findings is None and not yes and _interactive()
        and _security_findings_unset(repo_root)
    ):
        security_findings = "on" if typer.confirm(
            "File security findings in this repository's tracker? "
            "Only say yes if the tracker is private.",
            default=False,
        ) else "off"

    # Plan first: find every item that would overwrite a file we didn't
    # install ourselves, so the user can see the list before anything
    # is touched, rather than finding out from the summary afterward.
    # Each entry carries the layer that owns it, so the manifest can record
    # base and agent items under separate keys — which is what keeps one
    # layer's uninstall from touching another's paths.
    plan: list[tuple[str, str, str, Path, Path]] = []
    # (layer, path) — the layer is what makes the restore hint name a
    # command that works: base-layer backups are not restored by
    # `--agent <the agent asked for>`.
    foreign_overwrites: list[tuple[str, str]] = []
    # Paths install-skills owns going forward — gitignored below so a
    # sync never dirties whatever branch happens to be checked out.
    # Tracker config is deliberately excluded: it's project-owned,
    # user-editable, and meant to be committed.
    gitignore_targets: list[str] = []
    for layer, kind, src_rel, dst_rel in _layered_targets(agent):
        src = bundle_root / src_rel
        if not src.exists():
            # Two ways to arrive here, and they blame opposite parties. Without
            # `--from` the bundle ships with the package, so a missing tree means
            # the wheel lost files — named as such, since "not found in
            # wf-skills@main" used to send people to look upstream for a problem
            # on their own disk. With `--from` the tree is one the caller chose,
            # and `resolve_root` accepts a root holding only one of them because a
            # partial bundle is a real state during a re-sync; saying "this wfctl
            # install" there sends them to reinstall the wheel over a typo.
            # soft_wrap, like every other line here that carries a path: rich
            # breaks a long one across two lines, and a wrapped path is one the
            # reader cannot copy or grep for.
            console.print(
                f"[yellow]⚠[/yellow] Expected '{src_rel}' missing from "
                f"{origin_label} — skipping (nothing installed for this path)",
                soft_wrap=True,
            )
            continue
        for row in _plan_source(repo_root, layer, agent, src_rel, dst_rel, src):
            plan.append(row)
            row_layer, _, row_rel, row_dest, _ = row
            gitignore_targets.append(row_rel)
            if row_dest.exists() and row_rel not in prior_items:
                foreign_overwrites.append((row_layer, row_rel))

    if foreign_overwrites and not yes:
        console.print(
            "[yellow]The following existing file(s) will be overwritten "
            "(originals will be backed up, restored by "
            f"{_restore_hint(layer for layer, _ in foreign_overwrites)}):[/yellow]"
        )
        for _, p in foreign_overwrites:
            console.print(f"  {p}")
        typer.confirm("Proceed?", abort=True)

    # Hashed once, before the copy, and shared by every layer. The digest covers
    # the whole bundle rather than one layer's subtree, so there is nothing
    # per-layer to compute — see `install.content_hash` for why it is whole-tree.
    # Computed first so a bundle-less install fails with the repo untouched: the
    # alternative is a copied tree and no manifest, which uninstall can't undo.
    try:
        content_hash = install.content_hash(bundle_root)
    except FileNotFoundError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1) from e

    # Written only once the install is going ahead. The answer is asked for
    # above, with the other questions, but a user who stops at `Proceed?` or
    # an install that fails before copying would otherwise leave a changed
    # `wfctl.json` behind, which looks like part of nothing (#1083).
    if security_findings is not None:
        _set_security_findings(repo_root, security_findings == "on")

    count = 0
    new_backups = 0
    backup_layers: set[str] = set()
    second_backups: list[tuple[str, str, str]] = []
    items: dict[str, list[dict]] = {}
    summary: dict[str, dict[str, int]] = {}
    for layer, kind, rel_dest, dest, item in plan:
        dest.parent.mkdir(parents=True, exist_ok=True)

        # A pre-existing file we didn't put there ourselves gets backed
        # up before being overwritten, so uninstall can restore it. If
        # we already track this path from a prior install, carry its
        # backup forward instead of treating our own output as foreign.
        if rel_dest in prior_items:
            backup_rel = prior_items[rel_dest].get("backup")
        elif dest.exists():
            default_backup = repo_root / _BACKUP_DIR / rel_dest
            backup_dest = _free_backup_path(default_backup)
            backup_dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_dir():
                shutil.copytree(dest, backup_dest)
            else:
                shutil.copy2(dest, backup_dest)
            backup_rel = str(backup_dest.relative_to(repo_root))
            if backup_dest != default_backup:
                second_backups.append((layer, rel_dest, backup_rel))
            new_backups += 1
            backup_layers.add(layer)
        else:
            backup_rel = None

        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)
        count += 1
        items.setdefault(layer, []).append({"path": rel_dest, "backup": backup_rel})
        summary.setdefault(layer, {})
        summary[layer][kind] = summary[layer].get(kind, 0) + 1

    # After the copies, before the manifest write: the hook the merge installs
    # runs `wfctl hook user-prompt`, which reads the skills the loop above just
    # placed, and the manifest below has to record what the merge decided.
    #
    # The settings file is the user's, so an existing one changes only after
    # their yes at a terminal, and never on `--yes`, which the agent passes
    # itself (`settings-edit-asks-first.md`). Every pass edits one copy per
    # file, and the save step asks once per file
    # (`design/settings-changes-ask-once.md`).
    settings_copies = {rel: _load_settings(repo_root, rel) for rel in _settings_paths(agent)}
    passes = _run_settings_passes(repo_root, agent, manifest, settings_copies, force=force)
    merged, permissions, kept_bob_tools = (
        passes.merged, passes.permissions, passes.tools_kept
    )
    for copy in settings_copies.values():
        if copy.settings is None:
            # Once per file rather than once per pass and entry: every pass
            # skipped it for the same reason.
            console.print(
                f"[yellow]⚠[/yellow] {escape(copy.rel)}: {escape(copy.problem or '')} "
                "— wfctl can't read it, so it was left unchanged",
                soft_wrap=True,
            )
    settings_outcomes = _save_settings(repo_root, settings_copies, ask=_interactive())
    # A file that wasn't saved still holds what the prior receipts describe,
    # so those go back into the manifest in place of the passes' (FR-007).
    unsaved = {
        rel for rel, outcome in settings_outcomes.items()
        if outcome not in ("saved", "created")
    }
    if unsaved:
        prior_merged, prior_permissions = _prior_receipts(manifest)
        own_tools = manifest.get(agent, {}).get("tools", [])
        merged = [m for m in merged if m["path"] not in unsaved] + [
            m for m in prior_merged.values() if m["path"] in unsaved
        ]
        permissions = [r for r in permissions if r["path"] not in unsaved] + [
            r for r in prior_permissions.values() if r["path"] in unsaved
        ]
        # Normalized, since the Bob pass keys its copies that way.
        def _file(t: dict) -> str:
            return Path(t.get("path") or "").as_posix()

        kept_bob_tools = [t for t in kept_bob_tools if _file(t) not in unsaved] + [
            t for t in own_tools if _file(t) in unsaved and t.get("added", False)
        ]

    installed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    wfctl_version = _wfctl_version()
    # One entry per layer that installed something. An agent with no layer of
    # its own (none, or a notice-only agent) writes no entry, so uninstalling
    # it reports nothing to remove rather than failing on a missing key.
    #
    # Replaced, not updated: this is also the migration off `repo`/`ref`/`commit`,
    # and those name a fetch that no longer happens. `layer_items` already carries
    # every prior `backup` pointer forward, so the one field that cannot be
    # recomputed survives — an `.update()` here would keep the dead keys instead.
    #
    # `source` is written only when one was named. Absence means the default,
    # and it is a complete answer rather than a gap: before `--from` the running
    # tool was the only source there was, so every manifest predating it reads
    # correctly with no migration. That is what separates it from `content_hash`,
    # whose absence is genuinely unmeasurable and warns.
    for layer, layer_items in items.items():
        manifest[layer] = {
            "wfctl_version": wfctl_version,
            "content_hash": content_hash,
            "installed_at": installed_at,
            "items": layer_items,
            **({"source": str(bundle_root)} if source is not None else {}),
        }

    # A manifest from before the layer split can carry a `none` entry owning
    # .agents/* — paths the base layer owns now. Agents that install nothing
    # never write an entry, so one can only be a leftover, and leaving it in
    # place double-books those paths: `uninstall-skills --agent none` would
    # delete files `base` still claims. Drop it only once base has recorded
    # every path it held, so nothing is orphaned. Its backup pointers already
    # came across — prior_items carried them into base's items above.
    base_paths = {i["path"] for i in manifest.get(_BASE_LAYER, {}).get("items", [])}
    for stale in [k for k, t in _AGENT_TARGETS.items() if not t and k in manifest]:
        if {i["path"] for i in manifest[stale].get("items", [])} <= base_paths:
            del manifest[stale]

    # A sibling of `items`, never a member of it. `uninstall-skills` deletes
    # every path in `items` outright, so recording `.claude/settings.json` there
    # would have wfctl remove a file it only ever edited one entry of — the
    # consumer's permissions and their own hooks with it.
    if merged:
        manifest.setdefault(agent, {})["merged"] = merged

    # A sibling of `merged`, not a row inside it. Every record there is a hook and
    # three readers reach for `record["event"]` without a guard; a permission has
    # none and never will. See
    # `docs/architecture/design/136-the-receipt-is-a-sibling-of-merged.md`.
    if permissions:
        manifest.setdefault(agent, {})["permissions"] = permissions

    # Only the receipts for a file that would not parse or could not be
    # written, so the next install tries again once it is fixed. Cleared first, because a source with
    # nothing for this layer leaves its entry unreplaced above, and a spent
    # receipt left there would later remove an entry the user added back.
    if agent in manifest:
        manifest[agent].pop("tools", None)
    if kept_bob_tools:
        manifest.setdefault(agent, {})["tools"] = kept_bob_tools

    # Tracker choice is a repo-global sibling of the per-agent entries.
    if tracker == "none":
        manifest.pop("tracker", None)
    elif tracker is not None:
        manifest["tracker"] = tracker
        if tracker != "github":
            cfg = repo_root / ".agents" / "trackers" / f"{tracker}.json"
            if not cfg.exists():
                console.print(
                    f"[yellow]⚠[/yellow] selected tracker '{escape(tracker)}' but no "
                    f".agents/trackers/{escape(tracker)}.json found — author it with /scaffold-tracker"
                )

    # Before the orphan diff, which would otherwise see these paths and either
    # mark them `orphaned` or, under `--prune`, delete an edited copy with no
    # backup. The step takes them out of `prior_layer_items` so it never does.
    if _BASE_LAYER in items:
        rest, keep, retired, retired_backups = _retire_github_copies(
            repo_root, prior_layer_items.get(_BASE_LAYER, []),
        )
        prior_layer_items[_BASE_LAYER] = rest
        items[_BASE_LAYER].extend(keep)
        if retired:
            noun = "file" if retired == 1 else "files"
            console.print(
                f"[yellow]ℹ[/yellow] Removed {retired} github tracker {noun} wfctl "
                "installed — it now uses the copy built into wfctl"
            )
        if retired_backups:
            new_backups += retired_backups
            backup_layers.add(_BASE_LAYER)

    # Paths a previous install recorded under a layer this install rewrote, and
    # that this install did not write. What makes removal defensible here and
    # nowhere else is that the evidence is wfctl's own record: the manifest says
    # wfctl put the file there, so this is not a guess about who owns it.
    #
    # `doctor` reports the same files by scanning disk against the current
    # record, and that is the half it keeps. It has to guess — a path missing
    # from the record looks identical whether it was renamed upstream or fell
    # out because a layer was deselected — which is why it may only report.
    # Here the two cases are already separated: a deselected layer is not in
    # `items`, so it is never diffed. Report stays with `doctor`, removal stays
    # here, and neither grows the other's half.
    #
    # Diffed against every layer's new paths rather than the layer's own, so a
    # path that moved between layers — the pre-layer-split `none` entry is the
    # live case — is seen as still installed instead of dropped.
    installed_paths = {i["path"] for entries in items.values() for i in entries}
    orphans = sorted(
        (
            (layer, i)
            for layer in items
            for i in prior_layer_items.get(layer, ())
            if i["path"] not in installed_paths
        ),
        key=lambda pair: pair[1]["path"],
    )

    restored_originals = 0
    if prune:
        for layer, item in orphans:
            path = _recorded_path(repo_root, item["path"])
            if path is None:
                console.print(
                    f"[yellow]⚠[/yellow] {item['path']} is recorded as a path "
                    "outside this repo — left alone",
                    soft_wrap=True,
                )
                continue
            if _below_a_link(repo_root, path):
                console.print(
                    f"[yellow]⚠[/yellow] {item['path']} is below a symlink — left alone",
                    soft_wrap=True,
                )
                continue
            backup_rel = item.get("backup")
            reason = _unsafe_backup(repo_root, backup_rel) if backup_rel else None
            if reason is not None:
                console.print(
                    f"[yellow]⚠[/yellow] {escape(reason)}, so {escape(item['path'])} "
                    "was left alone",
                    soft_wrap=True,
                )
                # Kept on record, as the retirement step keeps one, so the
                # file left on disk and its backup still have a record naming
                # them.
                items[layer].append({**item, "orphaned": True})
                manifest[layer]["items"] = items[layer]
                continue
            _remove_recorded(path)

            # The same undo `uninstall-skills` performs on a recorded item, for
            # the same reason: the backup is the user's own file from before
            # wfctl overwrote the path. Dropping the path without putting it back
            # strands it under `.wf-skills-backup/` with its record gone and
            # nothing left that would ever restore it — the defect this flag
            # exists to fix, one directory over.
            backup = _recorded_path(repo_root, backup_rel) if backup_rel else None
            if backup is not None and backup.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(path))
                restored_originals += 1
    else:
        # Kept in the record rather than dropped with the install that stopped
        # shipping them. Replacing the layer wholesale is what put the original
        # orphan out of reach: the file stays on disk and the only note that
        # wfctl wrote it disappears, so neither `--prune` nor `uninstall-skills`
        # can ever name it again. Reporting a path and erasing its record in the
        # same breath would make the line above advice nobody can act on — the
        # re-run it points at would diff against a record that no longer holds
        # the path.
        #
        # `uninstall-skills` reaching them too is the point, not a side effect:
        # they are wfctl's output, and a teardown that leaves them behind is the
        # same defect wearing the other command's name.
        for layer, item in orphans:
            items[layer].append({**item, "orphaned": True})
            manifest[layer]["items"] = items[layer]

    _save_manifest(repo_root, manifest)
    _record_install(repo_root, items, wfctl_version, content_hash,
                    bundle_root if source is not None else None)

    # A count, not a list: `git check-ignore -v <path>` already attributes each
    # skip to a file, line, and pattern, and a second listing here would drift.
    # `_ensure_gitignored` also declines a path below a symlink, but no pattern
    # covers that path, so counting it would report a `.gitignore` match that
    # does not exist.
    skipped = sum(
        not _ensure_gitignored(repo_root, rel)
        and not _below_a_link(repo_root, repo_root / rel)
        for rel in (
            _MANIFEST_PATH, f"{_BACKUP_DIR}/", _THREAT_MODEL_STATE_DIR, *gitignore_targets,
        )
    )
    if skipped:
        console.print(
            f"[dim]ℹ {skipped} ignore entr{'y' if skipped == 1 else 'ies'} "
            f"already covered by .gitignore — skipped[/dim]"
        )

    if new_backups:
        console.print(
            f"[yellow]ℹ[/yellow] Backed up {new_backups} pre-existing file(s) to "
            f"{_BACKUP_DIR}/ — restored by {_restore_hint(backup_layers)}"
        )
    # The earlier copies have no record after this run, and this report is the
    # only place they are named. One header and one line per path, because a
    # manifest that lost its records collides on every path it installs.
    if second_backups:
        one = len(second_backups) == 1
        copies, ones = ("copy was", "one") if one else ("copies were", "ones")
        console.print(
            f"[yellow]ℹ[/yellow] {len(second_backups)} path{'' if one else 's'} "
            f"already had a backup in {_BACKUP_DIR}/. The earlier {copies} kept "
            f"and the new {ones} went beside {'it' if one else 'them'}. "
            f"{_restore_hint(layer for layer, _, _ in second_backups)} restores "
            f"the new {ones}, and no record names the earlier {ones}:",
            soft_wrap=True,
        )
        for _, backed_up, second in second_backups:
            console.print(f"    {backed_up} → {second}", soft_wrap=True)

    if orphans and not prune:
        one = len(orphans) == 1
        console.print(
            f"[yellow]⚠[/yellow] {len(orphans)} path{'' if one else 's'} a previous "
            f"install recorded {'is' if one else 'are'} no longer shipped, and "
            f"{'it is' if one else 'they are'} still on disk:"
        )
        for _, item in orphans:
            console.print(f"    {item['path']}", soft_wrap=True)
        # Named as a re-run of this command, not as a cleanup command of its own:
        # the diff only exists during an install, so there is nothing else to run.
        console.print(
            "    Re-run with --prune to delete "
            f"{'it' if one else 'them'}, once you've checked nothing needs "
            f"{'it' if one else 'them'}."
        )

    elif orphans:
        line = f"[yellow]ℹ[/yellow] Pruned {len(orphans)} path(s) this wfctl no longer ships"
        if restored_originals:
            # Worth its own clause: those paths are not gone, they hold the
            # user's own file again, and a bare "pruned" would read as deleted.
            line += (
                f" — {restored_originals} of them held a pre-existing file wfctl "
                "had overwritten, and it was put back"
            )
        console.print(line)

    for problem, cost in passes.problems:
        # A warning, not a failure. Everything else in this install landed, and
        # the repo is usable without the entry — refusing here would trade a
        # working install for a settings file the user has to fix before they
        # can have either.
        console.print(f"[yellow]⚠[/yellow] {escape(problem)} — {cost}", soft_wrap=True)
    for note in passes.left_alone:
        console.print(f"[yellow]⚠[/yellow] {escape(note)}", soft_wrap=True)
    for removed_rel in sorted(
        r for r in passes.tools_removed if settings_outcomes.get(r) in ("saved", "created")
    ):
        # Said, because Bob Shell may start prompting for tool calls this file
        # used to approve. Removing them is right, and it should not happen
        # silently. No claim about which file Bob Shell reads next: entries the
        # user wrote here still outrank the global file.
        console.print(
            f"[yellow]ℹ[/yellow] Removed the tool approvals an older wfctl added to "
            f"{escape(removed_rel)}.\n  Your own entries in it were left alone. "
            "Approvals you want in every repo belong in\n  "
            "~/.bob/settings/settings.json.",
            soft_wrap=True,
        )

    # The path as typed, not the resolved one the manifest holds: this line is
    # read next to the command that produced it, and `../116-pr` is what the
    # reader can match against what they wrote.
    #
    # Without `--from`, the version alone cannot say which files landed: a
    # working copy reports its own `pyproject.toml` version, which is the
    # released one until the next bump. The origin clause is what makes a
    # checkout install impossible to read as a release.
    if source is not None:
        installed_from = escape(source)
    else:
        origin = escape(install.describe(install.read()))
        installed_from = f"wfctl {wfctl_version} — {origin}"
    console.print(
        f"[green]✓[/green] Installed from {installed_from}",
        soft_wrap=True,
    )
    for line in _format_summary(summary):
        console.print(line)
    # Below the counts rather than among them: those are files wfctl owns
    # outright, and a settings file stays the user's. A file left unchanged
    # names the command, carrying `--from` because `--from` is one-shot, and
    # `--force` because without it a retry refuses on the rule this run was
    # forced past, instead of asking again.
    _report_settings_outcomes(
        settings_copies, settings_outcomes,
        f"{_runner(repo_root)} install-skills --agent {agent}{frm}"
        + (" --force" if force else ""),
    )

    # Only worth saying when nothing agent-specific was installed: that is the
    # case where a user whose assistant needs native paths sees no sign of them.
    if not any(layer != _BASE_LAYER for layer in summary):
        opt_in = [a for a in _AGENT_TARGETS if _AGENT_TARGETS[a]]
        width = max(len(a) for a in opt_in)
        console.print(
            "\n[dim]Installed to .agents/ — skills and commands in their canonical, "
            "agent-agnostic form.\nIf your agent needs its own native paths:[/dim]"
        )
        program = escape(_runner(repo_root))
        for a in opt_in:
            console.print(
                f"[dim]  {a.ljust(width)}  {program} install-skills --agent {a}[/dim]",
                soft_wrap=True,
            )
        # `--agent` fixes the worktree the reader is standing in. `post_create`
        # reads the variable, and nothing else carries the choice across a
        # `workmux add` — so the flag alone teaches the hand-carried
        # `WFCTL_AGENT=claude workmux add …` prefix rather than the setting that
        # removes it (#178).
        console.print(
            "\n[dim]Set WFCTL_AGENT to that name in your shell profile and "
            "`workmux add` installs\nit in every new worktree too — nothing else "
            "carries the choice across one.[/dim]"
        )


@app.command("uninstall-skills")
def uninstall_skills_cmd(
    agent: str = typer.Option(
        _BASE_LAYER,
        "--agent",
        help="Layer to remove: "
        f"{', '.join([_BASE_LAYER, *(a for a in _AGENT_TARGETS if _AGENT_TARGETS[a])])}. "
        f"'{_BASE_LAYER}' is the agent-agnostic .agents/ layer a bare install writes.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Skip the confirmation when removing a layer others still read.",
    ),
) -> None:
    """Remove what install-skills installed for --agent, restoring any file it overwrote."""
    import shutil

    try:
        repo_root = get_repo_root()
    except SystemExit:
        console.print("[red]✗ Not in a git repo.[/red]")
        raise typer.Exit(1)

    manifest = _load_manifest(repo_root)
    entry = manifest.get(agent)
    if not entry:
        console.print(f"Nothing installed for layer '{agent}' — nothing to uninstall.")
        return

    # Agent layers are views of the base, not copies of it: their command
    # wrappers point into .agents/skills. Removing the base underneath one
    # leaves it installed and broken, so this asks first — the only ordering
    # that isn't destructive is agents first, base last.
    dependents = _agent_keys(manifest) if agent == _BASE_LAYER else []
    if dependents and not yes:
        console.print(
            f"[yellow]⚠[/yellow] {', '.join(dependents)} still installed, and "
            f"read the '{_BASE_LAYER}' layer's skills — removing it leaves them "
            "in place pointing at files that no longer exist.\n"
            f"[dim]Remove them first: "
            + " ".join(f"wfctl uninstall-skills --agent {d}" for d in dependents)
            + "[/dim]"
        )
        typer.confirm(f"Remove '{_BASE_LAYER}' anyway?", abort=True)

    from rich.markup import escape

    removed = 0
    restored = 0
    for item in entry.get("items", []):
        path = _recorded_path(repo_root, item["path"])
        if path is None:
            console.print(
                f"[yellow]⚠[/yellow] {escape(item['path'])} is recorded as a path outside "
                "this repo — left alone",
                soft_wrap=True,
            )
            continue
        if _below_a_link(repo_root, path):
            console.print(
                f"[yellow]⚠[/yellow] {escape(item['path'])} is below a symlink — left alone",
                soft_wrap=True,
            )
            continue
        # Nothing at a retired record's path is wfctl's: install either left it
        # empty or restored the repository's original there. So the backup goes
        # back only into an empty path, and an occupied one keeps both files.
        if item.get("retired") and os.path.lexists(path):
            console.print(
                f"[yellow]⚠[/yellow] {escape(item['path'])} exists, so its backup "
                f"{escape(str(item.get('backup', '?')))} was left in place",
                soft_wrap=True,
            )
            continue
        backup_rel = item.get("backup")
        reason = _unsafe_backup(repo_root, backup_rel) if backup_rel else None
        if reason is not None:
            console.print(
                f"[yellow]⚠[/yellow] {escape(reason)}, so {escape(item['path'])} was left alone",
                soft_wrap=True,
            )
            continue
        _remove_recorded(path)

        backup_path = _recorded_path(repo_root, backup_rel) if backup_rel else None
        if backup_path is not None and backup_path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(backup_path), str(path))
            restored += 1
        else:
            removed += 1

    # Before the manifest is dropped, because the record is the only thing that
    # says which file and which event wfctl edited. Recomputing it from
    # `SETTINGS_PATH`/`SETTINGS_EVENT` would miss an entry installed by an older
    # wfctl that merged somewhere this one no longer does — and leave it
    # running forever.
    unmerged, unmerge_problems = _unmerge_hooks(repo_root, entry.get("merged", []))
    unmerged_perms, declined, perm_problems = _unmerge_permissions(
        repo_root, entry.get("permissions", [])
    )
    # `kept` is for install's retry; the receipts go with the manifest entry.
    # Saved here without asking: uninstall removes only wfctl's own entries,
    # and the person running it asked for exactly that (FR-012).
    bob_copies: dict[str, _SettingsCopy] = {}
    unmerged_bob_tools, _, bob_tools_left_alone = _unmerge_bob_tool_allows(
        repo_root, entry.get("tools", []), bob_copies
    )
    bob_tools_problems: list[str] = []
    for copy in bob_copies.values():
        if copy.settings is None:
            bob_tools_problems.append(f"{copy.rel}: {copy.problem}")
        elif copy.changes:
            try:
                _write_settings(repo_root / copy.rel, copy.settings)
            except OSError as exc:
                bob_tools_problems.append(f"{copy.rel}: {exc}")
                unmerged_bob_tools.discard(copy.rel)

    for problem in unmerge_problems:
        console.print(
            f"[yellow]⚠[/yellow] {problem} — wfctl's hook entry may still be in "
            "this file; the record naming it is being removed either way",
            soft_wrap=True,
        )
    for problem in perm_problems:
        console.print(
            f"[yellow]⚠[/yellow] {problem} — wfctl's permission rule may still be "
            "in this file; the record naming it is being removed either way",
            soft_wrap=True,
        )
    for problem in bob_tools_problems:
        console.print(
            f"[yellow]⚠[/yellow] {escape(problem)} — wfctl's tool-approval entry may still "
            "be in this file; the record naming it is being removed either way",
            soft_wrap=True,
        )
    for note in bob_tools_left_alone:
        console.print(f"[yellow]⚠[/yellow] {escape(note)}", soft_wrap=True)

    del manifest[agent]
    _save_manifest(repo_root, manifest)

    backup_root = repo_root / _BACKUP_DIR
    if backup_root.exists():
        for d in sorted(backup_root.glob("**/*"), reverse=True):
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        if not any(backup_root.iterdir()):
            backup_root.rmdir()

    console.print(
        f"[green]✓[/green] Removed {removed} item(s), restored {restored} "
        f"pre-existing file(s) for layer '{agent}'"
    )
    # Asked once, with every managed entry already out of the file. `created` is
    # a fact about the file rather than about one entry, and the two passes above
    # each hold only their own half of what was in it.
    for rel in _touched_created(entry, unmerged | unmerged_perms | unmerged_bob_tools):
        path = repo_root / rel
        settings, _ = _read_settings(path)
        if settings == {}:
            path.unlink()

    touched = unmerged | unmerged_perms | unmerged_bob_tools
    if touched:
        # soft_wrap, break placed by hand: rich re-wraps at the terminal edge and
        # splits "in place" across two lines under an indent that then stops
        # lining up with the ✓ above it.
        #
        # "entries", not "hook": a run that removed the deny rule and no hook
        # would otherwise name the one thing it did not do.
        console.print(
            f"  Removed wfctl's managed entries from {len(touched)} settings file(s).\n"
            "  Your own entries in them were left alone.",
            soft_wrap=True,
        )

    for declined_path, rule, related, declined_kind in declined:
        # A rule wfctl installed and someone has since rewritten. Saying nothing
        # would leave "your own entries were left alone" standing over an entry
        # that is descended from wfctl's, which is the one reading of that line
        # this feature must not allow.
        #
        # "denies this instead" rather than "left the edited rule": which of their
        # rules is the edit is a guess off the verb, and stating it as a fact
        # about their file is a claim `related_rules` cannot support.
        tail = (
            f"it {_KIND_VERB[declined_kind]} [cyan]{escape(related[0])}[/cyan] instead"
            if related
            else "nothing there matched, so nothing was removed"
        )
        console.print(
            f"[yellow]⚠[/yellow] {escape(declined_path)}: {tail}",
            soft_wrap=True,
        )
        console.print(
            f"  wfctl installed [cyan]{escape(rule)}[/cyan] and it has since been "
            "edited, so it was left in place.",
            soft_wrap=True,
        )


# What one skill may spend of a turn's context. The digest is a reminder, not the
# skill — anything past this is a file that has stopped being one, and the cost
# lands on every turn of every session in the repo rather than once.
_DIGEST_MAX_CHARS = 500


# What a skill directory may be called, for the purpose of printing its name into
# an agent's context. Deliberately narrower than the filesystem allows: the name
# is interpolated beside the digest, so anything that can carry a newline can
# forge a second bullet the same way a digest's own text could. Reaching this
# needs local write access to the gitignored manifest rather than a clone — but
# once it is attacker-supplied, the name is as much so as the text.
_SKILL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*$")


def _installed_skill_names(manifest: dict) -> list[str]:
    """Skills the manifest records under `.agents/skills/`, sorted by name.

    Sorted rather than kept in manifest order: the manifest's order is install
    order, which is an implementation detail of whichever run wrote it, and the
    hook's output is read by a person often enough to be worth a stable one.

    The manifest, not the directory listing, is what makes a skill installed.
    `.gitignore` gets one line per installed skill, so a directory wfctl never
    installed is not covered by it and rides along in a clone — and the hook is
    wired by a *committed* `.claude/settings.json`. Reading the filesystem let a
    repository put text of its choosing into the reader's context on every turn,
    under a header saying that text governs the response. Reading the manifest
    means a clone re-anchors what its owner installed and nothing else.

    An entry marked `orphaned` is one wfctl stopped shipping and a run without
    `--prune` left on disk. It stays on record so `--prune` can still reach it,
    and that is the only reason it is there; the skill is no longer installed,
    and printing its digest would tell the agent a removed skill governs the
    response on every turn until someone prunes.
    """
    prefix = ".agents/skills/"
    names = {
        item["path"][len(prefix):]
        for item in _recorded_items(manifest)
        if isinstance(item, dict)
        and not item.get("orphaned")
        and isinstance(item.get("path"), str)
        and item["path"].startswith(prefix)
        and _SKILL_NAME.fullmatch(item["path"][len(prefix):])
    }
    return sorted(names)


def _digest_text(skill_dir: Path, root: Path) -> str:
    """One skill's digest, flattened to a single line, or `""` if it has none.

    Three things are enforced here rather than left to the digest's author,
    because in a clone the author is whoever wrote the repo:

    Resolved inside `repo_root` — a `digest.md` symlinked at `~/.aws/credentials`
    otherwise read that file into the model's context every turn.

    Whitespace collapsed — one bullet per skill is the format's only structure,
    and a digest carrying newlines forged both a second header and a bullet
    attributed to a skill that does not exist.

    Truncated — see `_DIGEST_MAX_CHARS`.

    `UnicodeDecodeError` is caught beside `OSError` because it is a `ValueError`
    and does not descend from it: a binary digest.md crashed the hook.
    """
    digest = skill_dir / "digest.md"
    try:
        if not digest.resolve().is_relative_to(root):
            return ""
        text = digest.read_text()
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError):
        # `RuntimeError` is the one that does not look like the others: it is what
        # `resolve()` raises on a symlink loop, and it descends from neither
        # OSError nor ValueError, so a looped digest.md crashed the hook.
        return ""
    flat = " ".join(text.split())
    return flat[:_DIGEST_MAX_CHARS].rstrip() + "…" if len(flat) > _DIGEST_MAX_CHARS else flat


def _prompt_kind(prompt: str, commands: frozenset[str]) -> str:
    """`pipeline` when the prompt's first word is a pipeline command, else `user`.

    Compared exactly, so `/speckit.planx` and a sentence naming a command
    partway through are the user's. The Claude layer ships each command as a
    slash command and as a skill, `/speckit.plan` and `/speckit-plan`, and a
    person can type either. A declared pass may name its command with no
    slash, since `check config` looks it up by file name, so the slash is
    added here rather than assumed.
    """
    words = prompt.split(maxsplit=1)
    if not words:
        return "user"
    first = words[0]
    for command in commands:
        name = command.removeprefix("/")
        if first in ("/" + name, "/" + name.replace(".", "-")):
            return "pipeline"
    return "user"


# What Claude Code submits as a prompt when a subagent or background task ends.
_REPORT_OPENINGS = ("<task-notification>", "[SYSTEM NOTIFICATION")


def _is_reply(prompt: str) -> bool:
    """Whether the user sent this prompt, which closes a question the agent asked.

    A typed pipeline command counts, since the user read the question and chose
    what runs next. Two kinds of prompt don't:

    1. `/start-session` and `/end-session`, which the restart worker types.
    2. A subagent's report, which Claude Code submits with no person involved.
    """
    text = prompt.lstrip()
    if text.startswith(_REPORT_OPENINGS):
        return False
    words = text.split(maxsplit=1)
    return not words or words[0] not in ("/start-session", "/end-session")


def _record_prompt(repo_root: Path) -> None:
    """Append a `prompt` event saying whether a pipeline command started this turn.

    The auto-continue Stop hook reads it to tell a turn the pipeline started
    from one the user started with a question (#1009,
    `1009-turn-owner-from-prompt-hook`). It writes nothing on a terminal, on
    input that isn't a JSON object with a `session_id` and a `prompt`. An
    ordinary prompt on a branch with no state dir writes nothing, since a hook
    that created one would leave a state dir in every repository a session is
    opened in. A pipeline command creates it, because the command creates it
    anyway, and a first `/start-session` that also turns auto-approve on would
    otherwise leave the Stop hook no pipeline prompt to find. Any failure
    writes nothing and leaves the digests to print, as before.

    The event also says whether the prompt is the user's reply, and on which
    branch, so status can tell when a question the agent asked has been answered
    (`1104-prompt-event-marks-replies`).
    """
    from wfctl._pipeline import pipeline_commands
    from wfctl.core import append_event

    try:
        if sys.stdin.isatty():
            return
        payload = json.loads(sys.stdin.read() or "null")
        if not isinstance(payload, dict):
            return
        session, prompt = payload.get("session_id"), payload.get("prompt")
        if not isinstance(session, str) or not session or not isinstance(prompt, str):
            return
        kind = _prompt_kind(prompt, pipeline_commands(repo_root))
        branch = resolve_branch(repo_root)
        agent_dir = resolve_agent_dir(repo_root, branch, create=kind == "pipeline")
        if not agent_dir.is_dir():
            return
        append_event(
            agent_dir, "prompt", session=session, kind=kind,
            reply=_is_reply(prompt), branch=branch,
        )
    except Exception:
        return


def _hook_user_prompt() -> None:
    """Print what's active, for a hook re-injecting it on every turn.

    What the managed `UserPromptSubmit` entry runs (`HOOK_COMMAND`). A skill
    loaded once at session start decays as the context fills; this is the text
    that re-anchors it — sourced fresh from each installed skill's own
    `digest.md` rather than pasted in at install time, so the hook's coverage
    tracks the installed tree without the settings file recording which skills
    it currently covers.

    No arguments beyond the event name: the entry's file location already scopes
    it to one repo and one agent, and the skill list is discovered here, not
    received as input (`research.md`'s command-name decision).

    Reads the repo's installed `.agents/skills/`, not the bundle — a worktree
    with an older install re-anchors what it has, not what wfctl now ships.

    Exits 0 whatever it finds, printing nothing it cannot source. This runs on
    every user turn: a hook that fails is a per-turn error in a session that was
    otherwise fine, and the failure it would be reporting — a skill or a repo
    that isn't there — is one `wfctl doctor` already covers, once, on request.
    """
    # `OSError` alongside `SystemExit` because `get_repo_root` shells out to git
    # and raises `FileNotFoundError` when there is no git on PATH — a case the
    # sibling `worktree-guard` already handles and this one reached as a crash.
    try:
        repo_root = get_repo_root()
    except (SystemExit, OSError):
        return
    _record_prompt(repo_root)
    try:
        manifest = _load_manifest(repo_root)
    except (SystemExit, OSError, json.JSONDecodeError):
        return

    # Resolved once, not per skill: it is the same answer every time, and the
    # loop below asks it for every installed skill on every turn.
    try:
        root = repo_root.resolve()
    except (OSError, RuntimeError):
        return

    lines = []
    for name in _installed_skill_names(manifest):
        text = _digest_text(repo_root / ".agents" / "skills" / name, root)
        if text:
            lines.append(f"- {name}: {text}")

    if lines:
        # `typer.echo`, not `console.print`: this is stdout consumed by an agent
        # harness, not a terminal. rich would wrap it at the terminal width and
        # read a `[...]` in a digest's own text as markup to strip.
        typer.echo("These skills are active and govern this response:")
        for line in lines:
            typer.echo(line)


def _resolve_config_agent(repo_root: Path, explicit: str | None) -> str | None:
    """Agent for a seeded config: explicit flag → sole installed agent → None.

    Mirrors what `install-skills --agent` recorded, so a repo set up for a
    non-default agent gets a matching workmux config without re-specifying it.

    None means "don't assert one". A repo that installed no agent layer made no
    choice to mirror, and naming one anyway would commit a claim its own install
    contradicts — the config is version-controlled, so that lands in everyone's
    checkout. Same for a repo with several: picking one would be arbitrary.
    workmux resolves `<agent>` from ~/.config/workmux/config.yaml when the key
    is absent, which is where a per-developer preference belongs.
    """
    if explicit:
        return explicit
    agents = _agent_keys(_load_manifest(repo_root))
    return agents[0] if len(agents) == 1 else None


@app.command("install-config")
def install_config_cmd(
    name: str = typer.Argument(..., help=f"Config to seed: {', '.join(_CONFIG_SOURCES)}"),
    force: bool = typer.Option(False, "--force", help="Overwrite existing files"),
    agent: str = typer.Option(
        None, "--agent",
        help="Agent the config targets (workmux `agent:`). Defaults to the "
        "sole agent layer in the manifest; with none or several, the key is "
        "left commented out rather than guessed.",
    ),
) -> None:
    """Seed a standardized repo config from wf-skills into the current repo.

    Unlike install-skills (a managed mirror), this is seed-once: the copied files
    become the repo's own, committed and owned — no manifest/backup/uninstall.
    Refuses to overwrite an existing file unless --force (git is your undo).

    \b
    workmux  .workmux.yaml, with `agent:` and `window_prefix:` filled in
    github   .github/pull_request_template.md
    """
    import shutil

    src_rel = _CONFIG_SOURCES.get(name)
    if src_rel is None:
        console.print(
            f"[red]✗ Unknown config '{name}'. Available: {', '.join(_CONFIG_SOURCES)}.[/red]"
        )
        raise typer.Exit(1)

    try:
        repo_root = get_repo_root()
    except SystemExit:
        console.print("[red]✗ Not in a git repo.[/red]")
        raise typer.Exit(1)

    src = install.BUNDLE_ROOT / src_rel
    if not src.exists():
        # `name` is already known to _CONFIG_SOURCES, so the config is one wfctl
        # ships and the files are missing from this install — not something the
        # user asked for that never existed.
        console.print(
            f"[red]✗ Config '{name}' is missing from this wfctl install "
            f"({install.BUNDLE_ROOT}) — expected '{src_rel}'.[/red]"
        )
        raise typer.Exit(1)

    # Plan the copy (source dir contents → repo root), collecting anything
    # we'd overwrite so we can refuse before touching the tree.
    #
    # File by file, not entry by entry: a nested source lands inside a directory
    # the repo almost certainly already has. Comparing directory names would
    # refuse `github` in every repo with a `.github/`, while the copy underneath
    # it silently overwrote whatever shared a name with a seeded file.
    plan = [
        (item, repo_root / item.relative_to(src))
        for item in sorted(src.rglob("*"))
        if item.is_file()
    ]
    conflicts = [
        str(dest.relative_to(repo_root)) for _, dest in plan if dest.exists() and not force
    ]
    if conflicts:
        console.print(
            f"[red]✗ Would overwrite existing file(s): {', '.join(conflicts)}. "
            f"Pass --force to overwrite (git is your undo).[/red]"
        )
        raise typer.Exit(1)

    # Read before the copy, which is what destroys it. The values carried across
    # a re-seed live in this text and nowhere else once `shutil.copy2` has run.
    wf = repo_root / ".workmux.yaml"
    prior = wf.read_text() if name == "workmux" and wf.exists() else None

    for item, dest in plan:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)

    if name == "workmux":
        from rich.markup import escape

        # Resolve here, substitute in _workmux. The module takes plain values and
        # never touches git or the manifest, which is what keeps its tests
        # fixture-free — see wfctl/install/_workmux.py.
        #
        # `agent:` gets the installed/〈--agent〉 agent, or stays commented when
        # there is no single one to mirror (see _resolve_config_agent).
        chosen = _resolve_config_agent(repo_root, agent)

        # The project's name, not this checkout's. `get_repo_root` is
        # `--show-toplevel`, which inside a worktree returns the branch handle —
        # seeding from a worktree would commit `window_prefix: '9-some-branch__'`.
        raw_project = project_name(repo_root)
        proj = install.tmux_safe(raw_project)
        if proj != raw_project:
            console.print(
                f"[dim]ℹ window_prefix: '{raw_project}' → '{proj}' — tmux rewrites "
                ". and : in session names[/dim]",
                soft_wrap=True,
            )

        # Carried across a re-seed, like `agent:` and `window_prefix:` above.
        # `--force` overwrites this file, and this key is where every worktree in
        # the repo lives: restoring the template's `wt` relocates all of them and
        # leaves the directory they are actually in untracked, which is #35's own
        # symptom produced by the command that exists to prevent it.
        kept = install.worktree_dir_line(prior) if prior else None
        patched = install.patch_seed(
            wf.read_text(), agent=chosen, project=proj, worktree_dir_line=kept
        )
        wf.write_text(patched)
        if kept:
            console.print(
                f"[dim]ℹ kept {escape(kept.strip())}[/dim]", soft_wrap=True
            )

        # Gitignore what the config we just wrote declares, not a literal beside
        # it. Read after the write so the two cannot disagree — a second copy of
        # `wt` here is exactly the shadowing #35 is about.
        declared = install.worktree_dir(patched)
        pattern = _ignore_pattern(declared) if declared else None
        if pattern:
            _ensure_gitignored(repo_root, pattern)
        elif declared:
            # Loud, not a fallback, and for the same reason as the branch below:
            # an ignore that matches nothing leaves the real directory tracked
            # while looking like it was handled.
            console.print(
                f"[yellow]⚠[/yellow] worktree_dir: {escape(declared)} — outside this "
                "repo or not a literal path, so nothing gitignored.\n"
                "  workmux resolves it; .gitignore cannot.",
                soft_wrap=True,
            )
        else:
            console.print(
                "[yellow]⚠[/yellow] .workmux.yaml declares no worktree_dir — "
                "nothing gitignored.\n"
                "  Set the key, then ignore that directory by hand.",
                soft_wrap=True,
            )

        # Watch for the surviving placeholder, not for a missing key: if the
        # template renames `window_prefix` upstream, a key check passes at exactly
        # the moment the placeholder does ship. tmux accepts `<` and `>`, so an
        # unsubstituted prefix becomes a real session named `<project>__<branch>`
        # — committed, for everyone on the repo.
        if install.unsubstituted_placeholder(patched):
            console.print(
                f"[yellow]⚠[/yellow] .workmux.yaml still contains "
                f"'{install.PROJECT_PLACEHOLDER}' — the prefix was not substituted.\n"
                "  The template's window_prefix key may have been renamed or "
                "reformatted upstream.\n"
                f"  Fix: set window_prefix: '{proj}__'",
                soft_wrap=True,
            )

    console.print(
        f"[green]✓[/green] Seeded {name} config ({len(plan)} file(s)) "
        f"from wfctl {_wfctl_version()}"
    )


@app.command("tracker-check")
def tracker_check_cmd(
    name: str = typer.Argument(
        ...,
        help="Tracker name — validates .agents/trackers/<name>.json, or the "
        "built-in config for github",
    ),
) -> None:
    """Validate a tracker config; exit non-zero with the specific problems if bad.

    A malformed config doesn't crash `wfctl issue` — it silently disables the
    tracker. This catches the problem instead. Prints `OK: <verbs>` when valid;
    re-run after each fix until it passes.

    The path comes from `tracker.config_path`, the function dispatch reads
    through, so `github` checks the config that runs rather than a copy in the
    repository. The parse stays here because dispatch's loader folds a missing
    file, bad JSON and a non-object document into one "no config", and this
    command exists to say which.
    """
    repo_root = get_repo_root()
    path = tracker.config_path(repo_root, name)
    console.print(f"Checking {path}", markup=False)
    if not path.exists():
        console.print(f"[red]INVALID:[/red] {path} not found")
        raise typer.Exit(1)
    try:
        config = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        console.print(f"[red]INVALID:[/red] {e}")
        raise typer.Exit(1)

    errs = tracker.validate_config(config)
    if errs:
        console.print("[red]INVALID:[/red]")
        for err in errs:
            console.print(f"  - {err}")
        raise typer.Exit(1)
    console.print(f"[green]OK:[/green] {', '.join(config['verbs'])}")


review_app = typer.Typer(
    no_args_is_help=True,
    help="Record which commits each review group has covered on this branch.",
)
# A group for the reason `check` and `store` are: #402's `<noun> <verb>` shape,
# and four review commands under one noun keep `wfctl --help` short. `relay`
# stays top-level because the spec, its design record, and the roster line all
# name it that way (research.md R1).
app.add_typer(review_app, name="review")


def _say(line: str) -> None:
    """Print one line verbatim: no markup, and no folding at the terminal's
    width, since the panel skill parses these lines and a report path holds
    whatever characters the state directory's path does."""
    console.print(line, markup=False, soft_wrap=True, highlight=False)


def _required_groups_or_exit(
    repo_root: Path, branch: str | None, head: str | None = None,
) -> tuple[list[_ReviewGroup], str]:
    """The groups this branch must review, and the trunk ref they were read at.

    The list is the one `wfctl check reviews` requires: the trunk's committed
    `wfctl.json`, plus each group the head's adds (FR-010). The guard reads
    the same list, so a PR that passes here passes there. `head` defaults to
    the checked-out commit.
    """
    from wfctl import _review, _review_config

    try:
        head = head or _review.head_commit(repo_root)
        trunk_ref = _review.trunk_refs(repo_root, branch=branch)[0]
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    groups, problems = _review_config.required_at(repo_root, head, trunk_ref)
    if problems:
        for problem in problems:
            _say(f"✗ {problem}")
        raise typer.Exit(1)
    return groups, trunk_ref


class _LocalGroups(NamedTuple):
    """The groups `review start`, `review groups`, and `relay` accept.
    `override_lines` holds each group's warnings for its local overrides."""

    groups: list[_ReviewGroup]
    trunk: str
    required: set[str]
    override_lines: dict[str, list[str]] = {}


def _review_groups_or_exit(repo_root: Path, branch: str) -> _LocalGroups:
    """The declared groups with this clone's and branch's overrides applied.

    Exits when the override file can't be read or asks for a panel that can't
    run, since falling back to the declared one would run reviewers the user
    replaced.
    """
    from wfctl.evidence import apply_overrides

    local = _declared_groups_or_exit(repo_root, branch)
    data = _overrides_or_exit(repo_root)
    panel = apply_overrides(local.groups, data, None if is_detached(repo_root) else branch)
    if panel.problems:
        for problem in panel.problems:
            _say(f"✗ {problem}")
        raise typer.Exit(1)
    return local._replace(groups=panel.groups, override_lines=panel.lines)


def _overrides_or_exit(repo_root: Path) -> dict:
    from wfctl.evidence import OverrideError, load_overrides

    try:
        return load_overrides(repo_root)
    except OverrideError as e:
        _say(f"✗ {e}")
        _say("  Fix or delete the file in your own terminal.")
        raise typer.Exit(1)


def _declared_groups_or_exit(repo_root: Path, branch: str | None) -> _LocalGroups:
    """Every group the branch must review, plus any group only the working
    tree's `wfctl.json` lists (FR-010a).

    A group's skill and reviewers come from the working tree when it lists the
    group, so a person can change them before committing. Otherwise they come
    from the committed file that lists it, which is how a group the branch
    removed still runs. A group only the working tree lists can run, but
    nothing requires it until it's committed, so a person can try a new group
    before it's enforced.
    """
    from wfctl import _review_config

    working, problems = _review_config.load(repo_root)
    if problems:
        _say(f"✗ {_review_config.CONFIG_PATH}:")
        for problem in problems:
            _say(f"  - {problem}")
        raise typer.Exit(1)
    required, trunk_ref = _required_groups_or_exit(repo_root, branch)
    names = {g.name for g in required}
    by_name = {g.name: g for g in working}
    # Only the trunk marks a group first, so the flag never rides along with
    # the working tree's copy of a group (research R-002).
    groups = [
        replace(by_name[g.name], first=g.first) if g.name in by_name else g
        for g in required
    ]
    groups += [replace(g, first=False) for g in working if g.name not in names]
    trunk = trunk_ref.removeprefix("refs/remotes/origin/").removeprefix("refs/heads/")
    return _LocalGroups(groups, trunk, names)


def _one_line(message: object) -> str:
    """git's and `gh`'s messages on one line, since they often run to several
    and the warning's second line says what to do next."""
    return " ".join(str(message).split())


def _record_review_note(repo_root: Path, sha: str, line: str, again: str) -> bool | None:
    """Add `line` to the commit's review note. Returns True when it added the
    line, False when the note already held it, and None when the write
    failed, after warning that `again` is the command that records it."""
    from wfctl import _review, _review_notes

    try:
        return _review_notes.record(repo_root, sha, line)
    except _review.ReviewError as e:
        _say(f"⚠ couldn't write the review note: {_one_line(e)}")
        _say(f"  Run `{again}` again to record it.")
        return None


def _record_review_lines(
    repo_root: Path, sha: str, lines: Iterable[str], again: str,
) -> bool | None:
    """Add each of `lines` to the commit's note in order, stopping at the first
    one that fails, since a later line can depend on the ones before it.
    Returns what `_record_review_note` does, with True when any was added."""
    added = False
    for line in lines:
        wrote = _record_review_note(repo_root, sha, line, again)
        if wrote is None:
            return None
        added = added or wrote
    return added


def _round_note_lines(repo_root: Path, agent_dir: Path, branch: str, group: str, named_in: Path) -> list[str]:
    """What a completed round adds to its commit's note: today's line, the
    delivery the run started in, and every authorization that still applies.

    The run's own file names the delivery, since another one may have opened
    since it started. A file that can't be read leaves its lines out with a
    warning, since the review is done either way.
    """
    from wfctl import _review, _review_notes
    from wfctl.evidence import DeliveryError, issue_of, read_deliveries, read_run

    lines = [_review_notes.group_line(group)]
    issue = issue_of(repo_root, branch)
    if issue is None:
        return lines
    try:
        ran_in = read_run(named_in)
    except DeliveryError as e:
        _say(f"⚠ {e}, so the note names no delivery")
        return lines
    if ran_in is None:
        return lines
    lines.append(_review_notes.round_line(*ran_in, group))
    try:
        lines += _review_notes.authorization_lines(
            issue.key, read_deliveries(issue)[-1],
            _review.read_sign_off(agent_dir, _branch_id(repo_root, branch)),
        )
    except (DeliveryError, _review.ReviewError) as e:
        _say(f"⚠ {_one_line(e)}, so the note leaves out any added rounds")
    return lines


def _person_note_lines(repo_root: Path, agent_dir: Path, branch: str) -> list[str]:
    """What a person's sign-off adds to its commit's note: today's line, then the
    authorization it follows, whose added rounds it ends. The number comes from
    the saved sign-off, so running the command again writes the same one."""
    from wfctl import _review, _review_notes
    from wfctl.evidence import issue_of

    issue = issue_of(repo_root, branch)
    signed = _review.read_sign_off(agent_dir, _branch_id(repo_root, branch))
    follows = signed.authorization if signed else 0
    ends = [_review_notes.follows_line(issue.key, follows)] if issue and follows else []
    return [_review_notes.SIGN_OFF_LINE, *ends]


def _note_covers_only_reviewed(
    repo_root: Path, agent_dir: Path, group: str, head: str, branch: str,
) -> bool:
    """Whether a note on `head` would mark only reviewed commits as reviewed
    in CI, after warning about the commits when it wouldn't.

    The run stays complete either way, so the guard still allows the PR and
    CI fails it. That disagreement is the point: CI is the check an agent
    can't skip, and a note covering commits nobody reviewed would pass it.
    """
    from wfctl import _review, _review_notes

    again = f"wfctl review check {group}"
    try:
        found = _review_notes.unlisted(repo_root, agent_dir, group, head, branch=branch)
    except _review.ReviewError as e:
        _say(f"⚠ didn't write the review note: {_one_line(e)}")
        _say(f"  Fix that and run `{again}` again to record it.")
        return False
    if not found.commits:
        return True
    n = len(found.commits)
    shas = " ".join(sha[:7] for sha in found.commits)
    _say(
        f"⚠ didn't write the review note: CI would count {n} commit{'s' if n != 1 else ''} "
        f"no {group} run reviewed: {shas}"
    )
    it, isnt = ("it", "It isn't") if n == 1 else ("them", "They aren't")
    if _is_first_group(repo_root, group, head, branch):
        otherwise = (
            f"Otherwise ask the user to sign off on {group} alone: "
            f"{_review.first_sign_off_command(group)}"
        )
    else:
        otherwise = f"Otherwise a person has to sign off on {it} with `wfctl review sign-off`."
    _say(
        f"  {isnt} on origin/{found.trunk}. If origin/{found.trunk} is out of date, run "
        f"git fetch and `{again}` again. {otherwise}"
    )
    return False


def _is_first_group(repo_root: Path, group: str, head: str, branch: str) -> bool:
    """Whether the trunk marks `group` first, best-effort.

    `review check` loads no group list, so a broken `review` key on the trunk
    can't stop a finished review from being recorded (PR-024). This runs only
    once the note is already refused, and any failure reads as False, which
    names the ordinary sign-off the warning gave before the first group
    existed.
    """
    from wfctl import _review, _review_config

    try:
        trunk_ref = _review.trunk_refs(repo_root, branch=branch)[0]
        groups, problems = _review_config.required_at(repo_root, head, trunk_ref)
    except _review.ReviewError:
        return False
    return not problems and any(g.first and g.name == group for g in groups)


def _send_review_notes(repo_root: Path, agent_dir: Path, branch: str) -> None:
    """Send the review notes to `origin`, then rerun the PR's failed `review`
    job so it reads them, printing a line for each.

    A failure warns and leaves the exit code alone, since the review itself
    succeeded and the note is saved here. The rerun warning doesn't name
    `store reviews`, since the notes reached `origin` and it would find
    nothing to send (research R8).
    """
    from wfctl import _review, _review_notes

    try:
        _review_notes.send(repo_root, agent_dir, branch)
    except _review.ReviewError as e:
        _say(f"⚠ couldn't send review notes: {_one_line(e)}")
        _say("  The note is saved here. Run `wfctl store reviews` to send it.")
        return
    except _review.EventNotSaved as e:
        _say(f"⚠ The review notes are sent, but the event for it isn't saved: {_one_line(e)}")
    _say("✓ sent review notes to origin")
    _say_rerun(_review_notes.rerun(repo_root, branch), branch)


def _say_rerun(rerun: _ReviewRerun, branch: str) -> None:
    where = f"PR #{rerun.pr}" if rerun.pr is not None else f"{branch}'s PR"
    if rerun.reran:
        _say(f"↻ reran the failed review check on {where}")
    elif rerun.error is not None:
        _say(f"⚠ couldn't rerun the review check on {where}: {_one_line(rerun.error)}")
        _say("  The notes are on origin. Rerun the review check on the PR to pick them up.")


def _ids(ids: list[str]) -> str:
    """`s3`, `s3 and s4`, or `s3, s4, and s5`."""
    if len(ids) < 3:
        return " and ".join(ids)
    return f"{', '.join(ids[:-1])}, and {ids[-1]}"


@review_app.command("start")
def review_start_cmd(
    group: str = typer.Argument(..., help="The review group to start, such as security."),
    reason: str = typer.Option(
        None, "--reason", help="Why this run was started: first, correction, changed-input, asked, or other.",
    ),
    from_fixes: int = typer.Option(
        None, "--from-fixes", help="How many of the previous run's findings earlier fixes caused.",
    ),
) -> None:
    """Start the next run of a review group, listing its reviewers and where
    their reports go.

    The run covers every commit since the group's last complete run, or since
    the branch left the trunk when it has none. Prints that the group is up to
    date, and writes nothing, when there is nothing new to review. Refuses a
    run past `review.rounds` rounds since the latest sign-off, unless that
    sign-off covers every commit left.
    """
    from wfctl import _review, _review_config
    from wfctl import session as _session

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    if _session.names_no_issue(repo_root, branch):
        if is_detached(repo_root):
            _say("✗ this worktree is on a detached HEAD, so its review rounds have no issue to be counted under.")
            _say("  Switch to a branch that starts with the issue key:")
            _say("    git switch -c <key>-<slug>")
        else:
            _say(f"✗ '{branch}' names no issue, so its review rounds have nothing to be counted under.")
            _say("  Rename the branch to start with its issue key:")
            _say(f"    git branch -m <key>-{branch}")
        raise typer.Exit(1)
    local = _review_groups_or_exit(repo_root, branch)
    groups = local.groups
    chosen = next((g for g in groups if g.name == group), None)
    if chosen is None:
        _say(f"✗ no review group named '{group}'")
        for g in groups:
            _say(f"  {g.name}")
        raise typer.Exit(1)
    # Refused before anything is written, so a bad value uses no round.
    if reason is not None and reason not in _review.REASONS:
        _say(f"✗ --reason is one of {', '.join(_review.REASONS)}, not {reason!r}")
        raise typer.Exit(1)
    if from_fixes is not None and from_fixes < 0:
        _say(f"✗ --from-fixes is a count of 0 or more, not {from_fixes}")
        raise typer.Exit(1)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        for warning in _review.review_trunk(repo_root, None, branch=branch).warnings:
            _say(f"⚠ {warning}")
        trunk_cap = _review.trunk_rounds(repo_root, None, branch=branch)
        trunk_commands = _review.trunk_commands(repo_root, None, branch=branch)
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    if trunk_cap.warning:
        _say(f"⚠ {trunk_cap.warning}")
    cap = trunk_cap.cap
    mine = _review_config.load_rounds(repo_root)
    if mine is not None and mine != cap:
        _say(
            f"⚠ this branch sets review.rounds to {mine}, but wfctl reads {cap} "
            f"from {trunk_cap.ref} until the change merges"
        )
    my_commands = _review_config.load_commands(repo_root)
    if my_commands is not None:
        for line in _review.command_differences(
            my_commands, trunk_commands.commands, trunk_commands.ref,
        ):
            _say(f"⚠ {line}")
    chosen = _review_config.with_commands(chosen, trunk_commands.commands)
    override_lines = local.override_lines.get(group, [])
    for line in override_lines:
        _say(f"⚠ {line}")
    from wfctl.evidence import finding_reader, review_folders

    folders = review_folders(repo_root, branch, agent_dir)
    try:
        started = _review.start(
            repo_root, folders, chosen, branch=branch, cap=cap,
            findings=finding_reader(folders),
            rounds_dir=resolve_round_dir(repo_root, branch),
            commands_ref=trunk_commands.ref, groups=groups, overrides=override_lines,
            notes={"reason": reason, "from_fixes": from_fixes,
                   "method": _review.method(repo_root, trunk_commands.ref)},
        )
    except _review.FirstGroupPending as e:
        _say(f"✗ {e}")
        _say(
            f"  Run wfctl review start {e.first}, commit fixes for what it finds, "
            f"then start {e.group}."
        )
        _say(f"  {_review.first_sign_off_hint(e.first)}")
        raise typer.Exit(1)
    except _review.RoundCapReached as e:
        _say(f"✗ {e}")
        if e.old is not None:
            _say(
                f"  {e.old.count} of these rounds are from an older wfctl and name no "
                f"branch: {e.old.path}"
            )
        for name, ran in e.earlier.items():
            _say(f"  {ran} of them ran while this branch was named {name}")
        # An ordinary sign-off would also waive security and code, which a
        # first group stuck at the cap has no reason to cost.
        if any(g.first and g.name == e.group for g in groups):
            _say(f"  {_review.first_sign_off_hint(e.group)}")
        else:
            _say(_cap_line_under_auto_approve(repo_root, branch, agent_dir, e.cap, e.place))
        raise typer.Exit(1)
    except _review.ReviewError as e:
        _say_review_error(e)
        raise typer.Exit(1)

    since = f" since the sign-off at {started.since[:7]}" if started.since else ""
    if started.sign_off:
        if cap == 0:
            said = f"review.rounds is 0, so {group} doesn't run"
        elif started.rounds > started.limit:
            allows = "review.rounds" if started.limit == cap else "this delivery"
            said = (
                f"{group} has run {started.rounds} rounds{since}, "
                f"more than the {started.limit} {allows} allows"
            )
        else:
            said = f"{group} has run {started.rounds} of {started.limit} rounds{since}"
        if len(started.sign_off) == 1:
            covers = f"the sign-off at {started.sign_off[0][:7]} covers"
        else:
            tips = " and ".join(t[:7] for t in started.sign_off)
            covers = f"the sign-offs at {tips} together cover"
        _say(f"{said}; {covers} every commit left to review")
        return
    if started.run is None:
        _say(f"{group} is up to date at {started.head[:7]}")
        return
    n = len(started.commits)
    delivery = f"delivery {started.delivery} · " if started.delivery else ""
    _say(
        f"{group} run {started.run.number:03d} · {delivery}"
        f"round {started.rounds + 1} of {started.limit}{since} · "
        f"{n} commit{'s' if n != 1 else ''} "
        f"since {started.base[:7]} · head {started.head[:7]}"
    )
    _say(f"run: {folders.run_file(group, started.run.number)}")
    _say(f"reports: {folders.report_dir(group, started.run.number)}/")
    if started.brief is not None:
        _say(f"earlier: {started.brief.line}")
    id_width = max(len(r["id"]) for r in started.reviewers)
    width = max(len(r["model"]) for r in started.reviewers)
    for r in started.reviewers:
        line = f"{r['id']:<{id_width}} {r['model']:<{width}}"
        if "requested_model" in r:
            line += f" model={r['requested_model']}"
        if r["state"] == "unavailable":
            line += " ✗ unavailable"
        elif "command" in r:
            line += f" {r['command']}"
        _say(line.rstrip())
    for model, reason in started.unavailable.items():
        left_out = [r["id"] for r in started.reviewers if r["model"] == model]
        _say(f"⚠ {model}: {reason}; {_ids(left_out)} left out of this run")
    if not started.expected:
        _say(
            f"⚠ no reviewer in {group} can run; the run can't complete until one "
            "can, or a person signs off"
        )


@review_app.command("findings")
def review_findings_cmd(
    group: str = typer.Argument(None, help="The review group whose run the table is for."),
    file: Path = typer.Option(..., "--file", help="The finding table, a JSON list."),
    run: int = typer.Option(None, "--run", help="The run number. Default: the latest completed run."),
    report: str = typer.Option(
        None, "--report", help="Record a round of plan-review or testing-review instead of a group's run."),
) -> None:
    """Record what was decided about each finding of a review.

    For a group's completed run, the table has one entry per finding, and wfctl
    writes `findings.json` beside the run's reports. wfctl numbers each
    report's findings by their severity lines, and refuses the whole table when
    one has no entry, a report holds a finding it can't number, or a commit
    isn't on this branch.

    With `--report`, wfctl reads the spec folder's `plan-review.md` or
    `testing-review.md` and writes one entry for each finding to
    `findings/<review>/<round>.json` there. The table holds only the findings
    you decided, so `[]` is valid, and the rest are recorded as undecided.
    """
    from wfctl import core
    from wfctl.evidence import REVIEWS, FindingsRefused, record_findings, record_round, review_folders

    problem = None
    if report is None and group is None:
        problem = "name a review group, or give --report plan-review or --report testing-review"
    elif report is not None and group is not None:
        problem = "give a review group or --report, not both"
    elif report is not None and run is not None:
        problem = "--run is for a review group; wfctl finds a report's round itself"
    elif report is not None and report not in REVIEWS:
        problem = f"--report takes {' or '.join(REVIEWS)}, not {_one_line(report)}"
    if problem:
        _say(f"✗ {problem}")
        raise typer.Exit(1)

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    try:
        if report is not None:
            recorded = record_round(repo_root, core.feature_dir(branch, repo_root), report, file)
            _say(f"✓ recorded {recorded.count} findings for {report} round {recorded.round:03d}, "
                 f"{recorded.undecided} undecided")
            _say(f"  {recorded.path}")
            return
        folders = review_folders(repo_root, branch, resolve_agent_dir(repo_root, branch))
        done = record_findings(folders, repo_root, group, file, run)
    except FindingsRefused as e:
        for problem in e.problems:
            _say(f"✗ {_one_line(problem)}")
        if e.hint:
            _say(e.hint)
        raise typer.Exit(1)
    _say(f"✓ recorded {done.count} findings for {done.group} run {done.run:03d}")
    _say(f"  {done.path}")


@review_app.command("hold")
def review_hold_cmd(
    title: str = typer.Option(..., "--title", help="One line naming the finding."),
) -> None:
    """Save a security finding the project doesn't let wfctl file, with its
    details read from standard input.

    The file goes in the branch's private folder, where no repository can
    commit it. A second finding never replaces the first.
    """
    from wfctl import _review
    from wfctl.evidence import review_folders

    details = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    folders = review_folders(repo_root, branch, resolve_agent_dir(repo_root, branch))
    try:
        path = _review.hold(folders, title, details)
    except (_review.ReviewError, OSError) as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    _say(f"✓ held finding {path.stem}: {path}")


@review_app.command("check")
def review_check_cmd(
    group: str = typer.Argument(..., help="The review group to check, such as security."),
) -> None:
    """Judge the latest run's reports, print the roster, and complete the run
    when every expected reviewer has a counted report.

    A report counts when it has a `Reviewed: <sha>` line naming the run's
    newest commit and ends with a verdict. Exits 1 while the run is
    incomplete.
    """
    from wfctl import _review, _review_config
    from wfctl.evidence import review_folders

    if not _review_config.PLAIN_NAME.fullmatch(group):
        _say(f"✗ no review group named '{group}'")
        raise typer.Exit(1)
    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        checked = _review.check(review_folders(repo_root, branch, agent_dir), group)
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)

    head = checked.run.head[:7]
    _say(f"{group} run {checked.run.number:03d} · head {head}")
    for line in _review.roster_lines(checked.entries):
        _say(line)
    if checked.complete:
        _say(f"complete: {group} reviewed through {head}")
        _collect_measurement(repo_root, branch)
        if checked.missing:
            if checked.missing == 1:
                reports = "report no longer counts"
            else:
                reports = "reports no longer count"
            _say(f"⚠ {checked.missing} {reports} since the run completed at "
                 f"{checked.run.record['completed_at']}")
        # Every check of a complete run records and sends, not only the one
        # that completed it, so the next check repairs a note whose write or
        # push failed. The name passed `PLAIN_NAME` and the run exists, and no
        # group list is loaded, so a broken `review` key on the trunk can't
        # stop a finished review from being recorded (PR-024).
        again = f"wfctl review check {group}"
        if not _note_covers_only_reviewed(repo_root, agent_dir, group, checked.run.head, branch):
            return
        named_in = checked.run.folders.delivery_file(group, checked.run.number)
        lines = _round_note_lines(repo_root, agent_dir, branch, group, named_in)
        if _record_review_lines(repo_root, checked.run.head, lines, again) is not None:
            _send_review_notes(repo_root, agent_dir, branch)
        return
    if not checked.expected:
        _say(f"incomplete: no reviewer in {group} could run")
    else:
        _say(f"incomplete: {checked.missing} of {checked.expected} expected reports missing")
    raise typer.Exit(1)


@review_app.command("groups")
def review_groups_cmd() -> None:
    """List the review groups in the order they run, with each one's skill and
    reviewers.

    A group the trunk marks `"when": "first"` runs ahead of everything, once
    per branch. Security and code run next, in that order, and every other
    group follows in the order `wfctl.json` lists it.
    """
    repo_root = _get_repo_root_or_exit()
    groups = _review_groups_or_exit(repo_root, resolve_branch(repo_root)).groups
    name_width = max(len(g.name) for g in groups)
    skill_width = max(len(g.skill) for g in groups)
    for g in groups:
        _say(f"{g.name:<{name_width}}  {g.skill:<{skill_width}}  {_roster_of(g)}")


def _roster_of(group: _ReviewGroup) -> str:
    """One run of ids per agent and model, in list order:
    `s1 s2 claude, s3 s4 codex`."""
    runs: list[tuple[str, list[str]]] = []
    for r in group.reviewers:
        label = f"{r.model} {r.requested_model}".rstrip()
        if runs and runs[-1][0] == label:
            runs[-1][1].append(r.id)
        else:
            runs.append((label, [r.id]))
    return ", ".join(f"{' '.join(ids)} {label}" for label, ids in runs)


def _at_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


# The opening words of the two gaps install can't fix: it leaves a file it
# can't parse alone, and it never changes `disableAllHooks`.
_GAP_UNREADABLE = "a readable "
_GAP_HOOKS_OFF = "hooks turned on:"


def _protection_gaps(root: Path, agent: str = "claude") -> list[str]:
    """What `root`'s settings file for `agent` lacks of the worktree guard
    hook and the ask rules wfctl ships, empty when it has all of them.

    Only the file install writes and the guard reads, `settings.json` and not
    `settings.local.json`, so the two can't disagree about whether a rule is
    there. Bob Shell gets no ask rules, since it can't ask, so the guard hook
    is all its file has to carry.

    The file is read the way install reads it, so a blank file is `{}` here
    as it is there. `_read_settings` calls a blank file unreadable, and the
    refusal would then tell the user to hand-edit a file one install repairs.
    """
    rel = _settings_paths(agent)[0]
    copy = _load_settings(root, rel)
    settings, problem = copy.settings, copy.problem
    if settings is None:
        return [f"{_GAP_UNREADABLE}{rel} ({problem})"]
    gaps: list[str] = []
    guard = install.subcommand_of(GUARD_HOOK_COMMAND)
    if install.managed_command(settings, PRETOOL_EVENT, guard) is None:
        gaps.append("the worktree guard hook")
    elif install.managed_matcher(settings, PRETOOL_EVENT, guard) != _hook_matcher(
        agent, PRETOOL_EVENT
    ):
        # A guard scoped to a tool the agent's commands never reach refuses
        # nothing, so it counts as missing.
        gaps.append("the worktree guard hook's tool matcher")
    if agent == "bob":
        # Bob Shell's only hooks-off setting, `disableGlobalHooks`, leaves a
        # project's own hooks running, so there is no Bob form of the
        # `disableAllHooks` gap below.
        return gaps
    if settings.get("disableAllHooks") is True:
        # Claude Code runs no hook at all under this setting, the guard
        # included. Install never changes it, so the line says what to do.
        gaps.append(
            f"{_GAP_HOOKS_OFF} it sets disableAllHooks, which install doesn't "
            "change, so remove it yourself"
        )
    for rule in _managed_permissions("claude"):
        if rule.kind == "ask" and not install.permission_present(
            settings, rule.rule, "ask"
        ):
            gaps.append(f"the ask rule {rule.rule}")
    return gaps


def _refuse_unprotected(what: str) -> None:
    """Exit 1 under Claude Code when the repo's settings lack the worktree
    guard hook or a shipped ask rule, and under Bob Shell when its settings
    lack the guard hook.

    A repo that commits `.claude/settings.json` or `.bob/settings.json` gives
    every new worktree an existing settings file, and an unattended install
    leaves that file unchanged (`settings-edit-asks-first.md`). Without the
    hook, nothing refuses the forms the guard exists for. Under Claude Code,
    without the rules, Claude Code doesn't ask before `wfctl auto-approve on`
    or a person-only command.

    When both hosts' markers are set, both files are checked. A Bob Shell
    started from Claude Code inherits `CLAUDECODE`, a Claude Code started from
    Bob Shell inherits `BOBSHELL_CLI`, and nothing in the environment says
    which one is running the command.

    The check reads the checkout the command runs in, not the folder Claude
    Code launched from, since Claude Code gives that folder to hooks and not
    to the agent's shell. An agent that `cd`s into a protected checkout passes
    it, and the record accepts that gap: the check stops a mistake, not a
    deliberate bypass, as `prompted_host` does for `CLAUDECODE` set by hand.
    """
    from wfctl.evidence import bob_host, claude_code_shell

    agents = [a for a, on in (("bob", bob_host()), ("claude", claude_code_shell())) if on]
    if not agents:
        return
    root = _get_repo_root_or_exit()
    lacking = [(a, gaps) for a in agents if (gaps := _protection_gaps(root, a))]
    if not lacking:
        return
    import shlex

    manifest = _load_manifest(root)
    for agent, gaps in lacking:
        # Quoted and not escaped: `_say` prints without markup, so the escape
        # `_recorded_from` adds for rich would reach the shell as a literal `\`.
        source = manifest.get(agent, {}).get("source")
        frm = f" --from {shlex.quote(source)}" if source else ""
        # A plain install refuses when a rule wfctl recorded was removed, so
        # the line carries `--force`, which asks before restoring it.
        if _permission_drift(root, agent, manifest) is not None:
            frm += " --force"
        rel = _settings_paths(agent)[0]
        _say(f"✗ {what} needs wfctl's protections in {root / rel}, which lacks:")
        for gap in gaps:
            _say(f"    {gap}")
        # An install line for a gap install can't fix would send the user
        # round between install and this refusal.
        if all(g.startswith((_GAP_UNREADABLE, _GAP_HOOKS_OFF)) for g in gaps):
            _say("  Fix the file yourself, then try again.")
            continue
        _say("  Run this in your own terminal, then try again:")
        _say(f"    {_runner(root)} install-skills --agent {agent}{frm}")
    raise typer.Exit(1)


@review_app.command("sign-off")
def review_sign_off_cmd(
    branch_name: str = typer.Option(
        None, "--branch",
        help="Sign off on this branch's tip instead of the checked-out branch.",
    ),
    named_head: str = typer.Option(
        None, "--head",
        help="The sha of the commit you're signing off on. Required when the "
        "agent runs it under Claude Code.",
    ),
    group_name: str = typer.Option(
        None, "--group",
        help="Sign off on the first review group alone, when it can't run. "
        "Every other group still reviews every commit.",
    ),
) -> None:
    """Sign off on the commits no review covered, as a person at a terminal or
    through the agent after you approve it at Claude Code's prompt.

    `--group <name>` signs off on the first review group alone, for when it
    can't run, such as when the CodeRabbit CLI isn't installed. It accepts only
    the trunk's first group, covers no other group, and opens no round window,
    so security and code still review every commit.

    Lists every group's unreviewed commits, then asks you to type the head
    commit's short sha. With no terminal under Claude Code, it skips that
    question, since you already approved the command at the prompt. A sign-off
    covers those commits and none added after them, and the worktree guard
    then allows the pull request. It also gives each review group
    `review.rounds` more rounds. The guard refuses any form of this command
    Claude Code wouldn't ask about.

    `--branch` signs off on another branch's tip without checking it out,
    such as a release branch from the `main` checkout. Switching there and
    back left `main` on the release branch after both 0.31.0 cuts (#845).

    `--head` names the commit the sign-off covers, and the command refuses
    when the branch is anywhere else. Under Claude Code it's required, since
    the prompt shows only the command and the sha is how the user sees which
    commit they're approving.
    """
    from wfctl import _review, _review_notes
    from wfctl.evidence import holding_mode, prompted_host

    # A second obstacle behind the guard, not enforcement: a pseudo-terminal
    # satisfies it, and so does `CLAUDECODE` set by hand (research.md R9).
    prompted = not _at_terminal() and prompted_host()
    if not _at_terminal() and not prompted:
        _say("✗ wfctl review sign-off needs a person at an interactive terminal")
        raise typer.Exit(1)
    _refuse_unprotected("wfctl review sign-off")
    repo_root = _get_repo_root_or_exit()
    if branch_name is None:
        branch = resolve_branch(repo_root)
        head = None
    else:
        branch = branch_name
        try:
            head = _review.branch_tip_matching_origin(repo_root, branch)
        except _review.ReviewError as e:
            _say(f"✗ {e}")
            raise typer.Exit(1)
    groups, _ = _required_groups_or_exit(repo_root, branch, head)
    agent_dir = resolve_agent_dir(repo_root, branch)
    if group_name is not None:
        _sign_off_first_group(
            repo_root, agent_dir, branch, branch_name, head, groups, group_name,
            named_head, prompted,
        )
        return
    try:
        head = head or _review.head_commit(repo_root)
        pending = _review_notes.sign_off_scope(repo_root, agent_dir, groups, head, branch=branch)
        subjects = _review.subjects(repo_root, [c for cs in pending.values() for c in cs])
    except _review_notes.Unlistable as e:
        _exit_unlistable(repo_root, e.cause)
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    again = "wfctl review sign-off" + (f" --branch {branch_name}" if branch_name else "")
    # Before the note repair below, since a repair writes a note too, and one
    # for a commit other than the named one is a sign-off the user didn't see.
    if prompted or named_head is not None:
        refused = _review.named_head_refusal(named_head, head, again)
        if refused:
            _say(refused)
            raise typer.Exit(1)
    if not pending:
        # A sign-off whose note write failed leaves the head signed off here
        # and unreviewed in CI, and signing off again is the only way back to
        # the note (PR-009).
        if _review.signed_off(agent_dir) == head:
            added = _record_review_lines(
                repo_root, head, _person_note_lines(repo_root, agent_dir, branch), again,
            )
            if added is None:
                return
            if added:
                _say(f"✓ recorded the sign-off through {head[:7]} as a review note")
                _send_review_notes(repo_root, agent_dir, branch)
                return
        _say("nothing unreviewed; no sign-off needed")
        return
    for line in _review.pending_lines(pending, subjects):
        _say(line)
    # Counted before the prompt, so a run an agent starts while the person reads
    # it counts against the window this sign-off opens.
    rounds, authorization, earlier = _ended_by_sign_off(repo_root, branch, agent_dir)
    if not prompted:
        _typed_head_or_exit(head)
    # Under the lock the agent's sign-off takes for its last reads and its
    # write, so this one lands before those reads or after that write, never
    # between them. The prompt stays outside, since a person can take minutes.
    # The branch's ID is saved under it too, for the reason `_set_auto_approve`
    # gives. A sign-off still goes through without one, so a release never waits
    # on git's settings.
    no_id = no_event = None
    try:
        with holding_mode(agent_dir):
            if unattributed_state_dir() is not None:
                # The user can move an older wfctl's rounds out of the folder after
                # this. The tally has to hold them too, or the count drops below the
                # saved one, and the group gets a second window when it catches up.
                rounds_dir = resolve_round_dir(repo_root, branch)
                with _review.round_lock(agent_dir, rounds_dir, None):
                    for group, count in rounds.items():
                        _review.bring_tally_up(rounds_dir, group, count)
            try:
                own_id = ensure_branch_id(repo_root, branch)
            except BranchIdError as e:
                own_id, no_id = None, e
            _review.sign_off(
                agent_dir, head, own_id, rounds, branch=branch,
                authorization=authorization, earlier=earlier,
            )
    except _review.EventNotSaved as e:
        no_event = e
    except OSError as e:
        _say(f"✗ Couldn't save the sign-off: {_one_line(e)}")
        raise typer.Exit(1)
    _say(f"✓ signed off through {head[:7]}")
    if no_id is not None:
        _say(
            "⚠ This sign-off covers its commits but opens no more review rounds: "
            f"{_one_line(no_id)}"
        )
    if no_event is not None:
        _say(f"⚠ The sign-off is saved, but its event isn't: {_one_line(no_event)}")
    lines = _person_note_lines(repo_root, agent_dir, branch)
    if _record_review_lines(repo_root, head, lines, again) is not None:
        _send_review_notes(repo_root, agent_dir, branch)


authorize_app = typer.Typer(
    no_args_is_help=True,
    help="Give this branch's issue more review rounds, once the user agrees to it.",
)
review_app.add_typer(authorize_app, name="authorize")


@authorize_app.command("delivery")
def review_authorize_delivery_cmd(
    number: int = typer.Argument(..., help="The delivery to open, one past the open one."),
    reason: str = typer.Option("", "--reason", help="Why the issue needs another delivery."),
) -> None:
    """Open the issue's next delivery, so every review group starts again at
    round 1.

    Run it once the user says the next change on this issue is a delivery of its
    own, such as after the last one merged. It marks no commit as reviewed.
    Under Claude Code, the prompt is the approval. At a terminal, the command
    asks you to type the delivery's number.
    """
    from wfctl import _review
    from wfctl.evidence import DeliveryError, open_delivery

    asked = _authorization_or_exit(number, reason, opens=True)
    before = asked.ledger.delivery
    closing = before.number if before else number - 1
    started = before.started if before else {}
    if not asked.prompted:
        _say(f"This opens delivery {number} of {asked.issue.name} and closes delivery {closing}.")
        _typed_delivery_or_exit(number)
    try:
        opened = open_delivery(asked.repo_root, asked.branch, number, reason.strip(), asked.approved)
    except (DeliveryError, _review.ReviewError) as e:
        _say_review_error(e)
        raise typer.Exit(1)
    except OSError as e:
        _say(f"✗ couldn't save the authorization: {e}. Nothing was authorized.")
        raise typer.Exit(1)
    used = {g: n - started.get(g, 0) for g, n in opened.started.items()}
    said = ", ".join(f"{g} {n}" for g, n in asked.in_run_order(used).items() if n > 0)
    _say(f"✓ opened delivery {number} of {asked.issue.name}; each group has {_rounds_of(asked.cap)}")
    _say(f"  delivery {closing} used: {said or 'no rounds'}")
    _say("  No commit is marked as reviewed.")
    _send_review_notes(asked.repo_root, asked.agent_dir, asked.branch)


@authorize_app.command("rounds", context_settings={"ignore_unknown_options": True})
def review_authorize_rounds_cmd(
    count: str = typer.Argument("", help="How many rounds to add, 1 or more."),
    delivery: int = typer.Option(..., "--delivery", help="The open delivery's number."),
    reason: str = typer.Option("", "--reason", help="Why this work needs more rounds."),
) -> None:
    """Add rounds for every review group to the issue's open delivery.

    Run it once the user wants the same work reviewed further. A sign-off that
    covers every group, or the next delivery, ends the added rounds. It marks no
    commit as reviewed. Under Claude Code, the prompt is the approval. At a
    terminal, the command asks you to type the delivery's number.
    """
    from wfctl import _review
    from wfctl.evidence import DeliveryError, add_rounds

    rounds = int(count) if re.fullmatch(r"[0-9]+", count) else 0
    asked = _authorization_or_exit(delivery, reason, opens=False, rounds=rounds)
    if not asked.prompted:
        _say(f"This adds {_rounds_of(rounds)} to delivery {delivery} of {asked.issue.name}.")
        _typed_delivery_or_exit(delivery)
    try:
        extended, _ = add_rounds(
            asked.repo_root, asked.branch, delivery, rounds, reason.strip(), asked.approved,
        )
    except (DeliveryError, _review.ReviewError) as e:
        _say_review_error(e)
        raise typer.Exit(1)
    except OSError as e:
        _say(f"✗ couldn't save the authorization: {e}. Nothing was authorized.")
        raise typer.Exit(1)
    _say(f"✓ added {_rounds_of(rounds)} to delivery {delivery} of {asked.issue.name}")
    ledger = replace(asked.ledger, deliveries=(*asked.ledger.deliveries[:-1], extended))
    stands = {g.name: ledger.standing(g.name, asked.cap) for g in asked.groups}
    _say("  " + ", ".join(f"{g} {s.used} of {s.limit}" for g, s in stands.items()))
    _say("  No commit is marked as reviewed.")
    _send_review_notes(asked.repo_root, asked.agent_dir, asked.branch)


def _rounds_of(n: int) -> str:
    return f"{n} round" if n == 1 else f"{n} rounds"


@dataclass(frozen=True)
class _Authorization:
    """What `review authorize` read before it asked anyone."""

    repo_root: Path
    branch: str
    agent_dir: Path
    issue: _Issue
    groups: list[_ReviewGroup]
    cap: int
    ledger: _RoundLedger
    prompted: bool

    @property
    def approved(self) -> str:
        return "prompt" if self.prompted else "terminal"

    def in_run_order(self, counts: Mapping[str, int]) -> dict[str, int]:
        """`counts` with the groups the branch runs first, then any other."""
        names = [g.name for g in self.groups if g.name in counts]
        return {g: counts[g] for g in (*names, *(g for g in counts if g not in names))}


def _authorization_or_exit(
    number: int, reason: str, *, opens: bool, rounds: int | None = None,
) -> _Authorization:
    """Everything that refuses an authorization, checked before anyone is asked.

    A state that changes while the person reads is caught by the write, which
    checks the delivery again under the issue's lock.
    """
    from wfctl import _review
    from wfctl.evidence import DeliveryError, check_number, issue_of, prompted_host

    def refuse(line: str) -> NoReturn:
        _say(line)
        raise typer.Exit(1)

    # The sign-off's own check, and no more enforcement than it is there.
    prompted = not _at_terminal() and prompted_host()
    if not _at_terminal() and not prompted:
        refuse("✗ wfctl review authorize needs a person at an interactive terminal")
    _refuse_unprotected("wfctl review authorize")
    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    if unattributed_state_dir() is not None:
        refuse("✗ WFCTL_STATE_DIR is set, so issues may share this state folder (#1212)")
    issue = issue_of(repo_root, branch)
    if issue is None:
        refuse(f"✗ '{branch}' names no issue, so it has no delivery")
    groups, _ = _required_groups_or_exit(repo_root, branch)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        cap = _review.trunk_rounds(repo_root, branch=branch).cap
        if cap == 0:
            refuse("✗ review.rounds is 0, so no review runs. Change it on the trunk first")
        ledger = _review.round_ledger(repo_root, branch, agent_dir, issue.folder, issue)
        check_number(issue, ledger.deliveries, number, opens=opens)
    except (DeliveryError, _review.ReviewError) as e:
        _say_review_error(e)
        raise typer.Exit(1)
    if rounds is not None and rounds < 1:
        refuse("✗ the number of rounds is a whole number of 1 or more")
    if not reason.strip() or _PLACEHOLDER.fullmatch(reason.strip()):
        refuse("✗ --reason has to say why")
    return _Authorization(repo_root, branch, agent_dir, issue, groups, cap, ledger, prompted)


def _typed_delivery_or_exit(number: int) -> None:
    """Ask the person at the terminal to type the delivery's number, and exit
    with nothing written unless they do."""
    try:
        typed = input(f"Type {number} to authorize it: ")
    except EOFError:
        typed = ""
    if typed.strip() != str(number):
        _say("✗ not authorized; nothing written")
        raise typer.Exit(1)


def _ended_by_sign_off(
    repo_root: Path, branch: str, agent_dir: Path,
) -> tuple[dict[str, int], int | None, dict[str, dict[str, int]] | None]:
    """What a person's sign-off ends: each group's rounds so far, the issue's
    latest authorization, and the runs under the branch's earlier names.

    The rounds go into the issue's tally before the user confirms, so one started
    meanwhile gets a later number. If the user cancels, they stay there. The issue
    used them, and this branch's next `review start` would add them too.

    A shared folder has no `issue`, and its counts can include an older wfctl's
    rounds. The command adds those only once the user confirms, since the user can
    cancel and move the old files out instead (`state-folder-per-branch`).

    Either of the last two is None when there is none to end or it can't be read.
    The second case warns and doesn't refuse, since the user's decision about the
    commits doesn't depend on it.
    """
    from wfctl import _review
    from wfctl.evidence import (
        DeliveryError, earlier_name_runs, issue_lock, issue_of, read_deliveries, runs_by_name,
    )

    # Signing off again on the same commit writes nothing, so it can't end them.
    later = "The user's next sign-off, after another commit, ends them."
    rounds = _review.round_counts(agent_dir, resolve_round_dir(repo_root, branch, create=False))
    authorization, earlier = None, None
    issue = issue_of(repo_root, branch)
    try:
        if issue is not None:
            with issue_lock(issue):
                # Read first, since it notices a lost tally, and adding to one hides that.
                deliveries = read_deliveries(issue)
                rounds = _review.bring_tally_to_counts(agent_dir, issue.folder)
            authorization = max(d.last_authorization for d in deliveries)
    except DeliveryError as e:
        _say(
            f"⚠ {e}, so this sign-off couldn't end any added rounds, and the agent can't "
            "sign off at the cap until a later sign-off"
        )
        _say(f"  {e.remedy}. {later}")
    try:
        earlier = runs_by_name(earlier_name_runs(repo_root, branch))
    except DeliveryError as e:
        _say(f"⚠ {e}, so the earlier rounds still count")
        _say(f"  {e.remedy}. {later}")
    return rounds, authorization, earlier


def _say_review_error(error: Exception) -> None:
    """Print why a review command refused, and the step that fixes it when the
    error carries one."""
    _say(f"✗ {error}")
    remedy = getattr(error, "remedy", None)
    if remedy:
        _say(f"  {remedy}")


@review_app.command("agent-sign-off")
def review_agent_sign_off_cmd(
    named_head: str = typer.Option(
        ..., "--head", help="The sha of the branch's tip, the commit the sign-off covers.",
    ),
) -> None:
    """Sign off on the branch's tip as auto-approve, once the round cap ends
    the review.

    It runs only while auto-approve is on with a grant behind it, and only
    when every group that owes commits has used `review.rounds` rounds since
    the user's last sign-off, each group's last run completed, and no group's
    last completed run reports a blocker or, in a security group, any finding.
    Otherwise the user signs off with `wfctl review sign-off`.

    The sign-off covers the tip for the guard and for CI, which counts it only
    after recounting the rounds from the review notes. It gives no group more
    rounds, and a second one waits for the user's sign-off
    (`agent-signs-off-at-round-cap`).
    """
    from wfctl import _review, _review_notes
    from wfctl.evidence import (
        auto_approve,
        holding_mode,
        issue_of,
        newest_is_grant,
        review_folders,
        revoked,
    )

    _refuse_unprotected("wfctl review agent-sign-off")
    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        head = _review.head_commit(repo_root)
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    short = head[:7]
    stop = f"  The run stops here. Ask the user to sign off with wfctl review sign-off --head {short}."

    def refuse(*lines: str) -> NoReturn:
        for line in lines:
            _say(line)
        raise typer.Exit(1)

    own_id = _branch_id(repo_root, branch)
    if not auto_approve(agent_dir, own_id):
        reason = revoked(agent_dir)
        why = f"wfctl turned it off: {reason}" if reason else "it's off"
        refuse(f"✗ wfctl review agent-sign-off runs only while auto-approve is on, and {why}.", stop)
    if not newest_is_grant(agent_dir, own_id):
        refuse(
            "✗ wfctl review agent-sign-off found auto-approve on with no grant behind it "
            "in the event log.",
            "  The run stops here. Ask the user to run wfctl auto-approve on, or to sign "
            f"off with wfctl review sign-off --head {short}.",
        )
    named = named_head.strip().lower()
    if not head.startswith(named) or len(named) < 7:
        refuse(
            f"✗ --head {named} isn't the tip, which is {short}. Nothing written.",
            f"  Run it again with --head {short}.",
        )
    groups, _ = _required_groups_or_exit(repo_root, branch, head)
    again = f"wfctl review agent-sign-off --head {short}"
    issue = issue_of(repo_root, branch)
    rounds_dir = resolve_round_dir(repo_root, branch, create=False)

    def read_ledger() -> _RoundLedger:
        return _review.round_ledger(repo_root, branch, agent_dir, rounds_dir, issue)

    def note_lines(counted: _RoundLedger) -> tuple[str, ...]:
        # The sign-off's own line goes last, since CI counts it only beside the
        # lines that say how many rounds it needed.
        return (*counted.agent_lines(issue), _review_notes.AGENT_SIGN_OFF_LINE)
    try:
        person = _review.signed_off(agent_dir)
        if _review.agent_sign_off_unreadable(agent_dir):
            refuse(
                f"✗ wfctl can't read {_review.agent_sign_off_path(agent_dir)}, so it can't "
                "tell whether auto-approve already signed off since the user's last sign-off.",
                "  A person's sign-off doesn't rewrite the file, so this refusal stays until "
                "the user deletes it.",
                stop,
            )
        earlier = _review.agent_signed_off(agent_dir)
        if earlier is not None and earlier.sha == head and earlier.after == person:
            # The state file is written before the note, so a failed note write
            # is repaired by running the command again (research R3b).
            added = _record_review_lines(repo_root, head, note_lines(read_ledger()), again)
            if added is None:
                raise typer.Exit(1)
            if not added:
                _say(f"auto-approve already signed off through {short}")
                return
            _say(f"✓ recorded auto-approve's sign-off through {short} as a review note")
            _send_review_notes(repo_root, agent_dir, branch)
            return
        cap = _review.trunk_rounds(repo_root, branch=branch).cap
        if cap < 1:
            refuse("✗ review.rounds is 0, so every change needs the user's sign-off.", stop)
        last, signed, first_signed = _review.coverage_from_state(agent_dir, groups, agent=False)
        owing = _review.unreviewed(
            repo_root, groups, head, last, signed, first_signed, branch=branch,
        )
        if not owing:
            _say("nothing unreviewed; no sign-off needed")
            return
        if earlier is not None and earlier.after == person:
            refuse(
                f"✗ auto-approve already signed off at {earlier.sha[:7]} since the user's "
                "last sign-off.",
                stop,
            )
        for g in groups:
            if g.first and g.name in owing:
                refuse(
                    f"✗ {g.name} hasn't reviewed this branch, and the trunk runs it first.",
                    f"  Run wfctl review start {g.name}, then ask again.",
                )
        folders = review_folders(repo_root, branch, agent_dir)
        # Before the rounds left, since a group capped by old rounds keeps the
        # sign-off refused whatever another group's next round finds.
        for g in groups:
            if g.name in owing and _review.old_rounds_reach_cap(agent_dir, g.name, own_id, cap):
                refuse(
                    f"✗ {g.name} reached the cap on rounds from an older wfctl, which name "
                    "no branch.",
                    stop,
                )
        ledger = read_ledger()
        if names := ledger.unaccepted_names():
            refuse(
                f"✗ this branch ran reviews as {' and '.join(names)}, so a person has to sign off",
                stop,
            )
        for g in groups:
            if g.name not in owing:
                continue
            stands = ledger.standing(g.name, cap)
            if stands.used < stands.limit:
                start = ledger.since(g.name)
                if start:
                    since = f" since the sign-off at {start[:7]}"
                elif issue and ledger.delivery:
                    since = f" in delivery {ledger.delivery.number} of {issue.name}"
                else:
                    since = " on this branch"
                refuse(
                    f"✗ {g.name} has run {stands.used} of {stands.limit} rounds{since}.",
                    f"  Run wfctl review start {g.name} for its next round, then ask again.",
                )
        for g in groups:
            if g.name not in owing:
                continue
            stands = ledger.standing(g.name, cap)
            if said := ledger.ran_elsewhere(g.name, stands):
                refuse(f"✗ {said}, so a person has to sign off", stop)
            place = ledger.place(repo_root, issue, g.name, stands, head)
            if place is not None and not place.agent_can_read:
                refuse(f"✗ {place.line(g.name)}, so a person has to sign off", stop)
        for g in groups:
            latest = _review.latest_run(folders, g.name)
            if g.name in owing and latest is not None and not latest.record.get("completed_at"):
                refuse(f"✗ {g.name} run {latest.number:03d} hasn't completed.", stop)
        for g in groups:
            found = _review.last_run_blocker(folders, g, own_id, rounds_dir)
            if found is not None:
                said = "reports a blocker:" if found.counted else "has"
                refuse(
                    f"✗ {g.name} run {found.run:03d}: {found.reviewer} {said} "
                    f"{found.line.strip()}",
                    stop,
                )
        recount = _review_notes.agent_sign_off_counts(
            repo_root, head, groups, cap, branch=branch, adding=ledger.agent_lines(issue),
        )
    except _review.ReviewError as e:
        _say_review_error(e)
        raise typer.Exit(1)
    ci = "so the review check on GitHub wouldn't count this sign-off."
    if recount.first_owed is not None:
        refuse(f"✗ The review notes show {recount.first_owed} never reviewed this branch, {ci}", stop)
    if recount.repeat is not None:
        refuse(
            f"✗ The review notes show auto-approve already signed off at {recount.repeat[:7]} "
            f"since the user's last sign-off, {ci}",
            stop,
        )
    if recount.no_issue:
        refuse(
            "✗ The review notes on this branch name an issue's delivery, and this sign-off "
            f"would name none, {ci}",
            stop,
        )
    if recount.shortfall is not None:
        name, noted, start = recount.shortfall
        window = f"since {start[:7]}" if start else "on this branch"
        refuse(
            f"✗ The review notes show {name} reviewed on {noted} of {recount.limit} commits {window}, {ci}",
            stop,
        )
    # The grant is read again under the lock `auto-approve off` takes, so a
    # user who turns the mode off while the checks above run isn't overruled
    # by a write that lands after. The person's sign-off and the earlier agent
    # sign-off are read again under it too, and both of their writers take
    # it, so neither can land between these reads and the write. A commit
    # takes no lock, so the tip read only narrows that window: a commit made
    # after it isn't covered, since the sign-off names `head`.
    #
    # The round lock is inside it, since `review authorize` takes that one to
    # add rounds. Every command that takes both takes them in this order.
    with holding_mode(agent_dir), _review.round_lock(agent_dir, rounds_dir, issue):
        own_id = _branch_id(repo_root, branch)
        if not (auto_approve(agent_dir, own_id) and newest_is_grant(agent_dir, own_id)):
            refuse(
                "✗ auto-approve was turned off while wfctl review agent-sign-off ran. "
                "Nothing written.",
                stop,
            )
        try:
            moved = _review.head_commit(repo_root) != head
            person_now = _review.signed_off(agent_dir)
        except _review.ReviewError as e:
            refuse(f"✗ {e}. Nothing written.", stop)
        if person_now != person:
            refuse(
                "✗ The user signed off while wfctl review agent-sign-off ran. Nothing written.",
                stop,
            )
        if moved:
            refuse(
                f"✗ The branch tip moved off {short} while wfctl review agent-sign-off ran. "
                "Nothing written.",
                stop,
            )
        if _review.agent_sign_off_unreadable(agent_dir):
            refuse(
                f"✗ wfctl can't read {_review.agent_sign_off_path(agent_dir)}. Nothing written.",
                stop,
            )
        current = _review.agent_signed_off(agent_dir)
        if current is not None and current.after == person and current.sha != head:
            refuse(
                f"✗ auto-approve already signed off at {current.sha[:7]} since the user's "
                "last sign-off, from another run. Nothing written.",
                stop,
            )
        checked = ledger.deliveries
        try:
            ledger = read_ledger()
        except _review.ReviewError as e:
            _say_review_error(e)
            raise typer.Exit(1)
        for name in owing:
            stands = ledger.standing(name, cap)
            if stands.used < stands.limit:
                refuse(
                    f"✗ {name} has run {stands.used} of {stands.limit} rounds, since the user "
                    "added some while wfctl review agent-sign-off ran. Nothing written.",
                    f"  Run wfctl review start {name} for its next round, then ask again.",
                )
        # A group can be back at its limit because another branch ran the added
        # round, and the checks above never read that round's reports. With no
        # record, both reads make up delivery 1, so their times differ.
        if issue and issue.record.exists() and ledger.deliveries != checked:
            refuse(
                "✗ The user authorized more review while wfctl review agent-sign-off ran. "
                "Nothing written.",
                stop,
            )
        _review.agent_sign_off(agent_dir, head, person, branch=branch)
    _say(f"✓ signed off through {short} as auto-approve")
    _say(
        f"  Name this sign-off and {short} in the PR body, with the issues filed "
        "for unfixed nonmaterial findings."
    )
    if _record_review_lines(repo_root, head, note_lines(ledger), again) is None:
        raise typer.Exit(1)
    _send_review_notes(repo_root, agent_dir, branch)


def _ask_at_cap(repo_root: Path, branch: str, place: _CapPlace | None) -> str:
    """The lines that ask the user what to do at the cap, the same ones `wfctl
    status` prints."""
    from wfctl import _evidence, _review

    return _evidence.ask_at_cap(
        place, _review.pending_at_head(repo_root, branch, for_status=True),
    )


def _cap_line_under_auto_approve(
    repo_root: Path, branch: str, agent_dir: Path, cap: int,
    place: _CapPlace | None,
) -> str:
    """The lines under the cap refusal for any group but the first.

    Under auto-approve the cap ends the review, and the agent's own command
    checks the rest (`agent-signs-off-at-round-cap`). A group that owes commits
    and has rounds left runs first, whatever its last round said, since its
    next round can clear a blocker or an open run of its own. It runs only
    while `agent_sign_off_open` holds, since no round can add a grant or undo
    an earlier agent sign-off, and the line asks the user otherwise. Once
    every such group is capped, the line names the agent's sign-off only when
    `agent_may_sign` says it can succeed, notes recount included, since the
    skills file issues on that line before they sign off. When the user has to
    decide instead, it prints `_ask_at_cap`. It reads the coverage
    status reads, so the two can't disagree.
    """
    from wfctl import _review
    from wfctl.evidence import auto_approve

    if cap < 1 or not auto_approve(agent_dir, _branch_id(repo_root, branch)):
        return _ask_at_cap(repo_root, branch, place)
    # A person's sign-off doesn't rewrite the file, and the agent never runs
    # its own command once this line asks, so this is where the user hears of it.
    if _review.agent_sign_off_unreadable(agent_dir):
        return (
            f"{_ask_at_cap(repo_root, branch, place)}\n"
            f"  wfctl can't read {_review.agent_sign_off_path(agent_dir)}, "
            "and a person's sign-off doesn't rewrite it, so the agent can't sign off at "
            "the cap until the user deletes it."
        )
    # The coverage check judges this commit, so the line names the commit it
    # judged. The read after it asks the user when a commit landed meanwhile,
    # since the agent's command would refuse a `--head` that isn't the tip.
    try:
        head = _review.head_commit(repo_root)
    except _review.ReviewError:
        return _ask_at_cap(repo_root, branch, place)
    coverage = _review.pending_at_head(repo_root, branch, head=head, for_status=True)
    if coverage.error is not None:
        return _ask_at_cap(repo_root, branch, place)
    left = [g for g in coverage.pending if g not in coverage.capped]
    if left and coverage.agent_sign_off_open:
        return (
            f"  Auto-approve is on: run wfctl review start {left[0]} for its next round "
            "first, and file nothing yet. The agent signs off once every group that owes "
            "commits has used its rounds."
        )
    if not coverage.agent_may_sign:
        return _ask_at_cap(repo_root, branch, place)
    try:
        if _review.head_commit(repo_root) != head:
            return _ask_at_cap(repo_root, branch, place)
    except _review.ReviewError:
        return _ask_at_cap(repo_root, branch, place)
    return (
        "  Auto-approve is on: on a blocker, any security finding, a material finding "
        "that wasn't fixed or couldn't be checked in any round since the user's last "
        "sign-off, an open "
        "test-plan question, or a testing policy departure opening-a-change Step 1 "
        "lists, ask the user and file nothing. Otherwise file the nonmaterial findings "
        "you didn't fix, then run "
        f"wfctl review agent-sign-off --head {head[:7]}."
    )


def _unlisted_or_exit(
    repo_root: Path,
    agent_dir: Path,
    group: str,
    head: str,
    branch: str,
    signed_here: Sequence[str],
) -> tuple[str, ...]:
    """The commits CI would count as signed off for `group` that no run
    listed, leaving out those the last sign-off here covers. Exits when they
    can't be listed, since a note written anyway would cover whatever CI
    finds.
    """
    from wfctl import _review, _review_notes

    try:
        extra = _review_notes.unlisted(repo_root, agent_dir, group, head, branch=branch).commits
    except _review.ReviewError as e:
        _exit_unlistable(repo_root, e)
    return tuple(c for c in extra if not _review.is_under(repo_root, c, signed_here))


def _exit_unlistable(repo_root: Path, e: Exception) -> NoReturn:
    """Refuse a sign-off whose commits can't be listed.

    A repository with no `origin` refuses too. An origin added later receives
    the note from `wfctl store reviews`, and CI would read it as covering
    commits nobody was shown.
    """
    from wfctl import _review, _review_notes

    _say(f"✗ can't list the commits CI would count as signed off: {e}")
    if isinstance(e, (_review.NoTrunk, _review.NoRemoteTrunk)):
        if _review_notes.has_origin(repo_root):
            _say("  Check trunk in wfctl.json and git fetch, then sign off again.")
        else:
            _say("  Add an origin remote and push the trunk, then sign off again.")
    raise typer.Exit(1)


def _typed_head_or_exit(head: str) -> None:
    """Ask the person at the terminal to type the head's short sha, and exit
    with no sign-off written unless they do.

    An agent's shell has no terminal to type into, so there the user's yes at
    the host's prompt stands in for the typed sha. That yes comes before the
    commits are listed, which is why `--head` is required there: the sha in
    the command is what the user saw.
    """
    try:
        typed = input(f"Type {head[:7]} to sign off on these commits: ")
    except EOFError:
        typed = ""
    if typed.strip() != head[:7]:
        _say("✗ not signed off")
        raise typer.Exit(1)


def _sign_off_first_group(
    repo_root: Path,
    agent_dir: Path,
    branch: str,
    branch_name: str | None,
    head: str | None,
    groups: list[_ReviewGroup],
    name: str,
    named_head: str | None,
    prompted: bool,
) -> None:
    """`review sign-off --group`: a sign-off covering the first group alone.

    Only the trunk's first group, because a sign-off for any single group would
    let a person skip security alone (`first-review-group-sign-off.md`). It
    takes `--head` the same way as the ordinary form, since the sha in the
    command is what the user approves at the prompt.
    """
    from wfctl import _review, _review_notes

    first = next((g for g in groups if g.first), None)
    if first is None:
        _say("✗ this repository has no first review group, so --group has nothing to sign off")
        raise typer.Exit(1)
    if name != first.name:
        _say(f"✗ only the first group can be signed off alone, and that's {first.name}")
        _say("  To sign off every group, run wfctl review sign-off without --group.")
        raise typer.Exit(1)
    again = (
        "wfctl review sign-off" + (f" --branch {branch_name}" if branch_name else "")
        + f" --group {first.name}"
    )
    try:
        head = head or _review.head_commit(repo_root)
        last, local_sign_off, first_signed = _review.coverage_from_state(agent_dir, [first], agent=False)
        owed = _review.unreviewed(
            repo_root, [first], head, last, local_sign_off, first_signed, branch=branch,
        ).get(first.name, ())
        # The note covers what CI counts, which can include a commit only the
        # local `main` has, so the person sees those too, as the ordinary
        # sign-off shows them. A first group that has reviewed owes them
        # nothing either, under the rule CI applies, though measured here against
        # the local trunk rather than CI's `origin` one. That rule is asked
        # directly rather than read from an empty `owed`, since a branch with
        # no commits of its own owes nothing locally while CI still counts
        # every commit only the local `main` has. A commit under the first
        # group's own sign-off is left out as well: on such a branch that
        # sign-off can only land on a commit the local `main` has, where the
        # local rule never sees it, so it would list the same commit again on
        # every run. The review is read from the notes, not the state
        # directory, since `review check` can complete a run and still refuse
        # its note, and this sign-off is then the way to the note CI lacks. A
        # first-group sign-off saved here counts as well, since a person
        # approved it and only its note is missing.
        n_last, n_signed, n_first = _review_notes.coverage_from_notes(
            repo_root, head, [first], branch=branch, agent=False,
        )
        if not _review.reviewed_on_branch(
            repo_root, head, first.name, n_last, n_signed, (*n_first, *first_signed), None,
            branch=branch, trunk=None,
        ):
            extra = _unlisted_or_exit(
                repo_root, agent_dir, first.name, head, branch,
                _review.present_tips(repo_root, [*local_sign_off, *first_signed]),
            )
            owed = tuple(dict.fromkeys((*extra, *owed)))
        subjects = _review.subjects(repo_root, list(owed))
        # A sign-off whose note write failed leaves the guard passing and CI
        # failing, and running this again is the way back to the note. An
        # ordinary sign-off would also skip security and code (PR-014). The
        # signed-off commit can sit below HEAD, since the first group's
        # sign-off covers the whole branch and a commit made before the retry
        # leaves nothing owed. The note goes on the commit the user approved.
        saved = None if owed else _review.first_signed_off(agent_dir, [first])
        if saved and not (
            _review.present_tips(repo_root, [saved])
            and _review.is_under(repo_root, saved, [head])
        ):
            saved = None
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    if prompted or named_head is not None:
        refused = _review.named_head_refusal(named_head, head, again)
        # A repair writes no new approval, so `--head` may name the commit the
        # user approved the first time, which is the sha the earlier prompt
        # showed and the one the failure told them to run again.
        if refused and saved:
            refused = _review.named_head_refusal(named_head, saved, again)
        if refused:
            _say(refused)
            raise typer.Exit(1)
    line = _review_notes.first_sign_off_line(first.name)
    if not owed:
        if saved:
            added = _record_review_note(repo_root, saved, line, again)
            if added is None:
                return
            if added:
                _say(f"✓ recorded the {first.name} sign-off through {saved[:7]} as a review note")
                _send_review_notes(repo_root, agent_dir, branch)
                return
        _say(f"{first.name} has nothing unreviewed; no sign-off needed")
        return
    for pending_line in _review.pending_lines({first.name: owed}, subjects):
        _say(pending_line)
    if not prompted:
        _typed_head_or_exit(head)
    _review.first_sign_off(agent_dir, head, first.name, branch=branch)
    _say(f"✓ signed off {first.name} at {head[:7]}; security and code still review every commit")
    if _record_review_note(repo_root, head, line, again) is not None:
        _send_review_notes(repo_root, agent_dir, branch)


@app.command("relay")
def relay_cmd(
    reviewer: str = typer.Argument(..., help="The reviewer's id, such as s2."),
    reason: str = typer.Option(
        None, "--reason", help="Why the reviewer couldn't write its own report.",
    ),
    source: Path = typer.Option(
        None, "--from", help="The file holding the reviewer's report.",
    ),
) -> None:
    """Save the report of a reviewer that was blocked from writing it.

    The report is saved under the reviewer's id in its group's latest run,
    marked as relayed with the reason, and the roster shows that reason. It is
    read only from the file `--from` names, never from stdin, so a report
    can't travel in the command's text, where the worktree guard would match
    the commands it quotes.
    """
    from wfctl import _review
    from wfctl.evidence import review_folders

    if reason is None or not reason.strip():
        _say("✗ a relay needs --reason saying why the reviewer couldn't write")
        raise typer.Exit(1)
    if source is None:
        _say("✗ a relay needs --from naming the file that holds the report")
        raise typer.Exit(1)
    # A regular file only. `/dev/stdin` and `<(…)` would read a heredoc, which
    # puts the report back in the command's text.
    if source.exists() and not source.is_file():
        _say(f"✗ can't read {source}: not a regular file")
        raise typer.Exit(1)
    try:
        text = source.read_text()
    except (OSError, UnicodeDecodeError) as e:
        _say(f"✗ can't read {source}: {e.strerror if isinstance(e, OSError) else e}")
        raise typer.Exit(1)
    if not text.strip():
        _say(f"✗ {source} is empty; nothing to relay for {reviewer}")
        raise typer.Exit(1)

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    local = _review_groups_or_exit(repo_root, branch)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        saved = _review.relay(
            review_folders(repo_root, branch, agent_dir), local.groups, reviewer, reason, text,
            trunk=local.trunk, required=local.required,
        )
    except _review.ReviewError as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    _say(f"✓ {reviewer} relayed: {saved}")


config_app = typer.Typer(no_args_is_help=True, help="Read and change local settings.")
app.add_typer(config_app, name="config")


def _complete_review_group(incomplete: str) -> list[str]:
    """The group names Tab offers: the working tree's `wfctl.json` plus the
    default groups. A completion can't print an error, so a file it can't read
    leaves the defaults."""
    from wfctl import _review_config

    try:
        groups, problems = _review_config.load(get_repo_root())
    except Exception:
        groups, problems = [], ["unreadable"]
    if problems:
        groups, _ = _review_config.parse(None)
    return [g.name for g in groups if g.name.startswith(incomplete)]


@config_app.command("review")
def config_review_cmd(
    group: str = typer.Argument(
        None, help="The review group, such as code.", autocompletion=_complete_review_group,
    ),
    model: str = typer.Option(None, "--model", "-m", help="The model its reviewers use."),
    agent: str = typer.Option(None, "--agent", "-a", help="Which agent the change is for."),
    count: int = typer.Option(None, "--count", "-c", help="How many reviewers; 0 drops them."),
    rounds: int = typer.Option(None, "--rounds", "-r", help="Always refused."),
    local: bool = typer.Option(False, "--local", "-l", help="This clone (the default)."),
    branch_scope: bool = typer.Option(False, "--branch", "-b", help="This branch only."),
    unset: bool = typer.Option(False, "--unset", "-u", help="Remove an override."),
    show_origin: bool = typer.Option(
        False, "--show-origin", "-o", help="Where each value comes from.",
    ),
) -> None:
    """Read the review panel, or override it for this clone or branch.

    With no option but --show-origin, this reads and changes nothing. A write
    applies in every worktree of this clone unless you give --branch, and no
    commit carries it. --unset removes what you name: a group, one agent of it
    with --agent, or every override at the scope.

    The round cap can't be overridden: it's review.rounds in the trunk's
    wfctl.json. An agent such as codex takes no --model, since its model is
    part of its command in review.commands on the trunk.
    """
    from wfctl.evidence import Request

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    reviewed = _branch_under_review(repo_root, branch)
    # `is not None`, so an empty value is refused as a write instead of
    # reading as no option at all.
    writes = any((model is not None, agent is not None, count is not None,
                  rounds is not None, local, branch_scope, unset))
    if not writes:
        _show_review_panel(repo_root, branch, reviewed, group, show_origin)
        return
    _refuse_unasked_write()
    _write_review_override(repo_root, branch, reviewed, Request(
        group=group, agent=agent, model=model, count=count, rounds=rounds,
        local=local, branch_scope=branch_scope, unset=unset,
    ))


def _branch_under_review(repo_root: Path, branch: str) -> str | None:
    """`branch`, or None when it's the trunk.

    The trunk lookups refuse the trunk as the branch under review, which is
    right for a review and wrong here: the main checkout is where a person
    runs `config review` in their own terminal, and on the trunk the groups
    to show are the trunk's own.
    """
    from wfctl import _review

    try:
        trunk = _review.review_trunk(repo_root).name.removeprefix("origin/")
    except _review.ReviewError:
        return branch
    return None if trunk == branch else branch


def _refuse_unasked_write() -> None:
    """Exit 1 where nothing would ask the user before the write.

    Under Claude Code the guard hook asks, so the hook has to be installed.
    Codex and Bob Shell can't ask. Any other shell has no marker to read, so it
    needs a terminal, which an agent's shell doesn't have.
    """
    from wfctl.evidence import bob_host, claude_code_shell, codex_shell

    if codex_shell() or bob_host():
        _say("✗ this agent can't ask you before a change to your review settings.")
        _say("  Run the command in your own terminal.")
        raise typer.Exit(1)
    if claude_code_shell():
        _refuse_unprotected("wfctl config review")
        return
    if not _at_terminal():
        _say("✗ a change to your review settings needs a terminal; run it in your own.")
        raise typer.Exit(1)


def _show_review_panel(
    repo_root: Path, branch: str, reviewed: str | None, group: str | None, show_origin: bool,
) -> None:
    from wfctl.evidence import apply_overrides

    declared = _declared_groups_or_exit(repo_root, reviewed).groups
    data = _overrides_or_exit(repo_root)
    panel = apply_overrides(declared, data, None if is_detached(repo_root) else branch)
    shown = [g for g in panel.groups if group in (None, g.name)]
    if not shown:
        _say(f"✗ no review group named '{group}'")
        for g in panel.groups:
            _say(f"  {g.name}")
        raise typer.Exit(1)
    name_width = max(len(g.name) for g in shown)
    skill_width = max(len(g.skill) for g in shown)
    for g in shown:
        if not show_origin:
            _say(f"{g.name:<{name_width}}  {g.skill:<{skill_width}}  {_roster_of(g)}")
            continue
        for (name, agent), source in panel.sources.items():
            if name != g.name:
                continue
            mine = [r for r in g.reviewers if r.model == agent]
            # From the source, since an agent whose count is 0 has no reviewer
            # left to carry it.
            asked = panel.models.get((name, agent), "")
            model = f"model {asked} ({source['model']})" if asked else "model not set"
            _say(f"{name}  {agent}  count {len(mine)} ({source['count']})  {model}")
    if panel.problems:
        for problem in panel.problems:
            _say(f"✗ {problem}")
        raise typer.Exit(1)


def _write_review_override(
    repo_root: Path, branch: str, reviewed: str | None, request: _Request,
) -> None:
    from wfctl import _review, _review_config
    from wfctl.evidence import (
        OverrideError,
        Refused,
        change_overrides,
        load_overrides,
        locking_overrides,
        save_overrides,
    )

    declared = _declared_groups_or_exit(repo_root, reviewed).groups
    try:
        commands = _review.trunk_commands(repo_root, None, branch=reviewed).commands
        trunk_ref = _review.trunk_refs(repo_root, branch=reviewed)[0]
        # Read at the trunk alone, so a group only this branch adds isn't shared.
        trunk_groups, _ = _review_config.required_at(repo_root, trunk_ref, trunk_ref)
        with locking_overrides(repo_root):
            change = change_overrides(
                load_overrides(repo_root), declared, request,
                branch=None if is_detached(repo_root) else branch, commands=commands,
                shared=trunk_groups,
            )
            save_overrides(repo_root, change.data)
    except OverrideError as e:
        _say(f"✗ {e}")
        _say("  Fix or delete the file in your own terminal.")
        raise typer.Exit(1)
    except (Refused, _review.ReviewError) as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    for line in change.lines:
        _say(line)


check_app = typer.Typer(
    no_args_is_help=True, help="Check a repository's configuration and its spec store.",
)
# A new group rather than a peer of `tracker-check`/`check-body`'s existing
# hyphenated shape: #402 proposes `check <thing>` — noun group plus verb for
# anything with an object — and is open, so the direction is where the argument
# is going rather than somewhere it has arrived. Naming this one into the
# grouped form from its first commit costs nothing if #402 settles that way and
# leaves one verb to rename if it does not. Renaming the other two here would be
# a drive-by on a surface this feature does not otherwise touch, and it is
# #402's to do either way.
app.add_typer(check_app, name="check")


store_app = typer.Typer(
    no_args_is_help=True,
    help="Keep what a branch wrote where a worktree removal won't delete it.",
)
# A group for the reason `check` is one: #402's `<noun> <verb>` shape. The noun
# is the action and the object follows, so a later `store` of something other
# than specs has a place to go without a new top-level verb.
app.add_typer(store_app, name="store")


scope_app = typer.Typer(
    no_args_is_help=True,
    help="Keep the scope a branch agreed to, and see whether the issue changed since.",
)
app.add_typer(scope_app, name="scope")


@scope_app.command("check")
def scope_check_cmd() -> None:
    """Compare the issue with the branch's agreed scope. It writes nothing.

    It exits 0 when the issue matches, or when someone has already settled the
    change. It exits 1 on a change nobody has settled, and 2 when there's
    nothing to compare, nothing is saved, or the answer is unknown.
    """
    from wfctl.evidence import checked_scope, scope_exit_code, scope_lines

    # Not `_resolve_context`, which creates the branch's state folder.
    repo_root = _get_repo_root_or_exit()
    found = checked_scope(repo_root, resolve_branch(repo_root))
    _print_plain(scope_lines(found))
    raise typer.Exit(scope_exit_code(found))


@scope_app.command("save")
def scope_save_cmd(
    by: str | None = typer.Option(None, "--by", help="Who decided, when the save needs a decision."),
    where: str | None = typer.Option(None, "--where", help="Where they said it."),
    reason: str | None = typer.Option(None, "--reason", help="What they decided, and why."),
    issue_text: str | None = typer.Option(
        None, "--issue-text", help="The id `wfctl scope check` printed before you read the issue.",
    ),
) -> None:
    """Save the issue's title and body as the branch's agreed scope.

    A scope that's already saved stays as it is. When the test plan was written
    from another issue text, or part of an earlier record is missing, the save
    needs the maintainer's decision in --by, --where, and --reason. With
    --issue-text, it refuses when the issue changed since that id was printed.
    """
    from wfctl.evidence import save_scope

    _, repo_root, branch, _ = _resolve_context()
    result = save_scope(
        repo_root, branch, by=by, where=where, reason=reason, issue_text=issue_text,
    )
    _print_plain(result.lines)
    raise typer.Exit(result.exit_code)


@scope_app.command("record")
def scope_record_cmd(
    outcome: str = typer.Argument(..., help="editorial, amended, or declined."),
    issue_text: str = typer.Option(
        "", "--issue-text", help="The id `wfctl scope check` printed for the text you judged.",
    ),
    reason: str = typer.Option("", "--reason", help="Why this outcome is right."),
    by: str | None = typer.Option(None, "--by", help="Who decided. Not for editorial."),
    where: str | None = typer.Option(
        None, "--where", help="Where they said it. Not for editorial.",
    ),
) -> None:
    """Record what was decided about a change to the issue.

    An editorial edit changes no requirement, and the agent records it alone.
    The maintainer decides the other two: amended takes the whole issue text
    into the scope, and declined leaves the scope as it was.
    """
    from wfctl.evidence import record_scope

    _, repo_root, branch, _ = _resolve_context()
    result = record_scope(
        repo_root, branch, outcome, issue_text=issue_text, reason=reason, by=by, where=where,
    )
    _print_plain(result.lines)
    raise typer.Exit(result.exit_code)


fault_app = typer.Typer(
    no_args_is_help=True,
    help="Run a patch against the tests in a copy of HEAD, and record what the tests did.",
)
app.add_typer(fault_app, name="fault")


@fault_app.command("run")
def fault_run_cmd(
    patches: list[Path] = typer.Argument(..., help="Unified diffs, as `git diff` writes them."),
    tests: list[str] = typer.Option(
        [], "--tests", help="A test selection token appended to the declared command. Repeatable.",
    ),
) -> None:
    """Run each patch as a fault against unchanged tests, in one copy of HEAD.

    It exits 0 whatever the outcomes are, since an outcome isn't an error. It
    exits 1 when it refuses to start, or when git fails in the copy partway,
    which records every fault still waiting as inconclusive. No option sets an
    outcome: wfctl reads each one from the test report.
    """
    from wfctl.evidence import run_faults

    agent_dir, repo_root, _, _ = _resolve_context()
    raise typer.Exit(run_faults(repo_root, agent_dir, patches, tests, _fault_emit))


@fault_app.command("probe")
def fault_probe_cmd(
    patch: Path = typer.Argument(..., help="A unified diff that adds tests."),
    tests: list[str] = typer.Option(
        [], "--tests", help="A test selection token appended to the declared command. Repeatable.",
    ),
) -> None:
    """Run one patch that adds tests as a probe, with no baseline.

    A failed probe is a candidate finding, not a confirmed defect. No option
    sets an outcome: wfctl reads it from the test report.
    """
    from wfctl.evidence import run_probe

    agent_dir, repo_root, _, _ = _resolve_context()
    raise typer.Exit(run_probe(repo_root, agent_dir, patch, tests, _fault_emit))


@fault_app.command("list")
def fault_list_cmd() -> None:
    """List this branch's fault and probe records. It writes nothing."""
    from wfctl.evidence import list_faults

    # Not `_resolve_context`, which creates the state directory and removes
    # old session files before anything is read.
    repo_root = _get_repo_root_or_exit()
    agent_dir = resolve_agent_dir(repo_root, resolve_branch(repo_root), create=False)
    for line in list_faults(repo_root, agent_dir):
        _fault_emit(line)


def _fault_emit(line: str) -> None:
    """Print one `fault` line as written, never wrapped, since the agent
    reading it matches whole lines.

    Plain `print` rather than the console: rich turns a broken pipe into
    `SystemExit`, and after SIGHUP closes the terminal that would stop a
    stopped batch before it records every reserved fault. Here the
    `BrokenPipeError` reaches the batch, which drops the line and goes on.
    stdout is pointed at /dev/null first, as rich does, so the flush at exit
    doesn't fail again.
    """
    import os
    import sys

    try:
        print(line, flush=True)
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        raise


def _print_plain(lines: Iterable[str]) -> None:
    """Print the spec store's lines for `store specs`, `check specs` and removal.

    Unwrapped and without markup, because a line names a path that rich would
    otherwise break mid-word or read as a style tag, and a person copies the
    path or the remedy from it.
    """
    for line in lines:
        console.print(line, markup=False, highlight=False, soft_wrap=True)


@store_app.command("reviews")
def store_reviews_cmd() -> None:
    """Send the review notes to `origin`, then rerun the PR's failed `review`
    check so it reads them.

    wfctl sends the notes itself when a review completes or a person signs
    off. This is for a send that failed. When `origin` already has notes this
    machine doesn't, the two are joined and sent. Exits 1 when the notes
    couldn't be sent.
    """
    from wfctl import _review, _review_notes

    repo_root = _get_repo_root_or_exit()
    branch = resolve_branch(repo_root)
    agent_dir = resolve_agent_dir(repo_root, branch)
    try:
        sent = None
        if _review_notes.unsent(repo_root):
            sent = _review_notes.send(repo_root, agent_dir, branch)
    except _review_notes.NoOrigin as e:
        _say(f"✗ {e}")
        raise typer.Exit(1)
    except _review.ReviewError as e:
        _say(f"✗ couldn't send review notes: {_one_line(e)}")
        raise typer.Exit(1)
    except _review.EventNotSaved as e:
        sent = "sent"
        _say(f"⚠ The review notes are sent, but the event for it isn't saved: {_one_line(e)}")
    # The rerun runs with nothing to send too, since the CI failure says to
    # run this, and the notes can reach `origin` while that check is running.
    if sent is None:
        _say("✓ nothing to send; origin has every review note")
    elif sent == "joined":
        _say("✓ joined origin's review notes with this machine's and sent them")
    else:
        _say("✓ sent review notes to origin")
    _say_rerun(_review_notes.rerun(repo_root, branch), branch)


@store_app.command("specs")
def store_specs_cmd(
    overwrite: bool = typer.Option(
        False, "--overwrite",
        help="Replace differing files in the main checkout with the worktree's copies. "
        "Applies only to a spec dir copied out of the worktree.",
    ),
) -> None:
    """Commit this branch's spec dir in its spec store and push it, or copy it
    out of the worktree when it lives inside one.

    Reads the branch and spec dir the way `wfctl feature-paths` does, and
    stores only that one folder. A spec dir inside the worktree that is not in a
    spec store of its own can't be committed without landing on the code's
    branch, so it is copied to the main checkout's spec dir instead, and
    `--overwrite` replaces files there that differ. `--overwrite` does nothing
    on the commit-and-push path.

    Exits 1 when the spec dir is not backed up or copied afterwards, and 0 when
    it is, or when its layout has nowhere to push. A worktree with no main
    checkout to copy to also exits 0, because the removal hook saves its spec
    files with the unsaved work.
    """
    from wfctl import _spec_store
    from wfctl import session as _session
    from wfctl.evidence import record_outward_action

    import subprocess

    agent_dir, repo_root, branch, _ = _resolve_context()
    found = resolve_spec_dir(branch, repo_root)
    if found is not None and _spec_store.inside_worktree(found, repo_root):
        # Git is asked before the path decides. A spec store checked out inside
        # the worktree is still a spec store, and copying its folder out would
        # leave it uncommitted, so the `/store-specs` pass would ask for this
        # command again. Only a spec dir git can't commit in is copied out. A
        # layout git can't read goes to the store, which reports git's error.
        try:
            kind = _spec_store.layout(found.parent, repo_root).kind
        except (OSError, subprocess.CalledProcessError):
            kind = None
        if kind in ("in_repo", "unmanaged"):
            copied = _session.copy_out(found, branch, repo_root, overwrite=overwrite)
            _print_plain(copied.lines)
            raise typer.Exit(copied.exit_code)
    # The same fallback `feature-paths` makes. A branch with no spec dir of its
    # own, `main` included, names a folder that does not exist, and the store
    # reads that as `no_spec_dir` rather than as a failure.
    spec_dir = found if found is not None else spec_root(repo_root) / branch
    result = _spec_store.store(spec_dir, branch, repo_root)
    _print_plain(_spec_store.report_lines(result))
    # `stored` alone, because it is the only outcome that pushed, and the event
    # says an action was taken. Recording it is what lifts a hold the
    # `/store-specs` wrapper filed when the host refused this same command, so
    # a person who runs it in their own shell needs nothing more (research R15).
    if result.outcome == "stored":
        record_outward_action(agent_dir, branch, "store-specs")
    raise typer.Exit(result.exit_code)


def _checkout() -> tuple[Path | None, str | None]:
    """The checkout this command runs in and its branch, or None for both
    outside one. `wfctl store state` runs anywhere, since the state dir isn't
    tied to a checkout, so a missing one isn't an error here."""
    try:
        repo_root = get_repo_root()
    except SystemExit:
        return None, None
    return repo_root, resolve_branch(repo_root)


@store_app.command("state")
def store_state_cmd() -> None:
    """Commit everything that changed in the state dir's repository, rebase
    onto its upstream, and push it.

    Runs only if you've made the state dir a Git repository, and commits only
    when the repository's top folder is the state dir or
    `$XDG_STATE_HOME/wfctl`. A state dir inside another repository, such as a
    dotfiles repository at `$HOME`, is left alone. The worktree removal hook
    runs the same step, so this command is for a push that failed there.

    Exits 1 when a commit couldn't be pushed, or when nothing could be
    committed because of an error.
    """
    from wfctl import session as _session

    repo_root, branch = _checkout()
    result = _session.store_state(repo_root, branch)
    _print_plain(_session.report_line(result))
    raise typer.Exit(result.exit_code)


contract_app = typer.Typer(no_args_is_help=True, help="The `status --json` shape contract.")
app.add_typer(contract_app, name="contract")


def _contract_status_payload(cwd: Path, state_folder: Path) -> dict:
    """One `wfctl status --json` run in `cwd`, parsed — production's version
    of the subprocess call `test_status_contract.py._live_payload` makes for
    the test suite, reused here rather than duplicated a third time because
    both need exactly the same call and neither can import the other.
    """
    import subprocess

    from wfctl._contract import isolated_subprocess_env, wfctl_binary

    result = subprocess.run(
        [wfctl_binary(), "status", "--json"],
        cwd=cwd, env=isolated_subprocess_env(WFCTL_STATE_DIR=str(state_folder)),
        capture_output=True, check=True, timeout=15,
    )
    return json.loads(result.stdout)  # type: ignore[no-any-return]


@contract_app.command("regenerate")
def contract_regenerate_cmd(
    hold_version: bool = typer.Option(
        False, "--hold-version",
        help="Write the observed paths, but leave the version where it is (FR-014b).",
    ),
) -> None:
    """Rewrite `wfctl/contracts/status-payload.json` from the same union the
    shape check compares against.

    Five throwaway fixture repos (`wfctl._contract.fixture_states`) plus one
    live run of `wfctl status --json` against a sixth, isolated repo with no
    feature resolved — FR-013a and FR-013b's union, and the same one
    `test_status_contract.py` compares the shipped file against, so a clean
    tree runs this and gets no diff back. The live run does not use the repo
    this command was invoked in; `wfctl._contract.build_live_probe_repo`'s own
    docstring says why.

    A version bump edits `wfctl/_pipeline.py` too, not only the JSON file:
    `STATUS_PAYLOAD_VERSION` is the value `status_cmd` actually emits
    (FR-011), so a regenerate that touched only the shipped file would leave
    the two disagreeing — the one thing `test_status_contract.py`'s
    version-agreement test exists to catch, on this command's own commit.
    """
    from wfctl._contract import (
        apply_bump,
        bump,
        build_live_probe_repo,
        diff_message,
        fixture_states,
        merge_type_paths,
        type_paths,
    )
    from wfctl._pipeline import STATUS_PAYLOAD_VERSION

    import shutil

    # Every throwaway repo this command builds — five fixtures plus the live
    # probe — is a `tempfile.mkdtemp` directory `_init_throwaway_repo` never
    # removes; this is the one caller that runs outside a test process and
    # gets no OS-level temp cleanup between invocations, so it removes its own.
    states = fixture_states()
    live_root = build_live_probe_repo()
    try:
        maps = [
            type_paths(_contract_status_payload(env.repo_root, env.state_folder))
            for env in states.values()
        ]
        # `state_folder` isolated the same way `test_status_contract.py`'s own
        # live run does (`_live_payload`): without it, `WFCTL_STATE_DIR` from
        # the invoking shell leaks into what this probe promises is isolated,
        # and `spec_dir`'s observed type flips depending on what that shell
        # happened to have resolved.
        maps.append(
            type_paths(_contract_status_payload(live_root, live_root / ".agent-runs"))
        )
        observed = merge_type_paths(*maps)
    finally:
        for env in states.values():
            shutil.rmtree(env.repo_root, ignore_errors=True)
        shutil.rmtree(live_root, ignore_errors=True)

    contract_path = Path(__file__).resolve().parent / "contracts" / "status-payload.json"
    contract_existed = contract_path.exists()
    if contract_existed:
        existing = json.loads(contract_path.read_text())
        recorded, current_version = existing["paths"], existing["version"]
    else:
        # No prior baseline to diff against — `bump({}, observed)` would read
        # every observed path as newly added and always return "minor", a
        # bump this run does not owe: nothing changed shape, the file was
        # simply absent. Skip the comparison and write the current constant.
        recorded, current_version = {}, STATUS_PAYLOAD_VERSION

    which = bump(recorded, observed) if contract_existed else None
    new_version = current_version if hold_version else apply_bump(current_version, which)

    # Attempted before the contract file is written, not after: writing the
    # bumped file and then failing to move the constant leaves the shipped
    # contract and `STATUS_PAYLOAD_VERSION` disagreeing on disk — exactly what
    # the version-agreement test exists to catch, but only once that state is
    # committed. Ordering the attempt first means a failed move never writes
    # the contract file at all, and the command can exit nonzero honestly.
    if not hold_version and new_version != current_version:
        if not _rewrite_status_payload_version(new_version):
            console.print(
                f"[red]✗[/red] STATUS_PAYLOAD_VERSION in wfctl/_pipeline.py could "
                f"not be moved to {new_version} automatically — edit it by hand, "
                "then rerun. Contract file not written."
            )
            raise typer.Exit(1)

    from wfctl.core import write_atomic

    write_atomic(
        contract_path,
        json.dumps(
            {"version": new_version, "paths": dict(sorted(observed.items()))}, indent=2,
        ) + "\n",
    )

    if not contract_existed:
        console.print(
            f"[green]✓[/green] contract file created at {new_version} — "
            "no prior baseline to compare against"
        )
        return

    message = diff_message(recorded, observed)
    if message is None:
        console.print("[green]✓[/green] no change — the shape file already matches")
        return
    console.print(message)
    if hold_version:
        console.print(
            f"[yellow]paths updated, version held at {current_version}[/yellow] — "
            "say why in the commit body; the comparison cannot make that judgment"
        )
    else:
        console.print(f"[green]✓[/green] {current_version} -> {new_version} ({which})")


def _rewrite_status_payload_version(new_version: str) -> bool:
    """Move `STATUS_PAYLOAD_VERSION`'s literal in `wfctl/_pipeline.py` to
    `new_version`. Returns whether it found the one line to rewrite.

    A targeted substitution on the declaration line rather than an edit
    through `_contract`, which only computes the bump — writing source code
    is `cli`'s business the same way writing the JSON file two lines up is,
    and `_pipeline.py` is a sibling module this one already imports from.
    """
    path = Path(__file__).resolve().parent / "_pipeline.py"
    text = path.read_text()
    pattern = re.compile(r'^STATUS_PAYLOAD_VERSION = "[^"]*"$', re.MULTILINE)
    if len(pattern.findall(text)) != 1:
        return False
    from wfctl.core import write_atomic

    # `write_atomic`, not a plain `write_text`, for the same reason the JSON
    # file two lines up gets it: this module is live and importable, and a
    # concurrent `wfctl status` or pytest worker reading it mid-write would
    # otherwise see a truncated file rather than the whole one or the other.
    write_atomic(path, pattern.sub(f'STATUS_PAYLOAD_VERSION = "{new_version}"', text, count=1))
    return True


def _is_installed(repo_root: Path) -> Callable[[str], bool]:
    """Whether a declared pass's command ships from a command layer this
    repository has installed — `.agents/commands`, `.claude/commands` —
    checked by filesystem existence, the same test `doctor`
    would apply if this were its question (research.md R5). Every layer's
    directory is checked, not only whichever agent this session happens to run
    under: the repository may have several installed, and a command that
    shipped from one of them is installed regardless of which agent is asking.
    """
    dirs = [dst for src, dst in _BASE_TARGETS if src == "agents/commands"]
    dirs += [
        dst for targets in _AGENT_TARGETS.values() for src, dst in targets
        if src == "agents/commands"
    ]

    def installed(command: str) -> bool:
        name = command.lstrip("/") + ".md"
        return any((repo_root / d / name).exists() for d in dirs)

    return installed


@check_app.command("config")
def check_config_cmd() -> None:
    """Validate this repository's own declared pipeline passes, trunk, saved folders, PR sections, reviewers, fault runs, design record checks and security findings setting.

    Every rule `wfctl.json`'s `steps`, `trunk`, `save_on_remove`, `change_sections`, `review`, `faults`, `design_record_checks` and `file_security_findings` keys must satisfy, in one run
    (FR-022) — the repository's own configuration, never wfctl's installed
    state, which is `doctor`'s remit and not this one's (research.md R5).
    Nothing here is dropped silently: a declaration this command discards
    without saying so is indistinguishable to its author from one wfctl never
    read.
    """
    from rich.markup import escape

    from wfctl import core, _declared

    repo_root = get_repo_root()
    config_path = repo_root / _declared.CONFIG_PATH
    # Before the missing-file return, because the repository this finding is for
    # declares its outside arch root in the manifest or `WFCTL_ARCH_DIR` and may
    # have no `wfctl.json` at all. It still prints under that file's name, since
    # the fix is a key in it.
    design_checks = core.design_record_checks_problems(repo_root)

    if not config_path.exists():
        if design_checks:
            console.print(f"[red]✗[/red] {_declared.CONFIG_PATH}:")
            for problem in design_checks:
                console.print(f"  - {escape(problem)}")
            raise typer.Exit(1)
        console.print("[green]✓[/green] no configuration to check")
        return

    _, problems = _declared.load(repo_root, is_installed=_is_installed(repo_root))
    problems += core.declared_trunk_problems(repo_root)
    problems += core.security_findings_problems(repo_root)
    problems += core.sync_findings_problems(repo_root)
    problems += design_checks
    from wfctl import session as _session

    problems += _session.declared_paths(repo_root)[1]
    from wfctl import _sections

    required, section_problems = _sections.load_required(repo_root)
    problems += section_problems + _sections.template_problems(repo_root, required)
    from wfctl import _review_config

    problems += _review_config.load(repo_root)[1]
    from wfctl.evidence import faults_config_problems

    problems += faults_config_problems(repo_root)
    from wfctl import _verify

    light_notice, light_problems = _verify.light_notice(repo_root)
    problems += light_problems
    # A file that won't parse is found by every reader, and one line per reader
    # would read as several problems.
    problems = list(dict.fromkeys(problems))
    if problems:
        console.print(f"[red]✗[/red] {_declared.CONFIG_PATH}:")
        for problem in problems:
            console.print(f"  - {escape(problem)}")
        raise typer.Exit(1)

    # Counted from the raw declaration rather than from `_declared.load`'s
    # return, which also carries wfctl's own built-in passes — this message is
    # about what the repository itself wrote, not about what inference reads.
    try:
        declared = json.loads(config_path.read_text()).get("steps") or {}
    except (json.JSONDecodeError, OSError):
        declared = {}
    n_passes = sum(len(v) for v in declared.values() if isinstance(v, list))
    if not n_passes:
        console.print(f"[green]✓[/green] {_declared.CONFIG_PATH}: no passes declared")
    else:
        n_steps = sum(1 for v in declared.values() if isinstance(v, list) and v)
        console.print(
            f"[green]✓[/green] {_declared.CONFIG_PATH}: {n_passes} "
            f"pass{'es' if n_passes != 1 else ''} under "
            f"{n_steps} step{'s' if n_steps != 1 else ''}"
        )

    # The resolved form beside the declared one, because they differ whenever
    # origin carries the branch and a reader diffing against trunk by hand
    # needs the one wfctl actually uses.
    name, _ = core.declared_trunk(repo_root)
    if name is not None:
        console.print(
            f"[green]✓[/green] {_declared.CONFIG_PATH}: trunk {escape(name)}, "
            f"read as {escape(core.trunk_branch(repo_root) or name)}"
        )
    for line in light_notice:
        console.print(escape(line), soft_wrap=True)


@check_app.command("security-findings")
def check_security_findings_cmd() -> None:
    """Say whether the trunk allows security details in the plan files.

    The plan files are pushed, so an agent runs this before it writes a
    security finding in one. The answer comes from the trunk's
    `file_security_findings`, through the check `wfctl issue --security` makes,
    so the two commands agree in the same clone. Exits 1 with the reason when
    the details have to stay out.
    """
    from wfctl import _review

    found = _review.trunk_security_findings(_get_repo_root_or_exit(), _SECURITY_TIMEOUT)
    if not found.allowed:
        _say(f"✗ keep security details out of the plan files: {found.reason}")
        raise typer.Exit(1)
    _say("✓ the trunk allows security details in the plan files")


@check_app.command("reviews")
def check_reviews_cmd(
    base: str = typer.Option(
        None, "--base",
        help="The branch the PR merges into. CI passes it; without it the trunk "
        "is found the way the worktree guard finds it.",
    ),
    rules_commit: str = typer.Option(
        None, "--rules-commit",
        help="The commit whose review rules are running. CI passes it, with "
        "--default-branch.",
    ),
    default_branch: str = typer.Option(
        None, "--default-branch",
        help="The repository's default branch. The check fails if the head "
        "holds a commit of it that --rules-commit doesn't.",
    ),
) -> None:
    """Fail while a review group has commits on this branch it hasn't reviewed.

    Reads which groups reviewed which commits from the review notes, and
    reads no network. Given the PR's `--base`, it gives the same answer
    locally as in CI. Without it, commits on the local trunk branch are left
    out too, the way the worktree guard leaves them out. The groups
    are the trunk's committed `wfctl.json` plus any group the head's adds.
    A person's sign-off covers the commits under it.
    """
    from wfctl import _review, _review_config, _review_notes

    repo_root = _get_repo_root_or_exit()

    def fail(cause: str) -> NoReturn:
        _say(f"✗ can't check reviews: {cause}")
        raise typer.Exit(1)

    # Against None, since an empty value from CI has to fail rather than skip
    # the freshness check.
    if (rules_commit is None) != (default_branch is None):
        fail("--rules-commit and --default-branch go together")
    judged_by = None

    try:
        # CI checks out the PR's head, which leaves no branch checked out, so
        # there is nothing to compare `--base` against there.
        branch = _review.git(
            repo_root, "branch", "--show-current", timeout=None,
        ).stdout.strip() or None
        head = _review.head_commit(repo_root)
        # Before the groups are read, so obsolete rules give no verdict.
        if rules_commit is not None and default_branch is not None:
            newer, rules = _review.newer_than_rules(
                repo_root, head, rules_commit, default_branch,
            )
            if newer is not None:
                fail(
                    f"this PR contains {default_branch} {newer[:7]}, but the review "
                    f"rules come from {default_branch} {rules[:7]}, which doesn't include "
                    "it. Update the branch or push a commit to run the check again, "
                    "since a re-run uses the same rules."
                )
            judged_by = f"  Judged by the review rules at {default_branch} {rules[:7]}."
        refs = _review.trunk_refs(repo_root, branch=branch, trunk=base)
        groups, problems = _review_config.required_at(repo_root, head, refs[0])
        if problems:
            fail(problems[0])
        coverage = _review_notes.coverage_from_notes(
            repo_root, head, groups, branch=branch, trunk=base,
        )
        pending = _review.unreviewed(
            repo_root, groups, head, *coverage, branch=branch, trunk=base,
        )
        # One line per commit, oldest first, naming every group that owes it,
        # so the count is what a person has to review.
        owed: dict[str, list[str]] = {}
        for group in groups:
            for sha in pending.get(group.name, ()):
                owed.setdefault(sha, []).append(group.name)
        order = _review.branch_commits(repo_root, head, refs)[::-1]
        subjects = _review.subjects(repo_root, list(owed))
        # Named only when the agent's line is what covers the commits, since a
        # person can sign off on the same commit after CI refuses the agent's.
        by_agent = _review_notes.counted_agent_sign_offs(
            repo_root, head, groups, branch=branch, trunk=base,
        ) if not owed and _review.unreviewed(
            repo_root, groups, head,
            *_review_notes.coverage_from_notes(
                repo_root, head, groups, branch=branch, trunk=base, agent=False,
            ),
            branch=branch, trunk=base,
        ) else ()
    except _review.ReviewError as e:
        fail(str(e))

    if not owed:
        _say("✓ Every commit on this PR has been reviewed.")
        # A reviewer reading the check sees that no person signed off on
        # these commits, and finds the reason in the PR body.
        if by_agent:
            _say(
                f"  Commits through {by_agent[-1][:7]} are covered by auto-approve's "
                "sign-off, not a person's."
            )
        if judged_by:
            _say(judged_by)
        return
    position = {sha: i for i, sha in enumerate(order)}
    commits = sorted(owed, key=lambda sha: position.get(sha, len(position)))
    n = len(commits)
    _say(f"✗ {n} commit{' hasn' if n == 1 else 's haven'}'t been reviewed:")
    width = max(len(subjects.get(sha, "")) for sha in commits)
    for sha in commits:
        subject = subjects.get(sha, "")
        _say(f"    {sha[:7]} {subject:<{width}}   ({', '.join(owed[sha])})")
    if judged_by:
        _say(judged_by)
    _say("  Run the review panel. If you already did, run `wfctl store reviews`.")
    raise typer.Exit(1)


@check_app.command("specs")
def check_specs_cmd() -> None:
    """List every spec dir in the spec store that is not stored.

    Spec dirs a worktree of this repository resolves to are listed apart,
    under "In progress", because their branch can still store them. Exits 1
    only when some other spec dir is not stored, and 0 in a layout with
    nowhere to push. Reads no network.
    """
    import subprocess

    from wfctl import _spec_store
    from wfctl.core import worktree_branches

    repo_root = get_repo_root()
    root = spec_root(repo_root)
    spec_dirs: list[_spec_store.Unstored] = []
    in_progress: set[str] = set()
    try:
        found = _spec_store.layout(root, repo_root)
        # The whole root in one call, so the cost is two git calls however many
        # spec dirs there are. Both read git's local copy of the remote branch
        # and never fetch, so the answer is as fresh as the last store or fetch,
        # and the check still runs offline (FR-016).
        if found.kind == "store":
            spec_dirs = _spec_store.unstored(root, ["."])
    except (OSError, subprocess.CalledProcessError) as e:
        said = getattr(e, "stderr", None) or str(e)
        _print_plain([f"✗ git could not read {root}: {said.strip()}"])
        raise typer.Exit(1)
    if found.kind == "detached":
        _print_plain(_spec_store.check_lines(found, [], set()))
        raise typer.Exit(1)
    # Asked of `resolve_spec_dir` rather than matched on folder names,
    # because a branch's slug can differ from its spec dir's after the
    # issue key, and an epic's sub-issues resolve through `delivery.md`
    # (research R10). `worktree_branches` already drops prunable entries,
    # so a worktree deleted by hand does not keep its spec dir here.
    for branch in worktree_branches(repo_root) if spec_dirs else []:
        owned = resolve_spec_dir(branch, repo_root)
        if owned is not None:
            in_progress.add(owned.name)
    _print_plain(_spec_store.check_lines(found, spec_dirs, in_progress))
    if any(d.name not in in_progress for d in spec_dirs):
        raise typer.Exit(1)


def _verification_finding() -> list[str]:
    """Why `wfctl verify` has not passed against this tree, as a finding. Or none.

    The second source `check-body` composes, and the only one that reads the
    repository rather than the file it was handed. `_shape` stays a pure string
    module because of it: the state lives here, in the command's own module, and
    it never learns what a git repository is.

    Empty is the common answer and covers three unrelated silences — no
    repository, a repository that declares no definition of done, and a run that
    passed. The middle one is `wfctl-runs-the-verification`'s own degrade clause
    and is what keeps a copy edit openable in a repo that checks nothing.
    """
    from wfctl._evidence import pr_verification_block

    try:
        repo_root = get_repo_root()
    except SystemExit:
        # `opening-a-change` Step 5 already says to skip this command outside a
        # wfctl repo. Someone runs it there anyway, and a body that is fine is
        # not the place to report that git is missing.
        return []
    reason = pr_verification_block(repo_root)
    return [] if reason is None else [f"verification: {reason}"]


def _pre_open_findings(body: str) -> list[str]:
    """Why the pre-open step isn't done on this tree, and each problem that
    needs a person the body doesn't name.

    It reads the step through the same `assess()` the pipeline uses, with the
    live HEAD and the stored mode, so `check-body` and `status` can't disagree
    about whether the step is done. A problem that needs a person blocks an
    attended run until the user rules on it, and goes in the PR body under
    auto-approve, so in both modes the body has to name its subject. A stale or
    failed result lists no problems, since the next run may find different
    ones.
    """
    from wfctl import _verify
    from wfctl.evidence import CHECKS, assess, auto_approve, load_result

    try:
        repo_root = get_repo_root()
    except SystemExit:
        # Same reason as `_verification_finding`: outside a wfctl repo there is
        # no branch to check.
        return []
    sha, dirty = _verify.code_identity(repo_root)
    if not sha:
        # `WFCTL_REPO_ROOT` can name a folder git doesn't know, and
        # `get_repo_root` returns it without asking git. With no HEAD there's no
        # commit for a result to match, so the step has nothing to report.
        return []
    branch = resolve_branch(repo_root)
    agent_dir = resolve_agent_dir(repo_root, branch, create=False)
    result = load_result(agent_dir)
    shipped = tuple(name for name, _ in CHECKS)
    granted = auto_approve(agent_dir, _branch_id(repo_root, branch))
    state, reason, display = assess(result, sha, dirty, shipped, granted)
    # A state with no reason is cleared by running the checks again. An error
    # at HEAD carries a reason because a re-run rarely clears it, so it prints
    # without the command. The attended wait on a person prints no line here:
    # the step holds that run and the guard refuses the PR, while this command
    # judges the body, which names the subject in either mode (FR-014). A
    # problem to fix is the one reasonless state a bare re-run can't clear,
    # since nothing has changed for the checks to find.
    if state == "in_progress" and reason is None:
        fix = [p for p in result["problems"] if p["kind"] == "fix"] if result else []
        if fix and display is not None and display.startswith(f"{len(fix)} to fix: "):
            return [
                f"pre-open: {display} — do what `wfctl pre-open` printed for each, "
                "then run it again"
            ]
        return [f"pre-open: {display} — run `wfctl pre-open`"]
    if state == "in_progress" and result is not None and "error" in result:
        return [f"pre-open: {reason}"]
    if result is None:
        return []
    return [
        f"pre-open: the body doesn't mention {p['subject']}, which needs a person"
        for p in result["problems"]
        if p["kind"] == "person" and p["subject"] not in body
    ]


def _section_findings(body: str) -> list[str]:
    """Why a listed section of `body` is unanswered, and why the list is unreadable.

    The third source `check-body` composes, and like `_verification_finding` it
    reads the repository: the list lives in `wfctl.json`, which `_shape` has no
    business knowing about. Empty is the common answer — no repository, or one
    that lists no sections, which is every repository until it opts in.
    """
    from wfctl import _sections

    try:
        repo_root = get_repo_root()
    except SystemExit:
        # Same reason as `_verification_finding`: outside a wfctl repo there is
        # no `wfctl.json` to read, and a body that is fine is not the place to
        # report that git is missing.
        return []
    required, problems = _sections.load_required(repo_root)
    return problems + _sections.body_findings(body, required)


def _exception_findings(body: str) -> list[str]:
    """Each design exception or plan sign-off whose reason `body` doesn't carry.

    Plan sign-off reasons come from the branch's event log in the state dir,
    which is read without being created, since `check-body` only reads.

    The fourth source `check-body` composes. The gate reads the spec folder's
    copy of the answer and the reviewer reads the PR body's, and nothing else
    compares them (`design-exceptions-live-with-specs`). The reason is looked
    for anywhere in the body rather than under a heading, so wfctl still names
    no section (FR-011), and the check runs in a repo that lists none.

    Whitespace is collapsed in both texts first, since an author pasting a
    reason into a body wraps it to fit.

    An epic's boundary exception, inherited by a sub-issue, is skipped when the
    sub-issue changes a level-2 record. That record answers the boundary question
    for the sub-issue, so its body says yes and names it, and the epic's "no"
    stays true for the other sub-issues (FR-015). An inherited per-context "no"
    is skipped only when a record the branch changes governs that same context,
    so a record about one context can't hide the epic's "no" for another (#653).
    Inherited means the spec folder isn't named after the branch, the same test
    the worktree guard uses.
    """
    from wfctl import core, _design_exceptions
    from wfctl._evidence import branch_records

    try:
        repo_root = get_repo_root()
    except SystemExit:
        # Same reason as `_verification_finding`: outside a wfctl repo there is
        # no spec folder to read.
        return []
    branch = resolve_branch(repo_root)
    spec_dir = resolve_spec_dir(branch, repo_root)
    if spec_dir is None:
        return []

    def flat(text: str) -> str:
        return " ".join(text.split())

    carried = flat(body)
    found: list[str] = []
    inherited = not core.is_own_spec_dir(spec_dir, branch, repo_root)
    records = branch_records(repo_root, arch_root(repo_root)) if inherited else {}
    for label, reason in _design_exceptions.reasons(spec_dir):
        if flat(reason) in carried:
            continue
        if inherited and label == _design_exceptions.BOUNDARY and records:
            continue
        # An inherited per-context "no" is skipped only when a record this branch
        # changes governs that same context (#653). Every other one stays true
        # for the branch, so the body still has to quote it.
        prefix = f"{_design_exceptions.BOUNDARY} for "
        if inherited and label.startswith(prefix):
            context = label.removeprefix(prefix)
            if any(context in record.governs for record in records.values()):
                continue
        if label == _design_exceptions.SPEC:
            found.append(f"the no-spec reason isn't in the body: \"{flat(reason)}\"")
        elif label == _design_exceptions.BOUNDARY:
            found.append(f"the boundary exception's reason isn't in the body: \"{flat(reason)}\"")
        elif label.startswith(prefix):
            found.append(
                f"the boundary exception for {label.removeprefix(prefix)}: "
                f"its reason isn't in the body: \"{flat(reason)}\""
            )
        else:
            found.append(f"{label}'s exception reason isn't in the body: \"{flat(reason)}\"")
    # A plan sign-off is the other answer an agent gives without a review, and it
    # can clear an open BLOCKER. Its section sits in the spec folder since #598,
    # so the PR body is where a person reads it (`scans-live-in-spec-folder`).
    from wfctl import _plan_review

    agent_dir = resolve_agent_dir(repo_root, branch, create=False)
    for reason in _plan_review.sign_off_reasons(agent_dir, branch):
        if flat(reason) not in carried:
            found.append(f"the plan sign-off's reason isn't in the body: \"{flat(reason)}\"")
    # A decision about an edit to the issue is in the spec folder too, so the
    # body is the only place a reviewer sees it. This reads the saved rows and
    # never the tracker.
    from wfctl.evidence import scope_reasons

    for outcome, reason in scope_reasons(spec_dir):
        if flat(reason) not in carried:
            found.append(
                f"the agreed scope's {outcome} reason isn't in the body: \"{flat(reason)}\""
            )
    return found


def _agent_sign_off_findings(body: str) -> list[str]:
    """A finding when the agent signed off on a commit of this branch and
    `body` doesn't name that sign-off with the commit's sha.

    The reviewer reads the body first, and nobody approved the agent's
    sign-off in the session (`agent-signs-off-at-round-cap`). The sha, short
    or full and standing alone, has to share a line with "sign-off" in any of
    its forms, such as "signoff", "signed off", or "signs off", so a sha
    mentioned for another reason, such as an auto-approve regression it
    caused, doesn't pass. A sign-off on a commit the branch no longer has,
    such as after a rebase, covers nothing, so it needs no line.
    """
    from wfctl import _review

    try:
        repo_root = get_repo_root()
        branch = resolve_branch(repo_root)
    except SystemExit:
        return []
    signed = _review.agent_signed_off(resolve_agent_dir(repo_root, branch, create=False))
    if signed is None:
        return []
    on_branch = _review.git(
        repo_root, "merge-base", "--is-ancestor", signed.sha, "HEAD",
        timeout=None, answers=(0, 1, 128),
    ).returncode == 0
    short = signed.sha[:7]
    named = re.compile(rf"(?<![0-9a-fA-F]){short}")
    attributed = re.compile(
        r"(?<![A-Za-z])sign(?:ed|s|ing)?[- ]?off(?![A-Za-z])", re.IGNORECASE,
    )
    if not on_branch or any(
        named.search(line) and attributed.search(line) for line in body.splitlines()
    ):
        return []
    return [
        f"agent sign-off: the body doesn't name auto-approve's sign-off at {short}. "
        "Add a line naming it and the issues filed."
    ]


def _agent_accept_findings(body: str) -> list[str]:
    """Each record the agent accepted on this branch whose slug `body` doesn't carry.

    The fourth rule `check-body` applies. The record's `Log` line already says
    the agent accepted it, but in the diff, and the body is what the reviewer
    reads first (`agent-accepts-own-records`). The slug is looked for anywhere
    in the body, as exception reasons are, so wfctl names no section. It has
    to stand alone, with no letter, digit, or hyphen on either side, so
    `decision-x-v2` doesn't stand for `decision-x`.

    Every agent-accepted record in the arch root is a candidate, and one whose
    last accept line the branch point already held was accepted in an earlier
    PR, even if this branch edits something else in it.
    The trunk is the one the accept reads, from the default branch's
    `wfctl.json`, so a branch that redefines its own trunk can't hide a record
    from this check. When wfctl can't find or read the trunk, every
    agent-accepted record is listed rather than none, and the body clears
    each one by naming it.
    """
    from wfctl import arch as _arch
    from wfctl import core

    try:
        repo_root = get_repo_root()
    except SystemExit:
        # Same reason as `_verification_finding`: outside a wfctl repo there are
        # no records to read.
        return []
    accepted = [r for r in _arch.load_records(arch_root(repo_root)) if _arch.agent_accepted(r)]
    if not accepted:
        return []
    base = _agent_trunk_base(repo_root)

    def accepted_before_this_branch(record: "Record") -> bool:
        # The agent's last line is the one the branch point already held, so
        # an earlier PR wrote it, whatever else this branch adds to the record,
        # a person's redraw included. Lines are compared stripped, so a CRLF
        # working copy of an LF blob reads the same.
        if base is None:
            return False
        # Found by file name, so a branch that moved the records folder still
        # reads an earlier PR's copy.
        where = core.base_copy_of(repo_root, base, record.path)
        stored = core.blob_text(repo_root, base, where) if where else None
        if stored is None:
            return False
        return _arch.last_agent_line(stored) == _arch.last_agent_line(record.body)

    carried = " ".join(body.split())
    unnamed = [
        record.slug
        for record in sorted(accepted, key=lambda r: r.slug)
        if not re.search(rf"(?<![\w-]){re.escape(record.slug)}(?![\w-])", carried)
        and not accepted_before_this_branch(record)
    ]
    found = [
        f"{slug} was accepted by the agent on this branch, and the body doesn't name "
        "it. List each record the agent accepted, so the reviewer knows nobody "
        "approved it in the session."
        for slug in unnamed
    ]
    # Without a branch point every agent-accepted record is a candidate, so the
    # body can clear each one by naming it, and this line says why the list
    # may be longer than the branch's own.
    if base is None and found:
        found.append(
            "check-body couldn't read the trunk, so it lists every record the agent "
            "has accepted, not only this branch's."
        )
    return found


def _agent_trunk_base(repo_root: Path) -> str | None:
    """Where this branch left the trunk the agent's accept reads, or None.

    The merge base, not the trunk's tip, so a branch behind the trunk isn't
    asked about records a later trunk PR amended. The trunk comes from the
    default branch's `wfctl.json`, as `_refuse_trunk_record` reads it, and
    `core.trunk_merge_base` is the step both share. A trunk read from the
    working tree is None too, since the branch can set it. So is any trunk
    read with an inherited `GIT_DIR` or similar variable, which could name
    another repository's trunk, as `_refuse_trunk_record` refuses.
    """
    from wfctl import _review, core

    if core.inherited_git_location():
        return None
    try:
        resolved = _review.review_trunk(repo_root, branch=resolve_branch(repo_root))
    except _review.ReviewError:
        return None
    if resolved.source is None:
        return None
    return core.trunk_merge_base(repo_root, resolved.name)


@app.command("check-body")
def check_body_cmd(
    path: Path = typer.Argument(..., help="The change description to check, as a file"),
) -> None:
    """Check a PR description before `gh pr create` reads it.

    The cheaper half of a problem a `Stop` hook once covered, before the reply
    half was retired for costing more than it returned (#476): a PR body is a
    file on disk before `gh pr create` reads it, so checking it is a script over
    a file rather than a hook over a response. `opening-a-change` Step 5 already
    writes the body to a file and passes the file; this reads that file.

    **Why not a flag on `doctor`.** That was the first shape considered, and
    `doctor`'s own contract rules it out twice. It says what stays out of it is
    "anything whose answer depends on where the user is in their work" — a PR
    body exists only while a change is being opened, which is the definition of
    that. And it runs unprompted at every session start with no argument and one
    exit code for the whole repo; a check that needs a file named on the command
    line has nowhere to be handed one, and folding a per-file verdict into that
    exit code costs the signal `doctor` exists to carry. The same reasoning keeps
    it out of `verify`, which records that a *branch* is done rather than judging
    a file it is handed.

    **Why it reads the branch anyway, since #236.** That paragraph rules out
    putting a *file* verdict inside `verify`. It says nothing against reading
    `verify`'s record here, and the reason to is that this command is the only
    check on the road every change takes. `wfctl verify` had exactly one caller —
    `speckit-implement` step 9c — which runs only when the pipeline runs, and a
    bug fix or a copy edit that moves no boundary skips the pipeline. So the
    changes nothing verified were precisely the ones with no spec, and the
    agent's own account of its work was the only record of them. Opening a change
    is what those still do.

    That makes it a check rather than prose, which
    `a-rule-is-expressed-as-a-check` decides: a missing verification record is
    visible in an artifact the work already produces. Naming `wfctl verify` in a
    skill's Definition of Done was the cheaper repair and is the shape that
    already failed — every handoff listed four commands and this was in none of
    them.

    Two rules about the body itself. The first is the drawing rule, from
    `design-levels/references/choosing-a-drawing.md`, the drawing guide that
    `opening-a-change` links. A PR body is built out of headers, so there is no
    header rule for a check that only ever sees PR bodies to carry. The template
    names that guide's form-selection table as the single owner of which drawing
    to use, and `wfctl/_shape.py` carries the rule.

    The second is the sections a repository lists under `change_sections` in
    `wfctl.json`: each must be present, hold more than its template comment, and
    say more than N/A or a bare yes or no (`wfctl/_sections.py`). wfctl names no
    section itself, so a repository that lists none sees nothing new.

    A third rule reads the branch's spec folder and event log: every design
    exception's reason and every plan sign-off's reason has to appear somewhere
    in the body, since the reviewer can't see either (`_exception_findings`).
    A fourth names each record the agent accepted on the branch, so the
    reviewer knows which decisions nobody approved in the session
    (`_agent_accept_findings`). A fifth asks for the commit auto-approve signed
    off on, for the same reason (`_agent_sign_off_findings`). Each of these
    disclosures, and each listed section, counts only in the text a reader sees
    without expanding anything, outside HTML comments and `<details>` blocks
    (`_sections.visible`).

    **A rule this cannot settle does not belong here.** The review panel's
    disposition table was checked here until #347, and what ended it is that the
    check could see only that prose had been written, never that a panel ran —
    while an applied finding is already a commit on the branch, which the diff
    shows without anyone's prose. A check that observes the wrong half of its
    rule teaches a reader to ignore the half it does observe.

    Exits 1 when it finds something, so the finding is hard to walk past. It
    gates nothing — nothing runs this but the author. That is what keeps the
    verification finding from making a record mandatory: a copy edit whose author
    reads the line and opens the change anyway is the intended path, not a
    defect. A repository declaring no definition of done never sees the line at
    all.
    """
    try:
        # Explicit, not the platform default: wfctl's own descriptions are
        # written UTF-8 and a locale that is not would decide this differently on
        # two machines reading the same file.
        body = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        console.print(f"[red]Can't read {path}:[/red] {exc}")
        raise typer.Exit(1)

    from wfctl import _sections, _shape
    from rich.markup import escape

    # The drawing rule judges what the author drew, collapsed or not, so it
    # reads the raw body. Every disclosure counts only where the reader sees it
    # (#1109): a slug or a reason inside a comment or a collapsed block passes
    # a check the maintainer never reads.
    shown = _sections.visible(body)
    found = (
        _shape.body_findings(body)
        + _section_findings(shown)
        + _exception_findings(shown)
        + _agent_accept_findings(shown)
        + _agent_sign_off_findings(shown)
        + _verification_finding()
        + _pre_open_findings(shown)
    )
    if not found:
        console.print(f"[green]✓[/green] {path}: the body looks right", soft_wrap=True)
        return
    for line in found:
        console.print(f"[yellow]⚠[/yellow] {escape(line)}", soft_wrap=True)
    raise typer.Exit(1)


hook_app = typer.Typer(
    no_args_is_help=True,
    help="Run a hook. Not for interactive use — this is what an agent's "
    "`settings.json` entry or workmux's `.workmux.yaml` invokes, so the rule stays "
    "versioned with wfctl instead of pasted into one developer's config.",
)
app.add_typer(hook_app, name="hook")
hook_app.command("worktree-remove")(worktree_remove_cmd)


@hook_app.command(_USER_PROMPT)
def hook_user_prompt_cmd() -> None:
    """UserPromptSubmit. Re-anchor the skills installed in this repo.

    Prints each installed skill's `digest.md`. A skill loaded once at session
    start decays as the context fills; this is the text that re-anchors it,
    sourced fresh from the skills themselves rather than pasted in at install
    time, so the hook's coverage tracks the installed tree without the settings
    file recording which skills it currently covers.

    No arguments: the entry's file location already scopes it to one repo and
    one agent, and the skill list is discovered, not received as input
    (`research.md`'s command-name decision).
    """
    _hook_user_prompt()


@hook_app.command(_WORKTREE_GUARD)
def hook_worktree_guard_cmd() -> None:
    """PreToolUse/Bash. Refuse a command aimed at another worktree.

    Reads the agent's JSON payload on stdin. Refuses a command that mutates or
    executes in a git worktree other than the session's own; reads and `workmux`
    are allowed. Exits 2 to block, which is what puts the reason in front of the
    agent — exit 1 is *non-blocking* and lets the command through.

    The decision is `wfctl/guard/`, not here, and in practice this function
    does not run: `wfctl/_entry.py` dispatches the exact argv straight there so
    the hook never pays for typer and rich. This stays as the typer-visible
    command — it is what `wfctl hook --help` lists, and what runs if anything
    invokes the subcommand with a flag the fast path deliberately declines.

    See `wfctl/guard/_guard.py` for the decision and its known gaps.
    """
    from wfctl.guard import worktree_guard

    # `.buffer` for the same reason as `_entry`: the decode belongs under the
    # guard's own `except`, not out here where it becomes a hook error.
    if code := worktree_guard(sys.stdin.buffer.read()):
        raise typer.Exit(code)


@hook_app.command(_AUTO_CONTINUE)
def hook_auto_continue_cmd() -> None:
    """Stop. Under auto-approve, send an agent that stops early back to the next step.

    Blocks the stop and names `next_command` from `wfctl status --json`, unless
    a reason on the stop list lets it through: auto-approve off, a complete
    story, a reason a person is needed, a turn the user started with an
    ordinary message, running subagents, the restart threshold, or 3 sends with
    the pipeline unmoved. Exits 0 on every path.

    The decision is `wfctl/session/_auto_continue.py`. Like the restart hook,
    `wfctl/_entry.py` dispatches the exact argv there without loading typer and
    rich, and this command is what `wfctl hook --help` lists.
    """
    from wfctl.session import auto_continue_main

    auto_continue_main()


@hook_app.command(_SESSION_RESTART)
def hook_session_restart_cmd() -> None:
    """Stop. Restart a full pane — but only after it has written its handoff.

    Over `WFCTL_RESTART_THRESHOLD` tokens (`_restart.DEFAULT_THRESHOLD` when unset, `0` for off), types
    `/end-session restart` into the pane; once a stop lands after that, types
    `/clear` and `/start-session`. A restart that cannot finish safely — no stop
    recorded, no workmux pane, a `/clear` that did not take, or a conversation
    with no wfctl session open on the branch — says so once in the pane instead.
    Exits 0 on every path.

    The decision is `wfctl/session/_restart.py`, and like the guard this
    function does not run in practice: `wfctl/_entry.py` dispatches the exact
    argv there so a reply end that decides nothing never loads typer and rich.
    It stays as the command `wfctl hook --help` lists.
    """
    from wfctl.session import hook_main

    hook_main()


# Where releases come from. Tags are always read from here, even for a fork
# install: a fork's tag list freezes at fork time, so comparing against it would
# report "latest" straight through an upstream release. Where the *branch* comes
# from, and where every remedy points, is the recorded origin instead — see
# _installed_build.
_WFCTL_REPO = "https://github.com/aamarin/wfctl.git"
# The same repository as uv takes it on a command line, for the remedy printed
# when nothing was recorded. uv refuses a repository url without `git+`.
_WFCTL_REQUIREMENT = f"git+{_WFCTL_REPO}"


def _parse_semver(v: str) -> tuple | None:
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return None


class _Build(NamedTuple):
    """What the running wfctl records about where it came from."""

    url: str
    """The repository installed from, as `git ls-remote` reads it."""

    commit: str
    """The commit installed, for comparing against a branch tip."""

    pinned: bool
    """The user asked for a fixed revision, so drift against a branch is not news."""

    requirement: str
    """The same repository as uv reads it. Every remedy names this, pinned or not."""


def _installed_build() -> _Build | None:
    """Where this wfctl came from, or None if it did not come from a repository.

    `pinned` and `None` answer two different questions, and collapsing them loses
    the url. A pinned build still has an origin, and every remedy has to name it —
    telling someone who pinned a fork to install from upstream would swap their
    lineage, which is the one instruction this command must never give. So a pin
    suppresses only the branch comparison.

    None is for every `install.Kind` but VCS, since none of them has a branch
    to compare against:

      INDEX         installed from an index or a source archive
      DIRECTORY     a checkout is not drift, it is someone's working copy
      ARCHIVE       a wheel file carries no branch
      UNREADABLE    a health check must not raise on a metadata file
                    some other tool wrote

    `install-skills` reads the same parse and treats a checkout as its most
    important answer; the second row is where the two questions part company.
    """
    origin = install.read()
    if origin.kind is not install.Kind.VCS:
        return None
    return _Build(
        url=origin.url,
        commit=origin.commit,
        pinned=origin.pinned,
        requirement=origin.requirement,
    )


def _remote_state(url: str) -> tuple[str, str, list[str]] | None:
    """(default_branch, tip, tags) from one ls-remote, or None if unreachable.

    `--symref HEAD` answers both halves in a single round trip and reports the
    default branch by name, so nothing here hardcodes "master" and a rename to
    "main" needs no change.

    None means the query failed, which is deliberately distinct from a repo that
    simply has no tags — the caller has to tell "couldn't look" from "looked, and
    there is nothing", or a failed check reads as a passing one.
    """
    import re
    import subprocess as sp

    # No `--refs` here, deliberately: it filters out anything not under refs/,
    # which includes HEAD — so `--refs` and `--symref HEAD` cancel out and the
    # branch half silently goes missing. The cost is that annotated tags also
    # emit a `^{}` dereference row, which the tag pattern below matches twice;
    # harmless, since the comparison only takes a maximum.
    # `--` before the url, because the url comes from direct_url.json — a file on
    # disk that this process does not own. git reads leading-dash arguments as
    # options wherever they appear, so a recorded url of
    # `--upload-pack=<command>` would run that command on every doctor, i.e. on
    # every session start, forever. The terminator makes it a pathname again.
    r = sp.run(
        ["git", "ls-remote", "--symref", "--", url, "HEAD", "refs/tags/v*"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return None

    branch = re.search(r"^ref: refs/heads/(\S+)\tHEAD$", r.stdout, re.M)
    tip = re.search(r"^([0-9a-f]{40})\tHEAD$", r.stdout, re.M)
    if not branch or not tip:
        return None
    tags = re.findall(r"refs/tags/(v\d+\.\d+\.\d+)", r.stdout)
    return branch.group(1), tip.group(1), tags


def _check_wfctl_version() -> bool:
    """Report the wfctl tool's freshness. True if there is something to act on.

    Two independent verdicts. The release check asks whether a newer version has
    been published; the branch check asks whether this build is the branch it was
    installed from. They are not the same question, and for anyone following the
    README — which installs from the default branch — only the second one can
    answer "am I running the current code?".

    green ✓ = current · cyan ⬆ = action available · yellow ⚠ = couldn't check.
    """
    installed = _wfctl_version()
    cur = _parse_semver(installed)
    build = _installed_build()

    # Every remedy names the repo the user actually installed from — including a
    # pinned build, which still has an origin even though it is not branch-
    # comparable. Telling a fork user to install from upstream would replace
    # their build with a different lineage: the one instruction doctor must
    # never give.
    #
    # Quoted because the line is pasted into a shell and the requirement comes
    # from a file on disk. An ordinary requirement passes through unchanged.
    import shlex

    remedy = shlex.quote(build.requirement if build else _WFCTL_REQUIREMENT)

    # A pin is a deliberate choice of revision, so only the *branch* half is
    # suppressed; the release half and the remedy still apply.
    comparable = build if build is not None and not build.pinned else None

    # Releases always come from upstream, whoever you installed from: a fork's
    # tag list freezes at fork time.
    upstream = _remote_state(_WFCTL_REPO)

    # A newer release outranks the branch check, so it is answered first — the
    # upgrade it prescribes re-resolves the branch too, and two remedies is one
    # more than anyone acts on. Answering it here also means a fork never pays
    # for the second query below only to have its answer discarded.
    if upstream is not None and cur is not None:
        newer = [(pv, t) for t in upstream[2] if (pv := _parse_semver(t.lstrip("v")))]
        if newer and max(newer)[0] > cur:
            console.print(f"[cyan]⬆[/cyan] wfctl {installed} → {max(newer)[1].lstrip('v')} available")
            # Verbatim and unfolded: the vcs and url come from a file on disk,
            # where a bracket is markup to rich, and /start-session reads this
            # through a pipe, where rich folds at 80 columns and the pasted
            # command breaks.
            console.print(
                f"    upgrade: uv tool install --upgrade {remedy}", markup=False, soft_wrap=True
            )
            return True

    # The branch comes from wherever this build did. For the ordinary install
    # that is the same repo already queried above — one round trip, as before.
    # String equality is the test: uv and pip record the url verbatim, so the
    # worst a cosmetic difference (a trailing slash, a missing .git) costs is one
    # extra query, never a wrong verdict.
    if comparable is None:
        branch_state = None
    elif comparable.url == _WFCTL_REPO:
        branch_state = upstream
    else:
        branch_state = _remote_state(comparable.url)

    drift = comparable is not None and branch_state is not None and comparable.commit != branch_state[1]
    tags_lost = upstream is None
    branch_lost = comparable is not None and branch_state is None

    if not drift and (tags_lost or branch_lost):
        # One warning line, always, naming what could not run — and what could,
        # so a check that failed is never mistaken for a check that passed.
        if tags_lost and branch_lost:
            note = "couldn't check releases or branch (offline?)"
        elif branch_lost:
            note = "latest release; couldn't check branch drift"
        elif comparable is not None:
            note = "couldn't check releases; build matches branch tip"
        else:
            note = "couldn't check releases (offline?)"
        console.print(f"[yellow]⚠[/yellow] wfctl {installed} — {note}")
        return False

    if drift:
        assert comparable is not None and branch_state is not None  # implied by `drift`
        # One condition, one pair: a green ✓ next to "couldn't check" would be a
        # contradiction, and two ternaries are two chances to introduce it.
        mark, head = (
            ("[yellow]⚠[/yellow]", "couldn't check releases")
            if tags_lost
            else ("[green]✓[/green]", "latest release")
        )
        console.print(f"{mark} wfctl {installed} — {head}")
        console.print(
            f"[cyan]⬆[/cyan] build behind {branch_state[0]} — "
            f"{comparable.commit[:7]} → {branch_state[1][:7]}"
        )
        console.print("    bundled skills are from this build too")
        # Verbatim and unfolded, for the reasons the upgrade line gives.
        console.print(
            f"    reinstall: uv tool install --force {remedy}", markup=False, soft_wrap=True
        )
        return True

    console.print(f"[green]✓[/green] wfctl {installed} — latest")
    return False


def _archive_destination(repo_root: Path) -> str:
    """Where the removal hook would save unsaved files, for display only — creates nothing.

    `resolve_agent_dir` would answer this but also mkdirs, and a health check that
    creates directories while reporting on them is a check with side effects.
    """
    from wfctl.core import project_state_dir

    path = project_state_dir(repo_root) / "<branch>" / SAVED_WORK_DIR
    try:
        return f"~/{path.relative_to(Path.home())}/"
    except ValueError:
        return f"{path}/"


# The contract every `_check_*` below implements — the return value, not the
# arguments, which vary with what a check needs (`_check_abandoned_entries` takes
# the loaded manifest so it does not re-read one `doctor` already has).
#
#   True  — drift found, and still standing as the check returns.
#   False — no drift; or the check could not tell (offline, unreadable, nothing
#           recorded to compare against); or it found drift and repaired it.
#
# `doctor_cmd` ORs the results, so the exit code describes the repo's state when
# the run ends rather than what was seen along the way. Could-not-tell returning
# False is deliberate: a build must not fail because GitHub was briefly
# unreachable. Say so in the output — a silent False is indistinguishable from a
# pass, and the return value carries no message.
def _warn_missing_bootstrap(repo_root: Path) -> None:
    """Warn that a seeded `.workmux.yaml` won't install skills into new worktrees.

    Warns and returns; never a finding. `install-config` is seed-once, so the
    template fix reaches only repos seeded afterwards, and this is the one path
    by which an already-seeded repo hears about it. But a worktree without skills
    is recoverable by hand, and a repo may bootstrap its own way — so this must
    not hold the exit code hostage to a preference. `⚠` with the command, and the
    reader opts in.

    Runs after `_check_workmux_hook` so the teardown warning, which is data loss,
    is never the second thing on screen.
    """
    wf = repo_root / ".workmux.yaml"
    if not wf.exists():
        return
    try:
        text = wf.read_text()
    except OSError:
        return  # _check_workmux_hook already reported the unreadable file
    if install.post_create_wired(text):
        return

    console.print(
        "[yellow]⚠[/yellow] .workmux.yaml: post_create does not call "
        "`wfctl install-skills` — a new\n"
        "  worktree will start with no skills, commands, or .specify/ runtime."
    )
    # soft_wrap: meant to be pasted into a YAML list, and a wrapped line pastes
    # broken.
    console.print(
        "  Add this entry to post_create yourself:\n"
        '    - cd "$WM_WORKTREE_PATH" && wfctl install-skills '
        '${WFCTL_AGENT:+--agent "$WFCTL_AGENT"} || true',
        soft_wrap=True,
    )


def _check_workmux_hook(repo_root: Path) -> bool:
    """Report a `.workmux.yaml` that won't archive on teardown; offer to fix it.

    `install-config` is seed-once and refuses to overwrite, so fixing the upstream
    template only ever reaches repos seeded afterwards. This is the one path by
    which an already-seeded repo becomes protected.

    Deliberately reports `pre_remove` only — never an unsubstituted session
    prefix. A cosmetic warning beside a data-loss warning trains the reader to
    skim past both, and this is the one whose job is to be noticed.

    True when the hook is still unwired as this returns. The one check that can
    *resolve* what it found: accepting the offer leaves the repo protected, so it
    returns False having written the fix. An unreadable file is could-not-tell —
    reported, but no finding to fail on.
    """
    wf = repo_root / ".workmux.yaml"
    if not wf.exists():
        return False  # not every repo uses workmux
    try:
        text = wf.read_text()
    except OSError as exc:
        console.print(f"[yellow]⚠[/yellow] couldn't read .workmux.yaml: {exc}")
        return False
    if install.pre_remove_wired(text):
        return False

    if install.pre_remove_masked(text):
        # Not the unwired case below: there is no hook to add, and offering to
        # wire a second one beside the first would leave the `|| true` in place.
        console.print(
            "[yellow]⚠[/yellow] .workmux.yaml: pre_remove ends the removal hook in "
            "`|| true`, so a removal that would lose work\n"
            "  goes ahead anyway. Delete the `|| true` from that line."
        )
        return True

    console.print(
        "[yellow]⚠[/yellow] .workmux.yaml: pre_remove does not call "
        "`wfctl hook worktree-remove` — removing a\n"
        "  worktree will discard its untracked files and spec files."
    )
    # soft_wrap: rich would otherwise wrap this at the terminal width and could
    # split the path itself, which both reads badly and breaks assertions on it.
    console.print(
        f"  Unsaved files would be written to: {_archive_destination(repo_root)}",
        soft_wrap=True,
    )

    patched = install.wire_pre_remove(text)
    if patched is None:
        # Custom steps, or no key at all. Both leave the insertion point and
        # ordering unknowable, so hand it back rather than guess.
        # soft_wrap: this line is meant to be copy-pasted into a YAML list, and a
        # wrapped line pastes broken.
        console.print(
            "  pre_remove holds custom steps — add this entry to it yourself:\n"
            f"{install.REMOVE_HOOK}",
            soft_wrap=True,
        )
        return True
    if not _interactive():
        # /start-session runs doctor through a non-TTY shell. Without this line
        # the automated path reports a problem with no route to the fix.
        console.print("  Run `wfctl doctor` from a terminal to wire it.")
        return True
    if not typer.confirm("Wire it now?", default=True):
        # Declining is not recorded. Unlike choosing no tracker — a genuine
        # one-time decision — an unwired teardown hook is ongoing drift, and
        # re-reporting drift is what a doctor is for.
        return True
    try:
        wf.write_text(patched)
    except OSError as exc:
        console.print(f"[yellow]⚠[/yellow] couldn't write .workmux.yaml: {exc}")
        return True  # the hook is still unwired, whatever the cause
    console.print("[green]✓[/green] pre_remove wired — .workmux.yaml")
    return False


def _check_spec_root_migration(repo_root: Path) -> bool:
    """Report in-repo spec dirs stranded by a recorded `spec_root`.

    Recording a root migrates nothing, and the recorded root is the only one
    consulted — no fallback, so one feature's artifacts can never split across
    two locations. The cost is that pre-existing `specs/*` become invisible, and
    a silently invisible spec is the failure class this whole feature removes.

    Recurring drift, not a transition — which is why #36 swept the checks beside
    this one and left this one standing. The condition needs a repo that
    accumulated `specs/*` and then adopted a root elsewhere, and both halves are
    still produced today: `install-skills` asks every new project where its specs
    live, and `wfctl spec-root` re-answers it for an existing one. A project that
    adopts a root next year strands whatever it had, exactly as one that adopted
    a root last year did. There is no end condition to observe here.

    Reports only: never moves or deletes. True while spec directories are
    stranded — the repo stays misconfigured until they are moved or removed, and
    unlike the teardown hook beside it this one has no self-clearing path.
    """
    in_repo = repo_root / "specs"
    if not in_repo.is_dir():
        return False
    # Keyed on what a manifest *records*, not on what `spec_root` resolves. The
    # latter honors WFCTL_SPEC_DIR, so a one-off `WFCTL_SPEC_DIR=… wfctl doctor`
    # — or the env var exported in a shell profile, which this design warns
    # against but people do — would announce "spec_root is set" in a repo that
    # records nothing, and nag about moving specs to a transient directory.
    declared = spec_root_declaration(repo_root)
    if declared is None:
        return False
    root = declared[0]
    # Resolve both sides: a recorded relative value comes back resolved, while
    # repo_root does not have to be (WFCTL_REPO_ROOT is taken verbatim). Compared
    # raw, a root pointing at this very directory reads as a mismatch and the
    # warning tells the user to move specs from a directory to itself.
    if root.resolve() == in_repo.resolve():
        return False
    try:
        stranded = sorted(p for p in in_repo.iterdir() if p.is_dir())
    except OSError:
        # `is_dir()` above answers whether the path is a directory, not whether
        # this user can list it, so a `specs/` at mode 000 passes the guard and
        # raises here — a traceback out of the first command `/start-session`
        # runs, before doctor has reported anything at all. Silent rather than a
        # warning: a directory that cannot be listed is not evidence that
        # anything is stranded in it, and this check has nothing else to say.
        return False
    if not stranded:
        return False

    one = len(stranded) == 1
    console.print(
        f"[yellow]⚠[/yellow] spec_root is set, but {in_repo} still holds "
        f"{len(stranded)} spec {'directory' if one else 'directories'} that will not be found.",
        soft_wrap=True,
    )
    # soft_wrap: this names a path the reader is expected to act on; a wrapped
    # path reads as two paths and pastes broken.
    it = "it" if one else "them"
    console.print(f"  Move {it} to {root}, or remove {it}.", soft_wrap=True)
    return True


def _scanned_dirs(manifest: dict) -> tuple[str, ...]:
    """Where the abandoned-entry scan looks: wfctl's own destinations, taken from
    the target tables rather than restated, so adding a target cannot leave the
    scan behind.

    Fixed destinations, not every directory the manifest records into, and the
    agent roots — `.claude/`, `.bob/`, `.github/` — stay out with one exception.
    They are the user's own directories; a slash command someone authored there
    is not wfctl's abandoned output. Keeping them out costs nothing for a plain
    `_AGENT_TARGETS` entry, because the base source is copied whole *somewhere*:
    the rename that orphans `.claude/commands/old.md` orphans
    `.agents/commands/old.md` alongside it, and the base layer's copy is scanned.
    The real case is caught without reaching into shared ground.

    `_mirror_supersedes_wrapper` skips names inside one of those copies and does
    not weaken that: what it skips still ships to the base layer, so the scanned
    twin is exactly where the argument above already looks for it. A name it
    suppresses leaves `.claude/commands/<name>.md` behind on the install that
    adds it, and that one is caught as a recorded path this wfctl no longer
    ships — the other half of doctor, not this scan.

    `.claude/skills` is the exception because it is a *selective* mirror — only
    the skills `_MIRRORED_SKILLS` names — so its orphans have no twin under
    `.agents/`. Dropping a name from that set leaves `.agents/skills/<name>`
    installed and recorded and the `.claude/skills/<name>` copy on disk with
    nothing pointing at it (#110). Nowhere else reports it, so this is the one
    agent destination worth reaching into. The mirror root is not in
    `_AGENT_TARGETS` — no (src, dst) pair produces it, the mirror does, one item
    at a time — so it comes from the constant that mirror declares.

    Gated on the claude layer being recorded, so a `--agent bob` repo's
    `.claude/` is not read at all. That gate alone is not enough: in a repo that
    *did* install for claude, `.claude/skills/` is still shared ground, and
    `_scan_owns` is what keeps the user's own skills out of the report.

    `.agents/trackers/` stays out, since `/scaffold-tracker` documents it as the
    place to hand-author `<name>.json` for a custom tracker, and install writes
    nothing there. Scanning it would report a repo's own Jira config as abandoned
    and, under this contract, fail its build over a file wfctl never wrote. It is
    shared ground wearing an owned tree's prefix, and it stays out by not being a
    target — no special case to keep in sync.
    """
    return (
        *(dest for _, dest in (*_BASE_TARGETS, *_RUNTIME_TARGETS)),
        *((_CLAUDE_NATIVE_SKILL_ROOT,) if "claude" in _agent_keys(manifest) else ()),
    )


def _scan_owns(repo_root: Path, scanned: str, child: Path) -> bool:
    """Whether an unrecorded `child` of `scanned` is wfctl's to report at all.

    True everywhere except the Claude skill mirror, whose root is the one scanned
    directory the user writes to as well — Claude Code and its plugins keep
    project-local skills there, and `.claude/` is commonly gitignored whole (this
    repo does it), so `_tracked_paths` cannot tell a hand-authored skill from an
    orphan the way it can under `.agents/`.

    A mirror is a copy of a base-layer skill, so the copy is wfctl's only when the
    thing it copies is on disk. That is exactly the shape of the case this scan
    exists for — un-mirroring drops the name from `_MIRRORED_SKILLS` and leaves
    `.agents/skills/<name>` right where it was — and never the shape of a skill
    someone wrote themselves, which has no base-layer counterpart.

    On disk, not in the record: a skill dropped upstream entirely leaves both
    copies unrecorded, and both should report.
    """
    if scanned != _CLAUDE_NATIVE_SKILL_ROOT:
        return True
    return (repo_root / _BASE_SKILL_ROOT / child.name).exists()


def _tracked_paths(repo_root: Path, candidates: list[str]) -> set[str]:
    """Which of `candidates` git tracks — a directory counts when it holds a
    tracked file.

    `ls-files`, not `check-ignore`: ignore rules never untrack, so a path can be
    matched by a pattern and still be committed. Asking about coverage would
    answer a different question and clear the exception lines — `!pfms-*` beside
    `.agents/skills/*` — that are exactly the case worth keeping.

    One process for the whole set rather than one per path: this runs at every
    session start, and the scan is a handful of directory entries.

    Empty on failure, which reports every candidate. The alternative fallback
    treats everything as tracked and silences the check outright — better to warn
    about a committed file than to go quiet about an orphaned one.
    """
    import subprocess as sp

    if not candidates:
        return set()
    result = sp.run(
        ["git", "ls-files", "-z", "--", *candidates],
        cwd=repo_root, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return set()

    # A tracked path arrives as itself (a file) or as its contents (a directory),
    # so a candidate is tracked when it is listed or prefixes something listed.
    listed = [p for p in result.stdout.split("\0") if p]
    return {
        rel
        for rel in candidates
        if any(p == rel or p.startswith(f"{rel}/") for p in listed)
    }


def _check_verify_config(repo_root: Path) -> bool:
    """Report a malformed `wfctl.json`. Returns whether drift still stands.

    A broken definition of done is worse than an absent one: absent degrades to
    the old behaviour honestly, while broken means the gate silently does not
    run — the failure this whole check exists to remove, one level up. `verify`
    already refuses it, but only someone who runs `verify` finds out, and the
    people who most need to know are the ones whose CI calls `doctor`.
    """
    from wfctl import _verify

    _, errs = _verify.load_config(repo_root)
    if not errs:
        return False
    for e in errs:
        console.print(f"[yellow]⚠[/yellow] {e}")
    console.print("    fix it, or `wfctl verify` and the implement gate stay blocked")
    return True


def _check_arch_records(repo_root: Path) -> bool:
    """Report link-integrity findings across the architecture record set.

    A dangling or split supersession reads exactly like a healthy set otherwise:
    `arch context` prints the accepted records and judges nothing, so two records
    replacing the same decision are both delivered as the contract (#113).

    Only `error` holds the exit code, matching the severity `Finding` carries. A
    record marked `superseded` whose successor is still on a branch is the normal
    state mid-review, and failing CI on it would make this a check to route
    around rather than read.

    The one check here that reads a directory wfctl never wrote — `arch_root`
    defaults to `docs/architecture`, which a repo may have been keeping ADRs in
    long before it installed anything. Supersession alone can only reach
    `warning` there: an `error` from VR-003/VR-004 needs a `supersedes:`
    frontmatter key, which is this tool's own convention and not MADR's or
    adr-tools', while `status: superseded` alone is the VR-002 warning. VR-006
    (#109) is the exception: a foreign record that happens to carry a
    `diagram:` key outside `DIAGRAM_KINDS` gets an `error` with no dependency on
    `supersedes:` at all, because a misspelled kind is wfctl's own convention
    being read back, not a convention the record has to have opted into. The
    policy-shape check (#890) is the other: an accepted record whose name starts
    with `testing-policy` and isn't shaped like one is an `error`. MADR and
    adr-tools number their file names, so a foreign record reaches it only by
    taking wfctl's own prefix.

    Validates the top-level tier only, because `load_records` globs one level.
    That is the tier boundary `design-levels` draws — `<arch-root>/design/` is
    Level 3, `implementation/` is Level 4, and a `declarations/` file an older
    `arch none` left behind is no record at all, so all three stay out. Design records carry
    their own `supersedes:` and their own status vocabulary, so their link
    integrity is unchecked by anything (#166); an implementation note is prose
    and carries neither.
    """
    from rich.markup import escape

    from wfctl import arch as _arch

    root = arch_root(repo_root)
    findings = _arch.validate(_arch.load_records(root), _arch.names(root))
    # A domain-page entry that isn't a valid name is left off the list, so a
    # record naming it would be reported as unknown with nothing pointing at the
    # page. Reported here as well, and on the page's stem, for that reason.
    findings += [
        _arch.Finding(
            "error", stem,
            f'lists "{entry}", which isn\'t a lowercase name of letters, digits, and hyphens',
        )
        for stem, entry in _arch.malformed(root)
    ]
    for finding in findings:
        marker = "[red]✗[/red]" if finding.level == "error" else "[yellow]⚠[/yellow]"
        # soft_wrap: a finding can end in a line to paste into a record's Log,
        # and a line rich folded at the terminal width pastes as two.
        console.print(f"{marker} {escape(finding.slug)}: {escape(finding.message)}", soft_wrap=True)
    if findings:
        # The one repair is editing the records, so the reader needs the path
        # rather than a command — and the root is configurable, so it cannot be
        # guessed from the slug.
        #
        # soft_wrap: an out-of-tree root prints absolute, and a path rich folded
        # at the terminal width reads as two paths and pastes broken.
        console.print(f"    records: {_arch_location(root, repo_root)}/", soft_wrap=True)
    return any(f.level == "error" for f in findings)


def _check_record_placement(repo_root: Path) -> bool:
    """Report a record whose headings disagree with the tier holding it.

    A record's level is carried by the directory it sits in, and until this
    check nothing asked whether the file agreed. `load_records` globs one level,
    so a level-2 record written under `design/` is not reported wrong by `arch
    context` — it is absent, and a session loads a contract silently lacking it
    (#419).

    The tiers are globbed by name rather than walked, and `load_records` is not
    called for either. Both are decided in
    `design/419-placement-reads-the-tiers-by-name.md`, and the second is the one
    worth restating here: `parse_record` applies `STATUSES`, the level-2
    vocabulary, so every `approved` design record comes back with an empty
    status. The loader classifies by tier before the placement question is
    asked, which is the assumption under test.

    `implementation/` is a destination and never a source. A note there decided
    nothing and is where the `⚠` row sends a record that weighed nothing, so
    reading it back as a tier would report the repair as a fresh finding.

    Silent entirely over an arch root that has not adopted the format, which is
    the limit `_check_arch_records` states for the same directory — nagged, not
    failed — held to by a check that has no `supersedes:` key to earn it the way
    that one does. `docs/architecture` is the default because it is where a
    project already keeps ADRs, so the population reached here is mostly other
    people's records: a forty-record adr-tools tree carries neither section
    forty times, and one of them carrying an ordinary `Diagram` heading turns
    `/start-session` red in a repo that did nothing wrong.

    Adoption is read off the tree rather than off each file. A per-file test —
    frontmatter, a `status:` key — was the alternative, and MADR carries one
    too, so it answers "is this a record" and never "is this *ours*". The tree
    answers the second: a `design/` directory or one root record carrying
    `Owns truth` is a thing only these two templates produce. It is also
    self-clearing, which a configured exemption would not be — the first record
    a repo writes opens the gate over every file, legacy ones included.

    `Diagram` is not one of the two signals, and the asymmetry is the price.
    A repo whose *only* record is a level-3 one misfiled up at the root, with no
    `design/` directory yet, reads as unadopted and is not reported. Admitting
    `Diagram` would close that and reopen the whole foreign-tree case with it,
    because an ordinary ADR draws diagrams and never claims to own truth. The
    gap needs all three of: no level-2 record anywhere, no `design/`, and a
    first design record filed wrong — and the next correctly-placed record of
    either tier closes it.

    `Ubiquitous Language` stays out of the signals for the same reason, and
    pays the same price: a tree whose first artifact is a domain model filed at
    the root is silent. A DDD glossary is at least as common in someone else's
    ADR tree as a diagram is. `model-the-domain` hands off to a record, so the
    gap lasts until the round it belongs to writes one.

    A domain model is the one heading row with no tier guard, because neither
    tier walked here is its home — `domain/` is a destination, like
    `implementation/`, and is never read back.
    """
    from rich.markup import escape

    from wfctl import arch as _arch
    from wfctl.core import DESIGN_DIR, DOMAIN_DIR, IMPLEMENTATION_DIR
    from wfctl._evidence import missing_sections, quoted_out

    def carries(text: str, section: str) -> bool:
        return missing_sections(text, (section,)) == ()

    def readable(path: Path) -> str | None:
        try:
            return quoted_out(path.read_text())
        except (OSError, UnicodeDecodeError):
            # `parse_record`'s rule, and for its reason: a record root is a
            # directory anyone can drop a file into, and one undecodable file
            # must not take down the read of the whole tier.
            return None

    root = arch_root(repo_root)
    adopted = (root / DESIGN_DIR).is_dir() or any(
        text is not None and carries(text, _arch.LEVEL_2_SECTION)
        for text in (readable(path) for path in sorted(root.glob("*.md")))
    )
    if not adopted:
        return False

    findings: list[tuple[str, Path, str]] = []
    for tier, directory in (("root", root), (DESIGN_DIR, root / DESIGN_DIR)):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            text = readable(path)
            if text is None:
                continue
            if carries(text, _arch.LEVEL_2_SECTION):
                if tier == DESIGN_DIR:
                    findings.append((
                        "error", path,
                        f"carries `{_arch.LEVEL_2_SECTION}` but sits under {DESIGN_DIR}/ —"
                        " a level-2 decision filed here binds nothing. Move it to the"
                        " arch root.",
                    ))
            elif carries(text, _arch.LEVEL_3_SECTION):
                if tier == "root":
                    findings.append((
                        "error", path,
                        f"carries `{_arch.LEVEL_3_SECTION}` and no"
                        f" `{_arch.LEVEL_2_SECTION}` — a level-3 record at the arch root"
                        f" is projected as though it bound something. Move it to"
                        f" {DESIGN_DIR}/.",
                    ))
            elif carries(text, _arch.DOMAIN_MODEL_SECTION):
                findings.append((
                    "warning", path,
                    f"carries `{_arch.DOMAIN_MODEL_SECTION}` and no"
                    f" `{_arch.LEVEL_2_SECTION}` — a domain model describes and"
                    f" decides nothing, so it belongs under {DOMAIN_DIR}/.",
                ))
            else:
                findings.append((
                    "warning", path,
                    f"carries neither `{_arch.LEVEL_2_SECTION}` nor"
                    f" `{_arch.LEVEL_3_SECTION}` — it weighed nothing, so it belongs"
                    f" under {IMPLEMENTATION_DIR}/.",
                ))

    for level, path, message in findings:
        marker = "[red]✗[/red]" if level == "error" else "[yellow]⚠[/yellow]"
        # `_arch_location` escapes its own return; escaping it again would print
        # the backslashes it inserted.
        console.print(
            f"{marker} {_arch_location(path, repo_root)}: {escape(message)}",
            soft_wrap=True,
        )
    return any(level == "error" for level, _, _ in findings)


def _report_double_claimed_keys(repo_root: Path, only: str | None = None) -> None:
    """Name an issue key that two features both claim.

    `only`, when set, keeps the notice for that one key and drops the rest. It is
    `doctor --session`'s filter: a notice about another issue is the same every
    session and concerns no branch reading it, and a branch's own is kept since it
    decides which spec folder the branch resolves to. `"unknown"` matches no key,
    so a trunk branch prints none.

    Resolution is not in question and does not move: a branch's own directory
    beats an epic's grouping map row naming its key, which is
    `a-branch-is-claimed-not-inherited` in force. What is missing is that the
    losing claim is never mentioned. Decompose an epic onto a sub-issue that
    already grew its own spec dir and the sub-issue stays on a pipeline of its
    own, with nothing anywhere saying the map row was read and set aside.

    Both claims are artifacts the work already produces — a directory name and a
    table row — readable without a branch, which is what makes this a check
    rather than a caveat somebody has to have read
    (`a-rule-is-expressed-as-a-check`).

    Names, never a finding: no `⚠`, and no contribution to the exit code. A
    collision has no clearing path, so the first one a spec root accumulates is
    permanent — and the shape it fires on includes the finished past, where a
    decomposed epic's sub-issues legitimately grew directories of their own.
    wfctl's own spec root holds three. Held against the exit code, this check
    would turn the definition of done red forever on the repo that ships it,
    which is the cost `doctor_cmd`'s docstring names for anything admitted here.
    """
    from rich.markup import escape

    conflicts = claim_conflicts(repo_root)
    if only is not None:
        conflicts = [c for c in conflicts if c.key == only]
    for c in conflicts:
        console.print(
            f"[dim]ℹ[/dim] issue {escape(c.key)} is claimed by "
            f"{len(c.own) + len(c.mapped)} features:"
        )
        # escape() and soft_wrap on every path line, for two different failures:
        # a bracketed directory name parses as a rich style tag, so `[wip]-42`
        # prints as `-42` and `[/x]` raises outright; and a path rich folded at
        # the terminal width reads as two paths and pastes broken.
        for d in c.own:
            console.print(f"    {escape(str(d))} — its own directory", soft_wrap=True)
        for d in c.mapped:
            console.print(
                f"    {escape(str(d))} — a row in its Issue Grouping Map", soft_wrap=True
            )
        # A named winner only where it holds for every branch carrying the key.
        # `extract_issue_key` accepts a key with no slug, and resolution's glob
        # (`{key}[-_]*`) does not, so a directory named the bare key is reached
        # by the branch of that exact name and by no other — naming it the
        # winner tells a branch called `200-child` the opposite of what it gets.
        if len(c.own) == 1 and c.own[0].name != c.key:
            console.print(f"  Resolution returns {escape(str(c.own[0]))}.", soft_wrap=True)
        elif c.own:
            console.print("  Which one resolution returns depends on the branch name.")
        else:
            console.print("  Resolution returns nothing while more than one row claims the key.")
    if conflicts:
        # Once, not per collision: the repair is the same one every time, and a
        # spec root that accumulated several would otherwise spend more of the
        # session-start report on restating it than on the keys themselves.
        console.print("  Settle one by renaming a directory, or dropping a grouping-map row.")


def _check_pending_settings(repo_root: Path, manifest: dict) -> None:
    """List the settings changes the next attended install would ask about.

    Runs the same passes install runs, on copies it never saves, so the list
    here is the list install's question shows. It covers a hook missing or
    behind, a shipped rule never added, and a retired rule still present,
    none of which the bundle content hash can see, since the entries live in
    a file wfctl doesn't own.

    Returns nothing, so none of it reaches the exit code (FR-011). Only the
    user can apply these changes, at their own terminal, so a red `doctor`
    would stay red in every session the agent runs until they do.

    Silent when nothing is pending. The file is the user's, and a line on
    every clean run trains them to skim the run that has one.
    """
    from rich.markup import escape

    runner = escape(_runner(repo_root))
    layers = _layer_keys(manifest)
    for layer in ("claude", "bob"):
        if layer not in layers:
            continue
        copies = {rel: _load_settings(repo_root, rel) for rel in _settings_paths(layer)}
        passes = _run_settings_passes(repo_root, layer, manifest, copies, force=False)
        command = f"{runner} install-skills{_agent_flag(layer)}{_recorded_from(manifest, layer)}"
        if _permission_drift(repo_root, layer, manifest) is not None:
            # A plain install would refuse on the removed rule before asking.
            command += " --force"
        for problem, cost in passes.problems:
            console.print(f"[yellow]⚠[/yellow] {escape(problem)} — {cost}", soft_wrap=True)
        for copy in copies.values():
            if copy.settings is None:
                # Once per file: an unparseable settings file is one problem
                # however many entries wfctl keeps in it.
                console.print(
                    f"[yellow]⚠[/yellow] {escape(copy.rel)}: {escape(copy.problem or '')} "
                    "— can't tell whether wfctl's entries in it are current",
                    soft_wrap=True,
                )
                continue
            if not copy.changes:
                continue
            # A missing file is created by the next install without a question,
            # so it gets one line rather than the change list. It still needs
            # saying: the layer was installed, so the file was deleted, and the
            # worktree guard went with it.
            if not copy.existed:
                console.print(
                    f"[yellow]⚠[/yellow] {escape(copy.rel)} is missing, so wfctl's "
                    "hooks and rules in it are gone",
                    soft_wrap=True,
                )
                console.print(f"  Run: {command}", soft_wrap=True)
                continue
            _print_settings_changes(
                copy, f"[yellow]⚠[/yellow] {escape(copy.rel)} needs these changes:"
            )
            console.print(f"  Run in your terminal: {command}", soft_wrap=True)


def _check_managed_permissions(repo_root: Path, manifest: dict) -> None:
    """Say when a managed permission rule this repo recorded is no longer there.

    Returns nothing, and that is the point: a rule's absence never reaches the
    exit code. A missing deny rule narrows the guard's reach from most relative
    paths to none, which still leaves a working guard, and `cd` is an ordinary
    command a repo may have decided it needs. Failing a build over that
    decision turns it red for as long as the decision stands.

    So this warns and `install-skills` refuses: `doctor` only reads, so a repo's
    CI stays green, while the write that would paper over the edit stops and asks.

    Every receipt counts, `added` or not, because install refuses over both
    (`_permission_drift`), and a refusal `doctor` never mentioned is one the
    user meets first in an unattended run.
    """
    from rich.markup import escape

    # Keyed by path and rule, with the shipped kind, the way `_permission_drift`
    # matches receipts. A warning for a receipt install doesn't refuse on, such
    # as a shipped rule recorded against `.claude/settings.local.json`, would
    # print a `--force` that restores nothing.
    shipped = {(m.path, m.rule): m for m in _managed_permissions("claude")}
    copies: dict[str, _SettingsCopy] = {}
    reported: set[tuple[str, str]] = set()
    for layer in _layer_keys(manifest):
        for record in manifest[layer].get("permissions", []):
            if not _receipt_names_rule(record):
                continue
            rel, rule = record["path"], record["rule"]
            # A rule this wfctl no longer ships is meant to be gone, and
            # `install-skills` drops its receipt.
            managed = shipped.get((rel, rule))
            if managed is None or (rel, rule) in reported:
                continue
            # A hand-edited receipt can name a path outside the repo, and the
            # check below would read it.
            if _recorded_path(repo_root, rel) is None:
                continue
            if rel not in copies:
                copies[rel] = _load_settings(repo_root, rel)
            copy = copies[rel]
            if not _rule_removed(repo_root, copy, [record], rule, managed.kind):
                continue
            reported.add((rel, rule))
            whose = (
                "which wfctl installed"
                if record.get("added", False)
                else "which wfctl recorded as already yours"
            )
            console.print(
                f"[yellow]⚠[/yellow] {layer}: [cyan]{escape(rule)}[/cyan], {whose}, "
                f"is gone from {escape(rel)}\n  {escape(managed.cost)}",
                soft_wrap=True,
            )
            console.print(
                "    every install refuses until this is settled, including the "
                "one `/start-session`\n    runs unattended"
            )
            console.print(
                f"    restore: {escape(_runner(repo_root))} install-skills"
                f"{_agent_flag(layer)}{_recorded_from(manifest, layer)} --force",
                soft_wrap=True,
            )


def _recorded_from(manifest: dict, layer: str) -> str:
    """The `--from` a printed repair for `layer` has to carry, or nothing.

    `--from` is one-shot, so a repair line without it does not fail. It
    installs the running bundle over the source the layer was installed from
    and reports success, which destroys the thing the repair was called on.
    Quoted before it is escaped, since the line is copied into a shell and a
    source under a directory with a space printed as two arguments.
    """
    import shlex

    from rich.markup import escape

    source = manifest[layer].get("source")
    return f" --from {escape(shlex.quote(source))}" if source else ""


def _check_abandoned_entries(repo_root: Path, manifest: dict) -> bool:
    """Report entries wfctl installed and no longer records, and name — without
    reporting — the paths in its destinations that it cannot account for.

    A rename upstream writes the new path and leaves the old file; the manifest is
    then replaced per layer, so the old path falls out of the record entirely.
    `uninstall-skills` removes only what the manifest lists, so neither command can
    reach it afterwards — the file is wfctl's output but no longer its
    responsibility. It is not inert: a stale command file is still invocable and
    still instructs an agent to write to a handoff path nothing reads.

    Found by comparing disk against the current record rather than against
    history, because a dropped path leaves no trace to compare against.

    Scans fixed destinations rather than the parents of recorded paths. Deriving
    them from the record looks tidier and has a hole in it: the last recorded
    entry in a directory falling out takes the whole directory out of the scan
    with it, so the orphan goes unreported in exactly the case worth reporting.

    One level deep, not recursive. Every recorded path sits directly inside one of
    these destinations, so a one-level listing sees exactly the units the record
    describes; recursing would descend into recorded directories and report their
    contents — files that are installed and accounted for. That also gives the
    granularity rule for free: a skill is installed and recorded as one directory,
    so an abandoned one is one finding rather than one per file inside it.

    Reports only, and cannot do otherwise for what it finds by scanning: a path
    missing from the record looks identical whether it was renamed upstream, was
    edited locally, or fell out because a layer was deselected, so removing on
    that evidence would eventually delete someone's work. `install-skills
    --prune` removes instead of reporting because it has evidence this check
    cannot get — the record naming the path, under a layer it just rewrote.
    Paths that install flagged on the way past are reported here too, so a
    finding keeps standing after the one run that noticed it.

    Tracked paths are excluded. These destinations are shared ground: a project
    may commit its own skills and commands beside the installed ones, naming them
    as exceptions to a `.gitignore` that ignores the rest. Being in the record is
    what makes a path wfctl's, and being tracked is what makes it the repo's —
    absent from the record *and* tracked is the second, not an orphan. Reporting
    it invites the reader to delete committed work on wfctl's say-so.

    A finding needs evidence that wfctl wrote the path, and the check has three
    sources of it, not two (#183):

    - **The flag.** Since #38 an install that stops shipping a path keeps it on
      record marked `orphaned`, so the record itself says wfctl wrote it. Exact.
    - **A base-layer twin.** A mirror under `.claude/skills/` is a copy of a
      skill under `.agents/skills/`; the twin being on disk is why `_scan_owns`
      lets it through, and that is positive proof, not an absence of doubt.
    - **Nothing.** Under `.agents/`, `_scan_owns` returns `True` because no fact
      contradicts it. A hand-placed skill and an orphan left by a pre-0.16
      install are the same thing there — an untracked directory holding a
      `SKILL.md`, absent from the record — and no filter can separate them,
      because there is no fact on disk for one to read.

    So the third group is named and nothing more. The bug was never a missing
    filter beside `_scan_owns`; it was a verdict stronger than its evidence,
    which claimed wfctl had installed a file, that it was dropped upstream, and
    that the reader should delete it — three false statements about a skill they
    had written that morning, with exit 1 behind them.

    `.agents/skills/` being shared ground does not contradict the `layer-model`
    record. That record governs *this* repo's source-versus-generated split —
    editing `.agents/` here reaches nothing, because `wfctl/agents/` is the
    source. It says nothing about a consuming repo, where #87 already found a
    project keeping its own skills in that tree.

    The trade is a line that stays in a repo keeping its own skills, and silence
    about a pre-0.16 orphan under `.agents/`. Both beat what #87 priced: a check
    that fails a consumer's build over their file and tells them to delete it.
    """
    recorded_items = _recorded_items(manifest)
    recorded = {i["path"] for i in recorded_items}
    # The same finding reached from the other side. `install-skills` knows a path
    # was dropped at the moment it stops writing it, and keeps the record with a
    # flag rather than erasing it — erasing was what put the orphan beyond every
    # command's reach. Without reading the flag here, that install's one line is
    # the only time the path is ever named, and this check would go quiet on
    # exactly the case it was written for.
    #
    # A path is either on record carrying this flag or absent from the record and
    # found by the scan below, never both, so the two halves cannot report one
    # file twice. Existence is checked because a reader may already have deleted
    # it by hand, and the record outlives the file.
    # Keyed by layer, unlike `_recorded_items`, because the repair below is
    # per-layer: `install-skills` diffs only the layers the run installs, so a
    # bare `--prune` cannot reach a path under `.claude/`.
    flagged = {
        i["path"]: layer
        for layer in _layer_keys(manifest)
        for i in manifest[layer].get("items", ())
        if i.get("orphaned") and (repo_root / i["path"]).exists()
    }

    # A third source of evidence: a path the manifest records that an install run
    # today would not write — the gap between a bundle update and the next
    # `install-skills`, which would flag it `orphaned` itself. Catching it here
    # lets `doctor` name the file instead of only saying the skills are stale.
    #
    # The question is "would the installer write this path", asked of the
    # installer's own planning (`_plan_source`) rather than of the bundle's file
    # listing. The two differ wherever the installer decides something the
    # filesystem does not record: a wrapper its mirror supersedes still sits in
    # the bundle, and `content_hash` does not cover that rule, so a layer can read
    # current while two registrations for one slash command stay on disk.
    #
    # Skipped: paths already in `flagged`; paths the reader deleted; layers
    # installed from a `--from` source, whose checkout cannot be walked from here;
    # and paths outside every planned or retired directory, such as merged
    # settings entries, which no plan produces and so cannot be judged by one.
    would_install = _installer_destinations(repo_root, manifest)
    # Membership is asked of every layer's plan, not the recorded layer's: a
    # manifest from before the layer split filed `.agents/*` under the agent key,
    # and the installer's own orphan diff is unkeyed for the same reason. The
    # recorded layer is still what names the repair below.
    planned_anywhere = set().union(*would_install.values())
    planned_dirs = _planned_dirs() | _RETIRED_DIRS
    not_in_bundle: dict[str, str] = {}  # dest_path -> layer
    for layer in _layer_keys(manifest):
        sourced = bool(manifest[layer].get("source"))
        for item in manifest[layer].get("items", ()):
            dest = item["path"]
            if item.get("orphaned") or dest in flagged:
                continue
            if not (repo_root / dest).exists():
                continue
            # A retired directory is retired whatever source the layer came
            # from, because the target table belongs to the running wfctl and
            # not to the bundle `--from` names. So the source checkout does not
            # need walking to judge it.
            if sourced and str(Path(dest).parent) not in _RETIRED_DIRS:
                continue
            # Install copies no tracker file, and its retirement step removes
            # the GitHub copies an older install recorded. What's left on record
            # there is a backup's record, or a path below a symlink the next
            # install tries again, and neither is dropped output.
            if str(Path(dest).parent) == _TRACKER_DIR:
                continue
            if str(Path(dest).parent) in planned_dirs:
                if dest not in planned_anywhere:
                    not_in_bundle[dest] = layer

    # Kept as (destination, path) pairs, because which destination a candidate
    # came from is what says whether `_scan_owns` proved anything about it.
    found = sorted(
        (scanned, rel)
        for scanned in _scanned_dirs(manifest)
        if (d := repo_root / scanned).is_dir()
        for child in d.iterdir()
        if (rel := str(child.relative_to(repo_root))) not in recorded
        if _scan_owns(repo_root, scanned, child)
    )
    tracked = _tracked_paths(repo_root, [rel for _, rel in found])
    untracked = [(scanned, rel) for scanned, rel in found if rel not in tracked]

    # `_scan_owns` is not a filter in one place and a verdict in the other; it
    # answers the same question, and only at the mirror root does it have a fact
    # to answer from. A mirror surviving it has a base-layer twin on disk, which
    # is positive proof wfctl put it there — so it is a finding, exactly as it
    # was before this split. Everywhere else the predicate returned `True`
    # because nothing contradicted it, which is not the same as knowing.
    proven = {rel for scanned, rel in untracked if scanned == _CLAUDE_NATIVE_SKILL_ROOT}
    unknown = {rel for scanned, rel in untracked if rel not in proven}
    # escape(): these lines carry rich markup, and this block's paths are by
    # definition ones wfctl did not write — the name is entirely the user's. An
    # unescaped `[draft]-skill` prints as `-skill`, and `[/x]-skill` raises
    # MarkupError out of a command that runs at every session start.
    from rich.markup import escape

    # Printed first and separately because it is not a finding, and saying so is
    # the whole of #183. Named under the same heading as the flagged half, these
    # paths borrowed a certainty the scan does not have and told a reader to
    # delete a skill they had written that morning.
    if unknown:
        one = len(unknown) == 1
        console.print(
            f"[dim]ℹ {len(unknown)} "
            f"{'path is' if one else 'paths are'} not on record under a "
            f"directory wfctl installs into:[/dim]"
        )
        for path in sorted(unknown):
            console.print(f"    [dim]{escape(path)}[/dim]", soft_wrap=True)
        # One line, short enough not to wrap at 80: it is the only place the
        # reader is told this is not a finding, and a sentence broken across two
        # lines beside a path list reads as the next path.
        console.print(
            "    [dim]Left alone — wfctl cannot tell yours from an old "
            "leftover.[/dim]"
        )

    # Only paths wfctl can show are its own return a finding. Exiting 1 on the
    # rest meant a repo keeping one skill of its own could never have a green
    # `doctor`, and the remedy offered for that was to delete the skill.
    # `not_in_bundle` joins here: it is equally proven — the manifest says wfctl
    # installed it, and the installer's plan says it would not write it today.
    abandoned = sorted({*flagged, *proven, *not_in_bundle})
    if not abandoned:
        return False

    one = len(abandoned) == 1
    console.print(
        f"[yellow]⚠[/yellow] {len(abandoned)} installed "
        f"{'path is' if one else 'paths are'} no longer shipped — "
        f"renamed, dropped, or no longer installed for their layer:"
    )
    for path in abandoned:
        console.print(f"    {escape(path)}", soft_wrap=True)
    # One repair per layer, and the whole invocation rather than the verb: the
    # printed line is what the reader runs, and `/start-session` runs it
    # unattended. `install-skills` diffs only the layers the run installs, so a
    # bare `--prune` against a flagged `.claude/` path is a no-op that doctor
    # then reports again forever; and `--from` is one-shot, so omitting a
    # recorded source repairs the drift by reinstalling the release over the
    # branch that produced it. The stale-skills repair below already carries
    # both for these reasons — this line is the same command and had neither.
    #
    # quote() before escape(), as there: the line is copied into a shell, and a
    # source path holding a space printed as two arguments.
    import shlex

    all_flagged_layers = {**flagged, **not_in_bundle}
    for layer in sorted(set(all_flagged_layers.values())):
        source = manifest[layer].get("source")
        frm = f" --from {escape(shlex.quote(source))}" if source else ""
        # soft_wrap for the same reason the path lines have it: this is a line
        # the reader pastes, and a wrapped one pastes as two broken commands.
        console.print(
            f"    Remove the recorded one(s) with "
            f"`{escape(_runner(repo_root))} install-skills{_agent_flag(layer)}{frm} --prune`.",
            soft_wrap=True,
        )
    if proven:
        console.print(
            "    Delete the rest by hand once you've checked nothing needs them."
            if all_flagged_layers
            else f"    Delete {'it' if one else 'them'} by hand once you've "
            f"checked nothing needs {'it' if one else 'them'}."
        )
    return True


def _report_unused_github_copy(repo_root: Path, manifest: dict) -> None:
    """Say that `.agents/trackers/github.json` does nothing, when nothing of
    wfctl's is at that path.

    The repository's file, so never deleted (`deletion-follows-recorded-files`),
    and never a finding, since it breaks nothing. Without the line a user goes on
    editing a config wfctl no longer reads. A recorded copy gets no line, since
    the next install removes it. A `retired` record doesn't count as recording
    the path: it records only a backup, and the file now at the path is the
    repository's.
    """
    if manifest.get("tracker") != "github":
        return
    rel = f"{_TRACKER_DIR}/github.json"
    if not os.path.lexists(repo_root / rel):
        return
    if any(i["path"] == rel and not i.get("retired") for i in _recorded_items(manifest)):
        return
    console.print(
        f"[dim]ℹ {rel} isn't used — wfctl's built-in github backend is.\n"
        "  Delete it, or rename it to use it as a custom backend.[/dim]",
        soft_wrap=True,
    )


def _report_stock_pr_template(repo_root: Path) -> None:
    """Name an unedited PR template that an older wfctl seeded (#1109).

    `install-config` writes the template once and never again, so without this
    line a repository seeded before the template changed keeps the old sections
    with no sign a newer one exists. Only a byte-identical copy is named, since
    an edited file is the project's own. A note, never a finding: the old
    template still works, and replacing it is the project's choice.
    """
    from rich.markup import escape

    releases = install.stock_pr_template_release(repo_root)
    if releases is None:
        return
    console.print(
        f"[dim]ℹ .github/pull_request_template.md is the PR template wfctl {releases} shipped, unedited.\n"
        "  wfctl now ships a newer one.\n"
        f"  to replace it: {escape(_runner(repo_root))} install-config github --force[/dim]",
        soft_wrap=True,
    )


@app.command("doctor")
def doctor_cmd(
    session: bool = typer.Option(
        False, "--session",
        help="Leave out claim notices that don't name this branch's issue",
    ),
) -> None:
    """Report state wfctl put in this repo that has since drifted.

    green ✓ current · cyan ⬆ upgrade available · yellow ⚠ warning · red ✗ error
    · dim ℹ named, not a finding — it does not reach the exit code.

    A check belongs here when it names state this command can decide is wrong on
    its own, and can point the reader at the repair — the command that performs
    it, or the file to edit when there is no command, as the record-set check
    has. Originally that read "something wfctl installed or seeded"; the
    record-set check is the one that widened it, because integrity over content
    wfctl only *reads* is still a question with one right answer.

    What stays out is anything whose answer depends on where the user is in
    their work. This command runs unprompted at every session start, which makes
    it a magnet for anything you want noticed, and each arrival costs the exit
    code some of its meaning. Uncommitted spec artifacts are the worked example:
    mid-feature they are the normal state, so reporting them here turns the one
    green signal red for a condition that is not wrong.

    Two of the checks below are freshness (the tool version, the content hash);
    the rest are integrity (the teardown hook, the spec-root move, the definition
    of done, the record set, record placement, abandoned entries and managed
    hooks) — `npm outdated` and `npm doctor` under one name.
    `_warn_missing_bootstrap`, the double-claimed-key report, the stock PR
    template note, the old state note, and the missing-agent-layer notice are in
    neither, because none of them ever becomes a finding. Named rather than counted: a numeral here has gone stale
    three times, and one that has to agree with the list beside it is a second
    place to be wrong.

    An earlier count made the sixth check the sign to split the two halves. It
    arrived unremarked and so did the seventh, which is the evidence that the
    trigger was the wrong one: the cost is report length, and a healthy repo
    still prints two lines because every integrity check is silent when it
    passes. Split them when a green run stops fitting on a screen.

    Exits 1 when a check found drift that still stands as the run ends, 0
    otherwise — including when a check could not reach an answer, which is a
    warning rather than a finding. Every applicable check runs before exiting, so
    one run reports everything wrong at once. `⚠` is the one marker that maps to
    either code: both cases warn a person, only one is a repo problem.
    """
    from rich.markup import escape

    # Each check reports whether it found drift; the command's exit code is the
    # OR of them. The contract itself is stated above `_check_workmux_hook`.
    exit_code = int(_check_wfctl_version())

    try:
        repo_root = get_repo_root()
    except SystemExit:
        console.print("[yellow]⚠[/yellow] not in a git repo — skipping skills check.")
        raise typer.Exit(exit_code)

    # Before the manifest gate below: a repo can have a .workmux.yaml, a recorded
    # spec_root, a wfctl.json or a set of architecture records without having
    # installed skills. Each is drift a repo can carry with nothing pinned, so
    # each is reported either way. The double-claim report below the list is
    # pre-gate for the same reason — an epic can be decomposed in a repo wfctl
    # only supplies the pipeline to.
    #
    # A list, not `a or b`: `or` short-circuits, so the first check finding drift
    # would suppress the second and a run would report one problem at a time.
    if any([
        _check_workmux_hook(repo_root),
        _check_spec_root_migration(repo_root),
        _check_verify_config(repo_root),
        _check_arch_records(repo_root),
        _check_record_placement(repo_root),
    ]):
        exit_code = 1

    # Not in the list above, and deliberately: these warn without ever
    # becoming a finding, so they have no bearing on the exit code to contribute.
    _warn_missing_bootstrap(repo_root)
    _report_stock_pr_template(repo_root)
    _report_old_state()
    _report_double_claimed_keys(
        repo_root,
        only=extract_issue_key(resolve_branch(repo_root), tracker.load_key_pattern(repo_root))
        if session else None,
    )

    manifest = _load_manifest(repo_root)
    layers = _layer_keys(manifest)
    if not layers:
        console.print(
            f"Nothing installed — run `{escape(_runner(repo_root))} install-skills` first.",
            soft_wrap=True,
        )
        raise typer.Exit(exit_code)

    # After the gate on purpose: with nothing recorded, every file in the owned
    # trees is unrecorded, and the check would name all of them.
    #
    # A list, not `or`: `or` short-circuits, so the first check finding drift
    # would suppress the second and a run would report one problem at a time.
    if _check_abandoned_entries(repo_root, manifest):
        exit_code = 1

    # Outside the exit code, never inside it. A pending settings change waits on
    # the user's yes at their own terminal, and a repo's deliberate removal of
    # one permission rule is its decision; failing on either would turn every
    # `doctor` run red, and `/start-session` and CI both read the code.
    _check_pending_settings(repo_root, manifest)
    _check_managed_permissions(repo_root, manifest)
    _report_unused_github_copy(repo_root, manifest)

    # Used only by the recorded-source branch below, which prints a path into a
    # shell-shaped line.
    import shlex

    # One hash per distinct bundle root, not one per layer: every entry produced
    # by a single install carries the same value, and layers installed from the
    # same source share the walk. In practice this holds one or two entries.
    running_version = _wfctl_version()
    digests: dict[Path, str] = {}

    def digest_of(root: Path) -> str:
        if root not in digests:
            digests[root] = install.content_hash(root)
        return digests[root]

    try:
        bundle_hash = digest_of(install.BUNDLE_ROOT)
    except FileNotFoundError as e:
        # Every remaining check compares against this digest, so there is no
        # partial report to salvage — the other checks above have already run.
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1) from e

    # Every repair line below starts with the same program, and it is the one
    # running now. `/start-session` runs these unattended, and a bare `wfctl`
    # printed by a working copy would repair the drift with the release.
    runner = _runner(repo_root)

    for agent in layers:
        entry = manifest[agent]
        recorded = entry.get("content_hash")
        if not recorded:
            # Unmeasurable, not stale: the layer may well be current, and there
            # is nothing the user could have done to avoid this record. Warn and
            # leave the exit code alone — re-installing writes a hash.
            console.print(
                f"[yellow]⚠[/yellow] {agent}: installed before content hashing — "
                "re-run install-skills to enable drift checking."
            )
            continue

        # A layer installed from a named source is measured against that source,
        # never against the running wheel. Comparing it to the wheel is what made
        # the edit-install-test loop report drift on every run — the condition
        # #146 exists to end — and the wheel's digest says nothing about whether
        # the checkout the caller named has moved.
        recorded_source = entry.get("source")
        if recorded_source:
            # A recorded source is a path off this repo's disk, and every line
            # below prints it. Bracketed directory names are legal and parse as
            # rich style tags, so an unescaped `/x/[old]/wfctl` prints as
            # `/x//wfctl` — a different path, with nothing said about it.
            shown_source = escape(recorded_source)
            try:
                source_hash = digest_of(install.resolve_root(Path(recorded_source)))
            except OSError:
                # A warning, not a finding. The install may well be current; what
                # is missing is the only thing that could tell us either way, and
                # a checkout moved or deleted is not a defect in this repo.
                # OSError rather than FileNotFoundError: a source on an unmounted
                # volume or under a directory this user cannot read is unmeasurable
                # for the same reason and has the same remedy. The narrower catch
                # let a PermissionError out as a traceback, and this runs inside
                # `/start-session` before it has reported anything at all.
                console.print(
                    f"[yellow]⚠[/yellow] {agent}: installed from {shown_source} "
                    "— source is gone, can't check",
                    soft_wrap=True,
                )
                continue

            if recorded == source_hash:
                console.print(
                    f"[green]✓[/green] {agent}: skills current (from {shown_source})",
                    soft_wrap=True,
                )
                continue

            exit_code = 1
            console.print(
                f"[cyan]⬆[/cyan] {agent}: source changed since install — {shown_source}",
                soft_wrap=True,
            )
            # `--from` carried through, for the same reason the agent flag is:
            # the printed command is what the reader runs, and a bare install
            # would repair the drift by discarding the source that produced it.
            # `/start-session` runs this repair unattended, so the line has to be
            # correct without anyone reading it.
            # quote() before escape(): this line is copied into a shell, and a
            # source under a directory with a space in its name printed as two
            # arguments — the second one rejected, so the repair that
            # `/start-session` runs unattended failed at parse.
            console.print(
                f"    update: {escape(runner)} install-skills{_agent_flag(agent)} "
                f"--from {escape(shlex.quote(recorded_source))}",
                soft_wrap=True,
            )
            continue

        if recorded == bundle_hash:
            console.print(f"[green]✓[/green] {agent}: skills current (wfctl {running_version})")
            continue

        exit_code = 1
        installed_by = entry.get("wfctl_version")
        if installed_by and installed_by != running_version:
            console.print(
                f"[cyan]⬆[/cyan] {agent}: skills stale — installed by wfctl "
                f"{installed_by}, running {running_version}"
            )
        else:
            # Same version, different content: an editable install whose skills
            # were edited in place. Naming the version twice would read as a bug.
            console.print(f"[cyan]⬆[/cyan] {agent}: bundled skills changed since install")
        # Names the layer it is reporting, because the bare form does not repair
        # this finding. `install-skills` rewrites the record only for layers it
        # installed, so a run without `--agent` leaves an agent layer exactly as
        # stale as it found it — and this line is what the reader runs next. The
        # advice then reports the same drift on every later session, each time
        # re-running the same incomplete fix.
        console.print(
            f"    update: {escape(runner)} install-skills{_agent_flag(agent)}",
            soft_wrap=True,
        )

    # Last, and dim: not a finding. `no-hardcoded-agent` is right that an unset
    # agent is the normal state, and the exit code stays out of it. What that
    # record's "Silence here is intended" governs is the flag; #178 is the
    # report, where a session start read this command, saw green, and hit a
    # `.claude/` path nothing had installed.
    #
    # No repair line, unlike every finding above. `/start-session` runs what
    # doctor prints, unattended — so a command here would install one developer's
    # agent into a repo that chose another, which is the record's whole subject.
    # The variable is a setting the reader applies, not a line to be executed.
    #
    # Silent when the environment already names an agent that installs nothing,
    # since no `--agent` value could produce its layer. When it names an agent
    # that does install a layer, the hint names that agent's install instead of
    # telling the developer to set a variable they already set. That's the case
    # for a Codex worktree installed before Codex had its rules file. Naming the
    # agent the environment chose doesn't install anyone else's.
    chosen = os.environ.get("WFCTL_AGENT", "")
    if not _agent_keys(manifest) and _AGENT_TARGETS.get(chosen):
        console.print(
            f"[dim]ℹ no {escape(chosen)} layer in this worktree. Run\n"
            f"  {escape(_runner(repo_root))} install-skills --agent {escape(chosen)} "
            "to add it.[/dim]"
        )
    elif not _agent_keys(manifest) and _AGENT_TARGETS.get(chosen) != []:
        console.print(
            "[dim]ℹ no agent layer — .agents/ only, which every\n"
            "  agent reads. Set WFCTL_AGENT to your agent's name\n"
            "  to install its own paths in new worktrees too.[/dim]"
        )

    raise typer.Exit(exit_code)


if __name__ == "__main__":
    app()
