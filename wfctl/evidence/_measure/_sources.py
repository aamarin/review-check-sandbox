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
from collections.abc import Callable
from pathlib import Path

from wfctl._review import REASONS, verdict_at_end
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


_SEVERITY_LINE = re.compile(
    r"^[\s*_`#>|\-\[(.\d)]*(?:Severity[\s*_`]*[:|][\s*_`]*(\w+)|(BLOCKER|MAJOR|MINOR)\b)", re.I)
_SECTION = re.compile(r"^## Review (\S+)\s*$", re.M)
# A section's `Open` line, such as "BLOCKER 2 · MAJOR 5 · MINOR 0 · Fixed since ...".
_OPEN_COUNT = re.compile(r"\b(BLOCKER|MAJOR|MINOR)\s+(\d+)\b")


def run_records(agent_dir: Path) -> list[dict]:
    """Each review run and each of its reports, from the run folders.

    Nothing is written back: a run folder is the review's own record.
    """
    records: list[dict] = []
    for path in sorted(agent_dir.glob("reviews/*/runs/*/run.json")):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(run, dict) or not isinstance(run.get("run"), int):
            continue
        group, number = str(run.get("group")), run["run"]
        started = _text_of(run, "started_at")
        reviewers = [{"id": str(r.get("id")), "model": str(r.get("model"))}
                     for r in run.get("reviewers") or [] if isinstance(r, dict)]
        from_fixes = run.get("from_fixes")
        records.append({
            "kind": "review-run", "id": f"{group}/{number}", "ts": started, "source": "review",
            "group": group, "run": number, "head": _text_of(run, "head"), "base": _text_of(run, "base"),
            "commits": [str(c) for c in run.get("commits") or []],
            "started": started, "completed": _text_of(run, "completed_at"),
            "reason": _text_of(run, "reason"),
            "from_fixes": from_fixes if isinstance(from_fixes, int) and from_fixes >= 0 else None,
            "method": run.get("method") if isinstance(run.get("method"), dict) else None,
            "reviewers": reviewers,
        })
        for reviewer in reviewers:
            try:
                text = (path.parent / f"{reviewer['id']}.md").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            counts: dict[str, int] = {}
            for line in text.splitlines():
                found = _SEVERITY_LINE.match(line)
                if found:
                    severity = (found.group(1) or found.group(2)).lower()
                    counts[severity] = counts.get(severity, 0) + 1
            records.append({
                "kind": "review-report", "id": f"{group}/{number}/{reviewer['id']}", "ts": started,
                "source": "review", "group": group, "run": number, "slot": reviewer["id"],
                "relayed": text.startswith("Relayed: "), "verdict": verdict_at_end(text),
                "severities": counts,
            })
    return records


def scan_sections(text: str) -> list[dict]:
    """One entry per `## Review <timestamp>` section of a plan review scan."""
    heads = list(_SECTION.finditer(text))
    sections = []
    for head, end in zip(heads, [*(h.start() for h in heads[1:]), len(text)]):
        lines = dict(re.findall(r"^- ([A-Z][\w ]*?):[ \t]*(.*)$", text[head.end():end], re.M))
        reason, fixes = lines.get("Reason", "").strip(), lines.get("From fixes", "").strip()
        verdict = lines.get("Verdict", "").split()
        sections.append({
            "ts": head.group(1),
            "verdict": verdict[0] if verdict else None,
            "reason": reason if reason in REASONS else None,
            "from_fixes": int(fixes) if fixes.isdigit() else None,
            # The line is typed text, and a pass is only ever compared with
            # the one before it, so a digest is all the record needs.
            "inputs": _digest(lines.get("Reviewed", "").strip()),
            "severities": {severity.lower(): int(count) for severity, count in
                           _OPEN_COUNT.findall(lines.get("Open", ""))} or None,
        })
    return sections


def _digest(text: str) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest()[:16] if text else None


