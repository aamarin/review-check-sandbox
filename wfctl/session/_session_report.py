"""The session-start report `wfctl status --session` prints (#432).

`/start-session` used to read six things and load the repository's open issues
and PRs every session, though a worktree session works on one issue. This
module builds one report from the branch's own context instead. wfctl builds it,
rather than the skill assembling it, so the rule about what a session loads is
code a test can hold (`session-start-reads-branch-progress`).

Every value is computed on each call and nothing is written
(`session-state-is-re-derived`). The builder takes the pipeline payload plain
`status` already built and adds to it, so pipeline state is inferred once
(`pipeline-state-is-one-payload`).
"""
from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

from wfctl import _review

if TYPE_CHECKING:
    from wfctl.evidence import Scope

from ._session import (
    in_flight_entries,
    in_flight_unfilled,
    names_no_first_action,
    one_line,
    stale_handoff_since,
    window_actions,
    window_began,
    window_since,
)

# With no trunk to measure from, the report can't tell which commits are the
# branch's, so it shows the most recent ones and marks none.
_FALLBACK_COMMITS = 20

# ASCII unit and record separators, so one `git log` call can be split back into
# commits without guessing at line breaks. A commit message can hold them, and
# one that does is split in the wrong place. That only changes what one report
# prints, so a rarer separator isn't worth a call per commit.
_FIELD = "\x1f"
_RECORD = "\x1e"

# Every way a git read can fail here: a bad exit, which `_review.git` raises as
# `ReviewError`, a missing binary, or the timeout. The report degrades on each
# rather than exiting, since a session start shouldn't stop on a git problem.
_GIT_ERRORS = (_review.ReviewError, OSError, subprocess.SubprocessError)


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    # None on a trunk branch, or when the trunk can't be found: there is no
    # issue to compare against, or no way to tell the branch's commits apart.
    mentions_issue: bool | None


def _git(repo_root: Path, *args: str) -> str:
    return _review.git(repo_root, *args, timeout=15).stdout


def commit_range(repo_root: Path) -> str | None:
    """The trunk ref the branch's commits are counted from, or None if not found.

    `review_trunk` decides the trunk, so the report, reviews, and the PR guard
    all count the same commits. The report departs from it in one case, a repo
    with no `origin/HEAD`: there `review_trunk` falls back to the working tree's
    `trunk`, which the agent can edit, and the spec says that case reads trunk
    not found. `review_trunk` also falls back to the working tree's `trunk` when
    `origin` doesn't fetch every branch, and the report follows it there, so
    reviews and the report still agree. Every error `review_trunk` raises reads
    as trunk not found, since a session start shouldn't stop on a trunk problem.
    """
    try:
        head = _review.git(
            repo_root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD",
            timeout=15, answers=(0, 1),
        ).stdout.strip()
        if not head:
            return None
        return _review.review_trunk(repo_root, timeout=15).name
    except _GIT_ERRORS:
        return None


def _mention_pattern(key: str) -> re.Pattern[str]:
    """A key that's only digits is mentioned as `#<key>`, so `432 tokens` in a
    commit body doesn't count. Any other key, such as `PROJ-123`, carries its
    own prefix and is matched as itself. Either way it has to stand alone, so
    `#4321` doesn't mention `#432`."""
    token = f"#{key}" if key.isdigit() else key
    return re.compile(rf"(?<!\w){re.escape(token)}(?!\w)")


def _branch_base(repo_root: Path) -> str | None:
    """The commit the branch left its trunk at, or None when the trunk can't be
    found. A trunk with no common ancestor is one the commits can't be counted
    from, so it reads as not found too."""
    trunk = commit_range(repo_root)
    if trunk is None:
        return None
    try:
        return _git(repo_root, "merge-base", trunk, "HEAD").strip()
    except _GIT_ERRORS:
        return None


