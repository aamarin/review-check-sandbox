"""One record per plan review and testing review round (#1182).

Each of those reviews overwrites one report per round, so the record has to come
from the report before the next round replaces it. wfctl lists the report's
findings itself and the agent gives only what it decided, so a finding nobody
looked at still has an entry that shows it (`1182-round-records-follow-report`).

The record is the one code review uses (`finding-records-beside-reports`), and
so are the rules, which `_findings.py` holds.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from wfctl import _plan_review, _review, core

from ._findings import (
    DECISION_FIELDS, FORMAT, SHA, WITHHELD, FindingsRefused, GroupRules, branch_commits,
    decision_fields, read_table, resolve_commits, rule_problems, security_findings, shape_problems,
    withheld_fields, withhold, withhold_elsewhere,
)

PLAN, TESTING = "plan-review", "testing-review"
REVIEWS = (PLAN, TESTING)
# A record's group is the report's file name. A repository can name a review
# group `testing-review`, but no group name can hold a dot.
GROUPS = tuple(f"{review}.md" for review in REVIEWS)
STATUSES = ("open", "fixed")
PRIORITIES = ("blocker", "major", "minor")
ROUND_ID = re.compile(r"((?:plan|testing)-review\.md)/(\d{3,})/((?:PR|TR)-\d+)")

_PREFIX = {PLAN: "PR", TESTING: "TR"}
_FINDING = {
    PLAN: re.compile(r"### (PR-\d+): \S"),
    TESTING: re.compile(r"### (TR-\d+) · (\w+) · (\w+)\s*$"),
}
# The number of any finding ID a line names, in any case and with either hyphen
# an editor can put in place of `-`. Not `\b`, since the underscores of bold text
# count as part of a word.
_ID = {review: re.compile(rf"(?<![A-Z0-9]){prefix}[-\N{{HYPHEN}}\N{{NON-BREAKING HYPHEN}}](\d+)",
                          re.IGNORECASE)
       for review, prefix in _PREFIX.items()}
# A plan finding's link can outlive the finding it names, and `/plan-review`
# tells the user which one does.
_REPEATS = re.compile(r"\s*- Repeats:")
# Only a space and then words can follow the value, so `fixed-in-part` and
# `fixed/pending` aren't read as `fixed`.
_FIELD = re.compile(r"- (Priority|Status):\s*(\w+)(?=\s*$|\s+[\w(])")
_COUNT = re.compile(r"(BLOCKER|MAJOR|MINOR):\s*(\d+)\s*$")
_NOT_RUN = re.compile(r"Review state:\s*not run\b")
_DOCUMENT = re.compile(r"(\S.*) ([0-9a-f]{40})")
_TEST_PLAN = "test-plan.md"

_REPORT_HINT = "Correct the report's format, then record again. Nothing was written."
_TABLE_HINT = "Fix the table, then run again with the same --file. Nothing was written."
_ROUND_HINT = "Restore the file, then record again. Nothing was written."


@dataclass(frozen=True)
class Reported:
    """One finding as the reviewer's report gives it."""

    id: str
    severity: str
    status: str


@dataclass(frozen=True)
class RecordedRound:
    review: str
    round: int
    count: int
    undecided: int
    path: Path


# --- the report -------------------------------------------------------------------


def _unfenced(lines: list[str]) -> tuple[list[int], int | None]:
    """The indexes of the lines outside fenced blocks, and of a fence that
    never closes, which hides every line after it."""
    found, mark, opening = [], "", None
    for i, line in enumerate(lines):
        if mark:
            if core.closes_fence(line, mark):
                mark = ""
        elif opened := core.opens_fence(line):
            mark, opening = opened, i
        else:
            found.append(i)
    return found, opening if mark else None