def pass_records(records: list[dict], sections: list[dict], *,
                 config_at: Callable[[str], str | None] = lambda ts: None) -> list[dict]:
    """The plan and testing review passes, finished and interrupted.

    A plan pass is a section of the scan, which takes the last write of
    `plan-review.md` before it. A testing pass is a write of
    `testing-review.md`, finished when the same writer then wrote
    `test-plan.md`. Every other reviewer is an interrupted pass.
    """
    writes = sorted((r for r in records if r["kind"] == "report-write"), key=lambda r: r["ts"])
    passes: list[dict] = []
    seen: set[str] = set()

    def add(kind: str, ts: str, session: str | None, writer: str | None, recorded: bool,
            section: dict | None = None) -> None:
        identity = f"{kind}/{session}/{writer}" if writer else f"{kind}/{ts}"
        if identity in seen:
            identity = f"{identity}/{ts}"
        seen.add(identity)
        found = section or {}
        passes.append({
            "kind": "review-pass", "id": identity, "ts": ts, "source": "agent", "type": kind,
            "session": session, "writer": writer, "recorded": recorded, "attribution": "inferred",
            "verdict": found.get("verdict"), "reason": found.get("reason"),
            "from_fixes": found.get("from_fixes"), "inputs": found.get("inputs"),
            "severities": found.get("severities"),
            "method": _method_at(records, ts, config_at),
        })

    plan = [w for w in writes if w["name"] == "plan-review.md"]
    taken: set[tuple] = set()
    previous = ""
    for section in sorted(sections, key=lambda s: s["ts"]):
        # A section's timestamp has no seconds, so a write in its minute counts.
        minute = section["ts"][:16]
        inside = [w for w in plan if previous < w["ts"][:16] <= minute]
        previous = minute
        if not inside:
            add("plan", section["ts"], None, None, True, section)
            continue
        write = inside[-1]
        taken.add((write["session"], write["subagent"]))
        add("plan", write["ts"], write["session"], write["subagent"], True, section)
    for write in {(w["session"], w["subagent"]): w for w in plan}.values():
        if (write["session"], write["subagent"]) not in taken:
            add("plan", write["ts"], write["session"], write["subagent"], False)

    open_pass: dict[tuple, dict] = {}
    for write in writes:
        who = (write["session"], write["subagent"])
        if write["name"] == "testing-review.md":
            open_pass.setdefault(who, write)
        elif write["name"] == "test-plan.md" and who in open_pass:
            first = open_pass.pop(who)
            add("testing", first["ts"], *who, True)
    for who, first in open_pass.items():
        add("testing", first["ts"], *who, False)

    reported = {(w["session"], w["subagent"]) for w in writes if w["name"] != "test-plan.md"}
    reported |= {(r["session"], r["subagent"]) for r in records
                 if r["kind"] == "call" and r.get("slot")}
    for read in records:
        if read["kind"] == "skill-read" and (read["session"], read["subagent"]) not in reported:
            add(read["name"].split("-")[0], read["ts"], read["session"], read["subagent"], False)
    return passes


def _method_at(records: list[dict], ts: str, config_at: Callable[[str], str | None]) -> dict:
    """The method as it stood at `ts`: the latest install or collection before it."""
    before = sorted((r for r in records if r["kind"] in ("extraction", "install") and r["ts"] <= ts),
                    key=lambda r: r["ts"])
    wfctl_version = bundle = None
    for record in before:
        if record["kind"] == "install":
            wfctl_version = record["version"]
            continue
        wfctl_version = str(record["extractor"]).removeprefix("wfctl ")
        bundle = ((record.get("layers") or {}).get("base") or {}).get("content_hash")
    return {"wfctl": wfctl_version, "bundle": bundle, "trunk_config": config_at(ts)}


def _text_of(record: dict, name: str) -> str | None:
    found = record.get(name)
    return found if isinstance(found, str) else None


def trunk_config_at(repo_root: Path, trunk_ref: str | None, ts: str) -> str | None:
    """The blob of the trunk's `wfctl.json` as of its last commit before `ts`."""
    if not trunk_ref:
        return None
    commit = _git(repo_root, "rev-list", "-1", f"--before={ts}", trunk_ref)
    return _git(repo_root, "rev-parse", "--verify", "--quiet", f"{commit}:wfctl.json") if commit else None