def read_commits(repo_root: Path, key: str | None) -> tuple[int | None, list[Commit]]:
    """How many commits the branch is ahead of its trunk, and those commits.

    The count is None when the trunk can't be found, and the list is then the
    last `_FALLBACK_COMMITS` commits with none of them marked. `key` is the
    branch's issue key, or None on a trunk branch, which marks nothing either.
    """
    fmt = f"--format=%h{_FIELD}%s{_FIELD}%b{_RECORD}"
    base = _branch_base(repo_root)
    try:
        if base is None:
            out = _git(repo_root, "log", fmt, f"-{_FALLBACK_COMMITS}")
        else:
            out = _git(repo_root, "log", fmt, f"{base}..HEAD")
    except _GIT_ERRORS:
        return None, []

    pattern = _mention_pattern(key) if key and base is not None else None
    commits = []
    for record in out.split(_RECORD):
        record = record.strip("\n")
        if not record:
            continue
        sha, subject, body = (record.split(_FIELD) + ["", ""])[:3]
        mentions = bool(pattern.search(f"{subject}\n{body}")) if pattern else None
        commits.append(Commit(sha, subject, mentions))
    return (len(commits) if base is not None else None), commits


def read_uncommitted(repo_root: Path) -> list[str] | None:
    """`git status --short`, one line per changed path. None when git didn't
    answer, since an empty list says the tree is clean."""
    try:
        out = _git(repo_root, "status", "--short")
    except _GIT_ERRORS:
        return None
    return [line for line in out.splitlines() if line.strip()]


def read_window_commits(
    repo_root: Path, since: str | None, *, on_issue: bool,
) -> tuple[str, list[Commit] | None]:
    """The commits made since `since`, newest first, and which range they're from.

    On an issue branch the range is the branch's own commits. On a trunk branch
    it's everything `HEAD` reaches, because the merge base with the trunk is
    `HEAD` itself once the work is pushed, and counting from it would hide that
    work. An issue branch with no trunk has no range of its own, so it gets the
    last few commits, and the scope says so.

    The list is None when git didn't answer.
    """
    if not on_issue:
        scope, revisions = "trunk", ["HEAD"]
    elif base := _branch_base(repo_root):
        scope, revisions = "branch", [f"{base}..HEAD"]
    else:
        scope, revisions = "last-20", [f"-{_FALLBACK_COMMITS}", "HEAD"]
    if since is not None:
        # As epoch seconds, so git doesn't interpret the text itself.
        revisions.insert(0, f"--since=@{int(datetime.fromisoformat(since).timestamp())}")
    try:
        out = _git(repo_root, "log", f"--format=%h{_FIELD}%s", *revisions)
    except _GIT_ERRORS:
        return scope, None
    rows = (line.partition(_FIELD) for line in out.split("\n") if line)
    return scope, [Commit(sha, subject, None) for sha, _, subject in rows]


def read_merged(repo_root: Path, began: str | None) -> bool:
    """Whether the trunk may hold this branch's work from inside the window.

    An issue branch's range starts where it left the trunk, so a commit that was
    merged is no longer in it. A trunk commit made since the window began could
    be one of those. Someone else's commit reads the same way, which costs a
    question instead of work done twice. True too when git or the log can't say.
    """
    base = _branch_base(repo_root)
    if base is None or began is None:
        return True
    since = f"--since=@{int(datetime.fromisoformat(began).timestamp())}"
    try:
        return bool(_git(repo_root, "log", "-1", "--format=%h", since, base).strip())
    except _GIT_ERRORS:
        return True


def read_push_state(repo_root: Path) -> str:
    """How `HEAD` stands against its upstream, in the words the report prints.

    Read from `git status`, which names a missing upstream and an upstream that
    is gone in one call and in a fixed format. `git rev-list @{upstream}...HEAD`
    fails for both with the same exit code, and only its translated message
    tells them apart.
    """
    try:
        out = _git(
            repo_root, "status", "--porcelain=v2", "--branch", "--ahead-behind",
            "--untracked-files=no",
        )
    except _GIT_ERRORS:
        return "unknown"
    counts = re.search(r"^# branch\.ab \+(\d+) -(\d+)$", out, re.MULTILINE)
    if counts is None:
        return "unknown" if "\n# branch.upstream " in out else "no upstream"
    ahead, behind = (int(n) for n in counts.groups())
    parts = [f"{n} {word}" for n, word in ((ahead, "ahead"), (behind, "behind")) if n]
    return ", ".join(parts) or "pushed"


# The three tracker reads the report makes on an issue branch, by payload key.
_TRACKER_READS = (
    ("issue_view", "verbs", "view", "id"),
    ("parent", "verbs", "parent", "id"),
    ("change", "changes", "branch", "branch"),
)

# The newest commits the report prints. Older ones print only when they don't
# mention the issue, since step 6 of the skill reports those by name.
_SHOWN_COMMITS = 5

