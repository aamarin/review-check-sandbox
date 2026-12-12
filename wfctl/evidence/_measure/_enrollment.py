"""When a branch's issue carried the `measure` label.

Measurement is opt-in, and it covers the time the label was on, so the tracker's
label history gives each interval its start and end. A run the user starts
measures with or without it.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from wfctl import tracker
from wfctl.core import extract_issue_key

LABEL = "measure"


@dataclass(frozen=True)
class History:
    """The label's intervals, oldest first.

    `intervals` is None when the history couldn't be read. `issue` is None when
    there is nothing to read: a repository with no tracker, or a branch that
    names no issue.
    """

    issue: str | None
    intervals: list[tuple[str, str | None]] | None

    @property
    def on(self) -> bool:
        """Whether the label is on the issue now."""
        return self.intervals is not None and bool(self.intervals) and self.intervals[-1][1] is None

    def records(self) -> list[dict]:
        return [{"kind": "enrollment", "id": f"label/{start}", "ts": start, "source": "label",
                 "start": start, "end": end} for start, end in self.intervals or []]


def label_history(repo_root: Path, branch: str) -> History:
    issue = extract_issue_key(branch, tracker.load_key_pattern(repo_root))
    if issue == "unknown":
        return History(None, [])
    code, out, _ = tracker.run_verb(repo_root, "verbs", "label-events", {"id": issue, "label": LABEL})
    if code == "no-tracker":
        return History(None, [])
    if code != "ok":
        return History(issue, None)
    return History(issue, _intervals(out or ""))


def _intervals(lines: str) -> list[tuple[str, str | None]]:
    found: list[tuple[str, str | None]] = []
    start = None
    for line in lines.splitlines():
        event, _, ts = line.strip().partition("\t")
        if event == "labeled" and start is None:
            start = ts
        elif event == "unlabeled" and start is not None:
            found.append((start, ts))
            start = None
    if start is not None:
        found.append((start, None))
    return found
