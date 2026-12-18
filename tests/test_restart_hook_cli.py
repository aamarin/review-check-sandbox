"""`wfctl hook session-restart`, as the harness runs it (#371).

`test_restart_decide.py` holds the rules. This file holds the wiring around them:
the stdin and stdout contract in `contracts/hook-session-restart.md`, the event
the hook writes, the worker it starts, the directory it must not create, and the
fast path that keeps typer out of every reply end.
"""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import use_state_folder
from wfctl.session import _restart
from wfctl.session._restart import (
    CLEAR_TEXT,
    DEFAULT_THRESHOLD,
    END_TEXT,
    START_TEXT,
    THRESHOLD_ENV,
    amend_summary_for_late_events,
    run_hook,
)

REPO = Path(__file__).resolve().parent.parent


def _transcript(path: Path, tokens: int, *extra: dict) -> Path:
    lines = [json.dumps({"message": {"usage": {
        "input_tokens": tokens, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }}})] + [json.dumps(record) for record in extra]
    path.write_text("\n".join(lines) + "\n")
    return path


def _launch(agent_id: str, description: str) -> dict:
    """A child starting, as the harness records it in the transcript (#425)."""
    return {"type": "user", "toolUseResult": {
        "isAsync": True, "status": "async_launched",
        "agentId": agent_id, "description": description,
    }}


def _reported(agent_id: str) -> dict:
    """That child reporting back."""
    return {"type": "user", "message": {"content": (
        f"<task-notification>\n<task-id>{agent_id}</task-id>\n</task-notification>"
    )}}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.setenv("WFCTL_BRANCH", "371-x")
    monkeypatch.delenv("WFCTL_STATE_DIR", raising=False)
    monkeypatch.delenv(THRESHOLD_ENV, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    return root.resolve()


def _payload(repo: Path, transcript: Path, session: str = "S") -> bytes:
    return json.dumps({
        "session_id": session, "transcript_path": str(transcript), "cwd": str(repo),
    }).encode()


# The `start` a running session has recorded. It carries no identity, so the
# holder reads as unknown whatever the test's environment presents, and the
# restart runs as it did before #1107 made it ask who holds the branch.
_STARTED = {"event": "start"}


def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[dict] = (),  # type: ignore[assignment]
           started: bool = True) -> Path:
    state = use_state_folder(monkeypatch, tmp_path / "state", tmp_path / "repo", "371-x")
    lines = ([_STARTED] if started else []) + list(events)
    (state / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
    return state


def _events(state: Path) -> list[dict]:
    """The log as the test wrote and the hook added to it, without `_STARTED`."""
    lines = (state / "events.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e != _STARTED]


# --- in-process: the path from payload to effect ------------------------------

def test_under_the_threshold_prints_nothing_and_creates_no_state_dir(
    repo: Path, tmp_path: Path
) -> None:
    """Most reply ends, in repos wfctl may never have run in. A directory created
    here is one per branch anyone ever replied on."""
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD - 1)
    assert run_hook(_payload(repo, t), os.environ) is None
    assert not (tmp_path / "xdg").exists()


def test_over_the_threshold_on_a_branch_wfctl_never_ran_on_decides_nothing(
    repo: Path, tmp_path: Path
) -> None:
    """With no log to remember the decision in, every reply end would plan the
    restart again. Nothing is the only answer that cannot repeat."""
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD)
    spawned: list[dict] = []
    assert run_hook(_payload(repo, t), os.environ, spawned.append, lambda _: "h") is None
    assert spawned == []
    assert not (tmp_path / "xdg").exists()


def test_over_the_threshold_records_the_decision_and_starts_the_worker(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state(tmp_path, monkeypatch)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    spawned: list[dict] = []

    out = run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: "371-x")

    assert out is None
    [event] = _events(state)
    assert {k: event[k] for k in ("event", "session", "decision", "occupancy", "threshold", "handle")} == {
        "event": "session-restart", "session": "S", "decision": "end",
        "occupancy": DEFAULT_THRESHOLD + 5, "threshold": DEFAULT_THRESHOLD,
        "handle": "371-x",
    }
    [plan] = spawned
    assert plan["texts"] == [END_TEXT]
    assert plan["handle"] == "371-x"
    assert plan["state_dir"] == str(state)
    assert plan["parent"] == os.getpid()


