"""One record per review finding (#1159).

wfctl numbers each counted report's findings by its severity lines, and
measurement counts them by the same lines, so the parser lives here and
`_measure/_sources.py` imports it (`1159-finding-identity-from-report-position`).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from wfctl import _review, _review_config, core
from wfctl.evidence._brief import Finding, FindingReader, RunFindings
from wfctl.evidence._folders import (
    FINDINGS_FILE,
    ReviewFolders,
    kept_report_name,
    report_name,
)

# The words the review rubrics use: BLOCKER, MAJOR and MINOR for the plan and
# testing reviews, BLOCKER, WARNING and NIT for code, each written bare in
# capitals, and CRITICAL to LOW after `Severity:` for security. Any other word
# after `Severity` is text someone typed, such as a table's own header, and
# a bare word in any other case is prose, such as "Warning: ...".
_BARE = r"(BLOCKER|MAJOR|MINOR|WARNING|NIT)\b"
_WORDS = "blocker|major|minor|warning|nit|critical|high|medium|low"
_NAMED = rf"(?i:({_WORDS}))\b"
_SEVERITY_LINE = re.compile(
    rf"^[\s*_`#>|\-\[(.\d)]*(?:(?i:Severity)[\s*_`]*[:|][\s*_`]*{_NAMED}|{_BARE})")

# The finding table and record (data-model.md in #1159's spec folder).
FORMAT = "findings 1"
DISPOSITIONS = ("applied", "accepted", "rejected", "unverified", "deferred", "escalated")
KINDS = ("test", "check", "code", "issue", "held", "doc", "none")
VULNERABILITIES = ("confirmed", "weakness", "not-security")
SEVERITIES = tuple(_WORDS.split("|"))
DECISION_FIELDS = ("disposition", "evidence", "same_as", "commits", "rule", "summary", "security",
                    "vulnerability")
WITHHELD = ("summary", "evidence.ref", "rule", "commits")
RULE = re.compile(r"[a-z0-9][a-z0-9/._-]{0,79}")
SHA = re.compile(r"[0-9a-fA-F]{7,40}")
ID = re.compile(r"([a-z][a-z0-9-]*)/(\d{3,})/([a-z]\d+)/([1-9]\d*)")

# The format check's three shapes (research.md R2), each run on lines the
# numbering didn't match, outside fences and indented code.
_OPENS_LIKE = re.compile(
    rf"^(?! {{4}})[\s*_#>|\-\[(.\d)]*"
    rf"(?:({_WORDS.upper()}|{_WORDS.title()})|(?<=\d\. )(?i:({_WORDS})))"
    r"\b[*_]*\s*(:|—|–|-\s|\.\s|\|)")
_SEVERITY_FIELD = re.compile(r"^[\s*_#>|\-\[(.\d)]*Severity[*_]*\s*:[*_\s]*([A-Za-z]+)")
_FINDING_HEADING = re.compile(r"^#{1,4}\s+Finding\s+\d+\b")
_HEADING = re.compile(r"^#{1,6}\s")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# What can sit between a severity word and the finding's text, or after it.
_TAIL = " *_`:—–-.|"

_FORMAT_HINT = ("Ask the reviewer to rewrite only the format of the named report, then record "
                "again. Don't start a new review.")
_COVERAGE_HINT = ("Every finding wfctl numbered needs one entry. Run with the same --file after "
                  "fixing it.")
_TABLE_HINT = "Fix the table, then run again with the same --file."
_CHANGED_HINT = "Restore the original report, then start a new run."


class FindingsRefused(Exception):
    """The table, the run, or a report is refused, so nothing is written."""

    def __init__(self, problems: list[str], hint: str = "") -> None:
        super().__init__("\n".join(problems))
        self.problems = problems
        self.hint = hint


@dataclass(frozen=True)
class Recorded:
    count: int
    group: str
    run: int
    path: Path


@dataclass(frozen=True)
class _Report:
    slot: str
    digest: str
    data: bytes
    text: str
    severities: list[str]


@dataclass(frozen=True)
class _Context:
    repo_root: Path
    folders: ReviewFolders
    group: str
    run: int
    skill: str
    reports: dict[str, _Report]

    def finding_id(self, slot: str, n: int) -> str:
        return f"{self.group}/{self.run:03d}/{slot}/{n}"


@dataclass(frozen=True)
class GroupRules:
    """What the trunk's and the branch's `wfctl.json` say about the group."""

    escalation: bool
    security: bool


def finding_lines(text: str) -> list[str]:
    """Each finding's severity in a report, in lower case. A finding's number is
    its place in this list, so a line inside a fence is numbered too, as measure
    has always counted it."""
    matches = (_SEVERITY_LINE.match(line) for line in text.splitlines())
    return [(m.group(1) or m.group(2)).lower() for m in matches if m]


def withheld_fields(security: bool, opted_in: bool) -> tuple[str, ...]:
    """What a record must not hold. #1175 replaces this body with the project's
    storage policy, and the record format stays."""
    return WITHHELD if security and not opted_in else ()


@contextmanager
def locked(folder: Path) -> Iterator[None]:
    """Hold `folder`'s lock from the first read of its records to the last write,
    so two recordings at once don't lose a decision or a security mark.

    The lock is on the folder itself, so it leaves no file behind. The OS drops
    it when the process exits."""
    # Imported here because `fcntl` is POSIX only.
    import fcntl

    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError as e:
        raise FindingsRefused([f"can't open {folder}: {e}"]) from e
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as e:
            raise FindingsRefused([f"can't lock {folder}: {e}"]) from e
        yield
    finally:
        os.close(fd)


def record_findings(
    folders: ReviewFolders, repo_root: Path, group: str, table: Path, number: int | None = None,
) -> Recorded:
    """Check the agent's disposition table for one completed run of `group` and
    write `findings.json` beside its reports. Nothing is written on a refusal,
    except the copy of a report refused for its format."""
    if not _review_config.PLAIN_NAME.fullmatch(group):
        raise FindingsRefused([f"not a review group name: {group}"])
    run = _completed_run(folders, group, number)
    # On every run of the group, since a later table can withhold an earlier run's details.
    with locked(folders.run_dir(group, run.number).parent):
        return _record(folders, repo_root, group, table, run)


def _record(folders: ReviewFolders, repo_root: Path, group: str, table: Path, run: _review.Run) -> Recorded:
    _open_reports(folders, group, run.number)
    reports = _counted_reports(run)
    _check_formats(run, reports)
    marked = _recorded_marks(run, reports)
    context = _Context(
        repo_root, folders, group, run.number, str(run.record.get("skill", "")), reports)
    records = _other_records(context)
    entries, elsewhere = _validate(context, read_table(table), records, marked)
    # Before this run's record, so a failure between the two leaves less stored.
    withhold_elsewhere(records, elsewhere, lambda other: _open_reports(folders, group, other))
    record = {
        "format": FORMAT, "group": group, "run": run.number, "recorded_at": _review.utc_now(),
        "reports": {slot: r.digest for slot, r in reports.items()}, "entries": entries,
    }
    path = run.new_file(FINDINGS_FILE)
    core.write_atomic(path, json.dumps(record, indent=2) + "\n")
    return Recorded(len(entries), group, run.number, path)


# --- the run and its reports ----------------------------------------------------


def _completed_run(folders: ReviewFolders, group: str, number: int | None) -> _review.Run:
    check = f"Run `wfctl review check {group}` first."
    try:
        if number is None:
            for candidate in reversed(_review.run_numbers(folders.state, group)):
                run = _review.run_at(folders, group, candidate)
                if run is not None and run.record.get("completed_at") is not None:
                    return run
            raise FindingsRefused([f"no {group} run is complete"], check)
        run = _review.run_at(folders, group, number)
    except _review.ReviewError as e:
        raise FindingsRefused([str(e)]) from e
    if run is None:
        raise FindingsRefused([f"{group} has no run {number}"])
    if run.record.get("completed_at") is None:
        raise FindingsRefused([f"{group} run {number:03d} isn't complete"], check)
    return run


def _counted_reports(run: _review.Run) -> dict[str, _Report]:
    """Each report the run counted, judged again, since a run stays complete
    when a report changes afterwards."""
    reports: dict[str, _Report] = {}
    problems = []
    for line in _review.judged_roster(run):
        if not line.expected:
            continue
        if not line.counted:
            problems.append(f"{line.id}.md no longer counts: {line.note}")
            continue
        path = run.find(report_name(line.id))
        if path is None:  # gone since the roster was judged
            problems.append(f"{line.id}.md no longer counts: no report")
            continue
        data = path.read_bytes()
        text = data.decode("utf-8", errors="replace")
        reports[line.id] = _Report(
            line.id, hashlib.sha256(data).hexdigest(), data, text,
            finding_lines(text))
    if problems:
        raise FindingsRefused(problems, "Restore the reports the run counted.")
    return reports


# --- the format check -----------------------------------------------------------


def _unfenced(lines: list[str]) -> set[int]:
    """The indexes of the lines outside fenced blocks and indented code."""
    open_fence, found = "", set()
    for i, line in enumerate(lines):
        fence = _FENCE.match(line)
        if fence:
            mark = fence.group(1)
            if not open_fence:
                open_fence = mark
            elif mark.startswith(open_fence):
                open_fence = ""
        elif not open_fence and not line.startswith("    "):
            found.add(i)
    return found


def _lacks_severity(lines: list[str], free: set[int], heading: int) -> bool:
    """Whether no severity line follows a `Finding N` heading before the next one."""
    for later in range(heading + 1, len(lines)):
        if later in free and _HEADING.match(lines[later]):
            return True
        if _SEVERITY_LINE.match(lines[later]):
            return False
    return True


def _malformed(lines: list[str]) -> dict[int, int]:
    """The index of each line that looks like a finding wfctl can't number, and
    which of the three shapes it is."""
    free = _unfenced(lines)
    flags: dict[int, int] = {}
    for i in sorted(free):
        line = lines[i]
        if _SEVERITY_LINE.match(line):
            continue
        field = _SEVERITY_FIELD.match(line)
        if _OPENS_LIKE.match(line):
            flags[i] = 1
        elif field and field.group(1).lower() not in SEVERITIES:
            flags[i] = 2
        elif _FINDING_HEADING.match(line) and _lacks_severity(lines, free, i):
            flags[i] = 3
    return flags


def _silent(text: str) -> bool:
    """Whether a report asks for changes and no line of it is a finding or looks
    like one, so only an added line can number its concern. The refusal and the
    correction check both ask here, so wfctl never advises a line it refuses."""
    return (not finding_lines(text) and not _malformed(text.splitlines())
            and _review.verdict_at_end(text) == "request changes")


def _check_formats(run: _review.Run, reports: dict[str, _Report]) -> None:
    """Refuse a report holding a finding wfctl can't number, keeping the
    original so that a correction can be checked against it."""
    changed = []
    for slot, report in reports.items():
        kept = run.find(kept_report_name(slot))
        if kept is not None:
            differs = _first_change(kept.read_text(encoding="utf-8", errors="replace"), report.text)
            if differs is not None:
                changed.append(
                    f"{slot}.md differs from {slot}.before-format.md at line {differs[0]}, "
                    f"which wasn't a line to correct: {differs[1]}")
    if changed:
        raise FindingsRefused(changed, _CHANGED_HINT)

    problems, refused = [], []
    for slot, report in reports.items():
        lines = report.text.splitlines()
        flags = _malformed(lines)
        problems += [f"{slot}.md line {i + 1} is a finding in a form wfctl can't number: "
                     f"{lines[i].strip()}" for i in flags]
        silent = _silent(report.text)
        if silent:
            problems.append(
                f'{slot}.md ends "Verdict: Request changes" with no finding wfctl can number. '
                "Keep every line and add a severity line for each concern.")
        if flags or silent:
            refused.append(slot)
    if not problems:
        return
    for slot in refused:
        # Once only, or a second refusal would save a partly corrected report
        # as the original.
        if run.find(kept_report_name(slot)) is None:
            kept = run.new_file(kept_report_name(slot))
            # `find` also misses a link to a file that isn't there yet. Writing
            # through it could put the report where the state store pushes it.
            kept.unlink(missing_ok=True)
            kept.write_bytes(reports[slot].data)
    raise FindingsRefused(problems, _FORMAT_HINT)


def _first_change(original: str, corrected: str) -> tuple[int, str] | None:
    """The first line, numbered as in the corrected report, that changes more
    than the format of a line the check flagged in the original.

    A flagged `Finding N` heading also takes one added severity line, and a
    silent report takes one for each concern it wrote as prose. Neither lets a
    line of the original change or go.
    """
    before, after = original.splitlines(), corrected.splitlines()
    flags = _malformed(before)
    silent = _silent(original)
    i = j = 0
    waiting = False  # a flagged heading with no severity line yet
    added = False  # the last line was an added one, so a blank may follow it
    while j < len(after):
        old = before[i] if i < len(before) else None
        new, shape = after[j], flags.get(i)
        severity = bool(_SEVERITY_LINE.match(new))
        blank = not new.strip()
        if new != old and shape not in (1, 2) and (
                (severity and (waiting or silent)) or (blank and (waiting or silent or added))):
            waiting, added = waiting and not severity, True
            j += 1
            continue
        if old is None:
            return j + 1, new
        elif shape in (1, 2):
            if not _rewrites(old, new, shape):
                return j + 1, new
            i, waiting = i + 1, False
        elif old != new:
            return j + 1, new
        else:
            # A blank line leaves the heading still waiting for its severity.
            waiting = shape == 3 or (waiting and not old.strip())
            i += 1
        added = False
        j += 1
    if i < len(before):
        return j + 1, f"missing: {before[i]}"
    return None


def _rewrites(old: str, new: str, shape: int) -> bool:
    """Whether `new` is `old` in the recognized form. The severity word can't
    change unless the old one was outside the vocabulary, and the text after it
    can't change at all."""
    # A corrected report replaces the one the sign-off reads, so a line that
    # stopped the sign-off has to go on stopping it.
    if any(_review.is_blocker_line(old, security) and not _review.is_blocker_line(new, security)
           for security in (False, True)):
        return False
    found = _SEVERITY_LINE.match(new)
    opened = _OPENS_LIKE.match(old) if shape == 1 else _SEVERITY_FIELD.match(old)
    if not found or not opened:
        return False
    if shape == 1:
        word = opened.group(1) or opened.group(2)
        if word.lower() != (found.group(1) or found.group(2)).lower():
            return False
    return old[opened.end():].strip(_TAIL) == new[found.end():].strip(_TAIL)


