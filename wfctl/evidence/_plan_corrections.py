"""How often a plan review finding's rule was already corrected (#1190).

`/plan-review` reassesses its approach before a third fix of one rule, so it
needs the number of earlier fixes. A report can't give it, since a finding that
reopens loses its `fixed` status and its earlier fix with it. The saved rounds
keep every fix, so the count comes from them, and it's unknown whenever some of
that history is missing (`plan-corrections-from-round-records`).

`count_plan` applies the rules to values that are already parsed, and
`read_history` reads the files. Generated histories test the first one without
writing a file for each.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from wfctl import _evidence

from ._findings import FindingsRefused
from ._rounds import PLAN, FINDING_ID, ROUND_ID, read_round, load_report, round_damage, unfenced, round_files

PLAN_FINDING = re.compile(r"PR-\d+", re.ASCII)


@dataclass(frozen=True)
class Entry:
    """One finding in one saved round. `same_as` is a finding's ID, and
    `link_round` the round whose entry the link names."""

    status: str
    disposition: str | None = None
    same_as: str | None = None
    link_round: int | None = None


@dataclass(frozen=True)
class SavedRound:
    at: datetime
    entries: dict[str, Entry]


@dataclass(frozen=True)
class Section:
    """One review's section of the scan file. `at` is None when its heading
    has no time wfctl can read. `complete` is whether it has a verdict and a
    coverage row, and `names` is each finding its list gives."""

    at: datetime | None
    reviewed: str | None
    heading: str = ""
    complete: bool = True
    names: frozenset[str] = frozenset()
    ran: bool = True


@dataclass(frozen=True)
class Baseline:
    """A reassessment's `Round` line. `round` is None when it can't be read."""

    finding: str
    round: int | None
    after: frozenset[str] = frozenset()
    text: str = ""


@dataclass(frozen=True)
class History:
    """What the files in the spec folder say. A round is None when its file
    can't be read, and `sections` is None when there's no scan file to read.
    `reported` is each finding's status in the current report, or None when
    there's no report to compare the latest round with."""

    rounds: dict[int, SavedRound | None]
    repeats: tuple[tuple[str, str], ...] = ()
    sections: tuple[Section, ...] | None = ()
    baselines: tuple[Baseline, ...] = ()
    lost: tuple[str, ...] = ()
    scan_problem: str = "scans/plan-review.md is missing"
    problems: tuple[str, ...] = ()
    reported: dict[str, str] | None = None
    damaged: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Gap:
    """One reason the count is unknown. A `lost` one holds for every finding
    and after a reassessment, since a link between any two may be gone."""

    text: str
    lost: bool = False


@dataclass(frozen=True)
class PlanCorrection:
    """One fix of one finding. `disposition` is None when the fix shows only
    as a later `fixed` status."""

    round: int
    finding: str
    disposition: str | None


@dataclass(frozen=True)
class PlanCount:
    finding: str
    corrections: tuple[PlanCorrection, ...]
    baseline: Baseline | None
    total: int
    total_known: bool
    missing: tuple[Gap, ...]
    # What the next reassessment's `Round` line names. None when the latest
    # round can't be read, so no line could be right.
    next_round: int | None
    next_after: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.corrections)

    @property
    def due(self) -> bool:
        return not self.missing and self.count >= 2

    @property
    def round_line(self) -> str | None:
        if self.next_round is None:
            return None
        after = f", after {', '.join(self.next_after)}" if self.next_after else ""
        return f"- Round: {self.next_round:03d}{after}"


class PlanNotRecorded(Exception):
    """The current report has no saved round, so its findings aren't in the history."""


# --- the rules ----------------------------------------------------------------------