# The most entries each of the check route's lists shows. A window with a start
# usually fits (#434 research R3), and one that doesn't prints its total.
_WINDOW_ENTRIES = 20

# Handoff sections the report leaves out, because the `Commits` and
# `Uncommitted` lines above it already show the same work. The JSON keeps the
# whole file. Every other heading prints, so a handoff in another shape, such as
# a `worktree-handoff` document, prints whole.
_DERIVED_SECTIONS = ("What We Accomplished", "Files Changed")

# Control characters other than tab and newline. Rich drops most of them on
# its own; stripping them first makes what the report prints a decision here
# rather than a detail of rich's version (FR-004).
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# A code fence as `_trim_handoff` reads one: the marker, then the info string
# on an opening fence, or nothing but spaces on a closing one.
_FENCE_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_FENCE_CLOSE = re.compile(r" {0,3}(`{3,}|~{3,}) *")


@dataclass(frozen=True)
class Notice:
    """One fact that isn't in its ordinary state, in words the agent can repeat
    to the user (`session-briefing-covers-notices`)."""

    kind: str
    text: str


@dataclass(frozen=True)
class LoggedAction:
    """One entry of the event log that shows work a commit doesn't, such as a
    push, an issue comment, or a completed review."""

    ts: str
    name: str


@dataclass(frozen=True)
class Window:
    """What happened since the session before the one that left the handoff
    unchanged, before the report cuts either list short.

    `commits` is None when git didn't answer. An empty list says no commit was
    made, which is a different fact.
    """

    since: str | None = None
    scope: str = "branch"
    commits: list[Commit] | None = field(default_factory=list)
    actions: list[LoggedAction] = field(default_factory=list)
    push_state: str = "unknown"
    # Whether work merged to the trunk may be missing from `commits`.
    merged: bool = False


@dataclass(frozen=True)
class StartRoute:
    """How the session starts, as the payload's `start` key carries it.

    The fields after `next_command` hold the evidence of the `check` route, and
    stay null or empty on every other route.
    """

    route: str
    reason: str
    next_command: str | None
    stale_since: str | None = None
    window_since: str | None = None
    window_scope: str = ""
    window_commits: list[dict] = field(default_factory=list)
    # None when git didn't answer, so the count isn't known.
    window_commit_total: int | None = 0
    window_actions: list[dict] = field(default_factory=list)
    window_action_total: int = 0
    window_complete: bool = False
    # Whether work merged to the trunk may be missing from `window_commits`.
    window_merged: bool = False
    push_state: str | None = None


@dataclass(frozen=True)
class Readers:
    """Where each part of the report comes from.

    Passed in rather than read here, so a test can build a report with no
    tracker and no git repository. `default_readers` builds the real ones.
    """

    tracker: Callable[[str, str, dict], tuple[str | None, str]]
    commits: Callable[[str | None], tuple[int | None, list[Commit]]]
    uncommitted: Callable[[], list[str] | None]
    handoff: Callable[[], str | None]
    last_stop: Callable[[], str]
    # (accepted, applying): every accepted record, and how many bind the branch
    # when the set was narrowed, else None.
    records: Callable[[], tuple[int, int | None]]
    # When the last stop was, if it left the handoff unchanged, else None.
    stale_since: Callable[[], str | None] = lambda: None
    # What happened since the session before that one. The argument says whether
    # this is an issue branch, which decides the range of commits. Only the
    # `check` route calls it, so no other session start pays for its git calls.
    window: Callable[[bool], Window] = lambda on_issue: Window()
    # The agreed scope against the live issue, or None where nobody looked. Its
    # own reader because `tracker` strips the trailing newlines, and with them
    # the id the scope is compared by.
    scope: Callable[[], "Scope | None"] = lambda: None
    # Whether the branch's spec folder is saved to its spec store, as the
    # `store-specs` pass reads it, or None when the branch has no spec folder.
    spec_store: Callable[[], tuple[str, str] | None] = lambda: None