# --- the table ------------------------------------------------------------------


def read_table(path: Path) -> list[object]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FindingsRefused([f"{path} isn't a JSON list: {e}"], _TABLE_HINT) from e
    if not isinstance(rows, list):
        raise FindingsRefused([f"{path} isn't a JSON list"], _TABLE_HINT)
    return rows


def shape_problems(row: object, named_by: tuple[str, ...] = ("slot", "n")) -> list[str]:
    """What is wrong with one entry on its own, before anything is looked up.

    `named_by` is the fields that say which finding the entry is for: a report
    and a number in a code review, and the reviewer's own ID in a plan or
    testing review.
    """
    if not isinstance(row, dict):
        return ["is not an object"]
    problems = [f"has an unknown field: {key}" for key in row
                if key not in (*named_by, *DECISION_FIELDS)]
    problems += [f"needs {key} as text" for key in (*named_by, "disposition")
                 if key != "n" and not isinstance(row.get(key), str)]
    n = row.get("n")
    if "n" in named_by and (not isinstance(n, int) or isinstance(n, bool) or n < 1):
        problems.append("n must be a whole number of 1 or more")
    evidence = row.get("evidence")
    if not isinstance(evidence, dict) or not isinstance(evidence.get("kind"), str):
        problems.append('needs evidence as {"kind": ..., "ref": ...}')
    else:
        problems += [f"has an unknown field: evidence.{k}" for k in evidence
                     if k not in ("kind", "ref")]
        if "ref" in evidence and not _text(evidence["ref"]):
            problems.append("needs evidence.ref as text")
        if evidence["kind"] not in KINDS:
            problems.append(f"has an unknown evidence kind: {evidence['kind']}")
    problems += [f"needs {key} as text" for key in ("same_as", "rule", "summary", "vulnerability")
                 if key in row and not _text(row[key])]
    if "security" in row and not isinstance(row["security"], bool):
        problems.append("needs security as true or false")
    commits = row.get("commits")
    if "commits" in row and not (isinstance(commits, list) and all(_text(c) for c in commits)):
        problems.append("needs commits as a list of SHAs")
    if isinstance(row.get("disposition"), str) and row["disposition"] not in DISPOSITIONS:
        problems.append(f"has an unknown disposition: {row['disposition']}")
    if _text(row.get("vulnerability")) and row["vulnerability"] not in VULNERABILITIES:
        problems.append(f"has an unknown vulnerability: {row['vulnerability']}")
    if _text(row.get("rule")) and not RULE.fullmatch(row["rule"]):
        problems.append("rule isn't a rule name, such as guard/notes-write")
    return problems


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _numbered(context: _Context, rows: list[object]) -> dict[str, dict]:
    """The entries by finding ID, refusing any shape or coverage problem."""
    problems: list[str] = []
    found: dict[str, list[dict]] = {}
    for position, row in enumerate(rows, 1):
        name = f"entry {position}"
        if isinstance(row, dict) and isinstance(row.get("slot"), str) and isinstance(row.get("n"), int):
            name = context.finding_id(row["slot"], row["n"])
        shape = shape_problems(row)
        problems += [f"{name} {problem}" for problem in shape]
        if shape or not isinstance(row, dict):
            continue
        report = context.reports.get(row["slot"])
        if report is None:
            problems.append(f"{name}: {row['slot']}/{row['n']} has no counted report")
        elif row["n"] > len(report.severities):
            problems.append(f"{name}: {row['slot']}/{row['n']} isn't a finding wfctl numbered, "
                            f"since {row['slot']}.md has {len(report.severities)}")
        else:
            found.setdefault(name, []).append(row)
    if problems:
        raise FindingsRefused(problems, _TABLE_HINT)
    coverage = [f"{i} has no entry" for i in _finding_ids(context) if i not in found]
    coverage += [f"{i} has {len(r)} entries" for i, r in found.items() if len(r) > 1]
    if coverage:
        raise FindingsRefused(coverage, _COVERAGE_HINT)
    return {i: r[0] for i, r in found.items()}


