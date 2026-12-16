"""`wfctl hook auto-continue`: keep an unattended run moving between steps.

Under auto-approve, an agent that ends its turn after a step leaves the run
idle until someone asks whether it paused (#1009). This Stop hook blocks that
stop and names the command to run next, unless a reason on the stop list lets
it through (`stop-hook-continues-autonomous-run`). The checks run in the order
`contracts/hook-auto-continue.md` gives, and the first that holds decides:

1. The input is malformed: let through, saying so if auto-approve is on.
2. Auto-approve is off for this branch: let through, with no status run, since
   this hook runs at every reply end of every session in the repository. If git
   doesn't give the branch's ID within 2 seconds, let through, saying why.
3. Subagents are still running: let through, since their reports start the
   next turn.
4. The context is past the restart threshold: let through, so only the
   restart hook acts.
5. The user started this turn with an ordinary message: let through, so a
   question mid-run gets an answer and a stop.
6. `wfctl status --json` can't be read: let through, saying why.
7. Status reports auto-approve off, since a person turned it off after step 2:
   let through.
8. Another conversation holds the branch: let through, saying so, since the
   orchestrate skill refuses to run there.
9. The story is complete: let through.
10. Status reports a reason a person is needed: let through, naming it. An
    open question is named only once, and one from `wfctl ask` waits for the
    first stop that can print it.
11. The agent was sent back 3 times and the pipeline didn't move: let through,
    saying so.
12. Otherwise block, and log the send.

Between steps 2 and 3, the hook logs the question the agent's final message
asks, if it asks one, and status then reports it as a reason a person is needed
until the user replies (`question-holds-unattended-run`). It logs before the
other checks because a question asked on a stop that steps 3 to 5 let through
has to hold the next session too. `wfctl ask` logs the same event while the
agent works, so a request this hook can't recognize holds the run as well.

Whether a person is needed is status's answer, read from the versioned payload
the orchestrate skill reads too (`1009-hook-reads-status-output`), so this hook
keeps no list of holds of its own. Who started the turn comes from the `prompt`
events the `UserPromptSubmit` hook writes (`1009-turn-owner-from-prompt-hook`),
and the send count from this hook's own `auto-continue` events. Both live in
the event log, so a compacted conversation keeps its count.

Every path exits 0. A non-zero exit on `Stop` blocks the stop, so an error
that escaped would trap the agent in a loop.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from ._restart import find_repo_root, occupancy, outstanding_children, threshold

EVENT = "auto-continue"
PROMPT_EVENT = "prompt"
QUESTION_EVENT = "question"
QUESTION_MAX = 200
CAP = 3
STATUS_TIMEOUT = 10
# The hook runs at every reply end, so a stuck git would hold the session.
ID_TIMEOUT = 2

# What can stand before a fence on its line: a list marker or a quote mark.
_BEFORE_FENCE = " \t>*+-.)0123456789"
_FENCE = re.compile(r"(`{3,}|~{3,})([^`]*)$")
_CODE_SPAN = re.compile(r"(?<!`)(`++)(.+?)(?<!`)\1(?!`)")
_LINK = re.compile(r"\[[^\[\]\n]*\]\((?:[^()\n]|\([^()\n]*\))*\)")
# Ends at a letter, digit, underscore, or slash, and takes a question mark only
# when a query follows it, so one after the URL stays the sentence's own. ASCII
# only, since Chinese and Japanese put no space between a URL and the next word.
_URL = re.compile(r"(?:https?://|www\.)(?:[!->@-~]|\?(?=[A-Za-z0-9_%]))*[A-Za-z0-9_/]")
# Chinese and Japanese use the full-width mark, and Arabic has its own.
_QUESTION_MARK = re.compile("[?？؟]")
# A sentence can close its emphasis, quote, or bracket after the full stop.
# Chinese and Japanese put no space between sentences. A full stop before a
# lowercase word, a digit, or a flag, or after one of these abbreviations,
# belongs to the sentence. A wrong guess only keeps more text.
_SENTENCE_END = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\bno)(?<!\bNo)(?<!\betc)"
    r"[.!?؟][*\"')\]]*\s+(?![\sa-z0-9]|-\S)"
    r"|[。！？][*\"')\]」』）]*|\n[ \t]*\n"
)
_LEADING_MARKS = re.compile(r"^(?:[-*+>#]+ |\d+[.)] |[*_]+)+")

_USAGE = (
    "wfctl hook auto-continue reads a Claude Code Stop payload on stdin, e.g.\n"
    "  printf '{\"session_id\":\"s\",\"cwd\":\".\",\"transcript_path\":\"t.jsonl\"}' "
    "| wfctl hook auto-continue\n"
)
_INPUT_FAILED = "Stopped: the auto-continue hook couldn't read its input from Claude Code."


class StatusUnreadable(Exception):
    """`wfctl status --json` gave no payload. The message is the cause."""


def read_status(
    repo_root: Path, runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict:
    """The payload `wfctl status --json` prints in `repo_root`.

    It runs `sys.argv[0]`, the wfctl Claude Code started this hook with, so the
    hook and the status it reads come from one install and agree on the payload
    version (research R1).
    """
    try:
        done = runner(
            [sys.argv[0], "status", "--json"], cwd=repo_root, capture_output=True,
            text=True, timeout=STATUS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise StatusUnreadable(f"timed out after {STATUS_TIMEOUT} seconds") from None
    if done.returncode != 0:
        raise StatusUnreadable(f"exited {done.returncode}")
    try:
        payload = json.loads(done.stdout)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise StatusUnreadable("printed something that isn't JSON")
    return payload


def digest(payload: dict) -> str:
    """The pipeline position the cap compares between sends.

    It covers the current step, the next command, each step's and sub-step's
    name and state, and each step's `progress`. It leaves out the reason,
    remedy and annotation. A failed verify names its commit in the reason, so a
    run that commits a fix and fails again would otherwise restart the count at
    every send and never stop. `progress` is what still shows a long step
    moving, such as a done task or a finished review run.
    """
    steps = [
        {
            "name": s.get("name"), "state": s.get("state"), "progress": s.get("progress"),
            "sub_steps": [
                {"name": sub.get("name"), "state": sub.get("state")}
                for sub in s.get("sub_steps") or []
            ],
        }
        for s in payload.get("steps") or []
    ]
    key = {"current": payload.get("current"), "next_command": payload.get("next_command"),
           "steps": steps}
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]


def _message(text: str) -> str:
    return json.dumps({"systemMessage": text})


def _since_prompt(events: list[dict], session: str) -> tuple[str | None, list[dict]]:
    """The kind of the session's newest `prompt` event, and the sends after it."""
    kind: str | None = None
    sends: list[dict] = []
    for event in events:
        if event.get("session") != session:
            continue
        if event.get("event") == PROMPT_EVENT:
            kind = event.get("kind") if isinstance(event.get("kind"), str) else None
            sends = []
        elif event.get("event") == EVENT:
            sends.append(event)
    return kind, sends