def default_readers(repo_root: Path, agent_dir: Path, branch: str) -> Readers:
    from wfctl import _evidence, evidence, tracker

    def records() -> tuple[int, int | None]:
        # `applying` is None whenever nothing was left out, whether the branch's
        # contexts covered every record or wfctl fell back to printing them all.
        # A count equal to the total would say the same thing less plainly.
        selection = _evidence.records_for_branch(repo_root, branch)
        applying = len(selection.records) if selection.narrowed else None
        return selection.total, applying

    def handoff() -> str | None:
        try:
            return (agent_dir / "session-summary.md").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def spec_store() -> tuple[str, str] | None:
        from wfctl import core

        spec_dir = core.resolve_spec_dir(branch, repo_root)
        return None if spec_dir is None else _evidence.spec_store_reading(spec_dir, repo_root)

    def window(on_issue: bool) -> Window:
        since = window_since(agent_dir, branch)
        scope, commits = read_window_commits(repo_root, since, on_issue=on_issue)
        actions = [LoggedAction(ts, name) for ts, name in window_actions(agent_dir, branch)]
        merged = on_issue and read_merged(repo_root, window_began(agent_dir, branch))
        return Window(since, scope, commits, actions, read_push_state(repo_root), merged)

    return Readers(
        tracker=lambda section, verb, params: tracker.read_text(repo_root, section, verb, params),
        commits=lambda key: read_commits(repo_root, key),
        uncommitted=lambda: read_uncommitted(repo_root),
        handoff=handoff,
        last_stop=lambda: evidence.last_stop(agent_dir, branch),
        records=records,
        stale_since=lambda: stale_handoff_since(agent_dir, branch),
        window=window,
        scope=lambda: evidence.scope_state(repo_root, branch),
        spec_store=spec_store,
    )


def trunk_label(repo_root: Path) -> str | None:
    """The trunk's branch name for the `Commits` line, such as `main`."""
    trunk = commit_range(repo_root)
    return trunk.removeprefix("origin/") if trunk else None


def build_session_report(base: dict, readers: Readers) -> dict:
    """The `status --json` payload in `base`, plus the session keys.

    On a branch whose issue is `unknown`, no tracker read runs and every tracker
    line is `not-applicable`. On an issue branch the three reads and the
    agreed scope's run at once, so a tracker that hangs holds the report for one
    15-second bound rather than four.
    """
    issue = base.get("issue")
    branch = base.get("branch")
    on_issue = bool(issue) and issue != "unknown"

    answers: dict[str, tuple[str | None, str]] = {
        key: (None, "not-applicable") for key, _, _, _ in _TRACKER_READS
    }
    scope = None
    if on_issue:
        values = {"id": issue, "branch": branch}
        with ThreadPoolExecutor(max_workers=len(_TRACKER_READS) + 1) as pool:
            comparing = pool.submit(readers.scope)
            futures = {
                key: pool.submit(readers.tracker, section, verb, {param: values[param]})
                for key, section, verb, param in _TRACKER_READS
            }
            answers = {key: future.result() for key, future in futures.items()}
            scope = comparing.result()

    ahead, commits = readers.commits(issue if on_issue else None)
    store = readers.spec_store()
    accepted, applying = readers.records()
    payload = dict(base)
    payload.update({
        "last_stop": readers.last_stop(),
        "handoff": readers.handoff(),
        "commits_ahead": ahead,
        "commits": [
            {"sha": c.sha, "subject": c.subject, "mentions_issue": c.mentions_issue}
            for c in commits
        ],
        "uncommitted": readers.uncommitted(),
        "accepted_records": accepted,
        "applying_records": applying,
        **{key: text for key, (text, _code) in answers.items()},
        "tracker_status": {key: code for key, (_text, code) in answers.items()},
        "change_state": _change_state(answers["change"]),
        "scope": None if scope is None else {"state": scope.state, "text_id": scope.text_id},
        "spec_store": None if store is None else {"state": store[0], "detail": store[1]},
    })
    stale_since = readers.stale_since()
    payload["notices"] = [asdict(n) for n in notices(payload, stale_since, scope)]
    start = start_route(
        on_issue=on_issue,
        handoff=payload["handoff"],
        last_stop=payload["last_stop"],
        stale_since=stale_since,
        issue_read=answers["issue_view"],
        next_command=base.get("next_command"),
    )
    if start.route == "check":
        start = _with_window(start, readers.window(on_issue))
    payload["start"] = asdict(start)
    return payload


def _change_state(answer: tuple[str | None, str]) -> str | None:
    """The PR's state, so a merged PR is a fact in the payload rather than
    something an agent has to find in a handoff that says so (#434)."""
    from wfctl import tracker

    return tracker.change_state(*answer)


