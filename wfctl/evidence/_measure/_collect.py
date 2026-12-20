"""One collection: read every source, merge into the records, write the files."""
from __future__ import annotations

import hashlib
import json
import os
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
    unattributed_state_dir,
    write_atomic,
)

from .._events import read_events
from .._folders import review_folders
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
    # The name becomes a folder under the spec root, so one git wouldn't
    # accept, such as `../x`, could write outside it. `--branch` would expand
    # `@{-1}` to another branch, so the name is checked as a full ref instead,
    # and the names `git branch` refuses that this check lets through are
    # refused by hand.
    if branch in ("HEAD", "@") or branch.startswith("-") or subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{branch}"], capture_output=True).returncode:
        raise ValueError(f"'{branch}' isn't a branch name git accepts")
    recovered = _enrollment.recovery_record(*recover) if recover else None
    history = history or _enrollment.label_history(repo_root, branch)
    folder = measurement_folder(repo_root, branch)
    path = folder / RECORDS_FILE
    stored = _records.read_records(path)
    cutoff = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    worktrees = _worktrees(repo_root)
    own = next((where for where, on in worktrees if on == branch), None)
    logged, skipped = _claude.read_logs(_claude.log_folders(_projects(), worktrees, branch), branch)
    trunk = trunk_branch(repo_root)
    state, old = resolve_agent_dir(repo_root, branch), unattributed_state_dir()
    folders = review_folders(repo_root, branch, state)
    found = [
        *logged,
        *_sources.event_records(
            _sources.branch_events(read_events(state), read_events(old) if old else [], branch)),
        *_sources.run_records(folders),
        *_sources.finding_records(folders, feature_dir(branch, repo_root)),
        *_sources.section_records(_scan_text(branch, repo_root)),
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
    # The PR is stamped with the run that first saw it, so a later run doesn't
    # move it past the end of the interval it opened in.
    found = [{**r, "ts": stored.by_id[(r["kind"], r["id"])]["ts"]}
             if r["id"].startswith("pr/") and (r["kind"], r["id"]) in stored.by_id else r for r in found]
    records = _records.merge(stored, found, skipped)
    # The open interval is for a branch that has never been labelled, as the
    # contract says, so a label added after a run by hand ends it.
    if any(r["source"] == "label" for r in enrolled):
        records.by_id.pop(("enrollment", "recovery/None"), None)
    # Passes are derived from records that are kept, so they are rebuilt
    # rather than kept, and a pass an older rule inferred is not published.
    for key in [k for k in records.by_id if k[0] == "review-pass"]:
        del records.by_id[key]
    sections = [r for (kind, _), r in records.by_id.items() if kind == "scan-section"]
    # Built from the merged records, so a pass whose log is gone still shows.
    records = _records.merge(records, _sources.pass_records(
        list(records.by_id.values()), sections,
        config_at=lambda ts: _sources.trunk_config_at(repo_root, trunk, ts)))

    folder.mkdir(parents=True, exist_ok=True)
    _records.write_records(path, records)
    summary = summarize(
        records, records_sha=hashlib.sha256(path.read_bytes()).hexdigest(),
        mixed=_sources.may_be_anothers(records.by_id.values(), state, old, branch))
    write_atomic(folder / SUMMARY_FILE, json.dumps(summary, indent=1, sort_keys=True) + "\n")
    write_atomic(folder / REPORT_FILE, render(summary))
    warnings = records.warnings()
    if history.intervals is None:
        warnings.append(f"couldn't read #{history.issue}'s label history; using the intervals already stored")
    return Collected(folder, summary, warnings)


def _scan_text(branch: str, repo_root: Path) -> str:
    scan = feature_dir(branch, repo_root) / "scans" / "plan-review.md"
    try:
        # Opening a pipe waits for a writer and raises nothing.
        return scan.read_text(encoding="utf-8", errors="replace") if scan.is_file() else ""
    except OSError:
        # The sections already stored are kept, so their passes survive.
        return ""


def _projects() -> Path:
    """Where Claude Code keeps its transcripts, which `CLAUDE_CONFIG_DIR` moves."""
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(config) if config else Path.home() / ".claude") / "projects"


def measurement_folder(repo_root: Path, branch: str) -> Path:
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
