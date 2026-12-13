"""The Claude Code reader: session logs into measurement records.

A port of `docs/architecture/scans/1062-measure.py`, whose docstring explains
the log format: one record per content block, each repeating the message's
usage, and copies of earlier messages in a forked session's file.

Two rules differ from the script. A line counts only when its `gitBranch` is
the measured branch, because a log folder belongs to a directory and a
checkout switches branches. And a turn is measurement overhead only when it
runs a measurement, not when it reads the script that does.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ._records import instant, is_utc

CC_TOKENS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
             "cache_read": "cache_read_input_tokens", "output": "output_tokens"}
REVIEWER = re.compile(r"\b(security|code|plan|testing)\s+(re-)?review(er)?\b|\bre-review\b", re.I)
VERIFY = re.compile(r"\bwfctl\s+(verify|pre-open|arch\s+check)\b|\bpytest\b|\bruff\s+check\b|\bmypy\b")
COMMIT = re.compile(r"\bgit\s+commit\b")
_SCRIPT = r"(?:1062-measure|metrics-extract|extract-\d+|tok\d*)\.py\b"
# Anchored to the start of a command, so `cat` and `grep` on a script don't match.
MEASURE = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*(?:uv\s+run\s+(?:--?\S+\s+)*)?"
    rf"(?:(?:python[\d.]*\s+(?:-\S+\s+)*)?[^\s;&|]*{_SCRIPT}|wfctl\s+measure\b)")
WRITERS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
FINAL_CONTEXT = re.compile(
    r"<task-id>(\w+)</task-id>(?:(?!<task-id>).)*?<subagent_tokens>(\d+)</subagent_tokens>", re.S)
INSTALLED = re.compile(r"Installed from wfctl ([0-9][\w.+-]*) (?:—|\\u2014) ([^\"\\]+)")
_VCS_ORIGIN = re.compile(r"\S+ @ [0-9a-f]{7}")


def _origin_kind(text: str) -> str:
    """The kind of origin `install.describe` printed, never its text.

    A working copy names a path, a VCS install names the repository it came
    from, and an archive names its file, so a record keeps only which shape
    the line had. Text in none of those shapes reads as unreadable.
    """
    if text.startswith("working copy"):
        return "working copy"
    if text.startswith("archive "):
        return "archive"
    if text in ("package index", "origin unreadable"):
        return text
    return "vcs" if _VCS_ORIGIN.fullmatch(text) else "origin unreadable"


NOT_A_PROMPT = ("<local-command-stdout>", "<local-command-caveat>", "<local-command-stderr>",
                "<task-notification>", "<bash-stdout>", "<bash-stderr>")
HOOK_FEEDBACK = "Stop hook feedback"
_CALL_FLAGS = ("verify", "commit", "writes", "measurement")
_RUN_REPORT = re.compile(r"reviews/([^/\s]+)/runs/(\d+)/([a-z]\d+)\.md\b")
# The files a plan or testing review writes. Neither has a run folder, so these
# writes are how a pass is found.
_PASS_FILES = ("plan-review.md", "testing-review.md", "test-plan.md")
_REVIEW_SKILL = re.compile(r"skills/(plan-review|testing-review)/SKILL\.md")


def _folder(projects: Path, path: Path) -> Path:
    return projects / re.sub(r"[^A-Za-z0-9-]", "-", str(path))


def log_folders(projects: Path, worktrees: list[tuple[Path, str | None]],
                branch: str) -> list[tuple[Path, bool]]:
    """The log folders to read, each with whether its path was guessed.

    `worktrees` is every `(path, branch)` pair git lists, the main checkout
    first. A removed worktree's logs stay under the path it had, so when the
    branch has no worktree, the folders a sibling of each would have had are
    read too.
    """
    own = [path for path, checked_out in worktrees if checked_out == branch]
    main = [path for path, _ in worktrees[:1]]
    found = [(_folder(projects, path), False) for path in [*own, *main]]
    if not own:
        found += [(_folder(projects, path.parent / branch), True) for path, _ in worktrees]
    seen: dict[Path, bool] = {}
    for folder, guessed in found:
        if folder.is_dir():
            seen.setdefault(folder, guessed)
    return list(seen.items())


def read_logs(folders: list[tuple[Path, bool]], branch: str) -> tuple[list[dict], dict[str, int]]:
    """The branch's measurement records, and counts of what was left out."""
    reader = _Reader(branch)
    for folder, guessed in folders:
        for main in sorted(folder.glob("*.jsonl")):
            reader.session(folder, main, guessed)
    return reader.records(), dict(reader.skipped)