def _with_window(start: StartRoute, window: Window) -> StartRoute:
    """The check route with its evidence, each list cut to `_WINDOW_ENTRIES`.

    `window_complete` is what lets the agent conclude an action was not done, so
    it's false whenever something the window should hold may be missing.
    """
    commits = window.commits or []
    return replace(
        start,
        window_since=window.since,
        window_scope=window.scope,
        window_commits=[
            {"sha": c.sha, "subject": c.subject} for c in commits[:_WINDOW_ENTRIES]
        ],
        window_commit_total=None if window.commits is None else len(commits),
        window_actions=[asdict(a) for a in window.actions[:_WINDOW_ENTRIES]],
        window_action_total=len(window.actions),
        window_complete=(
            window.commits is not None and window.scope != "last-20" and not window.merged
            and max(len(commits), len(window.actions)) <= _WINDOW_ENTRIES
        ),
        window_merged=window.merged,
        push_state=window.push_state,
    )


def _why_no_first_action(handoff: str | None) -> str | None:
    """Why the handoff gives the session nothing to start on, or None when it
    names something. Whether what it names is a usable action is the agent's
    call, since wfctl reads only that the section was filled in."""
    if handoff is None:
        return "no handoff on this branch"
    if not handoff.strip():
        return "the handoff is empty"
    if names_no_first_action(handoff):
        return "the handoff names no first action"
    return None


def _issue_body_empty(text: str) -> bool:
    """Whether the issue has no body, for a backend that prints a `--` line above
    it. Without that line the shape isn't known, so nothing reads as empty."""
    lines = text.splitlines()
    return "--" in lines and not "".join(lines[lines.index("--") + 1:]).strip()


def start_route(
    *, on_issue: bool, handoff: str | None, last_stop: str, stale_since: str | None,
    issue_read: tuple[str | None, str], next_command: str | None,
) -> StartRoute:
    """How the session starts. The first rule that holds decides
    (`session-report-names-start-route`).

    With no first action there is nothing to quote or to check, so that comes
    before the stale handoff. A trunk branch whose last session finished asks
    whatever its handoff holds, since `main` names no work of its own.
    """
    def route(name: str, reason: str, stale: str | None = None) -> StartRoute:
        return StartRoute(name, reason, next_command, stale_since=stale)

    missing = _why_no_first_action(handoff)
    if missing and on_issue:
        text, code = issue_read
        if code != "ok":
            return route("ask", f"the issue read has no answer ({code})")
        if _issue_body_empty(text or ""):
            return route("ask", "the issue body is empty")
        return route("pipeline", missing)
    if missing:
        what = "no handoff" if handoff is None else "no first action in the handoff"
        return route("ask", f"trunk branch, {what}")
    if not on_issue and last_stop != "continued":
        return route("ask-default", f"trunk branch, last stop {last_stop}")
    if stale_since is not None:
        return route("check", "the handoff hasn't changed since the last stop", stale_since)
    return route("handoff", "the handoff names the work")


# What each holder other than `self` means for the session, since the briefing
# reads the notice and not wfctl's own state names.
_HOLDER_NOTICES = {
    "other": "another conversation holds this branch, so `wfctl resume` and `wfctl end` "
             "will refuse this one",
    "none": "no conversation holds this branch, so `wfctl resume` and `wfctl end` will "
            "refuse until `wfctl start` runs",
    "unknown": "wfctl can't tell which conversation this is, because WFCTL_SESSION_ID isn't "
               "set and WFCTL_AGENT is unset or names an agent with no session variable",
}

# A tracker read with one of these codes was answered. `none` is a branch with no
# parent or PR, and `not-applicable` is a trunk branch, which makes no read.
_ANSWERED = ("ok", "none", "not-applicable")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _mention(issue: str | None) -> str | None:
    """How a commit names the issue: `#432`, or a key such as `PROJ-123` as is."""
    return f"#{issue}" if issue and issue.isdigit() else issue


def _commits_unread(payload: dict) -> bool:
    """Whether `git log` failed. `HEAD` always has a commit, so no count and no
    list can't mean a branch with none."""
    return payload["commits_ahead"] is None and not payload["commits"]


