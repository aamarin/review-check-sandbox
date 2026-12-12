"""What wfctl itself knows about a branch, read into records: the event log,
the review records, git, and the install manifest.

Each record keeps only the fields listed here. The records are published with
the specs, so a command line, a path, or a reason someone typed never enters
one.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

from wfctl.core import load_manifest
from wfctl.tracker import read_text

_EVENT_FIELDS = ("step", "group", "run", "head", "sha", "exit", "duration", "auto_approve", "continued")


def event_records(events: list[dict]) -> list[dict]:
    records = []
    for event in events:
        ts, name = event.get("ts"), event.get("event")
        if not isinstance(ts, str) or not isinstance(name, str):
            continue
        kept = {field: event[field] for field in _EVENT_FIELDS
                if isinstance(event.get(field), (str, int, float, bool))}
        if name == "verify" and isinstance(event.get("kind"), str):
            kept["verify_kind"] = event["kind"]
        if name == "session-restart-send":
            kept["restart"] = event.get("text") == "/clear"
        digest = hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()[:8]
        records.append({"kind": "event", "id": f"{ts}/{name}/{digest}", "ts": ts, "source": "wfctl",
                        "event": name, **kept})
    return records


def commit_records(repo_root: Path, branch: str, trunk: str | None) -> list[dict]:
    """The branch's own commits, or none when neither it nor `origin/` has a ref.

    Following first parents rather than only excluding the trunk keeps the
    commits countable after the branch's PR merges.
    """
    for ref in (branch, f"origin/{branch}"):
        if _git(repo_root, "rev-parse", "--verify", "--quiet", ref) is None:
            continue
        exclude = [f"^{trunk}"] if trunk and _git(
            repo_root, "merge-base", "--is-ancestor", ref, trunk) is None else []
        listed = _git(repo_root, "log", "--first-parent", "--no-merges", "--format=%H %cI", ref,
                      *exclude) or ""
        return [{"kind": "commit", "id": sha, "ts": ts, "source": "git", "sha": sha}
                for sha, ts in (line.split() for line in listed.splitlines())]
    return []


def extraction_record(repo_root: Path, worktree: Path | None, *, branch: str, cutoff: str,
                      extractor: str, trunk_ref: str | None) -> dict:
    """What was installed and checked out when this collection read its sources."""
    manifest = load_manifest(worktree) if worktree else {}
    layers = {
        layer: {name: entry.get(name) for name in ("wfctl_version", "content_hash", "installed_at")}
        for layer, entry in manifest.items() if isinstance(entry, dict) and entry.get("content_hash")
    }
    config = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{trunk_ref}:wfctl.json") if trunk_ref else None
    return {"kind": "extraction", "id": cutoff, "ts": cutoff, "source": "wfctl", "cutoff": cutoff,
            "branch": branch, "head": _git(repo_root, "rev-parse", "--verify", "--quiet", branch),
            "extractor": extractor, "layers": layers, "trunk_config": config}


def pr_records(repo_root: Path, branch: str, seen: str) -> list[dict]:
    """The branch's open PR, when the tracker names one.

    Only the number is kept, since a title is text someone typed. No open PR
    adds nothing, which is not the same as no PR having been opened.
    """
    text, _code = read_text(repo_root, "changes", "branch", {"branch": branch})
    found = re.match(r"#(\d+)\b", text or "")
    if not found:
        return []
    number = int(found.group(1))
    return [{"kind": "event", "id": f"pr/{number}", "ts": seen, "source": "tracker",
             "event": "pr-open", "number": number}]


def _git(repo_root: Path, *args: str) -> str | None:
    """git's output, or None when it failed."""
    result = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def run_records(agent_dir: Path) -> list[dict]:
    return []


def scan_sections(text: str) -> list[dict]:
    return [{}, {}]


def pass_records(records: list[dict], sections: list[dict]) -> list[dict]:
    return []