class _Reader:
    def __init__(self, branch: str) -> None:
        self.branch = branch
        self.calls: dict[str, dict] = {}
        self.files: dict[str, Path] = {}
        self.other: list[dict] = []
        self.slots: dict[tuple[str, str], set[tuple[str, int, str]]] = {}
        self.hosts: Counter[str] = Counter()
        self.skipped: Counter[str] = Counter()

    def session(self, folder: Path, main: Path, guessed: bool) -> None:
        session = main.stem
        # Each main-log line's branch, for records that carry none of their own.
        branches: list[tuple[str, str]] = []
        with self._opening():
            self._log(main, session, None, {}, guessed, branches)
        for sub in sorted((folder / session / "subagents").glob("agent-*.jsonl")):
            meta: dict = {}
            try:
                found = json.loads(sub.with_suffix(".meta.json").read_text(encoding="utf-8"))
                # Only the model and the description are read, and both are kept as text.
                meta = {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}
            except (OSError, ValueError):
                pass
            with self._opening():
                self._log(sub, session, sub.stem[len("agent-"):], meta, guessed, [])
        # By instant, since `.100Z` sorts before `Z` as text.
        branches.sort(key=lambda b: instant(b[0]))
        for record in sorted((folder / session / "subagents" / "model-calls").glob("*.record")):
            with self._opening():
                self._compactions(record, session, branches)

    @contextmanager
    def _opening(self) -> Iterator[None]:
        """Count a log that can't be opened or read, so one file doesn't end the
        collection of all the others."""
        try:
            yield
        except OSError:
            self.skipped["unreadable logs"] += 1

    def _log(self, path: Path, session: str, subagent: str | None, meta: dict,
             guessed: bool, branches: list[tuple[str, str]]) -> None:
        turn = 0
        last_assistant: str | None = None
        # The latest time this log has read, which a switch whose own time can't
        # be read takes instead.
        last_time: str | None = None
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                except ValueError:
                    self.skipped["unreadable lines"] += 1
                    continue
                if not isinstance(entry, dict):
                    self.skipped["unreadable lines"] += 1
                    continue
                # A value of a shape this reader doesn't expect, in any field,
                # makes the line unreadable rather than ending the run.
                try:
                    ts = entry.get("timestamp")
                    # Claude Code writes thousands of lines with neither a time
                    # nor a branch, such as its title and mode lines. A line that
                    # names a branch and has no time is read on, as damage.
                    if not ts and "gitBranch" not in entry:
                        continue
                    on = entry.get("gitBranch")
                    if on != self.branch:
                        # Another branch's line only places this one's records in
                        # time, so its damage isn't counted against this branch.
                        # The switch is kept even when the message, the branch, or
                        # the time can't be read, or a compaction after it would
                        # count for this branch. A switch whose time can't be read
                        # is placed at the last time read before it, so a
                        # compaction between the two counts for no branch.
                        try:
                            ts = _time(ts)
                        except (AttributeError, TypeError, KeyError, ValueError):
                            if last_time is not None:
                                branches.append((last_time, ""))
                            continue
                        last_time = ts
                        branches.append((ts, on if isinstance(on, str) else ""))
                        try:
                            sent = subagent is None and entry.get("type") == "user" and _sender(entry) is not None
                        except (AttributeError, TypeError, KeyError, ValueError):
                            sent = False
                        if on is None and entry.get("type") in ("assistant", "user"):
                            self.skipped["lines without a branch"] += 1
                        turn += sent
                        continue
                    ts = _time(ts)
                    last_time = ts
                    branches.append((ts, on))
                    _check(entry)
                    if entry.get("version"):
                        self.hosts[entry["version"]] += 1
                    self._notices(line, session, ts)
                    if entry.get("type") == "assistant":
                        message = entry.get("message") or {}
                        if not message.get("usage"):
                            continue
                        if message.get("model") == "<synthetic>":
                            self.skipped["synthetic messages"] += 1
                            continue
                        last_assistant = ts
                        self._call(entry, path, session, subagent, meta, turn, guessed)
                    elif entry.get("type") == "user" and subagent is None:
                        if entry.get("isCompactSummary"):
                            self.other.append(_compaction(session, ts, None, None, entry.get("uuid")))
                            continue
                        sender = _sender(entry)
                        if sender is None:
                            continue
                        turn += 1
                        wait = (instant(ts) - instant(last_assistant)).total_seconds() if last_assistant else None
                        self.other.append({"kind": "prompt", "id": entry.get("uuid") or f"{session}/{ts}", "ts": ts, "source": "agent",
                                           "session": session, "sender": sender[0], "origin": sender[1],
                                           "wait_s": wait, "turn": turn})
                except (AttributeError, TypeError, KeyError, ValueError):
                    self.skipped["unreadable lines"] += 1

    def _notices(self, line: str, session: str, ts: str) -> None:
        if "subagent_tokens" in line:
            self.other += [{"kind": "final-context", "id": m.group(1), "ts": ts, "source": "agent",
                            "session": session, "subagent": m.group(1), "tokens": int(m.group(2))}
                           for m in FINAL_CONTEXT.finditer(line)]
        if "Installed from wfctl" in line:
            for m in INSTALLED.finditer(line):
                source = _origin_kind(m.group(2).strip())
                # Claude Code repeats a tool's output, so one install shows
                # several times within a second.
                self.other.append({"kind": "install", "id": f"{session}/{ts[:19]}/{m.group(1)}", "ts": ts,
                                   "source": "agent", "session": session, "version": m.group(1),
                                   "origin": source})

    def _call(self, entry: dict, path: Path, session: str, subagent: str | None, meta: dict,
              turn: int, guessed: bool) -> None:
        message = entry["message"]
        key = message.get("id")
        if not key:
            key = f"uuid:{entry.get('uuid')}"
            self.skipped["records without a message ID"] += 1
        tools: set[str] = set()
        commands: list[str] = []
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tools.add(str(block.get("name")))
                given = block.get("input") or {}
                if block.get("name") == "Bash":
                    commands.append(str(given.get("command", "")))
                self._reviewing(str(block.get("name")), given, entry, session, subagent)
        usage = message.get("usage") or {}
        call = {
            "kind": "call", "id": key, "ts": entry["timestamp"], "source": "agent", "session": session,
            "role": "subagent" if subagent else "coordinator", "subagent": subagent,
            "turn": None if subagent else turn,
            "model": message.get("model"), "requested": meta.get("model"),
            "review": bool(subagent and REVIEWER.search(str(meta.get("description") or ""))),
            "verify": any(VERIFY.search(c) for c in commands),
            "commit": any(COMMIT.search(c) for c in commands),
            "writes": bool(tools & WRITERS),
            "measurement": any(MEASURE.search(c) for c in commands),
            "folder": "inferred" if guessed else "recorded",
            **{name: usage.get(field) or 0 for name, field in CC_TOKENS.items()},
        }
        prior = self.calls.get(key)
        if prior is None:
            self.calls[key], self.files[key] = call, path
        elif self.files[key] == path:
            self.skipped["repeated records of one message"] += 1
            for flag in _CALL_FLAGS:
                prior[flag] = prior[flag] or call[flag]
            prior.update({name: call[name] for name in CC_TOKENS})
        else:
            # A forked session's copy. The earliest record stays the source.
            self.skipped["copies in another session file"] += 1
            if call["ts"] < prior["ts"]:
                self.calls[key], self.files[key] = call, path

    def _reviewing(self, tool: str, given: dict, entry: dict, session: str,
                   subagent: str | None) -> None:
        """What a tool call shows about a review: the slot a report was written
        for, a plan or testing review's write, or a review skill that was read.

        Only the slot, the file's name, and the skill's name are kept, never the
        path or the command they came from.
        """
        text = str(given.get("command", "")) if tool == "Bash" else str(given.get("file_path", ""))
        writing = tool in WRITERS or (tool == "Bash" and ">" in text)
        who = f"{session}/{subagent or ''}"
        ts = entry["timestamp"]
        if subagent:
            for found in _RUN_REPORT.finditer(text if writing else ""):
                self.slots.setdefault((session, subagent), set()).add(
                    (found.group(1), int(found.group(2)), found.group(3)))
            skill = _REVIEW_SKILL.search(text) if not writing else None
            if skill:
                self.other.append({"kind": "skill-read", "id": f"{who}/{skill.group(1)}", "ts": ts,
                                   "source": "agent", "session": session, "subagent": subagent,
                                   "name": skill.group(1)})
        for name in _PASS_FILES:
            if tool in WRITERS:
                wrote = text == name or text.endswith("/" + name)
            else:
                wrote = tool == "Bash" and re.search(rf">\s*\S*/{re.escape(name)}\b", text) is not None
            if wrote:
                self.other.append({"kind": "report-write", "id": f"{entry.get('uuid') or who}/{name}/{ts}", "ts": ts,
                                   "source": "agent", "session": session, "subagent": subagent,
                                   "name": name})

    def _compactions(self, record: Path, session: str, branches: list[tuple[str, str]]) -> None:
        with record.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        raise TypeError
                    # Most lines of a record aren't compactions, so a line
                    # without an attachment is skipped, not counted.
                    attachment = entry.get("attachment") or {}
                    usage = (attachment.get("came") or {}).get("usage")
                    ts = entry.get("timestamp")
                    if not (usage and ts and attachment.get("source") == "compact"):
                        continue
                    _time(ts)
                    _counts(usage)
                    _text((attachment.get("sent") or {}).get("model"))
                    # This record names no branch, so it takes the session's at its time.
                    before = [on for at, on in branches if instant(at) <= instant(ts)]
                    if before and before[-1] == self.branch:
                        self.other.append(_compaction(
                            session, ts, (attachment.get("sent") or {}).get("model"), usage))
                except (AttributeError, TypeError, ValueError):
                    self.skipped["unreadable lines"] += 1

    def records(self) -> list[dict]:
        for call in self.calls.values():
            # A subagent that wrote two slots' reports can't be told apart.
            linked = self.slots.get((call["session"], call["subagent"]), set())
            if len(linked) == 1:
                call["group"], call["run"], call["slot"] = next(iter(linked))
        measuring = {(c["session"], c["turn"]) for c in self.calls.values()
                     if c["measurement"] and c["turn"] is not None}
        for call in self.calls.values():
            if (call["session"], call["turn"]) in measuring:
                call["measurement"] = True
        hosts = [{"kind": "host", "id": version, "ts": None, "source": "agent", "version": version,
                  "records": count} for version, count in sorted(self.hosts.items())]
        # A fork's log repeats the history. The copy read first is kept, as
        # for a call, so a prompt stays in the session its turn's calls are in.
        other: dict[tuple[str, str], dict] = {}
        for record in self.other:
            kept = other.setdefault((record["kind"], record["id"]), record)
            if record["kind"] == "final-context" and instant(record["ts"]) > instant(kept["ts"]):
                other[record["kind"], record["id"]] = record
            # A copied compaction is matched to the recorded one in any session
            # that holds it, so which file is read first doesn't matter.
            elif record["kind"] == "compaction" and record["session"] != kept["session"]:
                kept["sessions"] = sorted({*kept.get("sessions", [kept["session"]]), record["session"]})
        return [*self.calls.values(), *other.values(), *hosts]