def _finding_ids(context: _Context) -> list[str]:
    return [context.finding_id(slot, n)
            for slot, report in context.reports.items()
            for n in range(1, len(report.severities) + 1)]


def _group_rules(context: _Context) -> GroupRules:
    """The trunk alone allows `escalated`, since it loosens a rule and the agent
    edits the branch. Either copy makes a group security, and a copy that can't
    be read makes every group security, since withholding protects disclosure."""
    try:
        ref = _review.trunk_refs(context.repo_root, branch=core.resolve_branch(context.repo_root))[0]
    except _review.ReviewError as e:
        raise FindingsRefused([str(e)]) from e
    trunk, trunk_problems = _review_config.required_at(context.repo_root, ref, ref)
    branch, branch_problems = _review_config.required_at(context.repo_root, "HEAD", "HEAD")
    listed = [g for g in (*trunk, *branch) if g.name == context.group]
    return GroupRules(
        escalation=any(g.name == context.group and g.skill == "testing-review" for g in trunk),
        security=(bool(trunk_problems or branch_problems)
                  or any(_review.is_security_group(g)
                         for g in (*listed, _review_config.Group(context.group, context.skill, ())))),
    )


def _recorded_marks(run: _review.Run, reports: dict[str, _Report]) -> set[str]:
    """The findings this run's earlier record marked as security, so a table
    recorded again can't take the mark off.

    A finding's ID is its place in its report, so recording again after a
    report changed would give an existing ID to a different finding, and that
    is refused. An earlier record wfctl can't read is refused too, since its
    marks can't be known.
    """
    path = run.find(FINDINGS_FILE)
    if path is None:
        return set()
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        digests, entries = record["reports"], record["entries"]
        marked = {e["id"] for e in entries if e.get("security") or e.get("withheld")
                  or e.get("vulnerability") in ("confirmed", "weakness")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise FindingsRefused([f"can't read this run's earlier findings.json: {e}"],
                              "Restore it, or start a new run.") from e
    changed = sorted(set(digests) ^ set(reports)) + sorted(
        slot for slot in set(digests) & set(reports) if digests[slot] != reports[slot].digest)
    if changed:
        raise FindingsRefused(
            [f"{slot}.md changed since this run was recorded, so its findings would be "
             "numbered again" for slot in changed],
            "Restore the reports the run was recorded with, or start a new run.")
    return marked


def _other_records(context: _Context) -> list[tuple[int, Path, dict]]:
    """The record of every other run of the group, with its number and the path
    to write it back to.

    That path is in the private folder, where readers look first. A copy in the
    state dir stays as it was, since a tracked file left edited there stops the
    store's rebase."""
    found = []
    for number in _review.run_numbers(context.folders.state, context.group):
        if number == context.run:
            continue
        path = context.folders.find(context.group, number, FINDINGS_FILE)
        if path is None:
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            record["entries"] = [e for e in record["entries"] if "id" in e]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        found.append((number, context.folders.new_file(context.group, number, FINDINGS_FILE), record))
    return found


def _link_problems(context: _Context, rows: dict[str, dict], earlier: dict[str, dict]) -> list[str]:
    problems = []
    for name, row in rows.items():
        target = row.get("same_as")
        if target is None:
            continue
        match = ID.fullmatch(target)
        if not match or match.group(1) != context.group or not (target in rows or target in earlier):
            problems.append(f"{name}: same_as names {target}, which has no record in this run "
                            "or an earlier one of this group")
            continue
        seen, step = {name}, target
        while step in rows:
            if step in seen:
                problems.append(f"{name}: same_as forms a loop")
                break
            seen.add(step)
            step = rows[step].get("same_as", "")
    return problems


def security_findings(
    rules: GroupRules, rows: dict[str, dict], others: dict[str, dict], marked: set[str],
) -> set[str]:
    """Every security finding among this table and the other runs' records:
    marked so itself, or linked by `same_as`, either way and through any number
    of findings, to one that is."""
    entries = {**others, **rows}
    security = (set(rows) if rules.security else set()) | marked
    security |= {
        name for name, entry in entries.items()
        if entry.get("security") or entry.get("vulnerability") in ("confirmed", "weakness")
    }
    links = [(name, e["same_as"]) for name, e in entries.items() if e.get("same_as") in entries]
    grew = True
    while grew:
        grew = False
        for name, target in links:
            if (name in security) != (target in security):
                security |= {name, target}
                grew = True
    return security


def withhold_elsewhere(
    records: list[tuple[int, Path, dict]], security: set[str],
    open_folder: Callable[[int], None] | None = None,
) -> None:
    """Strip another run's record of what a security finding can't hold. A later
    table can make an earlier finding one after its details were stored.

    Each record is written to the path beside it. `open_folder` creates the
    folder for that number first, or refuses."""
    for number, path, record in records:
        changed = False
        for entry in record["entries"]:
            if entry["id"] not in security or entry.get("withheld"):
                continue
            withhold(entry)
            changed = True
        if changed:
            if open_folder is not None:
                open_folder(number)
            core.write_atomic(path, json.dumps(record, indent=2) + "\n")


def _open_reports(folders: ReviewFolders, group: str, number: int) -> None:
    try:
        folders.open_reports(group, number)
    except core.PrivateFolderRefused as e:
        raise FindingsRefused([str(e)], f"  {e.hint}") from e
    except OSError as e:
        raise FindingsRefused([f"can't write to the private folder for review reports: {e}"]) from e


def withhold(entry: dict) -> None:
    """Strip one stored entry of what a security finding can't hold."""
    entry.get("evidence", {}).pop("ref", None)
    entry.pop("summary", None)
    entry.pop("rule", None)
    commits = entry.pop("commits", None)
    if commits:
        entry["commit_count"] = len(commits)
    entry["security"] = True
    entry["withheld"] = list(WITHHELD)


def branch_commits(repo_root: Path) -> set[str]:
    try:
        refs = _review.trunk_refs(repo_root, branch=core.resolve_branch(repo_root))
        return set(_review.branch_commits(repo_root, "HEAD", refs))
    except _review.ReviewError as e:
        raise FindingsRefused([str(e)]) from e


def _full_sha(repo_root: Path, sha: str) -> str | None:
    if not SHA.fullmatch(sha):
        return None
    found = _review.git(repo_root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}",
                        answers=(0, 1, 128), timeout=None)
    return found.stdout.strip() or None


