"""`wfctl status --session` says how the session starts (#434, #1172).

Step 8 of `/start-session` held a four-row table the agent walked every session,
and the table had no row for a handoff the last stop left unchanged. An agent
quoted its first action and redid work the session before had committed. wfctl
now works the route out from facts it already reads, so each row is a case here
(`session-report-names-start-route`).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_session_report import _BASE, _git, _handoff, _readers, _render, _repo
from wfctl.cli import app
from wfctl.session import _session, _session_report
from wfctl.session._session_report import Commit, LoggedAction, Window

runner = CliRunner()

BRANCH = "418-storyctl"
KEPT = "# Handoff\n\nRebase, then run the suite.\n"
STOP = "2026-12-14T09:12:40Z"
ISSUE = {**_BASE, "next_command": "/speckit.plan"}
TRUNK = {**ISSUE, "issue": "unknown", "branch": "main"}
PLACEHOLDER = _handoff().replace("- [ ] Run the suite", "- [ ] (fill in)")
# `worktree-handoff`'s shape: no scaffold title and no `Next Session TODO`.
WORKTREE_HANDOFF = "# Handoff\n\n## Where to start\nRebase, then run the suite.\n"
BODY = ("title:\tSession start\n--\nbody text", "ok")


def _issue_read(text: str | None, code: str) -> dict:
    return {("verbs", "view"): (text, code)}


def _report(base: dict = ISSUE, **over) -> dict:
    return _session_report.build_session_report(
        base, _readers(**{"handoff": _handoff, "answers": _issue_read(*BODY), **over}),
    )


def _start_line(payload: dict) -> str:
    lines = [line for line in _render(payload).splitlines() if line.startswith("Start:")]
    assert len(lines) == 1, lines
    return lines[0]


# --- an issue branch ---


@pytest.mark.parametrize("handoff", [_handoff(), WORKTREE_HANDOFF])
def test_a_fresh_handoff_starts_the_session(handoff: str) -> None:
    """C1. A `worktree-handoff` document has no TODO section by design, so
    reading that as "no first action" would skip the fullest handoffs there
    are."""
    payload = _report(handoff=lambda: handoff)

    assert payload["start"]["route"] == "handoff"
    assert _start_line(payload) == (
        "Start: from the handoff · quote its first action, or take /speckit.plan if it names none"
    )


@pytest.mark.parametrize(("handoff", "reason"), [
    (None, "no handoff on this branch"),
    ("", "the handoff is empty"),
    (" \n\n", "the handoff is empty"),
    (PLACEHOLDER, "the handoff names no first action"),
])
def test_an_issue_branch_with_no_first_action_starts_from_the_pipeline(
    handoff: str | None, reason: str,
) -> None:
    """C2. A handoff file that exists isn't a first action, so a scaffold nobody
    filled in routes the same as no file."""
    payload = _report(handoff=lambda: handoff)

    assert payload["start"]["route"] == "pipeline"
    assert payload["start"]["reason"] == reason
    assert _start_line(payload) == f"Start: from the pipeline · /speckit.plan · {reason}"


@pytest.mark.parametrize("code", ["timeout", "failed", "no-tracker", "bad-config", "unsupported"])
def test_an_unread_issue_with_no_first_action_asks(code: str) -> None:
    """C8. With no handoff, the issue is the only thing that says what the
    branch is for, so a read with no answer leaves nothing to start from."""
    payload = _report(handoff=lambda: None, answers=_issue_read(None, code))

    assert payload["start"]["route"] == "ask"
    assert _start_line(payload) == f"Start: ask · the issue read has no answer ({code})"


@pytest.mark.parametrize(("text", "route"), [
    ("title:\tSession start\n--", "ask"),
    ("title:\tSession start\n--\n  \n\n", "ask"),
    ("title:\tSession start\n--\nbody text", "pipeline"),
    # A custom backend that prints no `--` line. Its shape isn't known, so wfctl
    # can't say the body is empty.
    ("title: Session start", "pipeline"),
])
def test_an_empty_issue_body_asks_only_when_wfctl_can_tell(text: str, route: str) -> None:
    """C8, C27."""
    payload = _report(handoff=lambda: None, answers=_issue_read(text, "ok"))

    assert payload["start"]["route"] == route
    if route == "ask":
        assert _start_line(payload) == "Start: ask · the issue body is empty"


def test_a_failed_issue_read_does_not_stop_a_session_with_a_handoff() -> None:
    """The handoff says what to do, so the tracker being down costs nothing."""
    payload = _report(answers=_issue_read(None, "timeout"))

    assert payload["start"]["route"] == "handoff"


# --- a trunk branch ---


@pytest.mark.parametrize("last_stop", ["wrapped", "none"])
def test_a_trunk_branch_whose_work_was_not_cut_off_asks(last_stop: str) -> None:
    """C6. `main` names no work of its own, so a finished session there leaves
    the next one a suggestion and not an instruction."""
    named = _report(TRUNK, last_stop=lambda: last_stop)
    unnamed = _report(TRUNK, last_stop=lambda: last_stop, handoff=lambda: PLACEHOLDER)
    missing = _report(TRUNK, last_stop=lambda: last_stop, handoff=lambda: None)

    assert named["start"]["route"] == "ask-default"
    assert _start_line(named) == (
        f"Start: ask, with a default · trunk branch, last stop {last_stop} · "
        "offer the handoff's first action"
    )
    assert unnamed["start"]["route"] == missing["start"]["route"] == "ask"
    assert _start_line(unnamed) == "Start: ask · trunk branch, no first action in the handoff"
    assert _start_line(missing) == "Start: ask · trunk branch, no handoff"


def test_a_trunk_branch_cut_off_partway_routes_as_an_issue_branch_does() -> None:
    """C7. A restart on `main` continues the work it interrupted."""
    fresh = _report(TRUNK, last_stop=lambda: "continued")
    stale = _report(TRUNK, last_stop=lambda: "continued", stale_since=lambda: STOP)

    assert fresh["start"]["route"] == "handoff"
    assert stale["start"]["route"] == "check"


def test_a_stale_handoff_on_a_finished_trunk_branch_still_asks() -> None:
    """C7. The person is asked either way, so checking the handoff first would
    only delay the question."""
    payload = _report(TRUNK, last_stop=lambda: "wrapped", stale_since=lambda: STOP)

    assert payload["start"]["route"] == "ask-default"


# --- the rule order ---


@pytest.mark.parametrize(("base", "route"), [(ISSUE, "pipeline"), (TRUNK, "ask")])
def test_a_stale_handoff_with_no_first_action_has_nothing_to_check(base: dict, route: str) -> None:
    """C39. The check route asks whether the first action was done, so a handoff
    that names none skips it. The notice still tells the user it's stale."""
    payload = _report(base, handoff=lambda: PLACEHOLDER, stale_since=lambda: STOP)

    assert payload["start"]["route"] == route
    assert "stale-handoff" in [n["kind"] for n in payload["notices"]]