def _hidden(match: re.Match[str]) -> str:
    return "_" * len(match[0])


def _without_fences(message: str) -> str:
    """`message` with its code fences hidden where two readings agree on them.

    An agent's fences don't always follow Markdown. Markdown ends one with the
    list item it opened in, and a reading line by line ends one at a fence shown
    inside it. Each then hides a question the other shows, so a line is hidden
    only when both call it code. If the fences don't pair up, nothing is hidden.
    """
    if "```" not in message and "~~~" not in message:
        return message
    # Imported here because most stops hold no fence, and this hook runs at each.
    from markdown_it import MarkdownIt

    lines = message.split("\n")
    by_line: set[int] = set()
    opened: tuple[int, str] | None = None
    for i, line in enumerate(lines):
        match = _FENCE.match(line.lstrip(_BEFORE_FENCE).rstrip())
        if match is None or (opened and not match[1].startswith(opened[1])):
            continue
        if opened is None:
            opened = i, match[1]
        elif match[2] or line.lstrip(" \t>")[0] not in "`~":
            # A label or a list marker opens a fence, so an earlier one never closed.
            return message
        else:
            by_line.update(range(opened[0], i + 1))
            opened = None
    if opened is not None:
        return message
    for token in MarkdownIt("commonmark").disable("inline").parse(message):
        if token.type == "fence" and token.map is not None:
            for i in by_line.intersection(range(*token.map)):
                lines[i] = "_" * len(lines[i])
    return "\n".join(lines)


def _without_code_spans(line: str) -> str:
    """`line` with each inline code span hidden, or the line as it is when a
    run of backticks on it has no partner. A stray backtick would otherwise
    pair with a later one and hide a question between them."""
    hidden = _CODE_SPAN.sub(_hidden, line)
    return line if "`" in hidden else hidden