def read_findings(review: str, text: str) -> list[Reported]:
    """The findings under a report's `## Findings`, in order.

    It raises with every problem and its line when any finding can't be read,
    since a list missing one finding would read as everything the round raised.
    """
    lines = text.splitlines()
    outside, unclosed = _unfenced(lines)
    free = [i for i in outside if not lines[i].startswith("    ")]
    name = f"{review}.md"
    if any(_NOT_RUN.match(lines[i]) for i in free):
        raise FindingsRefused([f"{name} says its review didn't run, so it has no findings to record"])
    start = next((i for i in free if lines[i].rstrip() == "## Findings"), None)
    if start is None:
        raise FindingsRefused([f"{name} has no `## Findings` section"], _REPORT_HINT)

    named = re.compile(rf"#+\s+{_PREFIX[review]}-\d+")
    found: list[Reported] = []
    problems: list[str] = []
    if unclosed is not None:
        problems.append(f"{name} line {unclosed + 1} opens a code block that never closes: "
                        f"{lines[unclosed].strip()}")
    section = []
    for i in (i for i in free if i > start):
        # A finding one heading level too high would end the section early.
        if re.match(r"##?\s", lines[i]) and not named.match(lines[i]):
            break
        section.append(i)
    problems += [f"{name} line {i + 1} is a finding outside `## Findings`: {lines[i].strip()}"
                 for i in free if i not in section and named.match(lines[i])]
    # A testing report states no counts, so an ID no heading gives is the only
    # sign of a finding written another way. Matching the forms it can take always
    # left one out. An indented line is checked too, since a finding can sit in a list.
    headed = {_ID[review].findall(lines[i])[0] for i in free if named.match(lines[i])}
    for i in outside:
        if review == PLAN and _REPEATS.match(lines[i]):
            continue
        lost = [f"{_PREFIX[review]}-{number}" for number in dict.fromkeys(_ID[review].findall(lines[i]))
                if number not in headed]
        if lost:
            problems.append(f"{name} line {i + 1} names {', '.join(lost)}, which has no heading "
                            f"of its own: {lines[i].strip()}")
    headings = [i for i in section
                if re.match(r"###?\s", lines[i]) or named.match(lines[i])]
    for i, until in zip(headings, [*headings[1:], len(lines)]):
        where, match = f"{name} line {i + 1}", _FINDING[review].match(lines[i])
        if match is None:
            problems.append(f"{where} isn't a heading for one finding: {lines[i].strip()}")
            continue
        if review == TESTING:
            given = {"Priority": match.group(2), "Status": match.group(3)}
        else:
            given = {}
            for j in (j for j in section if i < j < until):
                if field := _FIELD.match(lines[j]):
                    given.setdefault(field.group(1), field.group(2))
        for field_name, allowed in (("Priority", PRIORITIES), ("Status", STATUSES)):
            if given.get(field_name, "").lower() not in allowed:
                problems.append(f"{where}: {match.group(1)} needs a {field_name} of "
                                f"{', '.join(allowed)}: {lines[i].strip()}")
        if match.group(1) in (f.id for f in found):
            problems.append(f"{where}: {match.group(1)} appears twice")
        found.append(Reported(match.group(1), given.get("Priority", "").lower(),
                              given.get("Status", "").lower()))
    if not problems and review == PLAN:
        problems = _count_problems(name, [lines[i] for i in free], found)
    if problems:
        raise FindingsRefused(problems, _REPORT_HINT)
    return found


def _count_problems(name: str, lines: list[str], found: list[Reported]) -> list[str]:
    """Where the report's own summary disagrees with the findings it lists, or
    doesn't give a count. A finding written as a paragraph would otherwise go
    unrecorded in silence."""
    listed = Counter(f.severity for f in found if f.status == "open")
    stated: dict[str, list[int]] = {priority.upper(): [] for priority in PRIORITIES}
    section = None
    for line in lines:
        if line.startswith(("# ", "## ")):
            section = line.rstrip()
        elif section == "## Summary" and (count := _COUNT.match(line)):
            stated[count.group(1)].append(int(count.group(2)))
    problems = []
    for priority, counts in stated.items():
        if len(counts) != 1:
            problems.append(f"{name} needs one `{priority}: <n>` line under `## Summary`, with "
                            f"nothing else on the line, and has {len(counts)}")
        elif counts[0] != listed[priority.lower()]:
            problems.append(f"{name} says {priority}: {counts[0]}, and lists "
                            f"{listed[priority.lower()]} open under `## Findings`")
    return problems


