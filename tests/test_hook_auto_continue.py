"""`wfctl hook auto-continue`: the Stop hook that keeps an unattended run moving.

Under auto-approve, an agent that ends its turn between steps leaves the run
idle until someone notices (#1009). The hook blocks that stop and names the
next command, unless a reason on the stop list lets it through. Each test here
is one row of that list, or one way the hook must fail open: a Stop hook that
errors or blocks on its own failure traps the agent in a loop.

The hook reads `wfctl status --json` through `read_status`, which the tests
replace with a function returning a payload. The cap tests that need real
payloads build them with `build_report`, so the digest is computed over what
status prints rather than over a hand-made dict.
"""
from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path
from typing import Callable

import pytest

from wfctl.core import append_event
from wfctl.evidence import grant_auto_approve, read_events
from wfctl.session import _auto_continue as hook

SESSION = "sess-a"


def _payload(**over: object) -> dict:
    """A status payload with an automatic next step and nothing holding it."""
    base: dict = {
        "version": "1.5",
        "current": "implement",
        "next_command": "/speckit.implement",
        "auto": True,
        "attention": None,
        "steps": [
            {"name": "tasks", "state": "done", "progress": None, "reason": None,
             "annotation": None, "remedy": None, "sub_steps": []},
            {"name": "implement", "state": "in_progress", "progress": 12, "reason": None,
             "annotation": "12/46 done", "remedy": None, "sub_steps": [
                 {"name": "store-specs", "state": "pending", "annotation": None},
             ]},
        ],
    }
    base.update(over)
    return base


def _status(payload: dict) -> Callable[[Path], dict]:
    return lambda _root: payload


def _no_status(_root: Path) -> dict:
    raise AssertionError("status ran, and auto-approve is off")


@pytest.fixture
def repo(storyctl_dir: types.SimpleNamespace) -> types.SimpleNamespace:
    """The fixture repository with auto-approve granted and a pipeline prompt
    recorded for `SESSION`, so every check before the cap passes."""
    grant_auto_approve(storyctl_dir.agent_dir, True)
    append_event(storyctl_dir.agent_dir, "prompt", session=SESSION, kind="pipeline")
    return storyctl_dir


def _stdin(root: Path, **over: object) -> bytes:
    data: dict = {
        "session_id": SESSION, "cwd": str(root), "transcript_path": "/dev/null",
        "background_tasks": [],
    }
    data.update(over)
    data = {k: v for k, v in data.items() if v is not _DROP}
    return json.dumps(data).encode()


_DROP = object()


def _run(
    root: Path, status: Callable[[Path], dict], stdin: bytes | None = None,
    environ: dict[str, str] | None = None,
) -> dict | None:
    out = hook.run_hook(
        _stdin(root) if stdin is None else stdin, environ or {}, read_status=status,
    )
    return None if out is None else json.loads(out)


def _sends(agent_dir: Path) -> list[dict]:
    return [e for e in read_events(agent_dir) if e.get("event") == "auto-continue"]


# --- C1, C2, C9: off, story complete, and the block --------------------------

