"""The correction count against generated histories (#1190).

Reviews kept finding one more history where the count came out too low, and each
fix covered only that history. These tests generate the histories instead. The
generator plays reviews forward and keeps its own log of every fix, so the
expected count never comes from the rules under test. The two histories the
maintainer asked to keep are fixed cases in `test_plan_corrections.py`.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import product
from typing import Any, Iterator

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from wfctl.evidence import _plan_corrections as pc

# The same histories on every run, so a red build is never a lucky draw.
FIXED = settings(max_examples=400, deadline=None, database=None, derandomize=True)
START = datetime(2026, 12, 1, tzinfo=timezone.utc)

DISPOSITIONS = ("deferred", "rejected")
DAMAGE = ("deleted", "unreadable", "bad-time", "no-scan", "no-section", "changed")


def _at(minute: int) -> datetime:
    return START + timedelta(minutes=minute)


def _root(links: dict[str, str], finding: str) -> str:
    while finding in links:
        finding = links[finding]
    return finding


class Case:
    """One generated history, and what really happened in it.

    `since`, `total`, `start`, and `first` are by finding. `start` is the review
    its rule's baseline names, and `first` the review that first raised the rule.
    `reviews` maps each recorded review to its round, and `left_out` is every
    finding a round lists and the current report doesn't.
    """

    def __init__(self) -> None:
        self.rounds: dict[int, pc.SavedRound | None] = {}
        self.sections: list[pc.Section] | None = []
        self.repeats: dict[str, str] = {}
        self.baselines: list[pc.Baseline] = []
        self.since: dict[str, int] = {}
        self.total: dict[str, int] = {}
        self.start: dict[str, int | None] = {}
        self.first: dict[str, int] = {}
        self.reviews: dict[int, int] = {}
        self.last = 0
        self.unrecorded: int | None = None
        self.left_out: set[str] = set()
        self.fixes: list[tuple[int, str]] = []
        # What the checksum list says is wrong with each round.
        self.marked: dict[int, str] = {}
        # What `damaged` did: its kind, the review it hit, and whether a link
        # between two findings may be gone with it.
        self.kind = ""
        self.hit: int | None = None
        self.link_gone = False

    @property
    def history(self) -> pc.History:
        return pc.History(dict(self.rounds), tuple(self.repeats.items()),
                          None if self.sections is None else tuple(self.sections), tuple(self.baselines),
                          damaged=self.marked)

    def listed(self, finding: str) -> bool:
        return any(r is not None and finding in r.entries for r in self.rounds.values())


@st.composite
def histories(draw: Any, damage: bool = False) -> Case:
    """Plays 1 to 6 reviews forward. Each can raise, carry, reopen, fix, or leave
    out findings, and a reassessment can follow any fix."""
    case = Case()
    n = case.last = draw(st.integers(1, 6))
    repeats: dict[str, str] = {}
    same: dict[str, str] = {}
    both: dict[str, str] = {}
    status: dict[str, str] = {}
    silent: set[str] = set()
    just_fixed: set[str] = set()
    # Every finding a saved round lists.
    saved_before: set[str] = set()
    log: list[tuple[int, str]] = []
    held: dict[str, tuple[int, set[int]]] = {}
    clock = 0
    skip = draw(st.integers(1, n)) if damage and draw(st.booleans()) else None
    assert case.sections is not None
    entries: dict[str, pc.Entry] = {}
    for i in range(1, n + 1):
        clock += 10
        # Only a finding a saved round lists is left out, since the files show
        # no trace of any other. It's rare in the last report, where it makes
        # every count unknown.
        left = {f for f in sorted(saved_before) if draw(st.integers(0, 4 if i < n else 24)) == 0}
        for f in status:
            if f in left:
                continue
            if f in silent:
                status[f] = "fixed"
            elif f in just_fixed:
                status[f] = draw(st.sampled_from(["fixed", "open"]))
            elif status[f] == "fixed" and draw(st.integers(0, 2)) == 0:
                status[f] = "open"
        silent &= left
        just_fixed &= left
        for _ in range(draw(st.integers(0 if status else 1, 3))):
            f = f"PR-{len(status) + 1:03d}"
            if status and draw(st.integers(0, 3)):
                both[f] = draw(st.sampled_from(sorted(status)))
                (repeats if draw(st.integers(0, 2)) else same)[f] = both[f]
            status[f] = "fixed" if draw(st.integers(0, 7)) == 0 else "open"
            case.first.setdefault(_root(both, f), i)
            if status[f] == "fixed":
                log.append((i, f))
        # A review can read the same inputs as the one before it.
        reviewed = case.sections[-1].reviewed if case.sections and draw(st.integers(0, 3)) == 0 else f"r{i}"
        case.sections.append(pc.Section(_at(clock), reviewed, f"## Review {i}"))
        # The recorder keeps a given link only in the finding's first saved
        # round. Each later entry links to the finding's own earlier one.
        number = len(case.rounds) + 1
        entries = {}
        for f, s in status.items():
            if f not in left:
                named = f if f in saved_before else same.get(f)
                entries[f] = pc.Entry(s, None, named)
        recorded = i != skip
        for f in draw(st.permutations([f for f in sorted(entries) if entries[f].status == "open"])):
            move = draw(st.sampled_from(["none", "applied", "accepted", "applied", "other", "silent"]))
            if move in ("applied", "accepted"):
                entries[f] = replace(entries[f], disposition=move)
                just_fixed.add(f)
                log.append((i, f))
            elif move == "other":
                entries[f] = replace(entries[f], disposition=draw(st.sampled_from(DISPOSITIONS)))
            elif move == "silent" and i < n:
                silent.add(f)
                log.append((i, f))
            if recorded and draw(st.integers(0, 4)) == 0:
                top = _root(both, f)
                mine = {k for k, (j, g) in enumerate(log) if _root(both, g) == top and not (j == i and g in silent)}
                after = frozenset(log[k][1] for k in mine if log[k][0] == i)
                case.baselines.append(pc.Baseline(f, number, after))
                held[top] = (i, mine)
        if not recorded:
            case.unrecorded = i
            continue
        case.reviews[i] = number
        case.rounds[number] = pc.SavedRound(_at(clock + draw(st.integers(0, 4))), entries)
        saved_before.update(entries)
        # The scan mode copies a section only while the file has no complete one.
        if len(case.sections) == 1 and draw(st.integers(0, 2)) == 0:
            case.sections[-1] = replace(case.sections[-1], complete=False)
            case.sections.append(pc.Section(_at(clock + 6), reviewed, f"## Review {i}, again"))
    if draw(st.booleans()):
        # File order says nothing about which round is later.
        case.baselines.sort(key=lambda line: -(line.round or 0))
    if draw(st.integers(0, 5)) == 0:
        case.sections.append(pc.Section(_at(clock + 8), "later", "## Review later"))
    case.repeats = {f: g for f, g in repeats.items() if f in entries}
    case.left_out = {f for r in case.rounds.values() if r for f in r.entries} - set(entries)
    case.fixes = log
    for f in status:
        top = _root(both, f)
        start, done = held.get(top, (None, set()))
        mine = {k for k, (_, g) in enumerate(log) if _root(both, g) == top}
        case.since[f], case.total[f] = len(mine - done), len(mine)
        case.start[f], case.first[f] = start, case.first[top]
    return case


def _of(section: pc.Section, review: int | None) -> bool:
    """Whether `section` is the review's own, or the scan mode's copy of it."""
    return section.heading in (f"## Review {review}", f"## Review {review}, again")


@st.composite
def damaged(draw: Any) -> Case:
    """A history with one review nobody recorded, or one file damaged after."""
    case: Case = draw(histories(damage=True))
    case.link_gone = bool(case.left_out)
    if case.unrecorded is not None:
        case.kind, case.hit = "unrecorded", case.unrecorded
        return case
    case.kind = draw(st.sampled_from(DAMAGE))
    case.hit = draw(st.sampled_from(sorted(case.reviews)))
    number = case.reviews[case.hit]
    assert case.sections is not None
    if case.kind in ("deleted", "unreadable"):
        gone = case.rounds[number]
        assert gone is not None
        later = {f for n, r in case.rounds.items() if r and n > number for f in r.entries}
        case.link_gone |= any(e.same_as not in (None, f) and f in later for f, e in gone.entries.items())
    if case.kind == "deleted":
        del case.rounds[number]
    elif case.kind == "unreadable":
        case.rounds[number] = None
    elif case.kind == "bad-time":
        case.sections = [replace(s, at=None) if _of(s, case.hit) else s for s in case.sections]
    elif case.kind == "no-section":
        case.sections = [s for s in case.sections if not _of(s, case.hit)]
    elif case.kind == "changed":
        saved = case.rounds[number]
        assert saved is not None
        # Any entry can go, and the list is the only thing that says so.
        gone = draw(st.sampled_from(sorted(saved.entries))) if saved.entries else None
        case.rounds[number] = replace(saved, entries={f: e for f, e in saved.entries.items() if f != gone})
        case.marked[number] = "changed after wfctl saved it"
    else:
        case.sections, case.hit = None, None
    return case


def _count(case: Case, finding: str) -> pc.PlanCount | None:
    """The count, or None when the latest review has no file. The command refuses
    that one, since the report then has no saved round."""
    if case.kind in ("deleted", "unrecorded") and case.hit == case.last:
        return None
    return pc.count_plan(case.history, finding)


def _unplaced(case: Case, start: int) -> bool:
    """Whether the review nobody recorded could have run after review `start`
    was saved. It could when every round from the one after it up to `start` was
    saved in the minute of its own review."""
    if case.kind != "unrecorded" or case.hit is None or case.hit >= start:
        return False
    ran = {s.heading: s.at for s in case.sections or ()}
    saved = {i: case.rounds[case.reviews[i]] for i in range(case.hit + 1, start + 1)}
    return all(r is not None and r.at == ran[f"## Review {i}"] for i, r in saved.items())


def _kinds(case: Case) -> set[str]:
    """Which of the histories that matter `case` is."""
    found = {"left-out"} if case.left_out else set()
    found |= {"fixed-twice"} if len(case.fixes) > len({f for _, f in case.fixes}) else set()
    found |= {"rule-fixed-3-times"} if max(case.total.values()) >= 3 else set()
    found |= {"reassessed"} if case.baselines else set()
    if case.kind == "unrecorded" and case.sections and len({s.reviewed for s in case.sections}) < len(case.sections):
        found.add("unrecorded, same inputs")
    if case.kind:
        found |= {"lost-link"} if case.link_gone and not case.left_out else set()
        for start in (s for s in case.start.values() if s is not None):
            side = "any" if case.hit is None else "before" if case.hit < start else "after"
            if case.hit != start:
                found.add(f"{case.kind} {side}")
    return found


def test_the_generated_histories_include_the_ones_that_matter() -> None:
    """C58. A property passes on histories that never hold the hard case."""
    seen: set[str] = set()

    @settings(FIXED, max_examples=1500)
    @given(histories(), damaged())
    def collect(whole: Case, hurt: Case) -> None:
        seen.update(_kinds(whole), _kinds(hurt))

    collect()

    sides = {f"{kind} {side}" for kind in ("deleted", "unreadable", "bad-time", "no-section", "unrecorded", "changed")
             for side in ("before", "after")}
    assert seen >= sides | {"no-scan any", "left-out", "fixed-twice", "rule-fixed-3-times", "reassessed", "lost-link",
                            "unrecorded, same inputs"}


@FIXED
@given(histories())
def test_a_complete_history_gives_the_number_of_fixes_made(case: Case) -> None:
    """C52. A report that leaves a finding out may have dropped its link too, so
    that one history is never known. An older `Round` line can then name a
    finding that no longer looks related, which adds a reason of its own."""
    for finding in case.since:
        got = pc.count_plan(case.history, finding)
        if case.left_out:
            assert any(gap.lost for gap in got.missing), got
        else:
            assert got.missing == (), got
            assert (got.count, got.total) == (case.since[finding], case.total[finding]), got


@FIXED
@given(histories())
def test_one_more_fix_adds_one_to_its_own_rule_and_nothing_else(case: Case) -> None:
    """C53."""
    assume(not case.left_out)
    latest = case.rounds[max(case.rounds)]
    assert latest is not None
    free = [f for f, e in latest.entries.items() if e.status == "open" and e.disposition is None]
    assume(free)
    before = {f: pc.count_plan(case.history, f).count for f in case.since}
    links = {f: g for f, g in case.repeats.items()}
    links |= {f: e.same_as for r in case.rounds.values() if r for f, e in r.entries.items()
              if e.same_as and e.same_as != f}

    latest.entries[free[0]] = replace(latest.entries[free[0]], disposition="applied")

    for finding in case.since:
        same_rule = _root(links, finding) == _root(links, free[0])
        assert pc.count_plan(case.history, finding).count == before[finding] + same_rule, finding


@FIXED
@given(damaged())
def test_a_known_count_is_never_lower_than_the_fixes_made(case: Case) -> None:
    """C54. A count that's too low lets a third fix through."""
    for finding, since in case.since.items():
        got = _count(case, finding)
        assert got is None or got.missing or got.count >= since, got


