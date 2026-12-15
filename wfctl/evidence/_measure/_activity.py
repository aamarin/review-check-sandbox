"""Each delivery call's pipeline position and activity, from the records alone.

The activity comes from the first evidence rule that applies, in the order
`docs/architecture/call-activity-from-evidence.md` gives, and carries how it
was known: `recorded` when a record names the call, `inferred` when the rule
reads it from timing or a flag, and `unattributed` with a reason when nothing
does. The rules live here rather than in the summary so one rule's change
touches one function (`docs/architecture/design/1180-activity-evidence-ladder.md`).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

from ._records import instant

RULES = "classify 3"
PLANNING_STEPS = {"brainstorm", "specify", "clarify", "plan", "plan-review", "tasks",
                  "test-planning", "analyze", "decompose"}
SIGN_OFFS = {"review-sign-off", "review-first-sign-off", "review-agent-sign-off", "sign-off"}
_OWN_POSITIONS = {"review", "pre-open", "complete"}


class Label(NamedTuple):
    position: str
    activity: str
    basis: str
    reason: str | None


@dataclass
class _Window:
    start: datetime
    end: datetime | None
    # Coordinator sessions with calls inside, each as (first, last).
    spans: dict[str, tuple[datetime, datetime]] = field(default_factory=dict)
    never_completed: bool = False
    correction: bool = False
    # A pass that states no finding counts, so nobody can tell a fix from
    # planning inside its window.
    unknown: bool = False

    # Sessions that only measured, whose calls overlap nobody's work.
    measuring: frozenset[str] = frozenset()

    def holds(self, at: datetime) -> bool:
        return self.start <= at and (self.end is None or at < self.end)

    def alone(self, session: str) -> bool:
        """No other session's span overlaps this one's. Spans that touch at one
        second don't, since a restart can log its first call in the second the
        old session ended."""
        first, last = self.spans[session]
        return not any(o_first < last and first < o_last
                       for other, (o_first, o_last) in self.spans.items()
                       if other != session and other not in self.measuring)


def _at(record: dict) -> datetime:
    return instant(record["ts"])


def position(step: str | None) -> str:
    if step is None:
        return "unknown"
    if step in PLANNING_STEPS:
        return "planning"
    return step if step in _OWN_POSITIONS else "implementation"


def attribute(by_kind: dict[str, list[dict]]) -> dict[str, Label]:
    """Every call's label. Reads the records and changes none of them."""
    calls = sorted(by_kind.get("call", []), key=lambda c: (_at(c), c["id"]))
    events = sorted((e for e in by_kind.get("event", []) if e.get("ts")), key=_at)
    runs = [r for r in by_kind.get("review-run", []) if r.get("started")]
    coordinators = [c for c in calls if c["role"] == "coordinator"]

    steps = [(_at(e), e["step"]) for e in events
             if e["event"] in ("start", "resume") and e.get("step")]
    began = [instant(r["started"]) for r in runs]
    began += [_at(e) for e in events if e["event"] == "review-start"]
    review_began = min(began) if began else None
    done = [instant(r["completed"]) for r in runs if r.get("completed")]
    first_review_done = min(done) if done else None

    run_windows = _run_windows(runs, events)
    correction_windows = _correction_windows(by_kind, events) + _pass_windows(by_kind, events)
    measuring = _measuring_only(calls)
    for window in (*run_windows, *correction_windows):
        window.measuring = measuring
        for c in coordinators:
            at = _at(c)
            if window.holds(at):
                first, last = window.spans.get(c["session"], (at, at))
                window.spans[c["session"]] = (min(first, at), max(last, at))
    fixes = _fix_calls([c for c in coordinators if c["session"] not in measuring], by_kind.get("commit", []), [at for at, _ in steps])
    writers = {(p.get("session"), p.get("writer")) for p in by_kind.get("review-pass", [])
               if p.get("writer")}

    first_calls: dict[tuple, datetime] = {}
    for c in calls:
        first_calls.setdefault((c["session"], c.get("subagent")), _at(c))

    labels: dict[str, Label] = {}
    # Coordinators first, since rule 9 reads a coordinator's label, and a
    # subagent can log in its coordinator's millisecond.
    for c in sorted(calls, key=lambda c: c["role"] != "coordinator"):
        at = _at(c)
        here = position(next((s for t, s in reversed(steps) if t <= at), None))
        if c["role"] == "coordinator":
            found = (_verification(c) or _fix(c, fixes) or _run_window(c, at, run_windows)
                     or _unless_reopened(_correction_window(c, at, correction_windows),
                                         _task_counts(at, events, first_review_done))
                     or _position(here, at, review_began))
        else:
            found = (_report_link(c) or _pass_writer(c, writers) or _description(c)
                     or _verification(c)
                     or _coordinator(c, first_calls[(c["session"], c.get("subagent"))],
                                     coordinators, labels))
        labels[c["id"]] = Label(here, *found)
    return labels


