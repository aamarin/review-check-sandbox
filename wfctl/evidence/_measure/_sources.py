"""What wfctl itself knows about a branch, read into records: the event log,
the review records, git, and the install manifest."""
from __future__ import annotations


def event_records(events: list[dict]) -> list[dict]:
    return []