def asked_question(message: object) -> str | None:
    """The last question in an agent's final message, as one line of at most
    `QUESTION_MAX` characters, or None when it asks nothing.

    A question mark in fenced or inline code, a link, or a URL isn't a question.
    Each of those is replaced with underscores of the same length, so a position
    in the result is the same position in `message`. Anything that never closes, such
    as a code fence, is left alone, since reading a question that isn't there
    only stops the run, and missing one sends the agent past it.
    """
    if not isinstance(message, str):
        return None
    # Markdown reads all three line endings, and the positions have to agree.
    message = message.replace("\r\n", "\n").replace("\r", "\n")
    visible = _without_fences(message)
    visible = "\n".join(_without_code_spans(line) for line in visible.split("\n"))
    visible = _URL.sub(_hidden, _LINK.sub(_hidden, visible))
    marks = [m.start() for m in _QUESTION_MARK.finditer(visible)]
    if not marks:
        return None
    end = marks[-1]
    start = max((m.end() for m in _SENTENCE_END.finditer(visible, 0, end)), default=0)
    question = _LEADING_MARKS.sub("", question_line(message[start:end + 1]))
    if len(question) > QUESTION_MAX:
        # The question mark is at the end, so the start is what to cut.
        question = "…" + question[-(QUESTION_MAX - 1):]
    return question