def notices(
    payload: dict, stale_since: str | None, scope: "Scope | None" = None,
) -> list[Notice]:
    """Every fact in the report that isn't in its ordinary state, in the order
    the contract gives. The agent's briefing includes each one, so what counts
    as routine is decided here and not by whoever writes the shorter text
    (`session-briefing-covers-notices`).
    """
    found: list[Notice] = []
    if stale_since is not None:
        found.append(Notice(
            "stale-handoff",
            f"the handoff hasn't changed since the last stop at {one_line(stale_since)}",
        ))
    handoff = payload["handoff"] or ""
    if in_flight_unfilled(handoff):
        found.append(Notice(
            "in-flight-unfilled",
            "the last handoff left In Flight unfilled, so whatever that session was in the "
            "middle of wasn't recorded",
        ))
    elif entries := in_flight_entries(handoff):
        count = "1 entry" if entries == 1 else f"{entries} entries"
        found.append(Notice(
            "in-flight",
            f"In Flight has {count} from the last session, in the handoff below",
        ))
    holder = _HOLDER_NOTICES.get(payload.get("session_holder") or "")
    if holder:
        found.append(Notice("session-holder", holder))
    for key, label, name in (
        ("issue_view", "Issue", "issue"), ("parent", "Parent", "parent"), ("change", "PR", "PR"),
    ):
        code = payload["tracker_status"][key]
        if code not in _ANSWERED:
            found.append(Notice("tracker", f"{label}: {code}, so the {name}'s state is unknown"))
    if scope is not None and scope.state == "changed" and scope.row is not None:
        found.append(Notice(
            "scope",
            f"issue #{scope.issue} changed since {scope.row.date} and nobody has settled it, "
            "so run `wfctl scope check`",
        ))
    elif scope is not None and scope.state == "unknown":
        found.append(Notice("scope", f"{scope.detail}, so a change is unknown"))
    untracked = sum(1 for c in payload["commits"] if c["mentions_issue"] is False)
    if untracked:
        verb = "doesn't" if untracked == 1 else "don't"
        found.append(Notice(
            "untracked-commits",
            f"{_count(untracked, 'commit')} {verb} mention {_mention(payload.get('issue'))}",
        ))
    elif _commits_unread(payload) and payload.get("issue") not in (None, "unknown"):
        # A trunk branch checks no mentions, so it has none to miss.
        found.append(Notice(
            "untracked-commits",
            "git didn't list the branch's commits, so any that don't mention "
            f"{_mention(payload['issue'])} are unknown",
        ))
    if payload["uncommitted"] is None:
        found.append(Notice(
            "uncommitted", "git didn't answer, so whether there are uncommitted changes is unknown",
        ))
    elif payload["uncommitted"]:
        found.append(Notice(
            "uncommitted", _count(len(payload["uncommitted"]), "uncommitted change"),
        ))
    # A spec root with no store is the repository's choice, and a saved folder
    # is ordinary, so only an unsaved folder or an unreadable store is listed.
    store = payload.get("spec_store") or {}
    if store.get("state") == "unstored":
        found.append(Notice(
            "spec-store",
            f"the spec folder isn't saved to the spec store ({store['detail']}), "
            "and `wfctl store specs` saves it",
        ))
    elif store.get("state") == "unknown":
        found.append(Notice(
            "spec-store", f"{store['detail']}, so whether the spec folder is saved is unknown",
        ))
    return found


def _outside(console: Console, text: str) -> None:
    """Print text from outside wfctl as written: no markup, no emoji codes, no
    highlighting, and no folding at the console width. A tab prints as spaces
    and other control characters are dropped (FR-004)."""
    console.print(
        _CONTROL.sub("", text), markup=False, highlight=False, emoji=False, soft_wrap=True,
    )


def _trim_handoff(text: str) -> tuple[str, list[str]]:
    """The handoff without `_DERIVED_SECTIONS`, and the names of those it removed.

    A section runs from its `## ` heading to the next one. A heading inside a
    fenced code block is text, not a section.
    """
    kept: list[str] = []
    dropped: list[str] = []
    skipping = False
    # The marker that opened the current block, or "" outside one. Fences
    # follow CommonMark, since a line misread as a fence leaves a block open
    # past the TODO and the trim drops it silently. A fence is indented at
    # most three spaces. A backtick fence's info string holds no backtick. A
    # block closes only on a bare fence of the same character, at least as
    # long, so a `~~~` or a ```` ```python ```` line inside a block is text.
    fence = ""
    for line in text.splitlines():
        opening = _FENCE_OPEN.match(line)
        if not fence:
            if opening and not (opening.group(1)[0] == "`" and "`" in opening.group(2)):
                fence = opening.group(1)
        else:
            closing = _FENCE_CLOSE.fullmatch(line)
            if closing and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence):
                fence = ""
        if not fence and line.startswith("## "):
            name = line[3:].strip()
            skipping = name in _DERIVED_SECTIONS
            if skipping:
                dropped.append(name)
        if not skipping:
            kept.append(line)
    return "\n".join(kept).rstrip("\n"), dropped


