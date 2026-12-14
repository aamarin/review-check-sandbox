"""The records file, and the values computed from it.

The records file may be the only copy of a measurement, since agent logs get
deleted. So a collection merges into it and drops nothing it read: a record no
source returns stays, a line that can't be parsed stays as written, and a file
of a newer format is refused rather than rewritten. The review passes and the
open interval are worked out from the other records, so the collection rebuilds
them instead.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from wfctl.core import write_atomic

FORMAT = "measure-records 2"
SCHEMA = 1


class UnknownFormat(Exception):
    """A records file or summary written by a version this wfctl can't read."""


@dataclass
class Records:
    by_id: dict[tuple[str, str], dict] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    damaged: list[str] = field(default_factory=list)

    def warnings(self) -> list[str]:
        if not self.damaged:
            return []
        count = len(self.damaged)
        if count == 1:
            return ["1 records line couldn't be read; it's kept, and totals are partial"]
        return [f"{count} records lines couldn't be read; they're kept, and totals are partial"]


def usage_gap(records: Records) -> tuple[str, str | None]:
    """How far to trust the usage figures, and why.

    Read from what's stored, so a gap stays after the log that caused it is
    deleted.
    """
    if not any(kind == "call" for kind, _ in records.by_id):
        return "unavailable", "no-log-of-branch"
    if records.damaged:
        return "partial", "damaged-records"
    if records.skipped.get("unreadable logs"):
        return "partial", "unreadable-logs"
    if records.skipped.get("unreadable lines"):
        return "partial", "unreadable-lines"
    if records.skipped.get("lines without a branch"):
        return "partial", "lines-without-branch"
    return "measured", None


def in_intervals(ts: str, intervals: list[tuple[str | None, str | None]]) -> bool:
    """Whether a time falls in any interval. A null bound is unbounded."""
    at = instant(ts)
    return any((start is None or instant(start) <= at) and (end is None or at <= instant(end))
               for start, end in intervals)


# Every field a record stores a time in. The readers check each time's shape
# before storing it, but the summary parses these fields again from the file,
# so a line edited by hand is checked here too and kept as damaged.
_TIMES = ("ts", "started", "completed", "start", "end", "cutoff")


# The kinds wfctl stores without a time. Every other kind is looked up or
# ordered by it.
_UNTIMED = ("enrollment", "host", "review-run", "review-report")


def read_records(path: Path) -> Records:
    """The records file's content. A missing file holds no records."""
    records = Records()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return records
    if not lines:
        return records
    header = _object(lines[0])
    if header is None or header.get("format") != FORMAT:
        found = header.get("format") if header else "no header"
        raise UnknownFormat(f"{path.name} is in {found}, not {FORMAT}")
    records.skipped = dict(header.get("skipped") or {})
    for line in lines[1:]:
        if not line.strip():
            continue
        record = _object(line)
        if (record is None or not isinstance(record.get("kind"), str) or not isinstance(record.get("id"), str)
                or any(record.get(name) is not None and not is_utc(record[name]) for name in _TIMES)
                or (record.get("ts") is None and record["kind"] not in _UNTIMED)
                or (record["kind"] == "host" and not _count(record.get("records")))
                or (record["kind"] == "compaction" and not _sessions(record.get("sessions")))):
            records.damaged.append(line)
        else:
            records.by_id[(record["kind"], record["id"])] = record
    return records


def merge(stored: Records, new: Iterable[dict], skipped: dict[str, int] | None = None) -> Records:
    """`stored` with each new record added, or laid over the one of its identity.

    A field the new read lacks keeps its stored value. Sources disappear one
    file at a time, so a later read of a call can have the log and have lost
    the file that named the requested model.
    """
    new = list(new)
    # A table that parses is the whole truth for its run: an entry re-recorded
    # without a field must not keep the old one. A table that doesn't parse
    # says nothing, so what was read before stays.
    reread = {(r["group"], r["run"]) for r in new
              if r["kind"] == "finding-table" and r["availability"] != "unavailable"}
    by_id = {key: r for key, r in stored.by_id.items()
             if not (key[0] == "finding" and (r["group"], r["run"]) in reread)}
    # The largest count any read found, so a gap outlives its source.
    counts = dict(stored.skipped)
    for name, count in (skipped or {}).items():
        counts[name] = max(count, counts.get(name, 0))
    for record in new:
        key = (record["kind"], record["id"])
        if record["kind"] in ("finding-table", "finding"):
            by_id[key] = record
            continue
        known = {name: v for name, v in record.items() if v is not None}
        old = by_id.get(key)
        if old is None or _better_evidence(old, record):
            by_id[key] = {**record, **(old or {}), **known}
        else:
            by_id[key] = {**record, **{name: v for name, v in old.items() if v is not None}}
        if old and key[0] == "call":
            # Usage only grows while a message streams, so whichever copy
            # holds the larger count read it later, whatever its session.
            for name in ("input", "cache_write", "cache_read", "output"):
                counts_read = [r[name] for r in (old, record) if _count(r.get(name))]
                if counts_read:
                    by_id[key][name] = max(counts_read)
        if old and key[0] == "host":
            # A host's line count drops only when one of its logs is deleted.
            by_id[key]["records"] = max(old["records"], record["records"])
        if old and key[0] == "compaction":
            # Each fork that holds a copy, so one whose log is deleted still matches.
            held = {s for r in (old, record) for s in r.get("sessions") or [r.get("session")] if s}
            if len(held) > 1:
                by_id[key]["sessions"] = sorted(held)
    # Events stored before #1180 kept the `end` status line, and their log can
    # be gone, so each merge trims what's stored rather than waiting for a re-read.
    for key, record in by_id.items():
        if key[0] == "event":
            # A NaN stored before the collector dropped it is kept by the
            # merge above, since the re-read lacks the field.
            record = by_id[key] = finite(record)
        if key[0] == "event" and "step" in record:
            trimmed = {name: v for name, v in record.items() if name != "step"}
            if step_name(record["step"]):
                trimmed["step"] = step_name(record["step"])
            by_id[key] = trimmed
    return Records(by_id, counts, list(stored.damaged))