@pytest.mark.parametrize("over", [
    {}, {"handoff": lambda: None}, {"stale_since": lambda: STOP},
    {"handoff": lambda: None, "answers": _issue_read(None, "failed")},
])
def test_a_complete_story_never_prints_none_as_its_next_command(over: dict) -> None:
    """C40. The pipeline names no command once the story is complete, and a
    line reading "take None" is one an agent tries to run."""
    payload = _report({**ISSUE, "next_command": None}, **over)

    assert payload["start"]["next_command"] is None
    assert payload["start"]["route"]
    out = _render(payload)
    block = out[out.index("Start:"):out.index("Handoff")]
    assert "None" not in block
    if payload["start"]["route"] != "ask":
        assert "the story is complete" in block


# --- the check route: which stop the window starts at ---


def _digest(text: str) -> str:
    """What `end` records for a handoff with no In Flight section, hashed here
    rather than by the code under test."""
    return hashlib.sha256(text.rstrip("\n").encode("utf-8")).hexdigest()


def _end(ts: object, digest: object, *, wrote: bool = False, branch: str | None = BRANCH) -> dict:
    event = {"ts": ts, "event": "end", "continued": True, "summary_written": wrote}
    if branch is not None:
        event["branch"] = branch
    if digest is not None:
        event["summary_sha256"] = digest
    return event