def test_auto_approve_off_lets_the_stop_through_without_running_status(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C1 [O1]. Every Claude session in the repository runs this hook at every
    reply end, so with auto-approve off it has to cost nothing and change
    nothing, and a status run there would add its time to every reply."""
    append_event(storyctl_dir.agent_dir, "prompt", session=SESSION, kind="pipeline")

    assert _run(storyctl_dir.repo_root, _no_status) is None


def test_a_complete_story_lets_the_stop_through(repo: types.SimpleNamespace) -> None:
    """C2 [O2]. With nothing left to run, blocking would send the agent back
    to a null command."""
    assert _run(repo.repo_root, _status(_payload(next_command=None, current=None))) is None


def test_a_stop_nothing_covers_is_blocked_with_the_next_command(
    repo: types.SimpleNamespace,
) -> None:
    """C9 [O8, O10]. The defect in #1009: the agent ended its turn between
    steps and the run sat idle. The block names the command status printed, and
    the send is logged with the session and digest the cap reads."""
    out = _run(repo.repo_root, _status(_payload()))

    assert out is not None
    assert out["decision"] == "block"
    assert "/speckit.implement" in out["reason"]
    sends = _sends(repo.agent_dir)
    assert len(sends) == 1
    assert sends[0]["session"] == SESSION
    assert sends[0]["digest"] == hook.digest(_payload())


# --- C3: a reason a person is needed ------------------------------------------

@pytest.mark.parametrize("kind", ["blocked", "approval", "manual", "stalled"])
def test_attention_of_any_kind_lets_the_stop_through_and_names_it(
    repo: types.SimpleNamespace, kind: str,
) -> None:
    """C3 [O3]. Blocking at a hold only a person clears would waste the 3 sends
    and end with "didn't move", which names the wrong reason (US2)."""
    attention = {"kind": kind, "step": "review", "detail": "wfctl review sign-off"}

    out = _run(repo.repo_root, _status(_payload(attention=attention)))

    assert out is not None and "decision" not in out
    assert out["systemMessage"] == f"Stopped: {kind} at review: wfctl review sign-off"
    assert _sends(repo.agent_dir) == []


def test_a_branch_another_conversation_holds_lets_the_stop_through(
    repo: types.SimpleNamespace,
) -> None:
    """The orchestrate skill refuses to run when another conversation holds the
    branch. Blocking that stop would send the agent back into the same refusal
    until the cap ends it with "didn't move", which names the wrong reason. The
    holder is status's answer rather than a comparison with the hook's
    `session_id`, since Claude Code's hook payload and `CLAUDE_CODE_SESSION_ID`,
    the identity `wfctl start` records, carry different ids."""
    out = _run(repo.repo_root, _status(_payload(session_holder="other")))

    assert out is not None and "decision" not in out
    assert out["systemMessage"] == "Stopped: another conversation holds this branch."
    assert _sends(repo.agent_dir) == []


def test_auto_approve_off_in_the_status_read_lets_the_stop_through(
    repo: types.SimpleNamespace,
) -> None:
    """A person can turn auto-approve off between the hook's mode read and its
    status run. The status payload is the newer answer, so the hook follows it
    rather than sending the agent on once more."""
    assert _run(repo.repo_root, _status(_payload(auto_approve=False))) is None
    assert _sends(repo.agent_dir) == []


# --- C4, C23: who started the turn --------------------------------------------

@pytest.mark.parametrize("prompts", [["user"], [], ["pipeline", "user"]])
def test_a_turn_the_user_started_lets_the_stop_through(
    storyctl_dir: types.SimpleNamespace, prompts: list[str],
) -> None:
    """C4 [O4]. A question typed mid-run gets an answer and a stop (US3). With
    no prompt recorded, the turn counts as the user's, since a missing event
    must not read as permission to push the agent on."""
    grant_auto_approve(storyctl_dir.agent_dir, True)
    for kind in prompts:
        append_event(storyctl_dir.agent_dir, "prompt", session=SESSION, kind=kind)

    assert _run(storyctl_dir.repo_root, _status(_payload())) is None


def test_another_sessions_prompt_and_sends_dont_count(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C23 [O4, O7]. Two sessions can share one branch's state dir. Session A's
    pipeline prompt must not push B on, and A's sends must not use up B's cap."""
    grant_auto_approve(storyctl_dir.agent_dir, True)
    append_event(storyctl_dir.agent_dir, "prompt", session="sess-b", kind="pipeline")
    for _ in range(3):
        append_event(
            storyctl_dir.agent_dir, "auto-continue", session="sess-b",
            digest=hook.digest(_payload()),
        )

    assert _run(storyctl_dir.repo_root, _status(_payload())) is None

    append_event(storyctl_dir.agent_dir, "prompt", session=SESSION, kind="pipeline")
    out = _run(storyctl_dir.repo_root, _status(_payload()))
    assert out is not None and out.get("decision") == "block"


# --- C5, C6: the restart threshold and running subagents ----------------------

def test_above_the_restart_threshold_the_restart_hook_acts_alone(
    repo: types.SimpleNamespace, tmp_path: Path,
) -> None:
    """C5 [O5]. Both Stop hooks fire on every reply end. Above the threshold
    the restart hook clears the pane, and a block here would fight it."""
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"message": {"usage": {"input_tokens": 500}}}) + "\n")
    stdin = _stdin(repo.repo_root, transcript_path=str(transcript))

    out = _run(repo.repo_root, _status(_payload()), stdin, {"WFCTL_RESTART_THRESHOLD": "400"})

    assert out is None
    below = _run(repo.repo_root, _status(_payload()), stdin, {"WFCTL_RESTART_THRESHOLD": "600"})
    assert below is not None and below["decision"] == "block"