def count_plan(history: History, finding: str) -> PlanCount:
    """How many times the rule behind `finding` was corrected since its last
    reassessment, with every reason that number can't be trusted."""
    rounds = history.rounds
    good = {n: r for n, r in sorted(rounds.items()) if r is not None}
    latest = max(rounds, default=0)
    family = _family(history, finding)
    made = _corrections(good, family)
    missing = [Gap(text) for text in history.problems]
    missing += _unlisted(history, finding)

    own = [line for line in history.baselines if line.finding in family]
    missing += [Gap(f"the `Round` line under {line.finding} can't be read: `{line.text}`")
                for line in own if line.round is None]
    # `max` keeps the first of two equal rounds, and the last in the file counts.
    baseline = max(reversed([line for line in own if line.round is not None]),
                   key=lambda line: line.round or 0, default=None)
    first = _start_without_baseline(good, family)
    start = first
    since = made
    if baseline is not None and baseline.round is not None:
        start = baseline.round
        missing += _baseline_problems(baseline, start, latest, rounds, made)
        since = [c for c in made if c.round > start or (c.round == start and c.finding not in baseline.after)]
    missing += _review_gaps(history, good, start, latest)
    missing += _lost(history, latest)

    readable = latest in good
    return PlanCount(
        finding=finding, corrections=tuple(since), baseline=baseline, total=len(made),
        total_known=not missing and not _review_gaps(history, good, min(first, start), latest),
        missing=tuple(missing), next_round=latest if readable else None,
        next_after=tuple(c.finding for c in made if c.round == latest) if readable else (),
    )


def _links(history: History) -> list[tuple[str, str]]:
    links = list(history.repeats)
    for saved in history.rounds.values():
        links += [(f, e.same_as) for f, e in (saved.entries if saved else {}).items()
                  if e.same_as and e.same_as != f]
    return links


def _family(history: History, finding: str) -> set[str]:
    """Every finding of one rule, following links in both directions."""
    family, links = {finding}, _links(history)
    while grown := {f for link in links if family & set(link) for f in link} - family:
        family |= grown
    return family


def _corrections(good: dict[int, SavedRound], family: set[str]) -> list[PlanCorrection]:
    """Every fix of the rule, whether it worked or not, by round and then by ID."""
    found = []
    for finding in family:
        listed = [(n, saved.entries[finding]) for n, saved in good.items() if finding in saved.entries]
        for i, (n, entry) in enumerate(listed):
            later = listed[i + 1][1].status if i + 1 < len(listed) else None
            if entry.status == "fixed":
                # Every later report lists a fixed finding again, and only the
                # first one can be the fix itself.
                if i == 0:
                    found.append(PlanCorrection(n, finding, None))
            elif entry.disposition in ("applied", "accepted"):
                found.append(PlanCorrection(n, finding, entry.disposition))
            elif later == "fixed":
                found.append(PlanCorrection(n, finding, None))
    return sorted(found, key=lambda c: (c.round, c.finding))


def _start_without_baseline(good: dict[int, SavedRound], family: set[str]) -> int:
    """The latest round from before the rule was raised, or 0 for the first
    review. Nothing before it can hold a fix of the rule."""
    raised = min((n for n, saved in good.items() if family & set(saved.entries)), default=0)
    return max((n for n in good if n < raised), default=0)


def _baseline_problems(
    line: Baseline, start: int, latest: int, rounds: dict[int, SavedRound | None], made: list[PlanCorrection],
) -> list[Gap]:
    """What makes a `Round` line wrong. One that names a lost round is covered
    by the loss itself."""
    if not 1 <= start <= latest:
        return [Gap(f"the `Round` line under {line.finding} names round {start:03d}, which isn't saved")]
    if rounds.get(start) is None:
        return []
    fixed = {c.finding for c in made if c.round == start}
    return [Gap(f"the `Round` line under {line.finding} names {name}, which has no correction in "
                f"round {start:03d}") for name in sorted(line.after - fixed)]


def _saved_findings(history: History) -> set[str]:
    return {f for saved in history.rounds.values() if saved for f in saved.entries}


def _unlisted(history: History, finding: str) -> list[Gap]:
    """The named finding, when nothing lists it and no link names it. `_lost`
    gives the reason for one that a link names."""
    if finding in _saved_findings(history) or any(finding == b for _, b in _links(history)):
        return []
    return [Gap(f"no saved round lists {finding}")]