def resolve_commits(
    repo_root: Path, name: str, commits: list[str], on_branch: set[str],
) -> tuple[list[str], list[str]]:
    """The full SHAs of `commits`, and what is wrong with any of them."""
    resolved, problems = [], []
    for commit in commits:
        full = _full_sha(repo_root, commit)
        if full is None:
            problems.append(f"{name}: {commit} isn't a commit; give at least 7 characters of its SHA")
        elif full not in on_branch:
            problems.append(f"{name}: commit {commit} isn't on this branch")
        else:
            resolved.append(full)
    return resolved, problems


def rule_problems(
    name: str, row: dict, rules: GroupRules, is_security: bool, withheld: tuple[str, ...],
    *, document_fix: bool = False,
) -> list[str]:
    """What is wrong with one entry's disposition and evidence.

    `document_fix` says the entry's ref is a document identity the caller
    checks in place of a commit. The caller drops it from the record when it's
    withheld, so giving one isn't a disclosure.
    """
    disposition, kind = row["disposition"], row["evidence"]["kind"]
    ref = row["evidence"].get("ref")
    given = {"summary": "summary" in row, "evidence.ref": ref is not None, "rule": "rule" in row}
    problems = [
        f"{name} gives {field}, which a security finding can't carry unless the trunk's "
        "wfctl.json sets file_security_findings to true"
        for field in withheld if given.get(field) and not (document_fix and field == "evidence.ref")
    ]
    if disposition == "escalated" and not rules.escalation:
        problems.append(f"{name}: escalated is only for a testing review finding, or for a "
                        "group that runs testing-review on the trunk")
    if disposition == "deferred":
        if is_security:
            problems.append(f"{name}: a security finding can't be deferred; use unverified with "
                            "evidence kind issue or held")
        elif kind != "issue":
            problems.append(f"{name}: deferred needs evidence kind issue")
    if kind == "none" and disposition != "unverified":
        problems.append(f"{name}: evidence kind none is only for unverified")
    if kind == "held" and not (is_security and disposition == "unverified"):
        problems.append(f"{name}: held is only for an unverified security finding")
    if ref is None and kind != "none" and "evidence.ref" not in withheld:
        problems.append(f"{name} needs evidence.ref")
    if disposition in ("applied", "accepted") and not row.get("commits") and not document_fix:
        problems.append(f"{name} names no commit, which {disposition} needs")
    return problems


