"""One collection: read every source, merge into the records, write the files."""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from wfctl.core import (
    feature_dir,
    is_own_spec_dir,
    resolve_agent_dir,
    trunk_branch,
    write_atomic,
)

from .._events import read_events
from . import _claude, _enrollment, _records, _sources
from ._render import render
from ._summary import summarize

RECORDS_FILE = "measurement-records.jsonl"
SUMMARY_FILE = "measurement.json"
REPORT_FILE = "measurement.md"


@dataclass
class Collected:
    folder: Path
    summary: dict
    warnings: list[str]


def collect_if_enrolled(repo_root: Path, branch: str) -> str | None:
    """Collect when the issue carries the `measure` label now, and return the
    warning to print, if any.

    It runs inside other commands, so it never raises: a measurement that fails
    must not change what `review check`, `end`, or `pre-open` report.
    """
    try:
        history = _enrollment.label_history(repo_root, branch)
        if history.intervals is None:
            return f"measurement skipped: couldn't read #{history.issue}'s label history"
        if history.on:
            collect(repo_root, branch, history)
    except Exception as e:
        return f"measurement skipped: {e}"
    return None


def collect(repo_root: Path, branch: str, history: _enrollment.History | None = None,
            recover: tuple[str, str] | None = None) -> Collected:
    """Read what's available now and rewrite the branch's three files.

    `history` is the label history a caller has already read. `recover` adds
    the range a user chose, and raises ValueError before anything is written
    when the range isn't one.
    """
    recovered = _enrollment.recovery_record(*recover) if recover else None
    history = history or _enrollment.label_history(repo_root, branch)
    folder = _folder(repo_root, branch)
    path = folder / RECORDS_FILE
    stored = _records.read_records(path)
    cutoff = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    worktrees = _worktrees(repo_root)
    own = next((where for where, on in worktrees if on == branch), None)
    logged, skipped = _claude.read_logs(
        _claude.log_folders(Path.home() / ".claude" / "projects", worktrees, branch), branch)
    trunk = trunk_branch(repo_root)
    state = resolve_agent_dir(repo_root, branch)
    found = [
        *logged,
        *_sources.event_records(read_events(state)),
        *_sources.run_records(state),
        *_sources.commit_records(repo_root, branch, trunk),
        *_sources.pr_records(repo_root, branch, cutoff),
        _sources.extraction_record(repo_root, own, branch=branch, cutoff=cutoff,
                                   extractor=f"wfctl {version('wfctl')}", trunk_ref=trunk),
    ]
    found += history.records()
    # A run by hand on a branch that was never labelled reads all of it. A
    # recovering run reads only its range, and the next plain run reads the rest.
    enrolled = [*(r for (kind, _), r in stored.by_id.items() if kind == "enrollment"), *history.records()]
    if recovered:
        found.append(recovered)
    elif not any(r["source"] == "label" for r in enrolled):
        found.append({"kind": "enrollment", "id": "recovery/None", "ts": None, "source": "recovery",
                      "start": None, "end": None})
    records = _records.merge(stored, found, skipped)
    scan = feature_dir(branch, repo_root) / "scans" / "plan-review.md"
    sections = (_sources.scan_sections(scan.read_text(encoding="utf-8", errors="replace"))
                if scan.is_file() else [])
    # Built from the merged records, so a pass whose log is gone still shows.
    records = _records.merge(records, _sources.pass_records(
        list(records.by_id.values()), sections,
        config_at=lambda ts: _sources.trunk_config_at(repo_root, trunk, ts)))

    folder.mkdir(parents=True, exist_ok=True)
    _records.write_records(path, records)
    summary = summarize(records, records_sha=hashlib.sha256(path.read_bytes()).hexdigest())
    write_atomic(folder / SUMMARY_FILE, json.dumps(summary, indent=1, sort_keys=True) + "\n")
    write_atomic(folder / REPORT_FILE, render(summary))
    warnings = records.warnings()
    if history.intervals is None:
        warnings.append(f"couldn't read #{history.issue}'s label history; using the intervals already stored")
    return Collected(folder, summary, warnings)


def _folder(repo_root: Path, branch: str) -> Path:
    """The branch's spec folder, or its own subfolder of an epic's."""
    found = feature_dir(branch, repo_root)
    if is_own_spec_dir(found, branch, repo_root):
        return found
    return found / "measurements" / branch


def _worktrees(repo_root: Path) -> list[tuple[Path, str | None]]:
    """Every worktree git lists and the branch it holds, the main checkout first."""
    listed = subprocess.run(["git", "-C", str(repo_root), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True).stdout
    found: list[tuple[Path, str | None]] = []
    for line in listed.splitlines():
        if line.startswith("worktree "):
            found.append((Path(line.removeprefix("worktree ")), None))
        elif line.startswith("branch ") and found:
            found[-1] = (found[-1][0], line.removeprefix("branch refs/heads/"))
    return found