def _report(spec_dir: Path, review: str) -> tuple[bytes, list[Reported]]:
    path = spec_dir / f"{review}.md"
    try:
        # Opening a pipe waits for a writer and raises nothing.
        data = path.read_bytes() if path.is_file() else None
    except OSError as e:
        raise FindingsRefused([f"can't read {path}: {e}"]) from e
    if data is None:
        raise FindingsRefused([f"no {path}"], f"Run the {review} first.")
    return data, read_findings(review, data.decode("utf-8", errors="replace"))


# --- the round files ---------------------------------------------------------------


def round_files(spec_dir: Path, review: str) -> list[tuple[int, Path]]:
    """Each round's number and file, in order."""
    return sorted((int(path.stem), path) for path in (spec_dir / "findings" / review).glob("*.json")
                  if re.fullmatch(r"\d{3,}", path.stem, re.ASCII))


def _read_round(review: str, number: int, path: Path) -> dict:
    """One stored round. A file edited out of shape is refused by name, since
    its decisions and its security marks can't be known."""
    try:
        record: dict = json.loads(path.read_text(encoding="utf-8") if path.is_file() else "")
    except (OSError, ValueError) as e:
        raise FindingsRefused([f"can't read {path}: {e}"], _ROUND_HINT) from e
    if problem := round_problem(review, number, record):
        raise FindingsRefused([f"can't read {path}: {problem}"], _ROUND_HINT)
    return record


def round_problem(review: str, number: int, record: dict) -> str | None:
    """Why `record` isn't a round wfctl can have written, or None when it is.

    Recording, status, and measurement all ask here, so a round one of them
    refuses never counts in another."""
    try:
        if (record["format"], record["group"], record["run"]) != (FORMAT, f"{review}.md", number):
            raise ValueError(f"it isn't {review} round {number:03d} in format {FORMAT}")
        if not isinstance(record["recorded_at"], str) or not isinstance(record["reports"], dict):
            raise ValueError("recorded_at or reports has the wrong type")
        if not isinstance(record["entries"], list):
            raise ValueError("entries isn't a list")
        for entry in record["entries"]:
            _check_stored(entry, review, f"{review}.md/{number:03d}")
        if len({entry["id"] for entry in record["entries"]}) != len(record["entries"]):
            raise ValueError("a finding has two entries")
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return str(e)
    return None


def _check_stored(entry: dict, review: str, round_id: str) -> None:
    if not (
        ROUND_ID.fullmatch(entry["id"]) and entry["id"] == f"{round_id}/{entry['finding']}"
        and entry["severity"] in PRIORITIES and entry["status"] in STATUSES
        and ("disposition" in entry) == ("evidence" in entry)
        and ("same_as" not in entry or ROUND_ID.fullmatch(entry["same_as"]))
        and entry.get("security", True) is True
        and all(field in WITHHELD for field in entry.get("withheld", []))
    ):
        raise ValueError(f"the entry for {entry['id']} isn't one wfctl writes")
    if problems := _stored_decision_problems(entry, review) if "disposition" in entry else []:
        raise ValueError("; ".join(problems))


def _stored_decision_problems(entry: dict, review: str) -> list[str]:
    """What a stored decision breaks of the rules its table had to pass. A
    withheld one has no ref, and a count in place of its commits."""
    name, withheld = entry["id"], tuple(entry.get("withheld", []))
    row = {field: entry[field] for field in ("id", *DECISION_FIELDS) if field in entry}
    if shape := shape_problems(row, ("id",)):
        return [f"{name} {problem}" for problem in shape]
    document_fix = _is_document_fix(entry)
    if document_fix and "evidence.ref" not in withheld and not _DOCUMENT.fullmatch(
            entry["evidence"].get("ref", "")):
        return [f"{name} is a fix with no commit, and its evidence.ref names no identity"]
    if not all(SHA.fullmatch(commit) for commit in entry.get("commits", [])):
        return [f"{name} names a commit that isn't a SHA"]
    row["commits"] = entry.get("commits") or entry.get("commit_count")
    # A deferral stored before its finding was marked as security keeps its
    # disposition, though a table can't give a security finding that one.
    is_security = "security" in entry and entry["disposition"] != "deferred"
    return rule_problems(name, row, GroupRules(escalation=review == TESTING, security=False),
                         is_security, withheld, document_fix=document_fix)