def _stored(
    context: _Context, name: str, row: dict, is_security: bool, withheld: tuple[str, ...],
    commits: list[str],
) -> dict:
    """The entry as `findings.json` holds it."""
    return {
        "id": name, "slot": row["slot"], "n": row["n"],
        "severity": context.reports[row["slot"]].severities[row["n"] - 1],
        **decision_fields(row, is_security, withheld, commits),
    }


def decision_fields(row: dict, is_security: bool, withheld: tuple[str, ...], commits: list[str]) -> dict:
    """What the agent decided about one finding, as a record holds it. A field
    nobody gave is left out."""
    evidence = {"kind": row["evidence"]["kind"]}
    if "ref" in row["evidence"] and "evidence.ref" not in withheld:
        evidence["ref"] = row["evidence"]["ref"]
    entry: dict = {"disposition": row["disposition"], "evidence": evidence}
    if "same_as" in row:
        entry["same_as"] = row["same_as"]
    if commits and "commits" in withheld:
        entry["commit_count"] = len(commits)
    elif commits:
        entry["commits"] = commits
    entry.update({field: row[field] for field in ("rule", "summary") if field in row})
    if is_security:
        entry["security"] = True
    if "vulnerability" in row:
        entry["vulnerability"] = row["vulnerability"]
    if withheld:
        entry["withheld"] = list(withheld)
    return entry