@pytest.mark.parametrize(
    ("tasks", "blocks"),
    [
        ([{"id": "a1", "type": "agent"}], False),
        (
            [{
                "id": "b085bz4hz", "type": "shell", "status": "running",
                "description": "Run a 4-minute background sleep as the probe",
                "command": "sleep 240; echo t001-probe-done",
            }],
            False,
        ),
        ([], True),
        (_DROP, True),
    ],
)
def test_running_subagents_let_the_stop_through(
    repo: types.SimpleNamespace, tasks: object, blocks: bool,
) -> None:
    """C6 [O6]. A subagent's report starts the next turn, so a stop while one
    runs is the agent waiting, not drifting. A command reviewer such as Codex
    runs as a background shell instead, and its completion starts the next
    turn the same way. The shell row is the entry Claude Code sent a live Stop
    hook while one ran (T001), so a check that filters by `type` breaks it. A missing
    key falls back to the transcript, which names no children here."""
    out = _run(repo.repo_root, _status(_payload()), _stdin(repo.repo_root, background_tasks=tasks))

    assert (out is not None and out.get("decision") == "block") is blocks


# --- C10, C11, C32: failing open, and saying so -------------------------------

@pytest.mark.parametrize(
    ("result", "cause"),
    [
        (subprocess.CompletedProcess([], 3, "", "boom"), "exited 3"),
        (subprocess.CompletedProcess([], 0, "not json", ""), "printed something that isn't JSON"),
        (subprocess.CompletedProcess([], 0, "[1, 2]", ""), "printed something that isn't JSON"),
        (subprocess.TimeoutExpired(["wfctl"], 10), "timed out after 10 seconds"),
    ],
)
def test_a_status_that_fails_lets_the_stop_through_and_names_the_cause(
    repo: types.SimpleNamespace, result: object, cause: str,
) -> None:
    """C10, C32 [O9]. A Stop hook that blocks on its own failure traps the
    agent. Under auto-approve the stop still says why, so a person can tell
    it from a stop the list allowed."""
    def runner(*_a: object, **_k: object) -> subprocess.CompletedProcess:
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, subprocess.CompletedProcess)
        return result

    out = _run(repo.repo_root, lambda root: hook.read_status(root, runner=runner))

    assert out == {
        "systemMessage": f"Stopped: the auto-continue hook couldn't read wfctl status ({cause}).",
    }
    assert _sends(repo.agent_dir) == []


_INPUT_MESSAGE = {
    "systemMessage": "Stopped: the auto-continue hook couldn't read its input from Claude Code.",
}


@pytest.mark.parametrize(
    "over",
    [
        {"background_tasks": "a1"},
        {"session_id": _DROP},
        {"session_id": 7},
        {"transcript_path": 3},
    ],
)
def test_malformed_input_with_a_usable_cwd_says_so(
    repo: types.SimpleNamespace, over: dict,
) -> None:
    """C11, C32 [O9]. Contract step 2: a missing `session_id` or a field of the
    wrong type is malformed, and with `cwd` usable the hook can still tell
    auto-approve is on and say why it let the stop through."""
    out = _run(repo.repo_root, _no_status, _stdin(repo.repo_root, **over))

    assert out == _INPUT_MESSAGE


