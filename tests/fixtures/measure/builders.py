"""Builders for the inputs `wfctl measure` reads.

The #1114 and #1115 logs are gone, so these write the record shapes the #1062
script reads (`docs/architecture/scans/1062-measure.py`), with no message text
worth keeping and no real path.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

BRANCH = "7-measured"
MODEL = "claude-opus-5-5"


def log_folder(projects: Path, worktree: Path) -> Path:
    """The folder Claude Code keeps a worktree's session logs in."""
    return projects / re.sub(r"[^A-Za-z0-9-]", "-", str(worktree))


def _entry(kind: str, ts: str, branch: str | None, **fields: object) -> dict:
    entry: dict = {"type": kind, "timestamp": ts, "version": "2.1.341", **fields}
    if branch is not None:
        entry["gitBranch"] = branch
    return entry


def prompt(ts: str, *, branch: str | None = BRANCH, text: str = "go on") -> dict:
    return _entry("user", ts, branch, uuid=f"p-{ts}", origin={"kind": "human"},
                  message={"role": "user", "content": text})


def task_notice(ts: str, *, branch: str | None = BRANCH) -> dict:
    """The notice Claude Code sends when a background command finishes."""
    return _entry("user", ts, branch, uuid=f"t-{ts}",
                  origin={"kind": "task-notification", "producer": "session-task"},
                  message={"role": "user", "content": "<task-notification>done</task-notification>"})


def call(ts: str, message_id: str, *, branch: str | None = BRANCH, model: str = MODEL,
         tokens: tuple[int, int, int, int] = (1, 2, 3, 4), commands: tuple[str, ...] = (),
         tool: str | None = None, writes: str | None = None, reads: str | None = None) -> dict:
    """One assistant record. `tokens` is input, cache write, cache read, output."""
    content: list[dict] = [
        {"type": "tool_use", "name": "Bash", "input": {"command": c}} for c in commands
    ]
    if tool:
        content.append({"type": "tool_use", "name": tool, "input": {}})
    if reads:
        content.append({"type": "tool_use", "name": "Read", "input": {"file_path": reads}})
    if writes:
        content.append({"type": "tool_use", "name": "Write", "input": {"file_path": writes}})
    usage = dict(zip(("input_tokens", "cache_creation_input_tokens",
                      "cache_read_input_tokens", "output_tokens"), tokens))
    return _entry("assistant", ts, branch, uuid=f"u-{message_id}",
                  message={"id": message_id, "model": model, "usage": usage, "content": content})


def compact_summary(ts: str, *, branch: str | None = BRANCH) -> dict:
    return _entry("user", ts, branch, uuid=f"c-{ts}", isCompactSummary=True,
                  message={"role": "user", "content": "summary"})


def write_log(path: Path, entries: list[dict], *, damaged: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e) for e in entries] + ["{not json"] * damaged
    path.write_text("".join(line + "\n" for line in lines))
    return path


def write_session(folder: Path, session: str, entries: list[dict], *, damaged: int = 0) -> Path:
    return write_log(folder / f"{session}.jsonl", entries, damaged=damaged)


def write_subagent(folder: Path, session: str, agent_id: str, entries: list[dict], *,
                   description: str = "", model: str | None = None) -> Path:
    path = folder / session / "subagents" / f"agent-{agent_id}.jsonl"
    write_log(path, entries)
    # Claude Code always writes the session's own log beside its subagents'.
    (folder / f"{session}.jsonl").touch()
    meta: dict = {"description": description, "toolUseId": f"tool-{agent_id}"}
    meta.update({"model": model} if model else {"modelNotNamed": True})
    path.with_suffix(".meta.json").write_text(json.dumps(meta))
    return path


def write_events(state_dir: Path, events: list[dict]) -> Path:
    """Each event is `BRANCH`'s own unless it names another branch."""
    state_dir.mkdir(parents=True, exist_ok=True)
    return write_log(state_dir / "events.jsonl", [{"branch": BRANCH, **e} for e in events])


def write_run(state_dir: Path, group: str, run: int, *, reports: dict[str, str] | None = None,
              **fields: object) -> Path:
    """A review run folder with its `run.json` and one report per reviewer."""
    folder = state_dir / "reviews" / group / "runs" / f"{run:03d}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps({"group": group, "run": run, **fields}))
    for slot, text in (reports or {}).items():
        (folder / f"{slot}.md").write_text(text)
    return folder