def missing_entries(reported: list[Reported], record: dict) -> list[str]:
    """Each reported finding the record has no entry for."""
    held = {entry["finding"] for entry in record["entries"]}
    return [finding.id for finding in reported if finding.id not in held]


def _undecided(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e["status"] == "open" and "disposition" not in e]


def undecided_majors(spec_dir: Path) -> list[str]:
    """The open MAJOR findings of the current plan review report that nobody
    gave a disposition. With no round for this report, that's every one of them."""
    data, reported = _report(spec_dir, PLAN)
    majors = [f.id for f in reported if f.severity == "major" and f.status == "open"]
    rounds = round_files(spec_dir, PLAN)
    if not rounds:
        return majors
    record = _read_round(PLAN, *rounds[-1])
    if record["reports"].get(f"{PLAN}.md") != hashlib.sha256(data).hexdigest():
        return majors
    decided = {e["finding"] for e in record["entries"] if "disposition" in e}
    return [name for name in majors if name not in decided]


# --- recording a round --------------------------------------------------------------


@contextmanager
def _locked(spec_dir: Path) -> Iterator[None]:
    """Hold the spec folder's lock from the first read to the last write, so two
    recordings at once don't lose one of the two tables.

    The lock is on the folder, not on a file in it, since `wfctl store specs`
    pushes every file there. The OS drops it when the process exits."""
    # Imported here because `fcntl` is POSIX only.
    import fcntl

    try:
        fd = os.open(spec_dir, os.O_RDONLY)
    except OSError as e:
        raise FindingsRefused([f"can't open {spec_dir}: {e}"]) from e
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def record_round(repo_root: Path, spec_dir: Path, review: str, table: Path) -> RecordedRound:
    """Write one entry for each finding in `review`'s current report, with the
    decisions `table` gives. Nothing is written on a refusal."""
    with _locked(spec_dir):
        return _record(repo_root, spec_dir, review, table)


def _record(repo_root: Path, spec_dir: Path, review: str, table: Path) -> RecordedRound:
    data, reported = _report(spec_dir, review)
    digest = hashlib.sha256(data).hexdigest()
    rounds = [(number, path, _read_round(review, number, path))
              for number, path in round_files(spec_dir, review)]
    current = None
    if rounds and rounds[-1][2]["reports"].get(f"{review}.md") == digest:
        current = rounds.pop()
    number = current[0] if current else (rounds[-1][0] + 1 if rounds else 1)
    path = current[1] if current else spec_dir / "findings" / review / f"{number:03d}.json"
    before = {e["finding"]: e for e in current[2]["entries"]} if current else {}

    prefix = f"{review}.md/{number:03d}"
    rows = _rows(read_table(table), reported)
    entries, elsewhere = _entries(repo_root, spec_dir, review, prefix, reported, rows, before, rounds)
    record = {
        "format": FORMAT, "group": f"{review}.md", "run": number,
        "recorded_at": current[2]["recorded_at"] if current else _review.utc_now(),
        "reports": {f"{review}.md": digest}, "entries": entries,
    }
    missing = missing_entries(reported, record)
    if missing:
        raise FindingsRefused([f"{name} has no entry" for name in missing])
    path.parent.mkdir(parents=True, exist_ok=True)
    # Before this round's record, so a failure between the two leaves less stored.
    withhold_elsewhere(rounds, elsewhere)
    core.write_atomic(path, json.dumps(record, indent=2) + "\n")
    return RecordedRound(review, number, len(entries), len(_undecided(entries)), path)