def _validate(
    context: _Context, table: list[object], records: list[tuple[int, Path, dict]],
    marked: set[str],
) -> tuple[list[dict], set[str]]:
    """The entries to store, and the other runs' findings to strip of details."""
    rows = _numbered(context, table)
    rules = _group_rules(context)
    others = {e["id"]: e for _, _, record in records for e in record["entries"]}
    earlier = {e["id"]: e for number, _, record in records if number < context.run
               for e in record["entries"]}
    problems = _link_problems(context, rows, earlier)
    security = security_findings(rules, rows, others, marked & set(rows))
    opted_in = _review.trunk_security_findings(context.repo_root).allowed
    on_branch = branch_commits(context.repo_root) if any(r.get("commits") for r in rows.values()) else set()
    entries = []
    for name in _finding_ids(context):
        row = rows[name]
        is_security = name in security
        withheld = withheld_fields(is_security, opted_in)
        problems += rule_problems(name, row, rules, is_security, withheld)
        commits, bad = resolve_commits(context.repo_root, name, row.get("commits") or [], on_branch)
        problems += bad
        entries.append(_stored(context, name, row, is_security, withheld, commits))
    if problems:
        raise FindingsRefused(problems, _TABLE_HINT)
    return entries, security - set(rows) if withheld_fields(True, opted_in) else set()