_ENTRY_ID = re.compile(r"[\w.:-]{1,64}")


def _id(value: object) -> None:
    """An ID or version is stored and published, so it can't be free text."""
    if value is not None and not (isinstance(value, str) and _ENTRY_ID.fullmatch(value)):
        raise TypeError("not an ID")


def _check(entry: dict) -> None:
    """Raise AttributeError, TypeError or ValueError for a line of this branch
    with a value of the wrong type.

    The line is checked before anything is taken from it, so a line counted as
    unreadable adds no record. Each value checked here is stored, and the
    records file keeps every record, so one of the wrong type would break the
    summary of this collection and every later one.
    """
    _time(entry["timestamp"])
    _text(entry.get("gitBranch"))
    _id(entry.get("version") or None)
    _id(entry.get("uuid"))
    message = entry.get("message") or {}
    if entry.get("type") == "user":
        _sender(entry)
    if entry.get("type") != "assistant":
        return
    _id(message.get("id"))
    _text(message.get("model"))
    _counts(message.get("usage") or {})
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            if not isinstance(block.get("input") or {}, dict):
                raise TypeError("not a tool input")


def _time(ts: object) -> str:
    if is_utc(ts) and isinstance(ts, str):
        return ts
    raise TypeError("not a UTC time")


def _text(value: object) -> None:
    if value is not None and not isinstance(value, str):
        raise TypeError("not text")