def _lost(history: History, latest: int) -> list[Gap]:
    """Every sign that a link between two findings may be gone. The lost file
    is the only place that says what it held, so wfctl doesn't guess which
    losses are harmless."""
    said = []
    for n in range(1, latest + 1):
        if history.rounds.get(n) is None:
            how = "can't be read" if n in history.rounds else "is missing"
            said.append(f"round {n:03d} is lost: its file {how}")
    said += [f"a round is lost: plan.md says `{line}`" for line in history.lost]
    said += _damaged(history, latest)
    saved = _saved_findings(history)
    current = history.rounds.get(latest)
    if current is not None:
        said += [f"the report leaves out {f}, so a link may be lost" for f in sorted(saved - set(current.entries))]
    said += [f"no saved round lists {b}, which {a} repeats, so a link may be lost"
             for a, b in sorted(set(_links(history))) if b not in saved]
    return [Gap(text, lost=True) for text in said]


def _damaged(history: History, latest: int) -> list[str]:
    """What's wrong with a round that can be read but isn't what wfctl wrote.

    Nothing in a round file shows that an entry is gone, so this compares it with
    everything else that names the entry: the current report, for the latest
    round, and for every round a later link, the rounds on both sides of it, and
    the review's own scan section. Recording a later round replaces the report
    and links past the loss, so no one of them is enough."""
    said = []
    current = history.rounds.get(latest)
    if current is not None and history.reported is not None:
        said += [f"round {latest:03d} is damaged: {problem}" for problem in
                 round_damage(history.reported, {f: e.status for f, e in current.entries.items()})]
    left_out: dict[tuple[int, str], str] = {}
    linked: dict[tuple[int, str], int] = {}
    for n, saved in sorted(history.rounds.items()):
        for entry in saved.entries.values() if saved else ():
            if entry.same_as and entry.link_round is not None:
                linked.setdefault((entry.link_round, entry.same_as), n)
    for (n, finding), by in sorted(linked.items()):
        named = history.rounds.get(n)
        # `_lost` already names a round with no file.
        if named is not None and finding not in named.entries:
            left_out[n, finding] = f"round {by:03d} links to"
    good = {n: saved for n, saved in sorted(history.rounds.items()) if saved is not None}
    for finding in _saved_findings(history):
        listed = [n for n, saved in good.items() if finding in saved.entries]
        for before, after in zip(listed, listed[1:]):
            for n in (n for n in good if before < n < after):
                left_out.setdefault((n, finding), f"rounds {before:03d} and {after:03d} list")
    for n, names in _named_in_scan(history, good).items():
        for finding in names - set(good[n].entries):
            left_out.setdefault((n, finding), "its section in scans/plan-review.md names")
    return said + [f"round {n:03d} is damaged: it leaves out {finding}, which {where}"
                   for (n, finding), where in sorted(left_out.items())]


def _named_in_scan(history: History, good: dict[int, SavedRound]) -> dict[int, frozenset[str]]:
    """The findings each round's own scan section lists. A section that two
    rounds could both own shows nothing about either."""
    sections = history.sections or ()
    own = {n: max((i for i, s in enumerate(sections) if s.at and s.at <= saved.at), default=None)
           for n, saved in good.items()}
    owners = list(own.values())
    return {n: sections[i].names for n, i in own.items() if i is not None and owners.count(i) == 1}