# --- reading a record for the brief ---------------------------------------------


def finding_reader(folders: ReviewFolders) -> FindingReader:
    """The reader `review start` builds a later run's brief with."""
    return lambda group, number: _run_findings(folders, group, number)


def _run_findings(folders: ReviewFolders, group: str, number: int) -> RunFindings | None:
    """One run's `findings.json`, or None when it can't be read.

    A table with any entry this can't read is unreadable as a whole, since the
    entries left over would read as all the run raised. Reports are read only
    to hash them, so none of their text can reach the brief.
    """
    path = folders.find(group, number, FINDINGS_FILE)
    if path is None:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record["format"], record["group"], record["run"]) != (FORMAT, group, number):
            return None
        # An empty object or string iterates as no entries, which is a clean run.
        if not isinstance(record["entries"], list):
            return None
        findings = tuple(_recorded(e, group, number) for e in record["entries"])
        return RunFindings(findings, _changed(folders, group, number, record["reports"]))
    # `start` treats any reader failure as unrecorded, and the parser raises
    # past its own limits with types a list here would miss.
    except Exception:
        return None


def _changed(folders: ReviewFolders, group: str, number: int, reports: dict[str, str]) -> bool:
    """Whether a counted report no longer matches the hash it was recorded with."""
    changed = False
    for slot, digest in reports.items():
        # The slot becomes a file name, so a record can't name one elsewhere.
        if not re.fullmatch(r"[a-z]\d+", slot):
            raise ValueError(slot)
        path = folders.find(group, number, report_name(slot))
        changed |= path is None or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    return changed