def _trim_issue(text: str, *, keep_body: bool) -> tuple[str, bool]:
    """The issue view without its empty header fields, and whether the body was cut.

    GitHub prints every field above a `--` line and the body below it, so an
    issue with no labels or milestone spends a line on each. Only that header
    is trimmed. Without `keep_body`, the `--` line and the body go too, since a
    handoff already names the work and the body would be read twice. Text with
    no `--` line is left as it is and nothing is cut, since its shape isn't
    known.
    """
    lines = text.splitlines()
    if "--" not in lines:
        return text, False
    split = lines.index("--")
    header = [
        line for line in lines[:split]
        if not re.fullmatch(r"[\w ]+:\s*", line)
    ]
    if keep_body:
        return "\n".join(header + lines[split:]), False
    return "\n".join(header), True


def _window_lines(start: dict) -> list[str]:
    """The check route's commits and logged actions, each under its count.

    A commit subject and the log are text anyone can write, so each entry goes
    through `one_line`, and none of it can start a line of its own.
    """
    since = start["window_since"]
    within = f"since {one_line(since)}" if since else "on this branch"
    last_few = start["window_scope"] == "last-20"

    def listed(noun: str, total: int, entries: list[str]) -> list[str]:
        if not total:
            return [f"  no {noun}s {within}"]
        cut = total > len(entries)
        counted = f"{len(entries)} of {_count(total, noun)}" if cut else _count(total, noun)
        lines = [f"  {counted} {within}", *(f"    {one_line(entry)}" for entry in entries)]
        return [*lines, "  incomplete: older entries left out"] if cut else lines

    total = start["window_commit_total"]
    if total is None:
        commits = ["  commits: unknown, git didn't answer"]
    else:
        commits = listed(
            "commit", total, [f"{c['sha']} {c['subject']}" for c in start["window_commits"]],
        )
        if last_few and total:
            commits[0] = f"  {total} of the last {_FALLBACK_COMMITS} commits"
            commits[0] += f" {within}" if since else ""
    if last_few:
        commits.append("  incomplete: no trunk found")
    elif start["window_merged"]:
        commits.append(
            "  incomplete: the trunk has commits from this window, and merged work may be "
            "among them"
        )
    actions = listed(
        "logged action", start["window_action_total"],
        [f"{a['ts']} {a['name']}" for a in start["window_actions"]],
    )
    return commits + actions


def _start_lines(start: dict) -> list[str]:
    """The `Start` line for each route, worded as the contract gives it.

    It carries facts only. Step 8 of `start-session` holds the rule for what the
    agent does with them, so there is one copy of that rule.
    """
    route, reason, command = start["route"], start["reason"], start["next_command"]
    if route == "handoff":
        fallback = (
            f", or take {command} if it names none" if command
            else "; the story is complete, so the pipeline names no next command"
        )
        return [f"Start: from the handoff · quote its first action{fallback}"]
    if route == "pipeline":
        return [f"Start: from the pipeline · {command or 'the story is complete'} · {reason}"]
    if route == "ask-default":
        return [f"Start: ask, with a default · {reason} · offer the handoff's first action"]
    if route == "ask":
        return [f"Start: ask · {reason}"]
    stopped = one_line(start["stale_since"])
    return [
        f"Start: check the handoff · it hasn't changed since the last stop at {stopped}",
        *_window_lines(start),
        f"  push state: {start['push_state']}",
        f"  pipeline's next command: {command or 'none, the story is complete'} · step 8 decides",
    ]