@pytest.mark.parametrize("stdin", [b"", b"not json", b"[]", b'{"session_id": "s"}'])
def test_input_with_no_usable_cwd_lets_the_stop_through_silently(
    repo: types.SimpleNamespace, stdin: bytes,
) -> None:
    """C11, C32 [O9]. With no `cwd` the hook can't find the repository, so it
    can't tell whether auto-approve is on, and prints nothing."""
    assert _run(repo.repo_root, _no_status, stdin) is None


def test_malformed_input_with_auto_approve_off_prints_nothing(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C32 [O9]. The message is for an unattended run. An attended session
    sees no change in how its turns end (SC-005)."""
    out = _run(storyctl_dir.repo_root, _no_status, _stdin(storyctl_dir.repo_root, session_id=_DROP))

    assert out is None


def test_a_missing_transcript_path_isnt_malformed(repo: types.SimpleNamespace) -> None:
    """C11 [O9]. Contract step 2: a missing `transcript_path` skips the
    threshold check rather than ending the decision."""
    out = _run(repo.repo_root, _status(_payload()), _stdin(repo.repo_root, transcript_path=_DROP))

    assert out is not None and out["decision"] == "block"


def test_an_exception_after_the_mode_read_says_the_hook_failed(
    repo: types.SimpleNamespace,
) -> None:
    """C32 [O9]. A bug in the hook must not look like an agent that drifted."""
    def broken(_root: Path) -> dict:
        raise KeyError("x")

    out = _run(repo.repo_root, broken)

    assert out == {"systemMessage": "Stopped: the auto-continue hook failed (KeyError)."}


def test_hook_main_exits_0_on_every_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """C11 [O9]. A non-zero exit on Stop blocks the stop, so an error that
    escaped would turn every reply end into a loop."""
    monkeypatch.setattr(hook, "run_hook", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(
        isatty=lambda: False, buffer=types.SimpleNamespace(read=lambda: b"{}"),
    ))

    assert hook.hook_main() == 0
    assert capsys.readouterr().out == ""


# --- C7, C8, C29: the 3-send cap ----------------------------------------------

def _send(agent_dir: Path, payload: dict, session: str = SESSION) -> None:
    append_event(agent_dir, "auto-continue", session=session, digest=hook.digest(payload))


def test_two_sends_block_a_third_and_three_let_the_stop_through(
    repo: types.SimpleNamespace,
) -> None:
    """C7 [O7]. The boundary of the cap: an agent that can't make progress
    stops after at most 3 sends, saying the pipeline didn't move (SC-004)."""
    for _ in range(2):
        _send(repo.agent_dir, _payload())

    third = _run(repo.repo_root, _status(_payload()))
    assert third is not None and third["decision"] == "block"
    assert len(_sends(repo.agent_dir)) == 3

    fourth = _run(repo.repo_root, _status(_payload()))
    assert fourth == {
        "systemMessage": "Stopped: sent back 3 times and the pipeline didn't move from implement.",
    }
    assert len(_sends(repo.agent_dir)) == 3


def test_a_changed_pipeline_restarts_the_count(repo: types.SimpleNamespace) -> None:
    """C8 [O7]. A count of sends alone would stop a healthy run. Only sends
    that found the pipeline where it was count toward the cap."""
    moved = _payload(current="review", next_command="/fanning-out-code-review")
    for payload in (_payload(), _payload(), moved, moved):
        _send(repo.agent_dir, payload)

    out = _run(repo.repo_root, _status(moved))

    assert out is not None and out["decision"] == "block"


def test_a_pipeline_prompt_restarts_the_count(repo: types.SimpleNamespace) -> None:
    """C7 [O7]. The user typing a pipeline command starts a new run of sends."""
    for _ in range(3):
        _send(repo.agent_dir, _payload())
    append_event(repo.agent_dir, "prompt", session=SESSION, kind="pipeline")

    out = _run(repo.repo_root, _status(_payload()))

    assert out is not None and out["decision"] == "block"


def test_the_count_lives_in_the_event_log_per_session(
    repo: types.SimpleNamespace,
) -> None:
    """C29 [O7]. A compacted conversation keeps its session id, and a fresh
    hook process reads its 3 sends from the log. A cleared one gets a new id,
    so its count starts at 0."""
    for _ in range(3):
        _send(repo.agent_dir, _payload())

    assert _run(repo.repo_root, _status(_payload()))["systemMessage"].startswith(  # type: ignore[index]
        "Stopped: sent back 3 times",
    )
    append_event(repo.agent_dir, "prompt", session="sess-new", kind="pipeline")
    out = _run(repo.repo_root, _status(_payload()), _stdin(repo.repo_root, session_id="sess-new"))
    assert out is not None and out["decision"] == "block"


# --- C31, C33: the digest over payloads status really prints ------------------

def _report(storyctl_dir: types.SimpleNamespace) -> dict:
    from wfctl._pipeline import build_report

    report = build_report(storyctl_dir.spec_dir, storyctl_dir.repo_root, storyctl_dir.agent_dir)
    return {
        "current": report.current, "next_command": report.next_command,
        "steps": report.steps,
    }


def test_reason_text_alone_isnt_movement_and_a_done_task_is(
    repo: types.SimpleNamespace,
) -> None:
    """C31 [O7]. A failed verify names its commit in the reason, so a run that
    commits a fix and fails again would restart the count forever if the
    digest read reason text. A done task is real movement, though implement
    stays in progress."""
    repo.stage_upstream_of("tasks", tasks="- [x] T001 a\n- [ ] T002 b\n")
    base = _report(repo)
    implement = next(s for s in base["steps"] if s["name"] == "implement")
    reworded = json.loads(json.dumps(base))
    for step in reworded["steps"]:
        if step["name"] == "implement":
            step["reason"] = "verify failed at 4c16d82"
            step["annotation"] = "1/2 done · verify failed at 4c16d82"
    assert hook.digest(reworded) == hook.digest(base)

    sub_moved = json.loads(json.dumps(base))
    plan = next(s for s in sub_moved["steps"] if s["sub_steps"])
    plan["sub_steps"][0]["state"] = "in_progress" if plan["sub_steps"][0]["state"] != "in_progress" else "done"
    assert hook.digest(sub_moved) != hook.digest(base)

    (repo.spec_dir / "tasks.md").write_text("- [x] T001 a\n- [x] T002 b\n")
    after = _report(repo)
    assert next(s for s in after["steps"] if s["name"] == "implement")["progress"] == (
        implement["progress"] + 1
    )
    assert hook.digest(after) != hook.digest(base)


def test_a_finished_review_run_or_plan_review_is_movement(
    repo: types.SimpleNamespace,
) -> None:
    """C33 [O7]. Review and the plan-review loop stay in progress across every
    round, so before `progress` their movement showed only in annotation text.
    Three stops each separated by a finished run all block. After the last
    finished run, 3 more stops with nothing changed block, and the next one
    goes through."""
    repo.stage_upstream_of("tasks")
    for run in (1, 2, 3):
        append_event(repo.agent_dir, "review-complete", group="security", run=run, head="abc")
        out = _run(repo.repo_root, lambda _r: _report(repo))
        assert out is not None and out["decision"] == "block", run

    for _ in range(2):
        out = _run(repo.repo_root, lambda _r: _report(repo))
        assert out is not None and out["decision"] == "block"
    out = _run(repo.repo_root, lambda _r: _report(repo))
    assert out is not None and out.get("systemMessage", "").startswith("Stopped: sent back 3 times")

    before = hook.digest(_report(repo))
    scan = repo.spec_dir / "scans" / "plan-review.md"
    scan.parent.mkdir(parents=True, exist_ok=True)
    scan.write_text(scan.read_text() + "\n## Review 2026-12-08T20:00Z\n" if scan.exists()
                    else "## Review 2026-12-08T20:00Z\n")
    assert hook.digest(_report(repo)) != before


def test_read_status_returns_the_payload_status_printed(tmp_path: Path) -> None:
    """[O8]. The block names the command this payload carries, so the one
    path that hands it back has to be the one the hook reads."""
    payload = _payload()

    def runner(*_a: object, **_k: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], 0, json.dumps(payload), "")

    assert hook.read_status(tmp_path, runner=runner) == payload


