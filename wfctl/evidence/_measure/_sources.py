"""What wfctl itself knows about a branch, read into records: the event log,
the review records, git, and the install manifest.

Each record keeps only the fields listed here. The records are published with
the specs, so a command line or a path never enters one. The only typed reason
they keep is the one given to `wfctl review authorize`, since it says why the
branch needed more review.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from wfctl._review import REASONS, REVIEWER_ID, verdict_at_end
from wfctl.core import load_manifest
from wfctl.tracker import read_text

from .._events import read_events
from .._folders import FINDINGS_FILE, ReviewFolders, report_name
from .._findings import (
    DISPOSITIONS, FORMAT, ID, KINDS, RULE, SEVERITIES, SHA, VULNERABILITIES, WITHHELD, finding_lines,
)
from .._rounds import GROUPS, REVIEWS, ROUND_ID, round_files, round_problem
from ._records import finite, instant, is_utc, step_name

_EVENT_FIELDS = ("step", "group", "run", "head", "sha", "exit", "duration", "auto_approve", "continued",
                 "layer", "wfctl_version", "content_hash", "source_kind", "source_commit",
                 "inconclusive", "dirty")

# Read later than the rest, so they stay out of an event's ID. With them in it, a
# verify stored without one would get a second record when it's read again.
_OUTSIDE_ID = ("inconclusive", "dirty")

# Kept for `review-authorize` only. Another event's reason can hold a path or a
# command, such as what a host said when it refused a push.
_AUTHORIZATION_FIELDS = ("issue", "authorization", "delivery", "added", "approved", "reason")


def branch_events(own: list[dict], old: list[dict], branch: str) -> list[dict]:
    """The events that count toward `branch`.

    `own` is the log in the branch's folder, and all of it counts, including any
    event written under the name the branch had before a rename. `old` is the log
    every branch shared under an older wfctl, so only an event naming `branch`
    counts. Nothing shows whose an unnamed one is, so it's left out.
    """
    return [*own, *(e for e in old if e.get("branch") == branch)]


def may_be_anothers(records: Iterable[dict], own: Path, old: Path | None, branch: str) -> bool:
    """Whether `records` holds an event or a review run from the `old` shared
    folder that nothing ties to `branch`.

    An older wfctl measured that folder, and a measurement keeps every record it
    read. A record that's also in the branch's `own` folder is the branch's.
    Every branch has a `code/1`, so a run matches on its head and start time too.
    """
    if old is None:
        return False

    def identity(record: dict) -> tuple:
        return (record["kind"], record["id"], record.get("head"), record.get("started"))

    def runs(folder: Path) -> list[dict]:
        return [r for r in run_records(ReviewFolders(folder, folder)) if r["kind"] == "review-run"]

    events = read_events(old)
    ours = [*event_records(branch_events(read_events(own), events, branch)), *runs(own)]
    others = [*event_records([e for e in events if e.get("branch") != branch]), *runs(old)]
    doubtful = {identity(r) for r in others} - {identity(r) for r in ours}
    return any(identity(r) in doubtful for r in records if r["kind"] in ("event", "review-run"))


def event_records(events: list[dict]) -> list[dict]:
    records = []
    for event in events:
        ts, name = event.get("ts"), event.get("event")
        if not is_utc(ts) or not isinstance(name, str):
            continue
        fields = _EVENT_FIELDS + (_AUTHORIZATION_FIELDS if name == "review-authorize" else ())
        kept = {field: event[field] for field in fields
                if isinstance(event.get(field), (str, int, float, bool))}
        if name == "verify" and isinstance(event.get("kind"), str):
            kept["verify_kind"] = event["kind"]
        if name == "session-restart-send":
            kept["restart"] = event.get("text") == "/clear" and event.get("exit") == 0
        # The ID hashes the fields kept before #1180, so a stored event and its
        # re-read stay one record. The fields below are kept outside the hash.
        named = {field: value for field, value in kept.items() if field not in _OUTSIDE_ID}
        digest = hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()[:8]
        kept = finite(kept)
        kept.pop("step", None)
        if step_name(event.get("step")):
            kept["step"] = step_name(event.get("step"))
        if name == "verify" and _number(event.get("seconds")):
            kept["seconds"] = event["seconds"]
        for count in ("tasks_total", "tasks_incomplete"):
            if type(event.get(count)) is int and event[count] >= 0:
                kept[count] = event[count]
        records.append({"kind": "event", "id": f"{ts}/{name}/{digest}", "ts": ts, "source": "wfctl",
                        "event": name, **kept})
    return records


def _number(found: object) -> bool:
    """A duration: a finite count of seconds, since JSON parses NaN and a
    strict reader of the summary would refuse it."""
    return (isinstance(found, (int, float)) and not isinstance(found, bool)
            and (isinstance(found, int) or math.isfinite(found)) and found >= 0)


def commit_records(repo_root: Path, branch: str, trunk: str | None) -> list[dict]:
    """The branch's own commits, or none when neither it nor `origin/` has a ref,
    or no trunk is known. With nothing to exclude, the whole history would be
    stored as the branch's work, and the records file never drops it.

    Following first parents rather than only excluding the trunk keeps the
    commits countable after the branch's PR merges.
    """
    found = _branch_ref(repo_root, branch)
    if found is None or not trunk:
        return []
    ref, _ = found
    # git parses the trailers, so a body that quotes `Corrects:` doesn't count.
    # The value is a rule's name and is reduced to whether one is there.
    # `unfold` keeps a folded value on its commit's line, and the unit
    # separator keeps it apart from the parents.
    # NUL ends each commit, since a trailer can hold any other line break.
    listed = _git(repo_root, "log", "--first-parent", "-z",
                  "--format=%H %ct %P%x1f%(trailers:key=Corrects,valueonly,unfold,separator=%x2C)", ref,
                  *_trunk_before(repo_root, ref, trunk)) or ""
    commits: list[dict] = []
    # Oldest first. A merge isn't a commit of the branch's own, so it isn't a
    # record, but it is on the chain of first parents measure walks to tell
    # whether a verify's commit holds a fix. Each merge is listed, in order, on
    # the commit it was made on top of.
    for line in reversed([x for x in listed.split("\0") if x]):
        head, _, corrects = line.partition("\x1f")
        sha, at, *parents = head.split()
        if len(parents) > 1:
            if commits:
                commits[-1].setdefault("merges", []).append(sha)
            continue
        record = {"kind": "commit", "id": sha, "ts": _utc_seconds(int(at)), "source": "git", "sha": sha,
                  "corrects": bool(corrects.strip())}
        commits.append({**record, "parent": parents[0]} if parents else record)
    return commits[::-1]


def _branch_ref(repo_root: Path, branch: str) -> tuple[str, str] | None:
    """The branch's full ref and its commit, local before `origin/`, or None.

    Named in full, since git reads a bare name as a tag or a commit before a
    branch, so a tag named like the branch would be measured in its place.
    `show-ref` rather than `rev-parse`, which reads a missing `refs/heads/<b>`
    as a tag named `refs/heads/<b>`.
    """
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        sha = _git(repo_root, "show-ref", "--verify", "--hash", ref)
        if sha:
            return ref, sha
    return None


def _trunk_before(repo_root: Path, ref: str, trunk: str) -> list[str]:
    """The exclusion that leaves only the branch's own commits.

    While the branch is unmerged that is the trunk. Once the trunk holds the
    branch, excluding it would leave nothing, so the exclusion is the first
    parent of the commit that merged it: the oldest trunk commit on the path
    from the branch to the trunk. A branch the trunk took by fast-forward has
    no such commit, and its commits can't be told from the trunk's, so none count.
    """
    if _git(repo_root, "merge-base", "--is-ancestor", ref, trunk) is None:
        return [f"^{trunk}"]
    path = (_git(repo_root, "rev-list", "--first-parent", "--ancestry-path", f"{ref}..{trunk}") or "").split()
    return [f"^{path[-1]}^1"] if path else [f"^{ref}"]


def _utc_seconds(at: int) -> str:
    # Git's `%cI` keeps the committer's offset, and every other time in the
    # records is UTC, so they are compared as text.
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extraction_record(repo_root: Path, worktree: Path | None, *, branch: str, cutoff: str,
                      extractor: str, trunk_ref: str | None) -> dict:
    """What was installed and checked out when this collection read its sources."""
    manifest = load_manifest(worktree) if worktree else {}
    layers = {
        layer: {name: entry.get(name) for name in ("wfctl_version", "content_hash", "installed_at")}
        for layer, entry in manifest.items() if isinstance(entry, dict) and entry.get("content_hash")
    }
    config = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{trunk_ref}:wfctl.json") if trunk_ref else None
    found = _branch_ref(repo_root, branch)
    return {"kind": "extraction", "id": cutoff, "ts": cutoff, "source": "wfctl", "cutoff": cutoff,
            "branch": branch, "head": found[1] if found else None,
            "extractor": extractor, "layers": layers, "trunk_config": config}


def pr_records(repo_root: Path, branch: str, seen: str) -> list[dict]:
    """The branch's open PR, when the tracker names one.

    Only the number is kept, since a title is text someone typed. No open PR
    adds nothing, which is not the same as no PR having been opened.
    """
    text, _code = read_text(repo_root, "changes", "branch", {"branch": branch})
    # A merged or closed PR's line starts with that word, so it doesn't match.
    found = re.match(r"#(\d+)\b", text or "")
    if not found:
        return []
    number = int(found.group(1))
    return [{"kind": "event", "id": f"pr/{number}", "ts": seen, "source": "tracker",
             "event": "pr-open", "number": number}]


def _git(repo_root: Path, *args: str) -> str | None:
    """git's output, or None when it failed."""
    result = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, encoding="utf-8",
                            errors="replace")
    return result.stdout.strip() if result.returncode == 0 else None