def question_line(text: str) -> str:
    """`text` as one line of printable characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def record_question(state_dir: Path, branch: str, session: str, asked: str) -> None:
    """Log a question the agent gives `wfctl ask`, unless it's the open one.

    The `shown` field marks a question recorded here, and `_record_from_message`
    never replaces one. It's false until a stop prints the question, because the
    command's output goes to the agent. It starts true for a question a message
    already asked, since that stop has handled the printing.
    """
    from wfctl.core import append_event
    from wfctl.evidence import open_question_event

    opened = open_question_event(state_dir, branch)
    repeated = opened is not None and opened["text"] == asked
    if opened is not None and repeated and "shown" in opened:
        return
    append_event(
        state_dir, QUESTION_EVENT, session=session, branch=branch, text=asked, shown=repeated,
    )


def _record_from_message(
    payload: dict, session: str, repo_root: Path, state_dir: Path,
) -> bool:
    """Log the question this stop asks, and say whether the open one still has
    to be printed.

    A question from `wfctl ask` stays as recorded until the user replies,
    whatever the message asks. The agent wrote it to be the question, while
    `asked_question` keeps only a message's last sentence, such as "Sound
    good?". Nothing is logged for it here, because this stop can still print
    another hold, or nothing. `_mark_shown` logs it once it prints.

    Otherwise a message that repeats the open question, or only part of it, logs
    nothing. Any other is logged, so status shows the newest wording, but isn't
    printed again. That includes one that adds words to the open question, since
    they can name something else the user would be approving.
    """
    from wfctl.core import append_event, resolve_branch
    from wfctl.evidence import open_question_event

    branch = resolve_branch(repo_root)
    opened = open_question_event(state_dir, branch)
    if opened is not None and "shown" in opened:
        return opened["shown"] is False
    asked = asked_question(payload.get("last_assistant_message"))
    if asked is None:
        return False
    if opened is not None and asked in opened["text"]:
        return False
    append_event(state_dir, QUESTION_EVENT, session=session, branch=branch, text=asked)
    return opened is None


def _mark_shown(session: str, repo_root: Path, state_dir: Path) -> None:
    """Log that the user has now seen the question `wfctl ask` recorded."""
    from wfctl.core import append_event, resolve_branch
    from wfctl.evidence import open_question_event

    branch = resolve_branch(repo_root)
    opened = open_question_event(state_dir, branch)
    if opened is not None and opened.get("shown") is False:
        append_event(
            state_dir, QUESTION_EVENT,
            session=session, branch=branch, text=opened["text"], shown=True,
        )


def _malformed(payload: object) -> bool:
    if not isinstance(payload, dict):
        return True
    if not isinstance(payload.get("session_id"), str) or not payload["session_id"]:
        return True
    if not isinstance(payload.get("cwd"), str) or not payload["cwd"]:
        return True
    if "transcript_path" in payload and not isinstance(payload["transcript_path"], str):
        return True
    return "background_tasks" in payload and not isinstance(payload["background_tasks"], list)


def _granted(cwd: object) -> tuple[Path, Path] | None:
    """The repo root and state dir when auto-approve is on for the branch, or
    None.

    Raises `subprocess.TimeoutExpired` when git doesn't give the branch's ID in
    `ID_TIMEOUT` seconds. A saved mode that's off counts for no branch, so its
    ID isn't looked up, and a session that never used auto-approve doesn't pay
    for the lookup at every reply end.
    """
    from wfctl.core import branch_id, resolve_agent_dir, resolve_branch
    from wfctl.evidence import auto_approve, uncounted_grant

    if not isinstance(cwd, str) or not cwd:
        return None
    repo_root = find_repo_root(cwd)
    if repo_root is None:
        return None
    branch = resolve_branch(repo_root)
    state_dir = resolve_agent_dir(repo_root, branch, create=False)
    if uncounted_grant(state_dir, None) is None:
        return None
    own_id = branch_id(repo_root, branch, timeout=ID_TIMEOUT)
    return (repo_root, state_dir) if auto_approve(state_dir, own_id) else None


def run_hook(
    stdin: bytes | str,
    environ: Mapping[str, str],
    read_status: Callable[[Path], dict] = read_status,
) -> str | None:
    """One reply end. The stdout to print, or None to let the stop through
    quietly.

    `read_status` is the hook's one call outside its own process, taken as an
    argument so a test can hand it a payload.
    """
    try:
        payload = json.loads(stdin or "")
    except ValueError:
        payload = None
    try:
        granted = _granted(payload.get("cwd") if isinstance(payload, dict) else None)
    except subprocess.TimeoutExpired:
        return _message(
            "Stopped: the auto-continue hook couldn't read this branch's git settings "
            f"within {ID_TIMEOUT} seconds."
        )
    if granted is None:
        return None
    if _malformed(payload):
        return _message(_INPUT_FAILED)
    assert isinstance(payload, dict)
    session: str = payload["session_id"]
    repo_root, state_dir = granted
    try:
        return _decide(payload, session, repo_root, state_dir, environ, read_status)
    except Exception as e:
        return _message(f"Stopped: the auto-continue hook failed ({type(e).__name__}).")


def _decide(
    payload: dict,
    session: str,
    repo_root: Path,
    state_dir: Path,
    environ: Mapping[str, str],
    read_status: Callable[[Path], dict],
) -> str | None:
    from wfctl.core import append_event
    from wfctl.evidence import WAITING, read_events

    unprinted = _record_from_message(payload, session, repo_root, state_dir)
    transcript = payload.get("transcript_path")
    tasks = payload.get("background_tasks")
    if tasks is None:
        # Research R2: the transcript's launch and report records stand in when
        # the host sends no list.
        tasks = outstanding_children(Path(transcript).expanduser()) if transcript else []
    if tasks:
        return None
    limit = threshold(environ)
    if limit and transcript:
        tokens = occupancy(Path(transcript).expanduser())
        if tokens is not None and tokens >= limit:
            return None

    kind, sends = _since_prompt(read_events(state_dir), session)
    if kind != "pipeline":
        return None

    try:
        status = read_status(repo_root)
    except StatusUnreadable as e:
        return _message(f"Stopped: the auto-continue hook couldn't read wfctl status ({e}).")
    # Status read the mode after this hook did, so its answer is the newer one.
    if status.get("auto_approve") is False:
        return None
    # Status's answer rather than a comparison with `session`: the hook payload's
    # id isn't the host session variable that `wfctl start` records, and
    # status reads the same variable the start did.
    if status.get("session_holder") == "other":
        return _message("Stopped: another conversation holds this branch.")
    command = status.get("next_command")
    if not command:
        return None
    attention = status.get("attention")
    if attention:
        kind, detail = attention.get("kind"), attention.get("detail")
        waiting = kind == "approval" and str(detail).startswith(WAITING)
        if waiting and not unprinted:
            return None
        if waiting:
            _mark_shown(session, repo_root, state_dir)
        return _message(f"Stopped: {kind} at {attention.get('step')}: {detail}")
    now = digest(status)
    recent = sends[-CAP:]
    if len(recent) == CAP and all(s.get("digest") == now for s in recent):
        return _message(
            f"Stopped: sent back {CAP} times and the pipeline didn't move from "
            f"{status.get('current')}."
        )
    append_event(state_dir, EVENT, session=session, digest=now)
    return json.dumps({
        "decision": "block",
        "reason": f"Auto-approve is on and nothing on the stop list holds. Run {command} now.",
    })


def hook_main() -> int:
    """`wfctl hook auto-continue`. Exit 0 on every path."""
    if sys.stdin.isatty():
        # Run by hand with nothing piped, a read to EOF looks like a hang.
        sys.stderr.write(_USAGE)
        return 0
    try:
        out = run_hook(sys.stdin.buffer.read(), os.environ)
    except Exception:
        return 0
    if out:
        try:
            print(out)
        except Exception:
            return 0
    return 0