def test_a_cwd_outside_any_repository_lets_the_stop_through(tmp_path: Path) -> None:
    """[O1]. A session opened outside a git repository has no state dir, so
    auto-approve can't be on there."""
    assert _run(tmp_path, _no_status) is None


# --- #1104: a question the agent asked holds the run until the user answers ----

ASKED = (
    "A push needs your approval, so I haven't run it. Should I push `7-farewell`, "
    "or run `/fanning-out-code-review` first? I'd review first."
)


def _full_report(repo: types.SimpleNamespace) -> dict:
    """What status prints, with the hold the hook reads. The hook gets its
    answer from status, so a stubbed `attention` would prove nothing here."""
    from wfctl._pipeline import build_report

    report = build_report(repo.spec_dir, repo.repo_root, repo.agent_dir)
    held = report.attention
    return {
        **_report(repo),
        "attention": None if held is None else held._asdict(),
    }


def _stop(repo: types.SimpleNamespace, message: str, session: str = SESSION) -> dict | None:
    return _run(
        repo.repo_root, lambda _r: _full_report(repo),
        _stdin(repo.repo_root, session_id=session, last_assistant_message=message),
    )


def test_a_question_to_the_user_lets_the_stop_through(repo: types.SimpleNamespace) -> None:
    """#1104. In two recorded sessions for #434, Sonnet asked whether to push,
    the hook answered "Run /fanning-out-code-review now", and the agent started
    the review four seconds later. Neither agent recorded that it was waiting,
    so the question in its last message is the only evidence."""
    repo.stage_upstream_of("tasks")

    out = _stop(repo, ASKED)

    assert out is None or out.get("decision") != "block"
    assert _sends(repo.agent_dir) == []