def _better_evidence(old: dict, new: dict) -> bool:
    """Whether a new read of a stored record may replace its values.

    A forked session's log starts with a copy of the history, and a copy is
    still read after the log it came from is deleted. So a record from another
    session replaces the stored one only on the rule the log reader uses
    between two copies: the earliest copy of an event is where it happened,
    and the latest final context of a subagent is its size. A reread of the
    same session's log, or of a source with no session, always replaces it,
    since a message collected while it was still being written has its final
    usage in the next read. An event's only source is the event log, so a
    re-read of one always replaces it.
    """
    if new["kind"] == "event":
        return True
    if old.get("session") == new.get("session") or not (old.get("ts") and new.get("ts")):
        return True
    if new["kind"] == "final-context":
        return instant(new["ts"]) > instant(old["ts"])
    return instant(new["ts"]) < instant(old["ts"])


def write_records(path: Path, records: Records) -> None:
    header = {"format": FORMAT, "skipped": records.skipped}
    ordered = sorted(records.by_id.values(), key=lambda r: (r["kind"], r.get("ts") or "", r["id"]))
    lines = [json.dumps(row, sort_keys=True) for row in [header, *ordered]] + records.damaged
    write_atomic(path, "".join(line + "\n" for line in lines))


def read_summary(path: Path) -> dict:
    """`measurement.json`, refusing a schema number this wfctl doesn't know."""
    summary = _object(path.read_text(encoding="utf-8", errors="replace"))
    if summary is None or summary.get("schema") != SCHEMA:
        found = f"schema {summary.get('schema')}" if summary else "not a summary"
        raise UnknownFormat(f"{path.name} is {found}; this wfctl reads schema {SCHEMA}")
    return summary


def value(amount: float | None, unit: str, source: str, *, availability: str = "measured",
          attribution: str = "recorded", reason: str | None = None) -> dict:
    """One measured figure, with where it came from and how far to trust it."""
    result = {"value": amount, "unit": unit, "source": source,
              "availability": availability, "attribution": attribution}
    if reason:
        result["reason"] = reason
    return result


def unavailable(unit: str, source: str, reason: str) -> dict:
    return value(None, unit, source, availability="unavailable", reason=reason)


def total(parts: list[dict], unit: str, source: str) -> dict:
    """The sum of the parts, `partial` when any part has a gap."""
    known = [p["value"] for p in parts if p["value"] is not None]
    if parts and not known:
        return unavailable(unit, source, parts[0].get("reason") or "not-recorded")
    attribution = next((a for a in ("inferred", "stated") if any(p["attribution"] == a for p in parts)),
                       "recorded")
    gap = any(p["availability"] in ("unavailable", "partial") for p in parts)
    availability = "partial" if gap else "measured"
    return value(sum(known), unit, source, availability=availability, attribution=attribution)


def instant(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# The one shape every source wfctl reads writes: Claude Code to the
# millisecond, git to the second.
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z", re.ASCII)


def finite(fields: dict) -> dict:
    """`fields` without a float that isn't finite. JSON parses NaN and
    Infinity, which a strict reader of the summary refuses."""
    return {key: v for key, v in fields.items()
            if not (isinstance(v, float) and not math.isfinite(v))}


_STEP = re.compile(r"[a-z][a-z0-9-]*(\.[a-z0-9-]+)?", re.ASCII)


def step_name(raw: object) -> str | None:
    """The step a raw `step` field names, or None.

    The `end` event's step is the status line, such as "implement 27/27 done
    — run `wfctl verify --light`", and the records must never hold a command.
    """
    if not isinstance(raw, str):
        return None
    first = raw.split(maxsplit=1)[0] if raw.strip() else ""
    return first if _STEP.fullmatch(first) else None


def is_utc(ts: object) -> bool:
    """Whether a time can be stored: UTC, in the one shape every source wfctl
    reads writes. Most times are compared as text, and the records file keeps
    every record it is given, so a time in any other shape that Python still
    reads would sort out of place: another offset, the basic form
    `20261210T010200Z`, a time with no seconds, or a comma before the fraction.
    Within one second, a time with a fraction still sorts before one without,
    so where a Claude Code time meets a wfctl or git one, such as a call's
    stage or a compaction's branch, times are compared as instants, and Python
    drops every fractional digit past the sixth, so a finer time can't be
    ordered either."""
    if not isinstance(ts, str) or not _UTC.fullmatch(ts):
        return False
    try:
        instant(ts)
    except ValueError:
        return False
    return True


def _count(value: object) -> bool:
    """Whether a stored line count can be compared with a new one, since a
    collection keeps the larger of the two."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _sessions(value: object) -> bool:
    """Whether a compaction's stored sessions can be merged with a new read's."""
    return value is None or isinstance(value, list) and all(isinstance(s, str) for s in value)


def _object(line: str) -> dict | None:
    try:
        parsed = json.loads(line)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