def _recorded(entry: dict, group: str, number: int) -> Finding:
    """One stored entry, raising on a value the contract doesn't allow."""
    evidence, withheld = entry["evidence"], entry.get("withheld", [])
    commits, count = entry.get("commits", []), entry.get("commit_count")
    match = ID.fullmatch(entry["id"])
    text = [entry.get("summary"), entry.get("rule"), entry.get("same_as"), evidence.get("ref")]
    if not (
        match and (match.group(1), int(match.group(2))) == (group, number)
        and entry["severity"] in SEVERITIES
        and entry["disposition"] in DISPOSITIONS
        and evidence["kind"] in KINDS
        and isinstance(withheld, list) and set(withheld) <= set(WITHHELD)
        and isinstance(commits, list) and all(isinstance(c, str) for c in commits)
        and (count is None or (type(count) is int and count >= 0))
        and all(value is None or isinstance(value, str) for value in text)
        and isinstance(entry.get("security", False), bool)
    ):
        raise ValueError(entry["id"])
    return Finding(
        id=entry["id"], run=number, severity=entry["severity"],
        disposition=entry["disposition"], evidence_kind=evidence["kind"],
        evidence_ref=evidence.get("ref"), summary=entry.get("summary"), rule=entry.get("rule"),
        corrected_by=tuple(commits), commit_count=count,
        # A security entry lists `commits` as withheld even when it had none,
        # and only `commit_count` says there was something to withhold.
        commits_withheld="commits" in withheld and not commits and count is not None,
        same_as=entry.get("same_as"),
        security=bool(
            entry.get("security") or withheld
            or entry.get("vulnerability") in ("confirmed", "weakness")
        ),
    )