def _measuring_only(calls: list[dict]) -> frozenset[str]:
    """The sessions that ran `wfctl measure` and never wrote, committed, or
    verified. Their other calls, such as reading the report, carry no flag."""
    ran = {c["session"] for c in calls if c.get("measurement")}
    worked = {c["session"] for c in calls
              if not c.get("measurement") and any(c.get(k) for k in ("writes", "commit", "verify"))}
    return frozenset(ran - worked)


_Found = tuple[str, str, "str | None"]


def _unattributed(reason: str) -> _Found:
    return ("unattributed", "unattributed", reason)


def _report_link(c: dict) -> _Found | None:
    """Rule 1. The reader linked the subagent to one run's report slot."""
    return ("review", "recorded", None) if c.get("slot") is not None else None


def _pass_writer(c: dict, writers: set[tuple]) -> _Found | None:
    """Rule 2. The subagent wrote a plan or testing review pass."""
    return ("review", "recorded", None) if (c["session"], c.get("subagent")) in writers else None


def _description(c: dict) -> _Found | None:
    """Rule 3. The subagent's description names a review."""
    return ("review", "inferred", None) if c.get("review") else None


def _verification(c: dict) -> _Found | None:
    """Rule 4. The call ran a verification command, which counts an attempt."""
    return ("verification", "inferred", None) if c.get("verify") else None


def _fix(c: dict, fixes: set[str]) -> _Found | None:
    """Rule 5. The call made the one commit carrying a `Corrects` trailer."""
    return ("correction", "inferred", None) if c["id"] in fixes else None


def _run_window(c: dict, at: datetime, windows: list[_Window]) -> _Found | None:
    """Rule 6. Between a run's start and its completion."""
    holding = [w for w in windows if w.holds(at)]
    if not holding:
        return None
    if all(w.never_completed for w in holding):
        return _unattributed("run-never-completed")
    window = next(w for w in holding if not w.never_completed)
    return ("review", "inferred", None) if window.alone(c["session"]) else _unattributed(
        "concurrent-sessions")


def _correction_window(c: dict, at: datetime, windows: list[_Window]) -> _Found | None:
    """Rule 7. After a completed run that found something or was followed by a
    fix, or after a plan review pass that found something."""
    holding = [w for w in windows if w.correction and w.holds(at)]
    if not holding:
        if any(w.unknown and w.holds(at) for w in windows):
            return _unattributed("pass-findings-not-recorded")
        return None
    if any(w.alone(c["session"]) for w in holding):
        return ("correction", "inferred", None)
    return _unattributed("concurrent-sessions")


def _unless_reopened(window: _Found | None, reopening: _Found | None) -> _Found | None:
    """Rules 7 and 8 together. A run or pass that found something doesn't make
    all later work correction, so when `implement` also reopened with a task
    left, the records support neither label."""
    if window and reopening and window[0] == "correction":
        return _unattributed("conflicting-evidence")
    return window or reopening


def _task_counts(at: datetime, events: list[dict],
                 first_review_done: datetime | None) -> _Found | None:
    """Rule 8. `implement` reopened after a completed review with a task left
    to do. A later review start or sign-off makes the counts stale. It never
    overrides a verification, a fix commit, or a review."""
    if first_review_done is None:
        return None
    for e in reversed(events):
        when = _at(e)
        if when > at:
            continue
        if e["event"] == "review-start" or e["event"] in SIGN_OFFS:
            return None
        if e["event"] in ("start", "resume") and e.get("step"):
            left = e.get("tasks_incomplete")
            reopening = e["step"] == "implement" and when >= first_review_done
            if reopening and type(left) is int and left > 0:
                return ("implementation", "inferred", None)
            return None
    return None


def _position(here: str, at: datetime, review_began: datetime | None) -> _Found:
    """Rule 10. The pipeline position, the last evidence there is."""
    if here == "unknown":
        return _unattributed("no-step-event")
    if review_began is not None and at >= review_began:
        return _unattributed("no-evidence-after-review")
    if here in _OWN_POSITIONS:
        return _unattributed("no-activity-evidence")
    return (here, "inferred", None)


def _coordinator(c: dict, started: datetime, coordinators: list[dict],
                 labels: dict[str, Label]) -> _Found:
    """Rule 9. A subagent does what its coordinator was doing when it started,
    so every call takes the label at the subagent's first call."""
    before = [o for o in coordinators if o["session"] == c["session"] and _at(o) <= started]
    if not before:
        return _unattributed("no-step-event")
    found = labels[before[-1]["id"]]
    return (found.activity, found.basis, found.reason)