def _rows(table: list[object], reported: list[Reported]) -> dict[str, dict]:
    """The table's decisions by finding ID."""
    known = {f.id for f in reported}
    problems: list[str] = []
    found: dict[str, list[dict]] = {}
    for position, row in enumerate(table, 1):
        given = row.get("id") if isinstance(row, dict) else None
        name = given if isinstance(given, str) else f"entry {position}"
        shape = shape_problems(row, ("id",))
        problems += [f"{name} {problem}" for problem in shape]
        if shape or not isinstance(row, dict):
            continue
        if name not in known:
            problems.append(f"{name} isn't a finding in the report")
        found.setdefault(name, []).append(row)
    problems += [f"{name} has {len(given)} entries" for name, given in found.items() if len(given) > 1]
    if problems:
        raise FindingsRefused(problems, _TABLE_HINT)
    return {name: given[0] for name, given in found.items()}


def _entries(
    repo_root: Path, spec_dir: Path, review: str, prefix: str, reported: list[Reported],
    rows: dict[str, dict], before: dict[str, dict], rounds: list[tuple[int, Path, dict]],
) -> tuple[list[dict], set[str]]:
    """The round's entries, and the other rounds' findings to strip of details."""
    earlier = {e["finding"]: e["id"] for _, _, record in rounds for e in record["entries"]}
    links, problems = _links(prefix, reported, rows, before, earlier)
    others = {e["id"]: e for _, _, record in rounds for e in record["entries"]}
    linked = {}
    for finding in reported:
        decision = dict(rows.get(finding.id) or before.get(finding.id, {}))
        decision.pop("same_as", None)
        if finding.id in links:
            decision["same_as"] = links[finding.id]
        linked[f"{prefix}/{finding.id}"] = decision
    # A mark given once holds, whatever a later table leaves out.
    marked = {e["id"] for e in before.values() if e.get("security") or e.get("withheld")}
    # Only a testing finding can need an answer from a person (FR-012).
    rules = GroupRules(escalation=review == TESTING, security=False)
    security = security_findings(rules, linked, others, marked)
    opted_in = _review.trunk_security_findings(repo_root).allowed
    on_branch = branch_commits(repo_root) if any(r.get("commits") for r in rows.values()) else set()

    entries = []
    for finding in reported:
        name = f"{prefix}/{finding.id}"
        entry: dict = {"id": name, "finding": finding.id, "severity": finding.severity,
                       "status": finding.status}
        is_security = name in security
        withheld = withheld_fields(is_security, opted_in)
        row = rows.get(finding.id)
        if row is None:
            entry = {**before.get(finding.id, {}), **entry}
        else:
            document_fix = _is_document_fix(row)
            problems += rule_problems(finding.id, row, rules, is_security, withheld,
                                      document_fix=document_fix)
            if document_fix:
                problems += _document_problems(spec_dir, review, finding.id, row["evidence"].get("ref"),
                                               before.get(finding.id, {}))
            commits, bad = resolve_commits(repo_root, finding.id, row.get("commits") or [], on_branch)
            problems += bad
            entry |= decision_fields(row, is_security, withheld, commits)
        if finding.id in links:
            entry["same_as"] = links[finding.id]
        if withheld and not entry.get("withheld"):
            withhold(entry)
        elif is_security:
            entry["security"] = True
        entries.append(entry)
    if problems:
        raise FindingsRefused(problems, _TABLE_HINT)
    return entries, security - set(linked) if withheld_fields(True, opted_in) else set()