@FIXED
@given(damaged())
def test_damage_matters_only_from_where_the_history_starts(case: Case) -> None:
    """C54. A count that's unknown for no reason asks the maintainer for nothing."""
    whole = [i for i in case.reviews if case.kind not in ("deleted", "unreadable") or i != case.hit]
    for finding in case.since:
        got = _count(case, finding)
        if got is None:
            continue
        start = case.start[finding]
        if start is None:
            # The last whole round from before the rule was raised.
            start = max((i for i in whole if i < case.first[finding]), default=0)
        if case.link_gone or not case.listed(finding) or case.kind in ("deleted", "unreadable", "changed"):
            assert got.missing, got
        elif case.kind == "no-scan":
            assert bool(got.missing) == (start != case.last), got
        else:
            assert case.hit is not None
            # A time nobody can read in the starting round's own section could
            # also be a later review that nobody recorded.
            after = case.hit > start or (case.kind == "bad-time" and case.hit == start)
            assert bool(got.missing) == ((after or _unplaced(case, start)) and start != case.last), got


@FIXED
@given(damaged())
def test_copying_the_printed_line_always_settles_the_count(case: Case) -> None:
    """C55. Otherwise the maintainer is asked the same question again."""
    for finding in case.since:
        got = _count(case, finding)
        if got is None or got.next_round is None or not case.listed(finding):
            continue
        line = pc.Baseline(finding, got.next_round, frozenset(got.next_after))

        after = pc.count_plan(replace(case.history, baselines=(*case.baselines, line)), finding)

        # Only a loss outlives a reassessment, and the agent reuses the answer
        # it has for that.
        assert all(gap.lost for gap in after.missing), after
        assert after.count == 0, after