def _review_gaps(history: History, good: dict[int, SavedRound], start: int, latest: int) -> list[Gap]:
    """The reviews after round `start` that have no round, and the rounds that
    have no review. Each round is matched to its own section, since comparing
    two totals misses one of each."""
    if start >= latest or latest not in good:
        return []
    if history.sections is None:
        return [Gap(history.scan_problem)]
    sections: list[Section] = []
    for section in history.sections:
        # The scan mode writes a second section from the same report, and only
        # while the file has no complete one, as `scan_reason` reads it. After
        # that, the same inputs mean another review.
        short = sections and not any(s.complete for s in sections)
        if short and section.reviewed and section.reviewed == sections[-1].reviewed:
            sections[-1] = replace(sections[-1], complete=section.complete)
        else:
            sections.append(section)
    began = good[start].at if start in good else None
    last = good[latest].at
    times = [s.at for s in sections]
    edge = max((i for i, at in enumerate(times) if at and began and at <= began), default=-1)

    said = [f"the time in `{s.heading}` can't be read" for s in sections[edge + 1:] if s.at is None]
    owned: set[int] = set()
    for n in range(start + 1, latest + 1):
        if n not in good:
            continue
        own = max((i for i, at in enumerate(times) if at and at <= good[n].at), default=-1)
        if own <= edge or own in owned:
            said.append(f"round {n:03d} has no section in scans/plan-review.md")
        else:
            owned.add(own)
    said += [f"the review at {at:%Y-%m-%dT%H:%MZ} has no saved round" for i, at in enumerate(times)
             if i > edge and at and at <= last and i not in owned]
    return [Gap(text) for text in said]


# --- the files ----------------------------------------------------------------------

_HEADING = re.compile(r"### (PR-\d+)\b", re.ASCII)
_REPEATS = re.compile(r"\s*- Repeats:([^(]*)")
# One finding in a scan section's list, such as `- **PR-003, BLOCKER, open.**`.
_LISTED = re.compile(r"- \**(PR-\d+)\b", re.ASCII)
# Nine digits, since `int` refuses a very long number.
_ROUND = re.compile(r"- Round:\s*(\d{1,9})(?:,\s*after\s+(PR-\d+(?:\s*,\s*PR-\d+)*))?\s*", re.ASCII)
# A line that opens with these words is a loss, whatever follows. A sentence read
# as one costs the maintainer a question, and the reason quotes it so it can be
# reworded. A line that's missed leaves the count known and too low. The one
# exception is a heading of the bare words, which can be a family's title.
_LOST_ROUND = re.compile(r"(?:[\W\d_]|\[x\])*lost[\W_]+rounds?(?![a-z])", re.ASCII | re.IGNORECASE)
_LOST_TITLE = re.compile(r"#+\s+lost rounds?\s*", re.IGNORECASE)


def count_plan_corrections(spec_dir: Path, finding: str) -> PlanCount:
    """The count for `finding` from the files in `spec_dir`, as `read_history`
    and `count_plan` give it."""
    return count_plan(read_history(spec_dir), finding)


def read_history(spec_dir: Path) -> History:
    """What the files in `spec_dir` say about its plan reviews.

    A damaged file becomes a reason in the count. Only the report itself
    raises, since nothing can be counted from one that can't be read or that
    nobody recorded.
    """
    data, findings = load_report(spec_dir, PLAN)
    digest = hashlib.sha256(data).hexdigest()
    rounds: dict[int, SavedRound | None] = {}
    recorded = None
    for number, path in round_files(spec_dir, PLAN):
        try:
            record = read_round(PLAN, number, path)
        except FindingsRefused:
            rounds[number] = recorded = None
            continue
        at = _minute(record["recorded_at"])
        rounds[number] = None if at is None else SavedRound(at, {
            e["finding"]: Entry(e["status"], e.get("disposition"), *_link(e.get("same_as"))) for e in record["entries"]})
        recorded = record["reports"].get(f"{PLAN}.md") if at else None
    # An unreadable latest round can't say which report it was recorded from.
    # It's reported as lost instead.
    if not rounds or (rounds[max(rounds)] is not None and recorded != digest):
        raise PlanNotRecorded

    sections, scan_problem = _sections(spec_dir / "scans" / "plan-review.md")
    baselines, lost, problems = _reassessments(spec_dir / "plan.md")
    return History(rounds, _repeats(data.decode("utf-8", errors="replace")), sections, baselines,
                   lost, scan_problem, problems, {f.id: f.status for f in findings})


def _link(same_as: str | None) -> tuple[str | None, int | None]:
    """The finding and the round a stored link names."""
    named = ROUND_ID.fullmatch(same_as or "")
    return (named.group(3), int(named.group(2))) if named else (None, None)


