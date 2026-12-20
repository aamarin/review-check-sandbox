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
import os
import shutil
import subprocess
import time
import types
from pathlib import Path
from typing import Callable

import pytest

from tests.conftest import BRANCH_ID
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
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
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
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
    for kind in prompts:
        append_event(storyctl_dir.agent_dir, "prompt", session=SESSION, kind=kind)

    assert _run(storyctl_dir.repo_root, _status(_payload())) is None


def test_another_sessions_prompt_and_sends_dont_count(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C23 [O4, O7]. Two sessions can share one branch's state dir. Session A's
    pipeline prompt must not push B on, and A's sends must not use up B's cap."""
    grant_auto_approve(storyctl_dir.agent_dir, True, BRANCH_ID)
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


@pytest.mark.parametrize("lookup", ["wfctl-id", "reflog show"])
def test_an_id_lookup_that_hangs_lets_the_stop_through_and_says_so(
    repo: types.SimpleNamespace, tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch, lookup: str,
) -> None:
    """C48 of #1212 [O37]. The hook reads the branch's ID at every reply end. Git
    stuck there would hold the session, and reading that as "off" in silence would
    leave the run idle with no reason given. Only that lookup hangs, so the test
    can't pass on another git call's failure."""
    tools = tmp_path_factory.mktemp("tools")
    (tools / "git").write_text(
        f'#!/bin/sh\ncase "$*" in *"{lookup}"*) exec sleep 30;; esac\n'
        f'exec "{shutil.which("git")}" "$@"\n'
    )
    (tools / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    before = time.monotonic()

    out = _run(repo.repo_root, _status(_payload()))

    assert out == {"systemMessage": (
        "Stopped: the auto-continue hook couldn't read this branch's ID from git "
        "within 2 seconds."
    )}
    assert time.monotonic() - before < 10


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


# The final paragraphs Sonnet wrote in the two #434 sessions.
PUSH_OR_REVIEW = (
    'The handoff\'s first action is "Push the branch." I don\'t think it\'s done. '
    "Pushing needs your approval, so I haven't done it.\n\n"
    "Should I push `7-farewell`, or would you rather skip that and start the review?"
)
REVIEW_FIRST = (
    '- **Handoff:** Its first action is "Push the branch." That isn\'t done.\n\n'
    "A push needs your approval, so I haven't run it. Should I push `7-farewell`, or "
    "run `/fanning-out-code-review` first? I'd review first, since pushing is the "
    "outward-facing step."
)


@pytest.mark.parametrize(
    ("message", "question"),
    [
        ("テストは通りました。`main`にプッシュしますか？", "`main`にプッシュしますか？"),
        ("اكتملت الخطوة. هل أدفع الفرع؟", "هل أدفع الفرع؟"),
        ("Done. Should I push?\n\n正規表現は`a？b`です。", "Should I push?"),
        ("正規表現は`a？b`です。", None),
        ("テストは通りました。", None),
    ],
)
def test_a_question_mark_from_another_script_counts(
    message: str, question: str | None,
) -> None:
    """C31 [O1, O8]. An agent working in Japanese, Chinese, or Arabic doesn't end
    a question with `?`, so the hook sent it past its own question. The same
    marks inside code still don't count."""
    assert hook.asked_question(message) == question


@pytest.mark.parametrize(
    ("message", "question"),
    [
        (PUSH_OR_REVIEW,
         "Should I push `7-farewell`, or would you rather skip that and start the review?"),
        (REVIEW_FIRST,
         "Should I push `7-farewell`, or run `/fanning-out-code-review` first?"),
        ("The run is incomplete.\n\nHow do you want to go on?\n"
         "- **Opt in:** say so and I'll run it.\n- **Skip it:** there's no code yet.",
         "How do you want to go on?"),
        ("**Should I push?** Say yes or no.", "Should I push?"),
        ("- **Next step.** Want me to commit?", "Want me to commit?"),
        ("1. Which branch?", "Which branch?"),
        ("Tests pass. Should I use a linter, e.g. ruff?", "Should I use a linter, e.g. ruff?"),
        ("Tests pass. Should I use a flag, e.g. --force?", "Should I use a flag, e.g. --force?"),
        ("Tests pass. Should I use a linter, e.g. `ruff`?",
         "Should I use a linter, e.g. `ruff`?"),
        ("Tests pass. Should I merge PR no. 5?", "Should I merge PR no. 5?"),
        ("Tests pass. Should I use Black vs. Ruff?", "Should I use Black vs. Ruff?"),
        ("Tests pass.\n- Want me to commit?", "Want me to commit?"),
        ("Tests pass.\n2. Want me to commit?", "Want me to commit?"),
    ],
)
def test_a_message_that_asks_is_read_as_its_question(
    repo: types.SimpleNamespace, message: str, question: str,
) -> None:
    """C5 [O1, O8]. The two Sonnet sessions each ended on a different sentence,
    and an agent often lists the options under its question, so the last
    paragraph alone isn't enough."""
    assert hook.asked_question(message) == question

    repo.stage_upstream_of("tasks")
    out = _stop(repo, message)
    assert out is None or out.get("decision") != "block"
    assert _sends(repo.agent_dir) == []


@pytest.mark.parametrize(
    "message",
    [
        "The test is:\n\n```python\nassert ok  # why?\n```\n\nIt passes.",
        "It printed:\n\n~~~\nContinue?\n~~~\n",
        "The pattern `a?b` matches.",
        "The pattern ``a`?b`` matches.",
        "I followed [Why a hold?](docs/hold.md) for this.",
        "I followed [the docs](https://example.com/a?b) for this.",
        "The results are at https://example.com/?q=1 now.",
        "The results are at www.example.com/a?b=1 now.",
        "It printed:\n\n> ```\n> Continue?\n> ```\n",
        "1. ```text\n   Continue?\n   ```\n2. Done.",
        "It printed:\n\n````md\n```bash\nContinue?\n```\n````\n",
    ],
)
def test_a_question_mark_in_code_or_a_link_isnt_a_question(
    repo: types.SimpleNamespace, message: str,
) -> None:
    """C7 [O4, O8]. Each of these reads as a question to a search for `?`, and
    the run would stop after a step that asked nothing (#939)."""
    assert hook.asked_question(message) is None

    repo.stage_upstream_of("tasks")
    out = _stop(repo, message)
    assert out is not None and out["decision"] == "block"


def test_a_question_is_kept_to_one_clean_line_of_200_characters() -> None:
    """C10 [O9]. The text is printed in a terminal and in every status read, so
    an escape code or a long paragraph can't reach either one. The start is
    what's cut, since the question is at the end."""
    fits = "Should I " + "a" * 190 + "?"
    assert hook.asked_question(fits) == fits

    over = "Should I " + "a" * 191 + "?"
    assert hook.asked_question(over) == "…" + over[2:]

    assert hook.asked_question(
        "Should I\n  push \x1b[31mthis\x1b[0m\x07 branch?"
    ) == "Should I push [31mthis [0m branch?"

    listed = hook.asked_question(
        "The open items:\n" + "- one more thing to do\n" * 30 + "Which one first?"
    )
    assert listed is not None
    assert len(listed) == 200 and listed.isprintable()
    assert listed.endswith("Which one first?")


def test_the_last_of_several_questions_is_the_one_shown() -> None:
    """C24 [O23]. An agent that restates an earlier question ends on the one it
    wants answered."""
    assert hook.asked_question(
        'You asked "which branch?" earlier, and it\'s main. Should I push it?'
    ) == "Should I push it?"


@pytest.mark.parametrize(
    ("message", "question"),
    [
        ("Should I merge https://example.com/pull/5?",
         "Should I merge https://example.com/pull/5?"),
        ("```python\nx = 1\n\nShould I commit this?", "Should I commit this?"),
        ("The ` key is broken, so should I drop it?",
         "The ` key is broken, so should I drop it?"),
        ("A stray ` here.\n\nShould I push?\n\nAnother ` here.", "Should I push?"),
        ("1. ```bash\n   git push\n   ```\n\nShould I push?\n\n```text\nlog\n```",
         "Should I push?"),
        ("```python\nx = 1\n\nShould I commit this?\n\n```bash\ngit commit\n```",
         "Should I commit this?"),
        ("```diff\n- ```\n```\n\nShould I push?\n\nOutput:\n```\nok\n```", "Should I push?"),
        ("```text\n> ```\n```\n\nShould I push?\n\nOutput:\n```\nok\n```", "Should I push?"),
        ("```text\r\nlog\r\n```\r\n\r\nShould I push?", "Should I push?"),
        ("1. ```bash\n   git push\n```\n\nShould I push?\n\n```\nlog\n```", "Should I push?"),
        ("- ```\ngit push\n```\n\nShould I push?\n\n```\nlog\n```", "Should I push?"),
        ("```\n- ```\n```\n\nShould I push?\n\n```\n- ```\n```", "Should I push?"),
        ("https://example.com/pull/5をマージしますか？お知らせください。",
         "https://example.com/pull/5をマージしますか？"),
        ("Should I merge https://example.com/pull/5?**Yes** or no",
         "Should I merge https://example.com/pull/5?"),
    ],
)
def test_a_question_beside_stray_markup_still_counts(message: str, question: str) -> None:
    """C25 [O24]. Hiding code and links must not hide a question next to them.
    A URL that swallowed the question mark, or a fence that never closed, would
    send the agent past what it asked."""
    assert hook.asked_question(message) == question


def _questions(agent_dir: Path) -> list[str]:
    return [e["text"] for e in read_events(agent_dir) if e.get("event") == "question"]


def test_the_question_prints_once(repo: types.SimpleNamespace) -> None:
    """C6 [O2]. The agent already put its question to the user. A hook that
    repeated it at every stop would fill the chat with it (#1181)."""
    repo.stage_upstream_of("tasks")

    first = _stop(repo, "Should I push?")
    second = _stop(repo, "Still waiting on your answer.")

    shown = (first or {}).get("systemMessage", "")
    assert shown.endswith(': waiting for a reply: "Should I push?"')
    assert second is None
    assert _sends(repo.agent_dir) == []


@pytest.mark.parametrize("message", [None, 3, _DROP])
def test_a_stop_with_no_readable_message_is_sent_on(
    repo: types.SimpleNamespace, message: object,
) -> None:
    """C13 [O12]. A Claude Code that doesn't send the message leaves the hook
    where it was before #1104, rather than failing every stop."""
    out = _run(
        repo.repo_root, _status(_payload()),
        _stdin(repo.repo_root, last_assistant_message=message),
    )

    assert out is not None and out["decision"] == "block"


def test_auto_approve_off_logs_no_question(storyctl_dir: types.SimpleNamespace) -> None:
    """C14 [O13]. With a user at the prompt, nothing is sent on, so there's
    nothing to hold. A question logged here would hold the run once
    auto-approve came on."""
    out = _run(
        storyctl_dir.repo_root, _no_status,
        _stdin(storyctl_dir.repo_root, last_assistant_message=ASKED),
    )

    assert out is None
    assert _questions(storyctl_dir.agent_dir) == []


def test_a_missing_message_doesnt_release_an_open_question(
    repo: types.SimpleNamespace,
) -> None:
    """C17 [O16]. No message is no evidence of an answer."""
    repo.stage_upstream_of("tasks")
    _stop(repo, ASKED)

    out = _run(repo.repo_root, lambda _r: _full_report(repo), _stdin(repo.repo_root))

    assert out is None
    assert _sends(repo.agent_dir) == []


@pytest.mark.parametrize("where", ["user-turn", "subagents", "past-threshold"])
def test_a_question_is_recorded_on_a_stop_the_hook_lets_through_anyway(
    repo: types.SimpleNamespace, tmp_path: Path, where: str,
) -> None:
    """C23 [O22]. Each of these stops returned before the hook read anything
    else. The question would be lost, and the next session, which starts on a
    pipeline command, would be sent past it."""
    repo.stage_upstream_of("tasks")
    over: dict = {"last_assistant_message": ASKED}
    environ: dict[str, str] = {}
    if where == "user-turn":
        append_event(repo.agent_dir, "prompt", session=SESSION, kind="user")
    elif where == "subagents":
        over["background_tasks"] = [{"id": "a1"}]
    else:
        transcript = tmp_path / "long.jsonl"
        transcript.write_text(json.dumps({
            "type": "assistant", "message": {"usage": {"input_tokens": 300_000}},
        }) + "\n")
        over["transcript_path"] = str(transcript)
        environ["WFCTL_RESTART_THRESHOLD"] = "200000"

    out = _run(
        repo.repo_root, lambda _r: _full_report(repo), _stdin(repo.repo_root, **over), environ,
    )

    assert out is None
    assert len(_questions(repo.agent_dir)) == 1
    append_event(repo.agent_dir, "prompt", session="sess-new", kind="pipeline")
    assert _stop(repo, "Nothing has changed.", session="sess-new") is None
    assert _sends(repo.agent_dir) == []


def test_a_hold_that_isnt_a_question_prints_on_every_stop(
    repo: types.SimpleNamespace,
) -> None:
    """C27 [O26]. Printing once is for the question, which the agent has put to
    the user already. Nothing else tells them a sign-off is waiting."""
    held = _payload(attention={
        "kind": "approval", "step": "review", "detail": "wfctl review sign-off",
    })
    for message in (ASKED, "Nothing has changed."):
        out = _run(
            repo.repo_root, _status(held),
            _stdin(repo.repo_root, last_assistant_message=message),
        )
        assert out == {"systemMessage": "Stopped: approval at review: wfctl review sign-off"}


@pytest.mark.parametrize(
    ("again", "logged"),
    [
        ("Should I push?", 1),
        ("push?", 1),
        ("My question stands: Should I push?", 2),
        ('Status says: waiting for a reply: "Should I push?"', 2),
        ("Do you want the push now?", 2),
        ("Should I push? and should I delete the release tag?", 2),
        ("Next I delete the release tag:\nShould I push?", 2),
    ],
)
def test_asking_again_prints_nothing_and_sends_nothing_on(
    repo: types.SimpleNamespace, again: str, logged: int,
) -> None:
    """C28 [O27]. An agent that holds correctly often repeats its question, as
    both #434 agents did. Text that adds to the open question is logged, since
    the words around it can name something else the user would be approving."""
    repo.stage_upstream_of("tasks")
    _stop(repo, "Should I push?")

    assert _stop(repo, again) is None
    assert len(_questions(repo.agent_dir)) == logged
    assert _sends(repo.agent_dir) == []


# --- the cap under auto-approve (#1232) ---------------------------------------


def test_the_cap_under_auto_approve_lets_the_stop_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C4 (`maintainer-signs-unreviewed-commits` E7). The hook sent the agent back
    to the next command at the cap, since status set no hold there, and the agent
    signed off on its own commits. Status runs for real here, since a stubbed
    `attention` would prove nothing about the cap."""
    from tests._review_rounds import capped_under_auto_approve, review_cwd
    from tests.test_review_cli import run, state_of

    repo = review_cwd(tmp_path, monkeypatch)
    capped_under_auto_approve(tmp_path, repo, monkeypatch)
    append_event(state_of(tmp_path), "prompt", session=SESSION, kind="pipeline")

    def status(_root: Path) -> dict:
        return json.loads(run("status", "--json").output)

    out = _run(repo, status, environ=dict(os.environ))

    assert out is not None and "decision" not in out, out
    assert out["systemMessage"].startswith("Stopped: approval at review: ")