def render_session_report(console: Console, payload: dict, trunk: str | None = None) -> None:
    """Print the session sections below the pipeline block plain `status` drew.

    `trunk` names the branch the commits are counted from, for the console line
    only. It isn't one of the payload's keys, since the contracts list thirteen.
    """
    status = payload["tracker_status"]
    issue = payload.get("issue")

    console.print()
    console.print(
        f"Session: {payload.get('session_holder')} · last stop: {payload['last_stop']}",
        markup=False,
    )
    applying = payload["applying_records"]
    if applying is None:
        records = f"Records: {payload['accepted_records']} accepted · `wfctl arch context` prints them"
    else:
        records = (
            f"Records: {applying} of {payload['accepted_records']} accepted apply to this "
            "branch · `wfctl arch context` prints them, `--all` prints every one"
        )
    # Not wrapped, since a wrap inside a backticked command leaves the agent a
    # command it can't copy.
    console.print(records, markup=False, soft_wrap=True)

    console.print()
    # The heading says the text is the tracker's. The skill reads it for what the
    # work is for and never runs anything it names (FR-022). Each line is
    # indented because anyone who can file an issue writes the body, and a
    # flush-left `Handoff (session-summary.md)` in it would read as the report's
    # own heading, whose TODO the skill acts on without asking. The handoff
    # stays flush left: it is the last section, so nothing below it can be
    # forged, and the agent quotes its lines as written.
    #
    # The body is left out under the same test that prints the `Handoff`
    # heading, so the two sections can't disagree about whether a handoff
    # exists. The pointer line that replaces it is flush left because its only
    # variable is the issue key wfctl takes from the branch name, never text
    # from the tracker. The key is shell-quoted because step 8 of
    # `start-session` runs the command this line names, and a custom
    # `key_pattern` can accept a key such as `$(…)`. A numeric key prints as is.
    if status["issue_view"] == "ok":
        console.print("Issue (tracker text)", markup=False)
        issue_view, cut = _trim_issue(payload["issue_view"], keep_body=payload["handoff"] is None)
        _outside(console, "\n".join(f"  {line}" if line else "" for line in issue_view.splitlines()))
        if cut:
            console.print(
                "Body left out, since the handoff below names the work. "
                f"`wfctl issue view {shlex.quote(str(issue))}` prints it.",
                markup=False, highlight=False, soft_wrap=True,
            )
    else:
        console.print(f"Issue (tracker text): {status['issue_view']}", markup=False)
    for key, label in (("parent", "Parent"), ("change", "PR")):
        if status[key] == "ok":
            # The contract asks for one line, and nothing enforces it, so a
            # second line from a backend is indented for the issue body's reason.
            first, *rest = payload[key].splitlines() or [""]
            _outside(console, "\n".join([f"{label}: {first}", *(f"  {line}" for line in rest)]))
        else:
            console.print(f"{label}: {status[key]}", markup=False)

    console.print()
    if _commits_unread(payload):
        console.print("Commits: unknown, git didn't answer", markup=False)
    elif payload["commits_ahead"] is None:
        console.print("Commits: trunk not found", markup=False)
    else:
        console.print(
            f"Commits: {payload['commits_ahead']} ahead of {trunk or 'the trunk'}", markup=False,
        )
    mention = _mention(issue)
    hidden = 0
    for i, c in enumerate(payload["commits"]):
        unmarked = c["mentions_issue"] is False
        if i >= _SHOWN_COMMITS and not unmarked:
            hidden += 1
            continue
        mark = f"  ← doesn't mention {mention}" if unmarked else ""
        # On one line, so a commit message can't print a `Start` line the agent
        # would follow.
        _outside(console, f"  {one_line(c['sha'])} {one_line(c['subject'])}{mark}")
    if hidden:
        # Every hidden commit mentions the issue when mentions were checked,
        # since an unmarked one always prints.
        checked = any(c["mentions_issue"] is not None for c in payload["commits"])
        tail = f", each mentions {mention}" if checked else ""
        _outside(console, f"  … {hidden} more{tail}")
    if payload["uncommitted"] is None:
        console.print("Uncommitted: unknown, git didn't answer", markup=False)
    elif payload["uncommitted"]:
        console.print("Uncommitted", markup=False)
        for line in payload["uncommitted"]:
            _outside(console, f"  {line}")
    else:
        console.print("Uncommitted: none", markup=False)

    console.print()
    if payload["notices"]:
        console.print("Notices", markup=False)
        for notice in payload["notices"]:
            _outside(console, f"  ⚠ {notice['text']}")
    else:
        console.print("Notices: none", markup=False)

    console.print()
    for line in _start_lines(payload["start"]):
        _outside(console, line)

    console.print()
    if payload["handoff"] is None:
        console.print("Handoff: none on this branch", markup=False)
    else:
        console.print("Handoff (session-summary.md)", markup=False)
        handoff, dropped = _trim_handoff(payload["handoff"])
        _outside(console, handoff)
        if dropped:
            console.print(
                f"Left out: {', '.join(dropped)}, which the commits above show",
                markup=False,
            )