_SECTION = re.compile(r"^## Review (\S+)\s*$", re.M)
# A heading that isn't a time is no section wfctl wrote, though it still ends
# the one before it.
_SECTION_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?Z")
_VERDICTS = ("satisfied", "unsatisfied", "inconclusive")
# A section's `Open` line, such as "BLOCKER 2 · MAJOR 5 · MINOR 0 · Fixed since ...".
_OPEN_COUNT = re.compile(r"\b(BLOCKER|MAJOR|MINOR)\s+(\d{1,6})\b")


def run_records(folders: ReviewFolders) -> list[dict]:
    """Each review run and each of its reports, from the run folders.

    Nothing is written back: a run folder is the review's own record.
    """
    records: list[dict] = []
    for folder_group, folder_number in folders.recorded_runs():
        try:
            run = json.loads(folders.run_file(folder_group, folder_number).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(run, dict) or not isinstance(run.get("run"), int):
            continue
        group, number = str(run.get("group")), run["run"]
        started = _utc_of(run, "started_at")
        reviewers = [{"id": str(r.get("id")), "model": str(r.get("model"))}
                     for r in run.get("reviewers") or [] if isinstance(r, dict)]
        from_fixes = run.get("from_fixes")
        records.append({
            "kind": "review-run", "id": f"{group}/{number}", "ts": started, "source": "review",
            "group": group, "run": number, "head": _text_of(run, "head"), "base": _text_of(run, "base"),
            "commits": [str(c) for c in run.get("commits") or []],
            "started": started, "completed": _utc_of(run, "completed_at"),
            "reason": run.get("reason") if run.get("reason") in REASONS else None,
            "from_fixes": from_fixes if isinstance(from_fixes, int) and from_fixes >= 0 else None,
            "method": run.get("method") if isinstance(run.get("method"), dict) else None,
            "reviewers": reviewers,
        })
        for reviewer in reviewers:
            report = folders.find(folder_group, folder_number, report_name(reviewer["id"]))
            if report is None:
                continue
            try:
                text = report.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            counts = dict(Counter(finding_lines(text)))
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
        if not _SECTION_TIME.fullmatch(head.group(1)):
            continue
        lines = dict(re.findall(r"^- ([A-Z][\w ]*?):[ \t]*(.*)$", text[head.end():end], re.M))
        reason, fixes = lines.get("Reason", "").strip(), lines.get("From fixes", "").strip()
        verdict = lines.get("Verdict", "").split()
        at = head.group(1)
        # plan-review heads a section to the minute, and every stored time
        # carries its seconds.
        at = at if len(at) > len("2026-12-10T01:05Z") else f"{at[:-1]}:00Z"
        # The heading pattern checks only the digits' shape, and the pass's
        # method is looked up by parsing this time, so February 30 is skipped.
        if not is_utc(at):
            continue
        sections.append({
            "ts": at,
            "verdict": verdict[0] if verdict and verdict[0] in _VERDICTS else None,
            "reason": reason if reason in REASONS else None,
            "from_fixes": int(fixes) if fixes.isdecimal() and len(fixes) <= 6 else None,
            # The line is typed text, and a pass is only ever compared with
            # the one before it, so a digest is all the record needs.
            "inputs": _digest(lines.get("Reviewed", "").strip()),
            "severities": {severity.lower(): int(count) for severity, count in
                           _OPEN_COUNT.findall(lines.get("Open", ""))} or None,
        })
    return sections


def section_records(text: str) -> list[dict]:
    """The scan's sections as records, so a pass survives its scan file."""
    seen: Counter[str] = Counter()
    records = []
    for section in scan_sections(text):
        seen[section["ts"]] += 1
        records.append({"kind": "scan-section", "id": f"{section['ts']}/{seen[section['ts']]}",
                        "source": "review", **section})
    return records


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
    seen: Counter[str] = Counter()

    def add(kind: str, ts: str, session: str | None, writer: str | None, recorded: bool,
            section: dict | None = None) -> None:
        identity = f"{kind}/{session}/{writer}" if writer else f"{kind}/{ts}"
        seen[identity] += 1
        if seen[identity] > 1:
            identity = f"{identity}/{seen[identity]}"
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
    # A reviewer that wrote through a script logs no write, only its read of
    # the skill, so a section with no write in its window takes that reader.
    readers = sorted((r for r in records if r["kind"] == "skill-read" and r.get("name") == "plan-review"
                      and r.get("subagent")), key=lambda r: r["ts"])
    taken: set[tuple] = set()
    previous = ""
    for section in sorted(sections, key=lambda s: s["ts"]):
        # A section is headed to the minute, so a write in its minute counts.
        minute = section["ts"][:16]
        inside = [w for w in plan if previous < w["ts"][:16] <= minute]
        # The coordinator writes the section, so a reviewer's write in the
        # same window is the one the section belongs to.
        inside = [w for w in inside if w["subagent"]] or inside
        if not inside or not inside[-1]["subagent"]:
            # A review the main session ran itself keeps its own write when
            # no reviewer read the skill in the window.
            inside = [r for r in readers if previous < r["ts"][:16] <= minute
                      and (r["session"], r["subagent"]) not in taken] or inside
        previous = minute
        if not inside:
            add("plan", section["ts"], None, None, True, section)
            continue
        write = inside[-1]
        taken.add((write["session"], write["subagent"]))
        add("plan", write["ts"], write["session"], write["subagent"], True, section)
    # A write by the main session that no section took is the coordinator
    # editing the review, not a reviewer that stopped partway.
    for write in {(w["session"], w["subagent"]): w for w in plan if w["subagent"]}.values():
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

    reported = taken | {(w["session"], w["subagent"]) for w in writes if w["name"] != "test-plan.md"}
    reported |= {(r["session"], r["subagent"]) for r in records
                 if r["kind"] == "call" and r.get("slot")}
    for read in records:
        if read["kind"] == "skill-read" and (read["session"], read["subagent"]) not in reported:
            add(read["name"].split("-")[0], read["ts"], read["session"], read["subagent"], False)
    return passes


def _method_at(records: list[dict], ts: str, config_at: Callable[[str], str | None]) -> dict:
    """The method as it stood at `ts`: the latest install or collection before it."""
    # By instant, since a pass's milliseconds sort before an install's whole
    # second as text.
    at = instant(ts)
    before = sorted((r for r in records
                     if (r["kind"] in ("extraction", "install") or _is_install_event(r))
                     and instant(r["ts"]) <= at),
                    key=lambda r: instant(r["ts"]))
    wfctl_version = bundle = None
    for record in before:
        if _is_install_event(record):
            wfctl_version, bundle = record.get("wfctl_version"), record.get("content_hash")
            continue
        if record["kind"] == "install":
            wfctl_version = record["version"]
            continue
        wfctl_version = str(record["extractor"]).removeprefix("wfctl ")
        bundle = ((record.get("layers") or {}).get("base") or {}).get("content_hash")
    return {"wfctl": wfctl_version, "bundle": bundle, "trunk_config": config_at(ts)}


def _is_install_event(record: dict) -> bool:
    return record["kind"] == "event" and record.get("event") == "install"


def _text_of(record: dict, name: str) -> str | None:
    found = record.get(name)
    return found if isinstance(found, str) else None


def _utc_of(record: dict, name: str) -> str | None:
    found = record.get(name)
    return found if is_utc(found) else None


def trunk_config_at(repo_root: Path, trunk_ref: str | None, ts: str) -> str | None:
    """The blob of the trunk's `wfctl.json` as of its last commit before `ts`."""
    if not trunk_ref:
        return None
    commit = _git(repo_root, "rev-list", "-1", f"--before={ts}", trunk_ref)
    return _git(repo_root, "rev-parse", "--verify", "--quiet", f"{commit}:wfctl.json") if commit else None


def finding_records(folders: ReviewFolders, spec_dir: Path | None = None) -> list[dict]:
    """Each run's finding table, and each plan and testing review round's, as one
    `finding-table` record and one `finding` record per entry.

    Neither a summary nor an evidence ref is copied, since both are text someone
    typed and the records are published with the specs.
    """
    records: list[dict] = []
    for folder_group, folder_number in folders.recorded_runs():
        path = folders.find(folder_group, folder_number, FINDINGS_FILE)
        run = _json_object(folders.run_file(folder_group, folder_number))
        group, number = run.get("group"), run.get("run")
        if path is None or not isinstance(group, str) or not isinstance(number, int):
            continue
        table = _json_object(path)
        readable = (table.get("format") == FORMAT and isinstance(table.get("entries"), list)
                    and isinstance(table.get("reports"), dict))
        ts = _utc_of(table, "recorded_at") or _utc_of(run, "completed_at")
        if ts is None:
            continue
        record = {"kind": "finding-table", "id": f"{group}/{number}", "ts": ts, "source": "review",
                  "group": group, "run": number}
        if not readable:
            reason = "unknown-format" if table.get("format", FORMAT) != FORMAT else "unparsable"
            records.append({**record, "availability": "unavailable", "reason": reason})
            continue
        slots = _unchanged_slots(folders, folder_group, folder_number, table.get("reports"))
        if slots is None:
            records.append({**record, "availability": "partial", "reason": "report-changed",
                            "slots": sorted(filter(REVIEWER_ID.fullmatch, table["reports"]))})
        else:
            records.append({**record, "availability": "measured", "slots": slots})
        findings = [_finding(entry, group, number) for entry in table["entries"]]
        if None in findings:
            # A dropped entry would read as a finding nobody raised, and the
            # table would replace the run's stored findings with fewer.
            records[-1] = {**record, "availability": "unavailable", "reason": "invalid-entry"}
            continue
        records += [{**finding, "ts": ts} for finding in findings if finding is not None]
    return records + (_round_records(spec_dir) if spec_dir else [])


def _round_records(spec_dir: Path) -> list[dict]:
    """The rounds' tables. A report isn't compared with the hash its round
    recorded, since the next review always overwrites it."""
    records: list[dict] = []
    for review, group in zip(REVIEWS, GROUPS):
        for number, path in round_files(spec_dir, review):
            table = _json_object(path)
            ts = _utc_of(table, "recorded_at") or _modified(path)
            record = {"kind": "finding-table", "id": f"{group}/{number}", "ts": ts, "source": "review",
                      "group": group, "run": number}
            reason = None
            if table.get("format", FORMAT) != FORMAT:
                reason = "unknown-format"
            elif not isinstance(table.get("entries"), list) or (
                    table.get("format"), table.get("group"), table.get("run")) != (FORMAT, group, number):
                reason = "unparsable"
            elif round_problem(review, number, table):
                # One entry that can't be read makes every count of the round wrong.
                reason = "invalid-entry"
            if reason:
                records.append({**record, "availability": "unavailable", "reason": reason})
                continue
            records.append({**record, "availability": "measured"})
            records += [{**finding, "status": entry["status"], "ts": ts} for entry in table["entries"]
                        if (finding := _finding(entry, group, number, ROUND_ID)) is not None]
    return records


def _modified(path: Path) -> str:
    """When a round file with no readable time was last written, which places it
    near the pass it belongs to."""
    try:
        at = path.stat().st_mtime
    except OSError:
        at = 0
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unchanged_slots(
    folders: ReviewFolders, group: str, number: int, reports: object,
) -> list[str] | None:
    """The slots the table numbered, or None when a report no longer matches."""
    if not isinstance(reports, dict):
        return None
    for slot, digest in reports.items():
        # A typed name isn't published, and a null byte can't name a file.
        if not REVIEWER_ID.fullmatch(slot):
            return None
        path = folders.find(group, number, report_name(slot))
        if path is None:
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != digest:
            return None
    return sorted(reports)


def _finding(entry: object, group: str, number: int, named: re.Pattern[str] = ID) -> dict | None:
    """One entry's published fields, each held to the values wfctl writes, since
    `findings.json` is a file anyone can edit. `named` is the form of its ID."""
    if not isinstance(entry, dict) or not named.fullmatch(str(entry.get("id"))):
        return None
    evidence = entry.get("evidence")
    allowed = {
        "slot": lambda v: isinstance(v, str) and bool(REVIEWER_ID.fullmatch(v)),
        "severity": lambda v: v in SEVERITIES,
        "disposition": lambda v: v in DISPOSITIONS,
        "same_as": lambda v: isinstance(v, str) and bool(named.fullmatch(v)),
        "security": lambda v: v is True,
        "vulnerability": lambda v: v in VULNERABILITIES,
        "rule": lambda v: isinstance(v, str) and bool(RULE.fullmatch(v)),
        "commits": lambda v: isinstance(v, list) and all(
            isinstance(c, str) and SHA.fullmatch(c) for c in v),
        "commit_count": lambda v: isinstance(v, int) and v >= 0,
        "withheld": lambda v: isinstance(v, list) and all(w in WITHHELD for w in v),
    }
    kept = {name: entry[name] for name, ok in allowed.items() if name in entry and ok(entry[name])}
    if isinstance(evidence, dict) and evidence.get("kind") in KINDS:
        kept["evidence_kind"] = evidence["kind"]
    return {"kind": "finding", "id": entry["id"], "source": "review", "group": group, "run": number,
            **kept}


def _json_object(path: Path) -> dict:
    # Opening a pipe waits for a writer and raises nothing.
    if not path.is_file():
        return {}
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}