# --- reviews less than a minute apart -------------------------------------------------


def _close_reviews() -> Iterator[tuple[pc.History, bool, bool]]:
    """Every history of 2 to 4 reviews that each start and are saved 0 or 1
    minute after the step before, with any of them unrecorded but the last. Each
    comes with whether a review before the baseline was missed, and one after."""
    for n in (2, 3, 4):
        for gaps, delays, kept in product(product((0, 1), repeat=n), product((0, 1), repeat=n),
                                          product((True, False), repeat=n - 1)):
            clock, sections, rounds, reviews = 0, [], {}, []
            for i, saved in enumerate((*kept, True)):
                clock += gaps[i]
                sections.append(pc.Section(_at(clock), f"r{i}", f"## Review {i}"))
                if saved:
                    clock += delays[i]
                    reviews.append(i)
                    rounds[len(reviews)] = pc.SavedRound(_at(clock), {"PR-001": pc.Entry("open")})
            for number, review in enumerate(reviews[:-1], 1):
                yield (pc.History(dict(rounds), (), tuple(sections), (pc.Baseline("PR-001", number),)),
                       not all(kept[:review]), not all(kept[review + 1:]))


def test_no_missed_review_goes_unseen_however_close_the_reviews_are() -> None:
    """C86. The histories above keep reviews 10 minutes apart, so none of them
    could show a missed review in the minute of the starting round's save. This
    is never the only reason a complete history is unknown, so it asks the
    maintainer nothing new about one."""
    seen = 0
    for history, before, after in _close_reviews():
        said = [gap.text for gap in pc.count_plan(history, "PR-001").missing]
        if after:
            seen += 1
            assert said, history
        elif not before:
            assert not said or any("may have run after" not in text for text in said), history
    assert seen > 100