def test_a_question_holds_the_stops_after_it(repo: types.SimpleNamespace) -> None:
    """#1104. An agent that holds correctly answers the next stop with "Still
    waiting", which asks nothing. Reading only the newest message would send it
    past the question on the second stop."""
    repo.stage_upstream_of("tasks")
    _stop(repo, ASKED)

    out = _stop(repo, "Still waiting on your answer about the push.")

    assert out is None or out.get("decision") != "block"


def test_a_question_outlives_a_restart(repo: types.SimpleNamespace) -> None:
    """#1104, from `1107-restart-send-misfire`. The pane restarted before the
    maintainer answered. The restart worker types `/start-session`, which is a
    pipeline command and not an answer."""
    repo.stage_upstream_of("tasks")
    _stop(repo, ASKED)
    append_event(repo.agent_dir, "prompt", session="sess-new", kind="pipeline")

    out = _stop(repo, "The last session's question is still open.", session="sess-new")

    assert out is None or out.get("decision") != "block"


def test_a_step_that_ends_without_a_question_still_continues(
    repo: types.SimpleNamespace,
) -> None:
    """#939, the opposite failure. A run that stops after every step needs a
    person to restart it, so a message that asks nothing is still sent on."""
    repo.stage_upstream_of("tasks")

    out = _stop(repo, "The tasks are written. EXECUTE_COMMAND: speckit.implement")

    assert out is not None and out["decision"] == "block"