def _links(
    prefix: str, reported: list[Reported], rows: dict[str, dict], before: dict[str, dict],
    earlier: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """What each finding's `same_as` names, and what is wrong with any the
    agent gave. An ID an earlier round has links to its latest entry there."""
    here = {f.id for f in reported}
    links, problems = {}, []
    for finding in here:
        given = rows[finding].get("same_as") if finding in rows else None
        if finding in earlier:
            links[finding] = earlier[finding]
            if given is not None:
                problems.append(f"{finding}: same_as can't be given, since an earlier round has "
                                f"{finding} and wfctl links to it")
        elif given == finding:
            problems.append(f"{finding}: same_as names itself")
        elif given is not None and given not in earlier and given not in here:
            problems.append(f"{finding}: same_as names {given}, which isn't a finding in this "
                            "round or an earlier one of this review")
        elif given is not None:
            links[finding] = earlier.get(given) or f"{prefix}/{given}"
        elif finding not in rows and "same_as" in before.get(finding, {}):
            links[finding] = before[finding]["same_as"]
    for finding in sorted(links):
        seen, step = {finding}, links[finding].removeprefix(f"{prefix}/")
        while step in links and step not in seen:
            seen.add(step)
            step = links[step].removeprefix(f"{prefix}/")
        if step == finding:
            problems.append(f"{finding}: same_as forms a loop")
    return links, sorted(problems)


def _is_document_fix(decision: dict) -> bool:
    """Whether a table's row or a stored entry is a fix shown by a file's
    identity, which is the only case where wfctl checks that identity."""
    return (decision.get("disposition") in ("applied", "accepted")
            and not decision.get("commits") and not decision.get("commit_count")
            and decision.get("evidence", {}).get("kind") == "doc")


def _rows_read(root: Path, review: str) -> dict[str, str]:
    """The identity of each input `review`'s current report says it read."""
    report = root / f"{review}.md"
    text = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
    return _plan_review.reviewed_identities(text)


def _document_problems(
    spec_dir: Path, review: str, finding: str, ref: str | None, stored: dict,
) -> list[str]:
    """What is wrong with a fix whose evidence is a file in the spec folder.

    The file is named by where it resolves, so `./plan.md` and a symlink are
    compared with the same reviewed row as `plan.md`.
    """
    match = _DOCUMENT.fullmatch(ref or "")
    if match is None:
        return [f"{finding}: a fix with no commit needs evidence.ref as "
                "`<file> <40-character identity>`"]
    named, given = match.groups()
    root = spec_dir.resolve()
    try:
        path = (root / named).resolve()
        if not path.is_relative_to(root):
            return [f"{finding}: {named} isn't in the spec folder"]
        if not path.is_file():
            return [f"{finding}: no file {named} in the spec folder"]
        name = path.relative_to(root).as_posix()
        if name == _TEST_PLAN:
            now = _plan_review.planned_part_identity(path)
            # Only the testing review records the part that its own write leaves alone.
            source, row = TESTING, f"{_TEST_PLAN} (planned part)"
        else:
            now, source, row = _plan_review.identity(path), review, name
        read = _rows_read(root, source).get(row)
        if (review, name) == (PLAN, _TEST_PLAN):
            # The testing report can be from an earlier round, since a plan review
            # runs when the testing reviewer can't. The plan review's own row shows
            # whether the file changed since, but not which part of it did.
            whole = _rows_read(root, PLAN).get(_TEST_PLAN)
            if whole is None or whole == "absent":
                source, row, read = PLAN, _TEST_PLAN, whole
            elif read is not None and whole == _plan_review.identity(path):
                source, read = PLAN, now
    except (OSError, RuntimeError, ValueError) as e:
        return [f"{finding}: can't read {named}: {e}"]
    # Checked when it was first stored. The testing reviewer can have read the
    # fixed test plan since, and its report then lists this same identity.
    if _is_document_fix(stored) and stored["evidence"].get("ref") == ref:
        return []
    # A security finding's identity was checked and then left out of the record,
    # so there is nothing here to compare this one with.
    keep = (f". The round already has a fix for {finding}, so leave {finding} out of the table to keep it"
            if _is_document_fix(stored) and "ref" not in stored["evidence"] else "")
    # Both files are always reviewed, so a missing row doesn't mean the fix added
    # the file. Any other file with no row can be one the fix added.
    if read is None and (name == _TEST_PLAN or (review, name) == (PLAN, "plan.md")):
        return [f"{finding}: no row in {source}.md gives the {row} that was reviewed, so wfctl "
                f"can't tell whether {name} changed. Cite the commit that fixed it, or leave {finding} out of the table "
                "to record it as undecided"]
    if given == read:
        return [f"{finding}: {given} is the {name} the review read, as {source}.md lists it, so it "
                f"shows no change{keep}"]
    if given != now:
        return [f"{finding}: {given} isn't {name}'s current identity, which is {now}{keep}"]
    return []