def test_a_spawn_that_raises_is_recorded_as_a_send_that_never_ran(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker that never started writes no send event of its own. Left
    unrecorded, `decide()` reads the decision with no send as "ambiguous, check
    again" on every later reply end — a silent, unbounded wedge with no report
    (#371 ledger). The hook must record the failure itself."""
    state = _state(tmp_path, monkeypatch)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)

    def boom(_: dict) -> None:
        raise OSError("could not fork")

    out = run_hook(_payload(repo, t), os.environ, boom, lambda root: "371-x")

    assert out is None
    [_, send] = _events(state)
    assert {k: send[k] for k in ("event", "session", "text", "exit")} == {
        "event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": -1,
    }

    # The next reply end reports rather than repeating the same silent decision.
    out = run_hook(_payload(repo, t), os.environ, boom, lambda root: "371-x")
    assert out is not None
    assert json.loads(out) == {
        "systemMessage": f"session restart never sent {END_TEXT} (workmux exited -1) — run it yourself"
    }


def test_the_branch_reaches_the_worker_and_the_send_the_hook_records_itself(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker runs outside the repository and can't resolve the branch, and
    `wfctl measure` counts a restart in a shared folder only when its send
    names the branch (#1196)."""
    state = _state(tmp_path, monkeypatch)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    plans: list[dict] = []

    def boom(plan: dict) -> None:
        plans.append(plan)
        raise OSError("could not fork")

    run_hook(_payload(repo, t), os.environ, boom, lambda root: "371-x")

    assert [p.get("branch") for p in plans] == ["371-x"]
    assert [e.get("branch") for e in _events(state) if e["event"] == "session-restart-send"] == ["371-x"]


def test_a_landed_handoff_starts_the_clear_and_start_session(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state(tmp_path, monkeypatch, [
        {"event": "session-restart", "session": "S", "decision": "end"},
        {"event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": 0},
        {"event": "end", "continued": True},
    ])
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    spawned: list[dict] = []
    run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: "371-x")
    assert [p["texts"] for p in spawned] == [[CLEAR_TEXT, START_TEXT]]


# --- #425: a full pane with children out is not restarted ---------------------

def test_a_fan_out_still_running_holds_the_restart_and_sends_nothing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole of #425, end to end. Without the hold this payload sends
    `/end-session restart`, the handoff goes out while the panel is still
    reporting, and the clear that follows takes its findings with it — a panel
    that found six problems and one that never ran leave the same absence.

    The event carries the descriptions because the log is the only place a
    restarted session could ever read which children were out."""
    state = _state(tmp_path, monkeypatch)
    t = _transcript(
        tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5,
        _launch("a1", "reviewer r1"),
        _launch("a2", "reviewer r2"),
        _reported("a2"),
    )
    spawned: list[dict] = []

    out = run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: "371-x")

    assert spawned == []
    [event] = _events(state)
    assert event["decision"] == "hold-children"
    assert event["children"] == ["reviewer r1"]
    assert out is not None
    assert json.loads(out) == {"systemMessage": (
        "session restart held: 1 subagent still running — context not cleared; "
        "run /end-session restart then /clear yourself if they never report"
    )}


def test_a_decision_with_no_children_writes_no_children_key(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The field is written only where it answers something. `decide` reads it back
    to tell a second fan-out from the one it already held, and an empty list on
    every other decision is a row answering that question for a decision nobody
    asked it — which is also the shape a stale reader would mistake for a hold that
    carried no children."""
    state = _state(tmp_path, monkeypatch)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)

    run_hook(_payload(repo, t), os.environ, lambda plan: None, lambda root: "371-x")

    [event] = _events(state)
    assert event["decision"] == "end"
    assert "children" not in event


def test_the_restart_runs_once_the_panel_has_reported(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same transcript one notification later. The hold is a condition on
    evidence, not a state to be cleared — nothing releases it but the report."""
    state = _state(tmp_path, monkeypatch, [
        {"event": "session-restart", "session": "S", "decision": "hold-children"},
    ])
    t = _transcript(
        tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5,
        _launch("a1", "reviewer r1"),
        _reported("a1"),
    )
    spawned: list[dict] = []

    out = run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: "371-x")

    assert out is None
    [plan] = spawned
    assert plan["texts"] == [END_TEXT]
    assert _events(state)[-1]["decision"] == "end"


# --- write state before clear: a late notify action reaches the summary ------

def test_a_push_recorded_after_the_handoff_is_folded_in_before_the_clear(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The traced defect (#371 ledger): the push was recorded eight seconds after
    `wfctl end` wrote the summary, in the same turn, and `/clear` would otherwise
    discard the only record of it. The verb was `wfctl notify push` then and is
    `wfctl report-action push` now; what the test pins is the event either one
    writes, which is why the rename did not reach the assertions below."""
    state = _state(tmp_path, monkeypatch, [
        {"event": "session-restart", "session": "S", "decision": "end"},
        {"event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": 0},
        {"ts": "2026-09-15T14:24:30Z", "event": "end", "continued": True},
        {"ts": "2026-09-15T14:24:38Z", "event": "notify-action", "action": "push"},
    ])
    (state / "session-summary.md").write_text("# Session Summary\n\nNo push mentioned.\n")
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    spawned: list[dict] = []

    run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: "371-x")

    assert [p["texts"] for p in spawned] == [[CLEAR_TEXT, START_TEXT]]
    summary = (state / "session-summary.md").read_text()
    assert "No push mentioned." in summary
    assert "## Recorded After This Summary Was Written" in summary
    assert "2026-09-15T14:24:38Z — push" in summary


def test_a_declined_line_from_an_old_log_is_not_folded_in(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--declined` went with the grant it was a decline of (#384). A log written
    before then can still carry the line; the handoff does not grow a section for
    a fact about authority the run no longer has a way to hold."""
    state = _state(tmp_path, monkeypatch, [
        {"event": "session-restart", "session": "S", "decision": "end"},
        {"event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": 0},
        {"ts": "2026-09-15T14:24:30Z", "event": "end", "continued": True},
        {"ts": "2026-09-15T14:24:38Z", "event": "notify-declined",
         "action": "issue-close", "reason": "partial progress only"},
    ])
    original = "# Session Summary\n"
    (state / "session-summary.md").write_text(original)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)

    run_hook(_payload(repo, t), os.environ, lambda _: None, lambda root: "371-x")

    assert (state / "session-summary.md").read_text() == original


def test_no_late_events_leaves_the_summary_untouched(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state(tmp_path, monkeypatch, [
        {"event": "session-restart", "session": "S", "decision": "end"},
        {"event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": 0},
        {"event": "end", "continued": True},
    ])
    original = "# Session Summary\n\nnothing new.\n"
    (state / "session-summary.md").write_text(original)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)

    run_hook(_payload(repo, t), os.environ, lambda _: None, lambda root: "371-x")

    assert (state / "session-summary.md").read_text() == original


def test_amend_with_no_summary_file_is_a_silent_no_op(tmp_path: Path) -> None:
    """Nothing to amend, and the restart still has to clear — this must never
    be the reason a reply end raises."""
    events = [
        {"event": "end"},
        {"ts": "2026-09-15T14:24:38Z", "event": "notify-action", "action": "push"},
    ]
    amend_summary_for_late_events(tmp_path, events, 0)
    assert not (tmp_path / "session-summary.md").exists()


@pytest.mark.parametrize(
    "events, handle, expected",
    [
        (
            [{"event": "session-restart", "session": "S", "decision": "end"},
             {"event": "session-restart-send", "session": "S", "text": END_TEXT, "exit": 0}],
            "371-x",
            "session restart held: /end-session restart recorded no stop — context not "
            "cleared; run /end-session restart yourself, and the hook sends /clear once "
            "the stop is recorded",
        ),
        ([], None, "session restart skipped: no workmux pane for {repo}"),
        (
            [{"event": "session-restart", "session": "S", "decision": "clear"},
             {"ts": "2026-09-15T12:33:03Z", "event": "session-restart-send",
              "session": "S", "text": CLEAR_TEXT, "exit": 0}],
            "371-x",
            "session restart sent /clear at 12:33Z and this session is still here — "
            "run /clear yourself, or /end-session first",
        ),
        (
            [{"event": "session-restart", "session": "S", "decision": "clear"},
             {"event": "session-restart-send", "session": "S", "text": CLEAR_TEXT, "exit": 1}],
            "371-x",
            "session restart never sent /clear (workmux exited 1) — run it yourself",
        ),
    ],
    ids=["hold", "skip", "not-taken-sent", "not-taken-never-sent"],
)
def test_each_report_is_one_system_message_and_starts_nothing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    events: list[dict], handle: str | None, expected: str,
) -> None:
    """`systemMessage` is the channel the person sees (#298); anything else on
    stdout is a hook error in the pane."""
    state = _state(tmp_path, monkeypatch, events)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    spawned: list[dict] = []

    out = run_hook(_payload(repo, t), os.environ, spawned.append, lambda root: handle)

    assert out is not None
    assert json.loads(out) == {"systemMessage": expected.format(repo=repo)}
    assert spawned == []
    assert _events(state)[-1]["decision"] in ("hold", "skip", "not-taken")


@pytest.mark.parametrize("stdin", [b"", b"not json", b"[1, 2]", b'{"session_id": 3}', b"\xff\xfe"])
def test_a_payload_it_cannot_read_decides_nothing(stdin: bytes) -> None:
    assert run_hook(stdin, os.environ) is None


def test_hook_main_exits_zero_and_prints_nothing_when_the_hook_raises(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 on `Stop` blocks the stop. A bug here would turn every reply end
    into a loop in the pane this hook types into."""
    def boom(*_: object, **__: object) -> str:
        raise RuntimeError("bug")

    class Piped:
        buffer = io.BytesIO(b"{}")

        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(_restart, "run_hook", boom)
    monkeypatch.setattr(sys, "stdin", Piped())
    assert _restart.hook_main() == 0
    assert capsys.readouterr().out == ""


# --- as a process: the fast path and the detach -------------------------------

def _entry(*args: str, stdin: bytes = b"", env: dict | None = None) -> subprocess.CompletedProcess[bytes]:
    code = (
        "import sys\n"
        f"sys.argv = ['wfctl', *{list(args)!r}]\n"
        "from wfctl import _entry\n"
        "try:\n"
        "    _entry.main()\n"
        "finally:\n"
        "    loaded = sorted(m for m in ('typer', 'rich', 'wfctl.cli') if m in sys.modules)\n"
        "    sys.stderr.write('LOADED=' + ','.join(loaded) + '\\n')\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code], input=stdin, capture_output=True, cwd=REPO,
        env=env,
    )


def test_the_exact_argv_takes_the_fast_path_and_loads_no_cli() -> None:
    """The saving is typer and rich on every reply end. Asserted on what got
    imported, as the guard's test does, because a timing assertion flakes."""
    result = _entry("hook", "session-restart", stdin=b"{}")
    assert result.returncode == 0, result.stderr
    assert result.stdout == b""
    assert b"LOADED=\n" in result.stderr


def test_the_restart_path_loads_only_the_restart_module_and_the_event_reader() -> None:
    """The restart hook runs on every reply end and reaches `_restart` through
    the session package, and it reads the event log through the evidence
    package. One eager import in either `__init__.py` would load the handoff,
    the archive, the session report, or the approval mode on each of those
    replies, and none of them is used there."""
    code = (
        "import sys\n"
        "sys.argv = ['wfctl', 'hook', 'session-restart']\n"
        "from wfctl import _entry\n"
        "try:\n"
        "    _entry.main()\n"
        "finally:\n"
        "    loaded = sorted(m for m in sys.modules\n"
        "                    if m.startswith(('wfctl.session', 'wfctl.evidence')))\n"
        "    sys.stderr.write('LOADED=' + ','.join(loaded) + '\\n')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], input=b"{}", capture_output=True, cwd=REPO,
    )
    assert result.returncode == 0, result.stderr
    assert (
        b"LOADED=wfctl.evidence,wfctl.evidence._events,wfctl.session,wfctl.session._restart\n"
        in result.stderr
    ), result.stderr


def test_the_hook_exits_before_the_worker_sends(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ordering the detached worker exists for, observed end to end: a stub
    `workmux` records when the send ran, and it must be after the hook process
    had already exited."""
    state = _state(tmp_path, monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "sends.log"
    stub = bin_dir / "workmux"
    stub.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = list ]; then\n'
        f"  printf '[{{\"handle\": \"371-x\", \"path\": \"{repo}\"}}]'\n"
        "  exit 0\n"
        "fi\n"
        f'python3 -c \'import json,sys,time; print(json.dumps({{"argv": sys.argv[1:], "t": time.time()}}))\' "$@" >> "{log}"\n'
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)

    result = _entry("hook", "session-restart", stdin=_payload(repo, t), env=env)
    hook_exited = time.time()
    assert result.returncode == 0, result.stderr
    assert _events(state)[0]["decision"] == "end"

    # Until a whole line is there, not until the file is: the stub's `>>` creates
    # the file before the line that goes in it, and under a loaded suite the read
    # lands in between.
    deadline = time.time() + 15
    while not (log.exists() and log.read_text().endswith("\n")) and time.time() < deadline:
        time.sleep(0.1)
    [line] = [json.loads(x) for x in log.read_text().splitlines()]
    assert line["argv"] == ["send", "371-x", END_TEXT]
    assert line["t"] > hook_exited

    deadline = time.time() + 5
    while len(_events(state)) < 2 and time.time() < deadline:
        time.sleep(0.1)
    assert [(e["event"], e["text"], e["exit"]) for e in _events(state)[1:]] == [
        ("session-restart-send", END_TEXT, 0)
    ]


def test_run_by_hand_on_a_terminal_prints_usage_instead_of_hanging() -> None:
    """A read to EOF on a terminal looks like a hang until Ctrl-D (#385)."""
    import pty

    primary, secondary = pty.openpty()
    try:
        code = (
            "import sys\n"
            "sys.argv = ['wfctl', 'hook', 'session-restart']\n"
            "from wfctl import _entry\n"
            "_entry.main()\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], stdin=secondary, capture_output=True,
            cwd=REPO, timeout=10,
        )
    finally:
        os.close(primary)
        os.close(secondary)
    assert result.returncode == 0
    assert b"reads a Claude Code Stop payload on stdin" in result.stderr


# --- #1107: the hook asks `wfctl end`'s question with `end`'s identity ---------

_HOLD_SESSION_TEXT = (
    "session restart held: this conversation has no wfctl session open on this "
    "branch — context not cleared; run /start-session to let the restart go "
    "ahead"
)


@pytest.mark.parametrize(
    "events, env, held",
    [
        ([{"event": "start", "session_id": "A"}], {"WFCTL_SESSION_ID": "B"}, True),
        ([], {"WFCTL_SESSION_ID": "B"}, True),
        ([{"event": "start", "session_id": "B"}, {"event": "end", "continued": True}],
         {"WFCTL_SESSION_ID": "B"}, True),
        ([{"event": "start", "session_id": "B"}], {"WFCTL_SESSION_ID": "B"}, False),
        ([{"event": "start", "session_id": "B"}], {}, False),
        ([{"event": "start", "session_id": "B"}],
         {"WFCTL_AGENT": "claude", "CLAUDE_CODE_SESSION_ID": "B"}, False),
    ],
    ids=["another-holder", "no-start", "own-end", "holder", "no-identity", "claude-variable"],
)
def test_the_hook_reads_the_holder_the_way_end_will_and_holds_once(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    events: list[dict], env: dict[str, str], held: bool,
) -> None:
    """C5. `decide` takes the holder as a callable, so its tests can't show the
    hook builds it from the identity `wfctl end` compares. The payload's
    `session_id` is "A" in every row, and it decides nothing: in the first row it
    matches the holder and the hook still holds, because `end` would refuse "B".

    Two reply ends in a row: the notice is printed once, and the second appends
    no second decision. Every row also checks the hook took nothing over. It
    appends no `start` or `end`, and runs nothing but its own `git rev-parse`."""
    for name in ("WFCTL_SESSION_ID", "WFCTL_AGENT", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    state = _state(tmp_path, monkeypatch, events, started=False)
    t = _transcript(tmp_path / "t.jsonl", DEFAULT_THRESHOLD + 5)
    ran: list[list[str]] = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):  # type: ignore[no-untyped-def]
        ran.append(list(argv))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(_restart.subprocess, "run", recording_run)
    spawned: list[dict] = []

    first = run_hook(_payload(repo, t, session="A"), os.environ, spawned.append, lambda _: "371-x")
    second = run_hook(_payload(repo, t, session="A"), os.environ, spawned.append, lambda _: "371-x")

    added = _events(state)[len(events):]
    if held:
        assert first is not None
        assert json.loads(first) == {"systemMessage": _HOLD_SESSION_TEXT}
        assert second is None
        assert [e["decision"] for e in added] == ["hold-session"]
        assert spawned == []
    else:
        assert spawned and spawned[0]["texts"] == [END_TEXT]
    assert {e["event"] for e in added} <= {"session-restart"}
    assert all(argv[0] == "git" and "rev-parse" in argv for argv in ran), ran