def _state(tmp_path: Path, events: list[dict], handoff: str = KEPT) -> Path:
    """A state dir holding this event log and this handoff."""
    agent_dir = tmp_path / "state"
    agent_dir.mkdir(exist_ok=True)
    (agent_dir / "session-summary.md").write_text(handoff)
    (agent_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return agent_dir


OLD, KEPT_DIGEST = _digest("# Handoff\n\nAn older one.\n"), _digest(KEPT)


@pytest.mark.parametrize(("events", "since"), [
    pytest.param([_end("2026-12-14T07:40:02Z", OLD), _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T07:40:02Z", id="one stale stop"),
    pytest.param([_end("2026-12-14T06:00:00Z", OLD), _end("2026-12-14T08:00:00Z", KEPT_DIGEST),
                  _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T06:00:00Z", id="two stale stops in a row"),
    pytest.param([_end("2026-12-14T06:00:00Z", OLD),
                  _end("2026-12-14T08:00:00Z", KEPT_DIGEST, wrote=True),
                  _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T08:00:00Z", id="a stop that wrote the handoff"),
    pytest.param([_end("2026-12-14T06:00:00Z", OLD),
                  _end("2026-12-14T08:00:00Z", OLD, branch="999-other"),
                  _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T06:00:00Z", id="another branch's stop in a shared state dir"),
    pytest.param([_end("2026-12-14T06:00:00Z", OLD), _end("2026-12-14T08:00:00Z", None),
                  _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T06:00:00Z", id="a stop with no digest is skipped"),
    pytest.param([_end("2026-12-14T06:00:00Z", OLD), _end("yesterday", OLD), _end(7, OLD),
                  _end(STOP, KEPT_DIGEST)],
                 "2026-12-14T06:00:00Z", id="a stop whose time git can't read is skipped"),
    pytest.param([_end("2026-12-14T08:00:00Z", KEPT_DIGEST), _end(STOP, KEPT_DIGEST)],
                 None, id="every stop kept this handoff"),
])
def test_the_window_starts_where_the_session_before_the_stale_one_ended(
    tmp_path: Path, events: list[dict], since: str | None,
) -> None:
    """C4, C5, C28. The work a stale handoff missed was done before the stop that
    left it stale, so counting from that stop lists nothing. When wfctl can't
    tell where that session began, it looks further back, since a list that's
    too long still holds the commit that did the work."""
    assert _session.window_since(_state(tmp_path, events), BRANCH) == since


def test_stops_an_older_wfctl_recorded_count_as_stale_too(tmp_path: Path) -> None:
    """C4 (TR-058). An older wfctl hashed In Flight into the digest. Compared
    with today's digest alone, each of its stops looks like a rewrite, so the
    window would start at the stale stop itself and hide that session's
    commits."""
    handoff = _handoff("- asked: run the review?")
    events = [
        _end("2026-12-14T06:00:00Z", OLD),
        _end("2026-12-14T08:00:00Z", _digest(handoff)),
        _end(STOP, _digest(handoff)),
    ]
    agent_dir = _state(tmp_path, events, handoff)

    assert _session.stale_handoff_since(agent_dir, BRANCH) == STOP
    assert _session.window_since(agent_dir, BRANCH) == "2026-12-14T06:00:00Z"


# --- the check route: the logged actions ---


_LATER = "2026-12-14T08:30:00Z"


@pytest.mark.parametrize(("event", "name"), [
    ({"event": "notify-action", "action": "push"}, "push"),
    ({"event": "notify-action", "action": "issue-comment"}, "issue-comment"),
    ({"event": "notify-action", "action": "change-comment"}, "change-comment"),
    ({"event": "notify-action", "action": "store-specs"}, "store-specs"),
    ({"event": "notify-action", "action": "store-reviews"}, "store-reviews"),
    ({"event": "review-complete", "group": "code"}, "review-complete code"),
    ({"event": "review-sign-off", "sha": "abc"}, "review-sign-off"),
    ({"event": "review-first-sign-off", "group": "bot"}, "review-first-sign-off bot"),
    ({"event": "review-agent-sign-off", "sha": "abc"}, "review-agent-sign-off"),
    ({"event": "sign-off", "reason": "fine as is"}, "sign-off"),
])
def test_each_kind_of_logged_work_is_listed_only_from_inside_the_window(
    tmp_path: Path, event: dict, name: str,
) -> None:
    """C31. A push or a comment leaves no commit, so without these a session
    reads "comment on the issue" as not done and posts it twice."""
    since = "2026-12-14T07:40:02Z"
    agent_dir = _state(tmp_path, [
        {"ts": "2026-12-14T07:00:00Z", "branch": BRANCH, **event},
        _end(since, OLD),
        {"ts": since, "branch": BRANCH, **event},
        {"ts": _LATER, "branch": "999-other", **event},
        *({"ts": _LATER, "event": kind, "branch": BRANCH}
          for kind in ("start", "resume", "prompt", "review-start")),
        {"ts": _LATER, "branch": BRANCH, **event},
        {"ts": "2026-12-14T08:45:00Z", **event},
        _end(STOP, KEPT_DIGEST),
    ])

    assert _session.window_actions(agent_dir, BRANCH) == [
        ("2026-12-14T08:45:00Z", f"{name} (branch not recorded)"), (_LATER, name),
    ]


def test_an_entry_with_no_branch_is_this_branchs_when_no_other_shares_the_log(
    tmp_path: Path,
) -> None:
    """The review events carry no branch. In the default state dir only one branch
    writes to the log, so marking them there would cast doubt on every review.
    The case above has a second branch in it, where the mark is needed: another
    branch's review would read as this one's."""
    agent_dir = _state(tmp_path, [
        _end("2026-12-14T07:40:02Z", OLD),
        {"ts": _LATER, "event": "review-complete", "group": "code"},
        _end(STOP, KEPT_DIGEST),
    ])

    assert _session.window_actions(agent_dir, BRANCH) == [(_LATER, "review-complete code")]


# --- the check route: the commits ---


def _commit(root: Path, subject: str, when: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "commit", "--allow-empty", "-m", subject],
        check=True, capture_output=True,
        env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when},
    )


BEFORE, SINCE, AFTER = "2031-01-01T00:00:00Z", "2031-01-02T00:00:00Z", "2031-01-03T00:00:00Z"


def _subjects(commits: list | None) -> list[str]:
    assert commits is not None
    return [c.subject for c in commits]


def test_an_issue_branch_lists_its_own_commits_since_the_window_began(tmp_path: Path) -> None:
    """C3."""
    root = _repo(tmp_path)
    _commit(root, "before", BEFORE)
    _commit(root, "after 1", AFTER)
    _commit(root, "after 2", AFTER)

    scope, commits = _session_report.read_window_commits(root, SINCE, on_issue=True)
    assert (scope, _subjects(commits)) == ("branch", ["after 2", "after 1"])

    # With no start time, the window is the whole branch and stops at the trunk.
    scope, commits = _session_report.read_window_commits(root, None, on_issue=True)
    assert (scope, _subjects(commits)) == (
        "branch", ["after 2", "after 1", "before", "feat: a (#432)"],
    )


def _merge_into_main(root: Path) -> None:
    """Merge `432-x` the way a PR does, then fetch it from the branch."""
    _git(root, "checkout", "main")
    _git(root, "merge", "--no-ff", "432-x", "-m", "Merge pull request #1")
    _git(root, "push", "origin", "main")
    _git(root, "checkout", "432-x")


def test_work_already_merged_to_the_trunk_leaves_the_window_incomplete(tmp_path: Path) -> None:
    """The branch's range starts where it left the trunk, so a merged commit
    isn't in it. A complete list saying "no commits" would tell the agent the
    work wasn't done, and it would do merged work again (#1172)."""
    root = _repo(tmp_path)
    agent_dir = _state(tmp_path, [
        {"ts": SINCE, "event": "start", "branch": "432-x"}, _end(AFTER, KEPT_DIGEST, branch="432-x"),
    ])

    def window() -> Window:
        return _session_report.default_readers(root, agent_dir, "432-x").window(True)

    _commit(root, "did the first action", AFTER)
    assert window().merged is False
    _merge_into_main(root)
    merged = window()
    assert (merged.commits, merged.merged) == ([], True)

    # Merged partway: the newer commit lists, and the merged one is still missing.
    _commit(root, "the next thing", AFTER)
    partway = window()
    assert (_subjects(partway.commits), partway.merged) == (["the next thing"], True)


def test_a_new_branch_with_no_commits_still_has_a_complete_window(tmp_path: Path) -> None:
    """Commits the trunk had before the window can't be the branch's merged work,
    so a fresh branch's empty list still shows that nothing was done."""
    root = _repo(tmp_path)
    _git(root, "reset", "--hard", "origin/main")
    agent_dir = _state(tmp_path, [
        {"ts": SINCE, "event": "start", "branch": "432-x"}, _end(AFTER, KEPT_DIGEST, branch="432-x"),
    ])

    assert _session_report.default_readers(root, agent_dir, "432-x").window(True).merged is False


def test_a_failed_read_of_the_trunk_counts_as_possibly_merged(tmp_path: Path) -> None:
    """A complete list is what lets the agent redo work, so a git failure can't
    be what makes the list complete."""
    assert _session_report.read_merged(tmp_path / "not-a-repo", SINCE) is True


@pytest.mark.parametrize("actions", [0, 25])
def test_a_window_that_may_miss_merged_work_says_it_is_incomplete(actions: int) -> None:
    """Step 8 reads each list on its own, so a cut in the logged actions can't
    stand in for the mark on the commits."""
    payload = _check(Window(SINCE, "branch", [], _actions(actions), "pushed", merged=True))

    assert payload["start"]["window_merged"] is True
    assert payload["start"]["window_complete"] is False
    assert (
        "  incomplete: the trunk has commits from this window, and merged work may be among them"
        in _block(payload)
    )


def test_a_trunk_branch_lists_the_commits_it_already_pushed(tmp_path: Path) -> None:
    """C28. On `main` the merge base with `origin/main` is `HEAD` once the work is
    pushed, so counting from it hides the commits #1172 is about."""
    root = _repo(tmp_path)
    _git(root, "checkout", "main")
    _commit(root, "before", BEFORE)
    _commit(root, "pushed", AFTER)
    _git(root, "push", "origin", "main")

    scope, commits = _session_report.read_window_commits(root, SINCE, on_issue=False)

    assert (scope, _subjects(commits)) == ("trunk", ["pushed"])


def test_an_issue_branch_with_no_trunk_lists_at_most_the_last_twenty(tmp_path: Path) -> None:
    """C28."""
    root = _repo(tmp_path, origin=False)
    for i in range(25):
        _commit(root, f"c{i}", AFTER)

    scope, commits = _session_report.read_window_commits(root, SINCE, on_issue=True)

    assert scope == "last-20"
    assert _subjects(commits) == [f"c{i}" for i in range(24, 4, -1)]


def test_a_git_failure_is_not_an_empty_window(tmp_path: Path) -> None:
    """P2. "No commits" tells the agent the work wasn't done, and a failed `git
    log` can't say that."""
    assert _session_report.read_window_commits(tmp_path, SINCE, on_issue=False)[1] is None

    out = _check(Window(since=SINCE, commits=None, push_state="pushed"))
    assert out["start"]["window_complete"] is False
    assert "  commits: unknown, git didn't answer" in _block(out)
    assert not any("no commits" in line for line in _block(out))


# --- the check route: the push state ---


def test_the_push_state_names_each_way_a_branch_can_stand(tmp_path: Path) -> None:
    """C32. A plain `git push` logs nothing, so this is the only trace of one."""
    root = _repo(tmp_path)
    _git(root, "push", "-u", "origin", "432-x")
    state = _session_report.read_push_state

    assert state(root) == "pushed"
    _commit(root, "one", AFTER)
    _commit(root, "two", AFTER)
    assert state(root) == "2 ahead"
    _git(root, "push")
    _git(root, "reset", "--hard", "HEAD~1")
    assert state(root) == "1 behind"
    _commit(root, "three", AFTER)
    _commit(root, "four", AFTER)
    assert state(root) == "2 ahead, 1 behind"

    _git(root, "checkout", "main")
    _git(root, "reset", "--hard", "432-x")
    _git(root, "push")
    _git(root, "reset", "--hard", "HEAD~1")
    assert state(root) == "1 behind"


def test_a_branch_with_nowhere_to_push_never_reads_as_pushed(tmp_path: Path) -> None:
    """C32."""
    root = _repo(tmp_path)
    state = _session_report.read_push_state

    _git(root, "checkout", "--no-track", "-b", "local")
    assert state(root) == "no upstream"

    _git(root, "checkout", "432-x")
    _git(root, "push", "-u", "origin", "432-x")
    _git(root, "update-ref", "-d", "refs/remotes/origin/432-x")
    assert state(root) == "unknown"

    _git(root, "checkout", "--detach")
    assert state(root) == "no upstream"

    assert state(tmp_path / "not-a-repo") == "unknown"


# --- the check route: what prints ---


def _check(window: Window, base: dict = ISSUE, **over) -> dict:
    return _report(base, stale_since=lambda: STOP, window=lambda on_issue: window, **over)


def _block(payload: dict) -> list[str]:
    """The `Start` line and the lines under it."""
    lines = _render(payload).splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Start:"))
    return lines[start:lines.index("", start)]


def _commits(n: int) -> list[Commit]:
    return [Commit(f"sha{i:02d}", f"subject {i}", None) for i in range(n)]


def _actions(n: int) -> list[LoggedAction]:
    return [LoggedAction(AFTER, f"push-{i:02d}") for i in range(n)]


def test_the_check_route_prints_its_evidence_and_no_instruction() -> None:
    """C3, C34. Step 8 holds the rule for what the agent does with these, so a
    second copy here could disagree with it."""
    payload = _check(Window(SINCE, "branch", _commits(2), _actions(1), "2 ahead"))

    assert _block(payload) == [
        f"Start: check the handoff · it hasn't changed since the last stop at {STOP}",
        f"  2 commits since {SINCE}",
        "    sha00 subject 0",
        "    sha01 subject 1",
        f"  1 logged action since {SINCE}",
        f"    {AFTER} push-00",
        "  push state: 2 ahead",
        "  pipeline's next command: /speckit.plan · step 8 decides",
    ]
    start = payload["start"]
    assert (start["route"], start["stale_since"], start["window_since"]) == ("check", STOP, SINCE)
    assert start["window_commits"][0] == {"sha": "sha00", "subject": "subject 0"}
    assert start["window_actions"] == [{"ts": AFTER, "name": "push-00"}]
    assert (start["window_commit_total"], start["window_action_total"]) == (2, 1)
    assert start["window_complete"] is True
    assert start["push_state"] == "2 ahead"


@pytest.mark.parametrize(("window", "lines"), [
    (Window(SINCE, "branch", [], [], "pushed"),
     [f"  no commits since {SINCE}", f"  no logged actions since {SINCE}"]),
    (Window(None, "branch", _commits(3), _actions(2), "pushed"),
     ["  3 commits on this branch", "  2 logged actions on this branch"]),
    (Window(None, "trunk", [], [], "pushed"),
     ["  no commits on this branch", "  no logged actions on this branch"]),
    (Window(SINCE, "last-20", _commits(4), [], "pushed"),
     [f"  4 of the last 20 commits since {SINCE}", "  incomplete: no trunk found"]),
    (Window(SINCE, "last-20", [], [], "pushed"),
     [f"  no commits since {SINCE}", "  incomplete: no trunk found"]),
])
def test_an_empty_or_unbounded_window_says_which_it_is(window: Window, lines: list[str]) -> None:
    """C22, C28."""
    payload = _check(window)
    block = _block(payload)

    assert [line for line in block if line in lines] == lines
    assert payload["start"]["window_scope"] == window.scope
    assert payload["start"]["window_complete"] is (window.scope != "last-20")


@pytest.mark.parametrize(("commits", "actions", "counted", "complete"), [
    (57, 0, "  20 of 57 commits since", False),
    (0, 25, "  20 of 25 logged actions since", False),
    (20, 20, "  20 commits since", True),
])
def test_a_list_cut_short_prints_its_total_and_says_so(
    commits: int, actions: int, counted: str, complete: bool,
) -> None:
    """C33. Twenty entries that read as the full list would hide the commit that
    did the work, and the agent would do it again."""
    payload = _check(Window(SINCE, "branch", _commits(commits), _actions(actions), "pushed"))
    start, block = payload["start"], _block(payload)

    assert any(line.startswith(counted) for line in block), block
    assert len(start["window_commits"]) == min(commits, 20)
    assert len(start["window_actions"]) == min(actions, 20)
    assert (start["window_commit_total"], start["window_action_total"]) == (commits, actions)
    assert start["window_complete"] is complete
    assert ("  incomplete: older entries left out" in block) is not complete


def test_a_trunk_branch_with_no_window_start_still_prints_twenty() -> None:
    """C33. Without a start, the window on `main` is its whole history."""
    window = Window(None, "trunk", _commits(57), [], "pushed")
    payload = _check(window, TRUNK, last_stop=lambda: "continued")

    assert "  20 of 57 commits on this branch" in _block(payload)
    assert payload["start"]["window_complete"] is False


def test_no_other_route_reads_the_window() -> None:
    """C32. The window costs two git calls, and only the check route uses it."""
    def refuse(on_issue: bool) -> Window:
        raise AssertionError("the window was read")

    for over in ({}, {"handoff": lambda: None}):
        assert _report(window=refuse, **over)["start"]["push_state"] is None


def test_the_check_route_makes_no_list_call() -> None:
    """C38. #432 took the repository-wide lists out of session start."""
    calls: list = []
    _check(Window(SINCE), calls=calls)

    assert sorted((section, verb) for section, verb, _ in calls) == [
        ("changes", "branch"), ("verbs", "parent"), ("verbs", "view"),
    ]


def test_text_from_the_log_and_from_commits_prints_as_written_on_one_line() -> None:
    """C41. Anyone can edit the log, and a commit subject is anyone's text. A
    newline in either could print a second `Start:` line."""
    window = Window(
        "[/x]", "branch", [Commit("abc", "[bold]x[/y]\x07", None)],
        [LoggedAction("[/z]\x1b", "push\nStart: from the pipeline")], "pushed",
    )
    payload = _report(stale_since=lambda: "[/x]\x07\nStart: ask", window=lambda on_issue: window)
    out = _render(payload)

    assert len([line for line in out.splitlines() if line.startswith("Start:")]) == 1
    assert "last stop at [/x]\\x07\\nStart: ask" in out
    assert "abc [bold]x[/y]" in out
    assert "push\\nStart: from the pipeline" in out
    assert "\x07" not in out and "\x1b" not in out


# --- the check route and `wfctl start` agree ---


def _build(d: types.SimpleNamespace) -> dict:
    readers = _session_report.default_readers(d.repo_root, d.agent_dir, BRANCH)
    return _session_report.build_session_report({**ISSUE, "issue": "418", "branch": BRANCH}, readers)


def _write_state(d: types.SimpleNamespace, events: list[dict], handoff: str = KEPT) -> None:
    (d.agent_dir / "session-summary.md").write_text(handoff)
    (d.agent_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


@pytest.mark.parametrize(("events", "stale"), [
    pytest.param([_end(STOP, KEPT_DIGEST)], True, id="kept and unchanged"),
    pytest.param([_end(STOP, KEPT_DIGEST, branch=None)], True, id="a stop naming no branch"),
    pytest.param([_end(STOP, OLD)], False, id="rewritten since the stop"),
    pytest.param([_end(STOP, KEPT_DIGEST, wrote=True)], False, id="the stop wrote it"),
    pytest.param([_end(STOP, KEPT_DIGEST, branch="999-other")], False, id="another branch's stop"),
    pytest.param([_end(STOP, None)], False, id="a stop with no digest"),
    pytest.param([_end(7, KEPT_DIGEST)], False, id="a time that isn't text"),
    pytest.param([_end(STOP, 7)], False, id="a digest that isn't text"),
    pytest.param([], False, id="no stop"),
])
def test_the_check_route_prints_exactly_when_start_warns(
    storyctl_dir: types.SimpleNamespace, events: list[dict], stale: bool,
) -> None:
    """C9, C20. Two readings of the same log that disagree would send the user a
    warning the session then ignores."""
    _write_state(storyctl_dir, events)

    payload = _build(storyctl_dir)
    started = runner.invoke(app, ["start"])

    assert (payload["start"]["route"] == "check") is stale
    assert ("stale-handoff" in [n["kind"] for n in payload["notices"]]) is stale
    assert started.exit_code == 0, started.output
    assert ("the handoff hasn't changed since the last stop" in started.output) is stale


@pytest.mark.parametrize("log", ["missing", "unreadable", "malformed"])
def test_a_log_wfctl_cannot_read_gives_no_check_route_and_no_crash(
    storyctl_dir: types.SimpleNamespace, log: str,
) -> None:
    """C20. FR-012: silence about a stale handoff is the state before #354, and a
    report that raised would leave the session with nothing."""
    _write_state(storyctl_dir, [])
    path = storyctl_dir.agent_dir / "events.jsonl"
    path.unlink()
    if log == "unreadable":
        path.mkdir()
    elif log == "malformed":
        path.write_text('{"event": "end", "bra\nnull\n[]\n')

    payload = _build(storyctl_dir)

    assert payload["start"]["route"] == "handoff"
    assert "stale-handoff" not in [n["kind"] for n in payload["notices"]]
    assert "Start: from the handoff" in _render(payload)


def test_the_route_follows_the_files_and_writes_none(storyctl_dir: types.SimpleNamespace) -> None:
    """C25. A restarted or compacted session gets the right answer by running the
    report again, which holds only while nothing is cached
    (`session-state-is-re-derived`)."""
    def snapshot() -> dict:
        return {p: p.read_bytes() for p in storyctl_dir.agent_dir.rglob("*") if p.is_file()}

    def route() -> str:
        before = snapshot()
        name = _build(storyctl_dir)["start"]["route"]
        assert snapshot() == before
        return name

    rewritten = KEPT + "\nThen open the PR.\n"
    _write_state(storyctl_dir, [_end(SINCE, OLD), _end(STOP, KEPT_DIGEST)])
    assert route() == "check"
    (storyctl_dir.agent_dir / "session-summary.md").write_text(rewritten)
    assert route() == "handoff"
    _write_state(storyctl_dir, [_end(STOP, KEPT_DIGEST), _end(AFTER, _digest(rewritten))], rewritten)
    assert route() == "check"


def test_the_default_readers_fill_the_window_from_the_log_and_git(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C3, end to end. Every case above passes a window in, so this is the one
    that shows the real readers are connected."""
    _commit(storyctl_dir.repo_root, "before", BEFORE)
    _commit(storyctl_dir.repo_root, "did the first action", AFTER)
    _write_state(storyctl_dir, [
        _end(SINCE, OLD),
        {"ts": AFTER, "event": "notify-action", "branch": BRANCH, "action": "issue-comment"},
        _end(AFTER, KEPT_DIGEST),
    ])

    start = _build(storyctl_dir)["start"]

    assert start["window_since"] == SINCE
    assert [c["subject"] for c in start["window_commits"]] == ["did the first action"]
    assert start["window_actions"] == [{"ts": AFTER, "name": "issue-comment"}]
    # The fixture's repository has no remote.
    assert (start["window_scope"], start["push_state"]) == ("last-20", "no upstream")