def _counts(usage: dict) -> None:
    for field in CC_TOKENS.values():
        value = usage.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise TypeError("not a count")


def _compaction(session: str, ts: str, model: str | None, usage: dict | None,
                entry_id: str | None = None) -> dict:
    return {"kind": "compaction", "id": entry_id or f"{session}/{ts}", "ts": ts, "source": "agent",
            "session": session, "recorded": usage is not None, "model": model,
            **{name: None if usage is None else usage.get(field) or 0
               for name, field in CC_TOKENS.items()}}


def _sender(entry: dict) -> tuple[str, str] | None:
    """Who sent a user record that starts a turn, and whether the agent said so."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
            return None
        content = " ".join(x.get("text", "") for x in content
                           if isinstance(x, dict) and x.get("type") == "text")
    text = (content if isinstance(content, str) else "").lstrip()
    if entry.get("isCompactSummary"):
        return None
    if entry.get("isMeta"):
        return ("hook", "inferred") if text.startswith(HOOK_FEEDBACK) else None
    origin = entry.get("origin")
    if isinstance(origin, dict):
        if origin.get("kind") == "human":
            return "person", "recorded"
        # An unattended session is one prompt and then a notice per background
        # command. Without a turn per notice, one measuring run at the end
        # would mark every call of the session as measuring.
        if origin.get("kind") == "task-notification":
            return "task", "recorded"
        return ("agent", "recorded") if "body" in origin else None
    if not text or text.startswith(NOT_A_PROMPT):
        return None
    return "person", "inferred"