def _run_windows(runs: list[dict], events: list[dict]) -> list[_Window]:
    """A run that never completed ends at the next run start in its group, a
    sign-off, or a step event, so it doesn't swallow every later call."""
    windows = []
    for r in runs:
        start = instant(r["started"])
        if r.get("completed"):
            windows.append(_Window(start, instant(r["completed"])))
            continue
        closers = [instant(o["started"]) for o in runs
                   if o["group"] == r["group"] and instant(o["started"]) > start]
        closers += [_at(e) for e in events if _at(e) > start and (
            e["event"] in SIGN_OFFS or e["event"] in ("start", "resume"))]
        windows.append(_Window(start, min(closers, default=None), never_completed=True))
    return windows


def _correction_windows(by_kind: dict[str, list[dict]], events: list[dict]) -> list[_Window]:
    """After each completed run, up to the next `review-start`, a sign-off, or
    the pipeline moving to `pre-open` or `complete`."""
    found: dict[tuple, int] = defaultdict(int)
    for r in by_kind.get("review-report", []):
        found[(r["group"], r["run"])] += sum((r.get("severities") or {}).values())
    corrects = [instant(c["ts"]) for c in by_kind.get("commit", []) if c.get("corrects")]
    windows = []
    for r in by_kind.get("review-run", []):
        if not r.get("completed"):
            continue
        start = instant(r["completed"])
        closers = [_at(e) for e in events if _at(e) > start and (
            e["event"] == "review-start" or e["event"] in SIGN_OFFS
            or (e["event"] in ("start", "resume") and e.get("step") in ("pre-open", "complete")))]
        window = _Window(start, min(closers, default=None))
        window.correction = (found[(r["group"], r["run"])] > 0
                             or any(window.holds(t) for t in corrects))
        windows.append(window)
    return windows


def _pass_windows(by_kind: dict[str, list[dict]], events: list[dict]) -> list[_Window]:
    """After each finished plan or testing pass made at a planning step, up to
    the next finished pass, a `review-start`, a sign-off, or the pipeline
    moving to another step. A window starts at the pass's time, which for a
    testing pass is the reviewer's first write.

    A plan pass states its finding counts, so its window is correction when
    they sum to more than zero. A testing pass states none, so its window
    marks the calls in it as unknown rather than guessing either way. A
    `start` for the step the pass ran in is a session restart, and the fix
    goes on across it.

    A pass made at `implement` opens no window. The design passes run the
    testing review there and go on to code with no step event, so nothing
    would end the window before the first review, and the build would read
    as unknown.
    """
    passes = sorted((p for p in by_kind.get("review-pass", [])
                     if p.get("recorded") and p.get("ts")), key=_at)
    windows = []
    for p in passes:
        start = _at(p)
        here = next((e.get("step") for e in reversed(events)
                     if e["event"] in ("start", "resume") and _at(e) <= start), None)
        if position(here) != "planning":
            continue
        closers = [_at(o) for o in passes if _at(o) > start]
        closers += [_at(e) for e in events if _at(e) > start and (
            e["event"] == "review-start" or e["event"] in SIGN_OFFS
            or (e["event"] in ("start", "resume") and e.get("step") != here))]
        window = _Window(start, min(closers, default=None))
        severities = p.get("severities")
        window.correction = severities is not None and sum(severities.values()) > 0
        window.unknown = severities is None
        windows.append(window)
    return windows


def _fix_calls(coordinators: list[dict], commits: list[dict], steps: list[datetime]) -> set[str]:
    """Committing calls matched to exactly one `Corrects` commit, by time to
    the second: at or after the call, and no later than the first sign the
    session moved on. That's its next call or the next step event, whichever
    comes first, and for a session's last call also the next coordinator call
    of any session, since a restarted session goes on under a new one.

    A commit two calls both match goes to neither. That covers two calls of
    one session in the same second, since a commit's time has no fraction.
    """
    by_session: dict[str, list[dict]] = defaultdict(list)
    for c in coordinators:
        by_session[c["session"]].append(c)
    matches: dict[str, list[dict]] = {}
    for found in by_session.values():
        for c, following in zip(found, [*found[1:], None]):
            if not c.get("commit"):
                continue
            low = _at(c).replace(microsecond=0)
            high = _moved_on(c, following, coordinators, steps)
            matches[c["id"]] = [m for m in commits if m.get("corrects")
                                and low <= _at(m) and (high is None or _at(m) <= high)]
    claimed: dict[str, int] = defaultdict(int)
    for found in matches.values():
        for m in found:
            claimed[m["id"]] += 1
    return {cid for cid, found in matches.items()
            if len(found) == 1 and claimed[found[0]["id"]] == 1}


def _moved_on(c: dict, following: dict | None, coordinators: list[dict],
              steps: list[datetime]) -> datetime | None:
    at = _at(c)
    later = [s for s in steps if s > at]
    if following:
        later.append(_at(following))
    else:
        later += [_at(o) for o in coordinators if _at(o) > at]
    return min(later, default=None)