def _minute(text: str) -> datetime | None:
    """A time to the minute, since a scan heading has no seconds."""
    try:
        at = datetime.fromisoformat(text.strip())
        return at.astimezone(timezone.utc).replace(second=0, microsecond=0) if at.tzinfo else None
    except (ValueError, OverflowError):  # a time near year 1 or 9999 can overflow in UTC
        return None


def _lines(text: str, indented: bool = False) -> list[str]:
    """The lines outside every code block. `indented` keeps a line four spaces
    in, which can be a nested list item."""
    lines = text.splitlines()
    return [lines[i] for i in unfenced(lines)[0] if indented or not lines[i].startswith("    ")]


def _never_closes(text: str) -> bool:
    """Whether a code block runs to the end of the file, hiding what's after it."""
    return unfenced(text.splitlines())[1] is not None


def _repeats(text: str) -> tuple[tuple[str, str], ...]:
    found, finding = [], None
    for line in _lines(text):
        if line.startswith("#"):
            heading = _HEADING.match(line)
            finding = heading.group(1) if heading else None
        elif finding and (link := _REPEATS.match(line)):
            # The family name in parentheses can mention another finding.
            found += [(finding, f"PR-{number}") for number in FINDING_ID[PLAN].findall(link.group(1))]
    return tuple(found)


def _sections(path: Path) -> tuple[tuple[Section, ...] | None, str]:
    """Each review that ran, in file order, or None and what's wrong with the file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None, "scans/plan-review.md is missing"
    except OSError:
        return None, "scans/plan-review.md can't be read"
    if _never_closes(text):
        return None, "scans/plan-review.md has a code block that never closes"
    found: list[Section] = []
    heading, reviewed, ran = None, None, True
    body: list[str] = []
    for line in [*_lines(text), "## end"]:
        if re.match(r"##?\s", line):
            if heading is not None and ran:
                found.append(Section(_minute(heading.removeprefix("## Review")), reviewed, heading,
                                     _evidence.scan_text_reason("\n".join(body)) is None,
                                     frozenset(m.group(1) for m in map(_LISTED.match, body) if m)))
            is_review = re.match(r"## Review\b", line)
            heading, reviewed, ran, body = line.rstrip() if is_review else None, None, True, []
        elif line.startswith("- Reviewed:") and reviewed is None:
            reviewed = line.removeprefix("- Reviewed:").strip()
        elif re.match(r"- Review type:\s*not run\b", line):
            ran = False
        body.append(line)
    return tuple(found), ""


def _under_reassessment(text: str) -> list[str]:
    """The lines of the plan's `## Reassessment` section, with its heading. It's
    cut out before any line is read, so nothing else in the plan can change a
    count."""
    found, inside = [], False
    for line in _lines(text, indented=True):
        if re.match(r"##?\s", line):
            inside = line.rstrip() == "## Reassessment"
        if inside:
            found.append(line)
    return found


def _reassessments(path: Path) -> tuple[tuple[Baseline, ...], tuple[str, ...], tuple[str, ...]]:
    """The `Round` and `Lost round` lines under the plan's `## Reassessment`,
    and what's wrong with the file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return (), (), ()
    except OSError:
        return (), (), ("plan.md can't be read",)
    if _never_closes(text):
        return (), (), ("plan.md has a code block that never closes",)
    baselines: list[Baseline] = []
    lost: list[str] = []
    finding = None
    for line in _under_reassessment(text):
        is_lost = bool(_LOST_ROUND.match(line)) and not _LOST_TITLE.fullmatch(line)
        if is_lost:
            lost.append(line.strip())
        if line.startswith(("## ", "### ")) or (is_lost and line.startswith("#")):
            heading = _HEADING.match(line)
            finding = heading.group(1) if heading else None
        elif finding and line.startswith("- Round:"):
            given = _ROUND.fullmatch(line)
            after = re.findall(r"PR-\d+", given.group(2) or "", re.ASCII) if given else []
            baselines.append(Baseline(finding, int(given.group(1)) if given else None, frozenset(after), line.rstrip()))
    return tuple(baselines), tuple(lost), ()
