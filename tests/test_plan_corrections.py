"""The count of earlier corrections of a plan review finding's rule (#1190).

`/plan-review` used to have the agent count `fixed` findings in the report, and
a finding that reopened took its earlier fix out of that count. These tests hold
the count to the saved rounds, and to saying it's unknown when a round, a
review, or a link between two findings is missing. The case numbers are the ones
in the feature's test plan.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from tests.test_findings import repo
from tests.test_rounds import plan_report, spec
from wfctl._plan_review import identity
from wfctl.cli import app
from wfctl.evidence import _plan_corrections as pc

__all__ = ["repo", "spec"]

runner = CliRunner()
START = datetime(2026, 12, 1, tzinfo=timezone.utc)
ONE, TWO, THREE, FOUR, FIVE = (f"PR-{n:03d}" for n in range(1, 6))


def at(minute: int) -> datetime:
    return START + timedelta(minutes=minute)


def entry(value: object) -> pc.Entry:
    """`open`, `fixed`, or a disposition of an open finding, with an optional link."""
    said, link = value if isinstance(value, tuple) else (value, None)
    return pc.Entry(said, None, link) if said in ("open", "fixed") else pc.Entry("open", said, link)


def sections(*minutes: int | None) -> tuple[pc.Section, ...]:
    return tuple(pc.Section(None if m is None else at(m), f"r{i}", f"## Review {m}")
                 for i, m in enumerate(minutes))


def history(rounds: dict[int, dict | None], times: dict[int, int] | None = None, **more: object) -> pc.History:
    """Round `n` is saved at minute `n * 10`, with a scan section at the same
    minute, unless `times` or `sections` says otherwise."""
    when = {n: n * 10 for n in rounds} | (times or {})
    found = {n: None if r is None else pc.SavedRound(at(when[n]), {f: entry(v) for f, v in r.items()})
             for n, r in rounds.items()}
    more.setdefault("sections", sections(*(when[n] for n in sorted(rounds))))
    return pc.History(found, **more)  # type: ignore[arg-type]


def known(h: pc.History, finding: str) -> tuple[int, int]:
    """The count and the total, where nothing is missing."""
    got = pc.count_plan(h, finding)
    assert got.missing == (), got
    return got.count, got.total


def gaps(h: pc.History, finding: str) -> list[str]:
    """Why the count is unknown, which has to be for some reason."""
    got = pc.count_plan(h, finding)
    assert got.missing, got
    assert not got.due
    return [gap.text for gap in got.missing]


def base(finding: str, number: int | None, *after: str) -> pc.Baseline:
    return pc.Baseline(finding, number, frozenset(after), "- Round: two")


# --- what counts as a correction --------------------------------------------------


def test_a_reopened_finding_keeps_both_corrections() -> None:
    """C1. Counting `fixed` findings in the report gives 1 here, so the third
    fix went ahead with no reassessment."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "fixed", TWO: "applied"}, 3: {ONE: "open", TWO: "fixed"}},
                repeats=((TWO, ONE),))

    assert known(h, ONE) == known(h, TWO) == (2, 2)
    assert pc.count_plan(h, ONE).corrections == (
        pc.PlanCorrection(1, ONE, "applied"), pc.PlanCorrection(2, TWO, "applied"))


def test_a_finding_carried_as_fixed_counts_once() -> None:
    """C2. Every later report lists a fixed finding again."""
    h = history({1: {ONE: "fixed"}, 2: {ONE: "fixed"}, 3: {ONE: "fixed"}})

    assert known(h, ONE) == (1, 1)


def test_the_count_is_the_same_from_either_end_of_a_link() -> None:
    """C3. `Repeats` names the earlier finding, so reading it one way only
    misses every later one."""
    repeats = history({1: {ONE: "applied", TWO: "open"}}, repeats=((TWO, ONE),))
    same_as = history({1: {ONE: "applied", TWO: ("open", ONE)}})

    for h in (repeats, same_as):
        assert known(h, ONE) == known(h, TWO) == (1, 1)


def test_a_finding_with_no_link_isnt_counted() -> None:
    """C4."""
    h = history({1: {ONE: "applied", TWO: "open"}})

    assert known(h, TWO) == (0, 0)


@pytest.mark.parametrize("then", ["open", "fixed", None])
@pytest.mark.parametrize("decided", ["applied", "accepted", "deferred", "rejected", "open"])
def test_only_a_fix_counts(decided: str, then: str | None) -> None:
    """C5. A deferred finding that the next round calls fixed was fixed by
    something, and one that stays open wasn't."""
    h = history({1: {ONE: decided}} | ({2: {ONE: then}} if then else {}))

    assert known(h, ONE)[0] == (1 if decided in ("applied", "accepted") or then == "fixed" else 0)


def test_one_finding_fixed_twice_counts_twice() -> None:
    """C59. A fix that didn't work is still a correction of the rule."""
    stayed = history({1: {ONE: "applied"}, 2: {ONE: "applied"}, 3: {ONE: "open"}})
    reopened = history({1: {ONE: "applied"}, 2: {ONE: "fixed"}, 3: {ONE: "applied"}, 4: {ONE: "fixed"}})

    assert known(stayed, ONE) == known(reopened, ONE) == (2, 2)


# --- when the history is missing something ------------------------------------------


def test_an_unrecorded_review_makes_the_count_unknown() -> None:
    """C6. Between two rounds, and before the first."""
    between = history({1: {ONE: "applied"}, 2: {ONE: "open"}}, {2: 30}, sections=sections(10, 20, 30))
    before = history({1: {ONE: "applied"}}, sections=sections(5, 10))

    assert gaps(between, ONE) == ["the review at 2026-12-01T00:20Z has no saved round"]
    assert gaps(before, ONE) == ["the review at 2026-12-01T00:05Z has no saved round"]
    assert pc.count_plan(between, ONE).count == 1


def test_an_id_no_round_lists_makes_the_count_unknown() -> None:
    """C8. A typo would otherwise read as a rule nobody has corrected."""
    h = history({1: {ONE: "applied"}})
    linked = history({1: {ONE: "applied", FIVE: "applied"}}, repeats=((FIVE, FOUR),))

    assert gaps(h, "PR-009") == ["no saved round lists PR-009"]
    for found in (linked, replace(linked, baselines=(base(FIVE, 1, FIVE),))):
        assert gaps(found, FIVE) == ["no saved round lists PR-004, which PR-005 repeats, so a link may be lost"]


def test_an_unrecorded_review_from_before_the_rule_is_ignored() -> None:
    """C9. The latest round that lists none of the rule's findings shows that
    nothing before it matters."""
    before = history({1: {FIVE: "open"}, 2: {FIVE: "open", ONE: "applied"}}, {1: 21, 2: 31},
                     sections=sections(10, 20, 30))
    after = history({1: {FIVE: "open"}, 2: {FIVE: "open", ONE: "applied"}}, {2: 30}, sections=sections(10, 20, 30))
    dropped = history({1: {ONE: "applied"}, 2: {TWO: "open"}, 3: {ONE: "open", TWO: "open", THREE: "open"}},
                      {2: 30, 3: 40}, sections=sections(10, 20, 30, 40), repeats=((THREE, ONE),))

    assert known(before, ONE) == (1, 1)
    assert gaps(after, ONE) == ["the review at 2026-12-01T00:20Z has no saved round"]
    assert gaps(dropped, THREE) == ["the review at 2026-12-01T00:20Z has no saved round"]


def test_a_section_that_isnt_another_review_changes_nothing() -> None:
    """C41 and C49. The scan mode writes a second section from the same report
    when the first one is missing its verdict or its coverage rows."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "open"}})
    first, second = sections(10, 20)
    short = replace(first, complete=False)
    again = replace(h, sections=(short, replace(first, at=at(12)), second))
    other = replace(h, sections=(first, pc.Section(at(12), "other"), second))
    later = replace(h, sections=(first, second, pc.Section(at(40), "later")))

    assert known(again, ONE) == known(later, ONE) == (1, 1)
    assert gaps(other, ONE) == ["the review at 2026-12-01T00:12Z has no saved round"]


def test_a_second_review_of_the_same_inputs_needs_its_own_round() -> None:
    """C69. A whole section needs no copy, so one with the same inputs is another
    review. Read as a copy, it hid a fix and allowed a third one."""
    first, second = sections(10, 30)
    same = replace(first, at=at(20))
    unrecorded = history({1: {ONE: "applied"}, 2: {ONE: "open"}}, {2: 30}, sections=(first, same, second))
    recorded = history({1: {ONE: "applied"}, 2: {ONE: "open"}}, sections=(first, same))

    assert gaps(unrecorded, ONE) == ["the review at 2026-12-01T00:20Z has no saved round"]
    assert known(recorded, ONE) == (1, 1)

    # The scan mode runs only while the whole file has no complete section.
    late = history({1: {ONE: "applied"}, 2: {ONE: "open"}, 3: {ONE: "open"}}, {3: 40},
                   sections=(first, replace(second, at=at(20), complete=False), replace(second, at=at(30)),
                             pc.Section(at(40), "last")))
    assert gaps(late, ONE) == ["the review at 2026-12-01T00:30Z has no saved round"]


def test_a_whole_section_of_a_review_that_didnt_run_ends_the_copies() -> None:
    """C69. Code review c1, run 005. The scan mode counts that section as the
    file's complete one, so a later section with the same inputs is a review."""
    first, second = sections(10, 20)
    skipped = replace(first, at=at(5), reviewed=None, ran=False)
    h = history({1: {ONE: "applied"}}, {1: 10}, sections=(
        skipped, replace(first, complete=False), replace(first, at=at(12)), second))
    h = replace(h, rounds={**h.rounds, 2: pc.SavedRound(at(20), {ONE: entry("open")})})

    assert gaps(h, ONE) == ["the review at 2026-12-01T00:12Z has no saved round"]
    assert known(replace(h, sections=h.sections[1:]), ONE) == (1, 1)  # type: ignore[index]


def test_a_round_with_no_section_is_named() -> None:
    """C43. An unrecorded review after it makes the number of sections equal
    the number of rounds, so comparing the two totals misses it."""
    rounds: dict = {1: {ONE: "applied"}, 2: {ONE: "open"}, 3: {ONE: "open"}}
    short = history(rounds, sections=sections(10, 30))
    evened = history(rounds, {3: 40}, sections=sections(10, 30, 40))
    untimed = history(rounds, sections=sections(10, None, 30))
    missing = history(rounds, sections=None)

    assert gaps(short, ONE) == ["round 002 has no section in scans/plan-review.md"]
    assert "round 002 has no section in scans/plan-review.md" in gaps(evened, ONE)
    assert "the time in `## Review None` can't be read" in gaps(untimed, ONE)
    assert gaps(missing, ONE) == ["scans/plan-review.md is missing"]


def test_a_round_cant_use_the_starting_rounds_section() -> None:
    """C43. The next round after a reassessment has the starting round's section
    as its nearest one, so taking it hides that its own is missing."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "open"}}, sections=sections(10), baselines=(base(ONE, 1, ONE),))

    assert gaps(h, ONE) == ["round 002 has no section in scans/plan-review.md"]


def missed(h: pc.History) -> bool:
    """Whether a review that can't be placed is why the count is unknown."""
    return any("may have run after round" in gap for gap in gaps(h, ONE))


def test_a_missed_review_in_the_minute_of_the_starting_save_makes_the_count_unknown() -> None:
    """C84. The acceptance review of PR #1258. A heading has no seconds, so the
    missed review looked like one from before the save. The count was 0, or 1
    after two fixes, and the third fix could go ahead."""
    open_, fix = {ONE: "open"}, {ONE: "applied"}
    start = (base(ONE, 2, ONE),)
    no_later_fix = history({1: fix, 2: fix, 3: open_}, sections=sections(10, 20, 20, 30), baselines=start)
    later_fix = history({1: fix, 2: fix, 3: fix, 4: open_}, sections=sections(10, 20, 20, 30, 40), baselines=start)
    late_save = history({1: fix, 2: fix, 3: open_}, {2: 24}, sections=sections(10, 20, 24, 30), baselines=start)
    no_reassessment = history({1: {FIVE: "open"}, 2: {FIVE: "open", ONE: "applied"}}, sections=sections(10, 10, 20))
    whole_minute = history({1: fix, 2: fix, 3: open_}, {1: 20}, sections=sections(20, 20, 20, 30), baselines=start)

    for h in (no_later_fix, later_fix, late_save, no_reassessment, whole_minute):
        assert missed(h)
    assert gaps(no_later_fix, ONE) == ["the review at 2026-12-01T00:20Z may have run after round 002 was saved"]


def test_a_missed_review_whose_time_goes_backward_makes_the_count_unknown() -> None:
    """C84. Sections are only ever added at the end, so one dated before the
    section above it has a wrong time, and can't be placed by it."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "applied"}, 3: {ONE: "open"}}, sections=sections(10, 20, 18, 30),
                baselines=(base(ONE, 2, ONE),))

    assert missed(h)


def test_a_review_missed_before_the_starting_one_can_look_the_same() -> None:
    """C84. The files are the same whether the first review or the second was
    missed, so the count is unknown. A save in a later minute tells them apart."""
    rounds: dict = {1: {ONE: "applied"}, 2: {ONE: "open"}}
    start = (base(ONE, 1, ONE),)

    assert missed(history(rounds, {1: 20, 2: 30}, sections=sections(10, 20, 30), baselines=start))
    assert known(history(rounds, {1: 21, 2: 30}, sections=sections(10, 20, 30), baselines=start), ONE) == (0, 1)


def test_a_complete_history_in_one_minute_stays_known() -> None:
    """C85. Every review before the save has its own round, so none is left to
    be the missed one. A lost round still has its number, and the reason it
    gives is enough, so the maintainer's answer to it keeps applying."""
    fix, start = {ONE: "applied"}, (base(ONE, 2, ONE),)
    together = history({1: fix, 2: fix, 3: {ONE: "open"}}, {1: 20}, sections=sections(20, 20, 30), baselines=start)
    late = history({1: fix, 2: fix, 3: fix}, {2: 24, 3: 36}, baselines=start, sections=sections(10, 20, 30))
    first, second = sections(10, 20)
    again = history({1: fix, 2: {ONE: "open"}}, baselines=(base(ONE, 1, ONE),),
                    sections=(replace(first, complete=False), first, second))
    lost = history({1: None, 2: fix, 3: {ONE: "open"}}, baselines=start)

    assert known(together, ONE) == (0, 2)
    assert known(late, ONE) == (1, 3)
    assert known(again, ONE) == (0, 1)
    assert gaps(lost, ONE) == ["round 001 is lost: its file can't be read"]


# --- a reassessment ---------------------------------------------------------------


def test_a_reassessment_restarts_the_count() -> None:
    """C46. One round holds three findings of one rule, so the line has to say
    which fixes came before it."""
    links = ((TWO, ONE), (THREE, TWO))
    made = {ONE: "applied", TWO: "applied", THREE: "open"}
    h = history({1: made}, repeats=links)
    assert known(h, THREE) == (2, 2) and pc.count_plan(h, THREE).due

    line = pc.count_plan(h, THREE)
    assert line.round_line == "- Round: 001, after PR-001, PR-002"
    again = replace(h, baselines=(base(THREE, 1, ONE, TWO),))
    assert known(again, THREE) == (0, 2)

    fixed = history({1: made | {THREE: "applied"}}, repeats=links, baselines=again.baselines)
    assert known(fixed, THREE) == (1, 3)


def test_only_the_rules_own_latest_reassessment_counts() -> None:
    """C10."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "fixed", TWO: "applied"}, 3: {ONE: "fixed", TWO: "open"}},
                repeats=((TWO, ONE),))

    assert known(replace(h, baselines=(base(FIVE, 3),)), ONE) == (2, 2), "another rule's"
    assert known(replace(h, baselines=(base(ONE, 2, TWO), base(ONE, 1, ONE))), ONE) == (0, 2), "file order"
    assert known(replace(h, baselines=(base(ONE, 2), base(TWO, 2, TWO))), ONE) == (0, 2), "the last of two"
    assert known(replace(h, baselines=(base(TWO, 2, TWO), base(ONE, 2))), ONE) == (1, 2), "the last of two"


def test_a_carried_fix_from_before_the_baseline_doesnt_count() -> None:
    """C10. One first listed as `fixed` afterward was made since."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "fixed"}, 3: {ONE: "fixed", TWO: "fixed"}},
                repeats=((TWO, ONE),), baselines=(base(ONE, 1, ONE),))

    assert known(h, ONE) == (1, 2)


def test_a_line_that_cant_be_right_makes_the_count_unknown() -> None:
    """C11 and C7."""
    h = history({1: {ONE: "applied", TWO: "open"}, 2: {ONE: "open", TWO: "open"}}, repeats=((TWO, ONE),))

    def said(*lines: pc.Baseline) -> list[str]:
        return gaps(replace(h, baselines=lines), ONE)

    assert said(base(ONE, 9)) == ["the `Round` line under PR-001 names round 009, which isn't saved"]
    assert said(base(ONE, 1, TWO)) == [
        "the `Round` line under PR-001 names PR-002, which has no correction in round 001"]
    assert said(base(ONE, None)) == ["the `Round` line under PR-001 can't be read: `- Round: two`"]


def test_an_older_line_that_names_a_lost_round_adds_no_reason() -> None:
    """C10."""
    h = history({1: {ONE: "applied"}, 3: {ONE: "open"}}, sections=sections(10, 20, 30),
                baselines=(base(ONE, 2, ONE), base(ONE, 3)))

    assert gaps(h, ONE) == ["round 002 is lost: its file is missing"]


# --- damage on each side of the baseline --------------------------------------------


@pytest.mark.parametrize("damaged, before_is_known", [
    ("unrecorded", True), ("bad time", True), ("missing", False), ("unreadable", False),
])
def test_damage_before_the_baseline(damaged: str, before_is_known: bool) -> None:
    """C40. A round that's gone may have held a link, so it matters on both sides."""

    def build(where: int, baseline: int) -> pc.History:
        rounds: dict = {n: {ONE: "open"} for n in range(1, 6)}
        times: list[int | None] = [10, 20, 30, 40, 50]
        if damaged == "unrecorded":
            times.insert(where - 1, where * 10 - 5)
        elif damaged == "bad time":
            times[where - 1] = None
        elif damaged == "missing":
            del rounds[where]
        else:
            rounds[where] = None
        # Each round is saved a minute after its review, so its time shows which
        # reviews came before the save (C84).
        return history(rounds, {n: n * 10 + 1 for n in range(1, 6)}, sections=sections(*times),
                       baselines=(base(ONE, baseline),))

    assert gaps(build(4, 2), ONE)
    if before_is_known:
        got = pc.count_plan(build(2, 4), ONE)
        assert (got.missing, got.count, got.total_known) == ((), 0, False)
    else:
        assert gaps(build(2, 4), ONE)


def test_a_missing_scan_file_matters_unless_the_baseline_is_the_latest_round() -> None:
    """C40."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "open"}}, sections=None)

    assert gaps(replace(h, baselines=(base(ONE, 1, ONE),)), ONE) == ["scans/plan-review.md is missing"]
    got = pc.count_plan(replace(h, baselines=(base(ONE, 2),)), ONE)
    assert (got.missing, got.count, got.total_known) == ((), 0, False)


def test_an_unreadable_baseline_round_makes_the_count_unknown() -> None:
    """C60."""
    h = history({1: None, 2: {ONE: "applied"}}, baselines=(base(ONE, 1),))

    assert "round 001 is lost: its file can't be read" in gaps(h, ONE)


# --- a lost round or link (C61) -----------------------------------------------------


def _both_links(second: dict | None) -> pc.History:
    """TR-037. PR-004 repeats PR-001 in the report, and only round 002 held its
    link to PR-002."""
    rounds: dict = {
        1: {ONE: "open", TWO: "open"}, 3: {ONE: "open", TWO: "open", FOUR: "open"},
        4: {ONE: "applied", TWO: "open", FOUR: "open"}, 5: {ONE: "open", TWO: "applied", FOUR: "open"},
        6: {ONE: "open", TWO: "open", FOUR: "open"},
    }
    return history(rounds | ({2: second} if second else {}), sections=sections(10, 20, 30, 40, 50, 60),
                   repeats=((FOUR, ONE),), baselines=tuple(base(f, 3) for f in (ONE, TWO, FOUR)))


def test_a_lost_round_can_hold_one_of_two_links() -> None:
    """TR-037, kept as a fixed case beside the generated ones. The count read 1
    after two corrections of one rule."""
    for finding in (ONE, TWO, FOUR):
        assert gaps(_both_links(None), finding) == ["round 002 is lost: its file is missing"]

    whole = _both_links({ONE: "open", TWO: "open", FOUR: ("open", TWO)})
    assert known(whole, ONE) == known(whole, TWO) == (2, 2)


def test_a_lost_round_can_hold_the_only_link() -> None:
    """TR-033."""
    rounds: dict = {
        1: {ONE: "applied"}, 3: {ONE: "open", FOUR: "open"}, 4: {ONE: "applied", FOUR: "open"},
        5: {ONE: "open", FOUR: "applied"}, 6: {ONE: "open", FOUR: "open"},
    }
    h = history(rounds, sections=sections(10, 20, 30, 40, 50, 60), baselines=(base(FOUR, 3),))
    assert gaps(h, FOUR) == ["round 002 is lost: its file is missing"]

    second = pc.SavedRound(at(20), {ONE: entry("open"), FOUR: entry(("applied", ONE))})
    assert known(replace(h, rounds={**h.rounds, 2: second}), FOUR) == (2, 4)


def test_a_link_to_a_finding_only_a_lost_round_listed() -> None:
    """Found by a run of 20,000 generated histories. PR-004 joined PR-005 to
    PR-001, and the count for PR-001 read as a known 0."""
    h = history({1: {ONE: "applied"}, 3: {ONE: "open", FIVE: "applied"}}, sections=sections(10, 20, 30),
                repeats=((FIVE, FOUR),), baselines=(base(ONE, 3),))

    assert gaps(h, ONE) == ["round 002 is lost: its file is missing",
                            "no saved round lists PR-004, which PR-005 repeats, so a link may be lost"]
    assert pc.count_plan(h, ONE).round_line == "- Round: 003", "PR-005 isn't known to be PR-001's rule"

    whole = replace(h, rounds={
        1: h.rounds[1], 2: pc.SavedRound(at(20), {ONE: entry("open"), FOUR: entry(("open", ONE))}),
        3: pc.SavedRound(at(30), {ONE: entry("open"), FOUR: entry("open"), FIVE: entry("applied")})})
    assert known(whole, ONE) == (1, 2)


def test_a_link_to_a_finding_only_an_unrecorded_review_raised() -> None:
    """C61, history 5."""
    h = history({1: {ONE: "applied"}, 2: {ONE: "open", FIVE: "applied"}}, {2: 30}, sections=sections(10, 20, 30),
                repeats=((FIVE, FOUR),), baselines=(base(ONE, 2),))

    assert gaps(h, ONE) == ["no saved round lists PR-004, which PR-005 repeats, so a link may be lost"]


def test_a_finding_the_report_leaves_out_takes_its_link_along() -> None:
    """C61, history 6. It holds for a finding with no link to it too."""
    h = history({1: {ONE: "open", TWO: "open", FOUR: "applied"}, 2: {ONE: "open", TWO: "open"}},
                baselines=(base(ONE, 2),))

    for finding in (ONE, TWO):
        assert gaps(h, finding) == ["the report leaves out PR-004, so a link may be lost"]


# --- reading the files ------------------------------------------------------------


def review(spec: Path, minute: int, found: dict[str, str], repeats: dict[str, str] | None = None,
           *, recorded: bool = True, section: bool = True, seconds: int = 0, listed: bool = True,
           inputs: int | None = None) -> None:
    """One plan review: a report, its section in the scan file, and its saved
    round with its checksum, in the form wfctl writes each one. A round from
    before wfctl kept the list isn't `listed`. Two reviews in one minute need
    different `inputs`."""
    read = minute if inputs is None else inputs
    status = {f: "fixed" if v == "fixed" else "open" for f, v in found.items()}
    text = plan_report(*((f, "MAJOR", s) for f, s in status.items()), inputs={"spec.md": f"{read:040x}"})
    for finding, link in (repeats or {}).items():
        text = re.sub(rf"(### {finding}: .*?- Status: \w+\n)", rf"\1- Repeats: {link}\n", text, flags=re.S)
    (spec / "plan-review.md").write_text(text)
    if section:
        scan = spec / "scans" / "plan-review.md"
        scan.parent.mkdir(exist_ok=True)
        before = scan.read_text() if scan.exists() else "# Plan review scan\n"
        scan.write_text(f"{before}\n## Review {at(minute):%Y-%m-%dT%H:%MZ}\n\n- Verdict: satisfied\n"
                        f"- Reviewed: plan.md {read:040x}\n- Review type: re-review\n")
    if recorded:
        folder = spec / "findings" / "plan-review"
        folder.mkdir(parents=True, exist_ok=True)
        number = len(list(folder.iterdir())) + 1
        entries = [{"id": f"plan-review.md/{number:03d}/{f}", "finding": f, "severity": "major", "status": s}
                   | ({"disposition": found[f], "evidence": {"kind": "doc", "ref": f"plan.md {'a' * 40}"}}
                      if found[f] not in ("open", "fixed") else {})
                   for f, s in status.items()]
        (folder / f"{number:03d}.json").write_text(json.dumps({
            "format": "findings 1", "group": "plan-review.md", "run": number,
            "recorded_at": f"{at(minute) + timedelta(seconds=seconds):%Y-%m-%dT%H:%M:%SZ}",
            "reports": {"plan-review.md": hashlib.sha256(text.encode()).hexdigest()}, "entries": entries}))
        if listed:
            held = json.loads(round_list(spec).read_text())["rounds"] if round_list(spec).exists() else {}
            held[f"{number:03d}"] = hashlib.sha256(round_file(spec, number).read_bytes()).hexdigest()
            round_list(spec).write_text(json.dumps({"format": "rounds 1", "rounds": held}))


def round_file(spec: Path, number: int) -> Path:
    return spec / "findings" / "plan-review" / f"{number:03d}.json"


def round_list(spec: Path) -> Path:
    return spec / "plan-review.rounds.json"


def reassess(spec: Path, finding: str, *lines: str) -> None:
    plan = spec / "plan.md"
    text = plan.read_text()
    text += "" if "## Reassessment" in text else "\n## Reassessment\n"
    plan.write_text(text + f"\n### {finding}\n\n" + "\n".join(lines) + "\n")


def test_the_files_give_the_count(spec: Path) -> None:
    """C3 and C6. A round saved seconds after its review still belongs to it."""
    review(spec, 10, {ONE: "applied", TWO: "open"}, {TWO: "PR-001 (a stale copy, see PR-005)"}, seconds=59)

    h = pc.read_history(spec)

    assert h.repeats == ((TWO, ONE),)
    assert known(h, TWO) == (1, 1)


def test_a_link_in_a_code_block_isnt_one(spec: Path) -> None:
    """C3."""
    review(spec, 10, {ONE: "applied", TWO: "open"}, {TWO: "PR-001"})
    report = spec / "plan-review.md"
    text = report.read_text().replace("- Repeats: PR-001", "```\n- Repeats: PR-001\n```")
    report.write_text(text)
    _edit(round_file(spec, 1), reports={"plan-review.md": hashlib.sha256(text.encode()).hexdigest()})
    listed = json.loads(round_list(spec).read_text())
    listed["rounds"]["001"] = hashlib.sha256(round_file(spec, 1).read_bytes()).hexdigest()
    round_list(spec).write_text(json.dumps(listed))

    assert known(pc.read_history(spec), TWO) == (0, 0)


def _edit(path: Path, **fields: object) -> None:
    path.write_text(json.dumps(json.loads(path.read_text()) | fields))


@pytest.mark.parametrize("damage, said", [
    (lambda p: p.unlink(), "its file is missing"),
    (lambda p: p.write_text(""), "its file can't be read"),
    (lambda p: p.write_text("{not json"), "its file can't be read"),
    (lambda p: p.write_text("[]"), "its file can't be read"),
    (lambda p: _edit(p, recorded_at=5), "its file can't be read"),
    (lambda p: _edit(p, recorded_at="yesterday"), "its file can't be read"),
    (lambda p: _edit(p, entries={}), "its file can't be read"),
], ids=["deleted", "empty", "not JSON", "a list", "a number for the time", "no time", "entries an object"])
def test_a_damaged_round_file_is_a_lost_round(damage: object, said: str, spec: Path) -> None:
    """C7. It's a reason and never a traceback. The review it was saved from has
    no round either, which is a second reason."""
    for minute in (10, 20, 30):
        review(spec, minute, {ONE: "applied"})
    damage(round_file(spec, 2))  # type: ignore[operator]

    assert f"round 002 is lost: {said}" in gaps(pc.read_history(spec), ONE)


def test_the_latest_round_unreadable_gives_no_line_to_copy(spec: Path) -> None:
    """C7. Any line would name a round nobody can check it against."""
    review(spec, 10, {ONE: "applied"})
    review(spec, 20, {ONE: "open"})
    round_file(spec, 2).write_text("")

    h = pc.read_history(spec)

    assert gaps(h, ONE) == ["round 002 is lost: its file can't be read"]
    assert pc.count_plan(h, ONE).round_line is None


def test_the_round_lines_are_read_from_the_plan(spec: Path) -> None:
    """C7, C10, and C61. A reassessment with no `Round` line restarts nothing."""
    review(spec, 10, {ONE: "applied"})
    reassess(spec, ONE, "1. **Outcome.** It works.")
    assert known(pc.read_history(spec), ONE) == (1, 1)

    reassess(spec, "PR-001: the line", "- Round: 001, after PR-001", "```", "- Round: 007", "```")
    assert known(pc.read_history(spec), ONE) == (0, 1)

    reassess(spec, ONE, "- Round: two")
    assert gaps(pc.read_history(spec), ONE) == ["the `Round` line under PR-001 can't be read: `- Round: two`"]


def test_a_round_number_too_long_to_read_is_reported(spec: Path) -> None:
    """C43. Python refuses to convert a number this long, which was a traceback."""
    review(spec, 10, {ONE: "applied"})
    reassess(spec, ONE, f"- Round: {'9' * 5000}")

    assert "the `Round` line under PR-001 can't be read" in gaps(pc.read_history(spec), ONE)[0]


def test_only_lines_under_the_reassessment_count(spec: Path) -> None:
    """C61. A `Round` line is tried before the section, after it, and with none."""
    review(spec, 10, {ONE: "applied"})
    line = "### PR-001\n\n- Round: two"
    for text in (f"{line}\n\n## Reassessment\n", f"## Reassessment\n\n## Design\n\n{line}\n", line):
        (spec / "plan.md").write_text(f"# Plan\n\n{text}\n")

        assert known(pc.read_history(spec), ONE) == (1, 1), text


def test_a_code_block_that_never_closes_makes_the_count_unknown(spec: Path) -> None:
    """C43 and C67. It hides everything after it, such as a `Round` line or a
    review with no round, so the count read as known."""
    review(spec, 10, {ONE: "applied"})
    review(spec, 20, {ONE: "open"})
    plan, scan = spec / "plan.md", spec / "scans" / "plan-review.md"

    plan.write_text("# Plan\n\n```\ncode\n\n## Reassessment\n\n### PR-001\n\n- Round: two\n")
    assert gaps(pc.read_history(spec), ONE) == ["plan.md has a code block that never closes"]

    plan.write_text("# Plan\n\n```\ncode\n```\n")
    assert known(pc.read_history(spec), ONE) == (1, 1)

    scan.write_text(scan.read_text() + "\n```\ncode\n")
    assert gaps(pc.read_history(spec), ONE) == ["scans/plan-review.md has a code block that never closes"]


def test_a_second_reassessment_section_starts_with_no_family(spec: Path) -> None:
    """C61. A `Round` line with no heading above it belongs to no finding."""
    review(spec, 10, {ONE: "applied"})
    (spec / "plan.md").write_text(
        "# Plan\n\n## Reassessment\n\n### PR-001\n\n## Design\n\n## Reassessment\n\n- Round: 001, after PR-001\n")

    assert pc.read_history(spec).baselines == ()


def test_a_review_that_didnt_run_and_a_sign_off_need_no_round(spec: Path) -> None:
    """C41."""
    review(spec, 10, {ONE: "applied"})
    scan = spec / "scans" / "plan-review.md"
    scan.write_text(scan.read_text() + "\n## Review 2026-12-01T00:12Z\n\n- Review type: not run (spec.md missing)\n"
                    "\n## Sign-off 2026-12-01T00:14Z\n\n- Reason: fine\n")
    review(spec, 20, {ONE: "open"})

    assert known(pc.read_history(spec), ONE) == (1, 1)


def test_the_scan_file_says_what_is_wrong_with_it(spec: Path) -> None:
    """C43."""
    review(spec, 10, {ONE: "applied"})
    scan = spec / "scans" / "plan-review.md"
    scan.write_text(scan.read_text().replace("2026-12-01T00:10Z", "this morning"))
    assert "the time in `## Review this morning` can't be read" in gaps(pc.read_history(spec), ONE)

    # Moving this one to UTC lands before the first year Python can hold.
    scan.write_text(scan.read_text().replace("this morning", "0001-01-01T00:00+14:00"))
    assert "the time in `## Review 0001-01-01T00:00+14:00` can't be read" in gaps(pc.read_history(spec), ONE)

    scan.unlink()
    assert gaps(pc.read_history(spec), ONE) == ["scans/plan-review.md is missing"]

    scan.mkdir()
    assert gaps(pc.read_history(spec), ONE) == ["scans/plan-review.md can't be read"]


def test_a_plan_that_cant_be_read_makes_the_count_unknown(spec: Path) -> None:
    """C67. The plan can hold a `Round` line nobody can check, so the
    count isn't settled. A missing plan has no reassessment, so every fix counts."""
    review(spec, 10, {ONE: "applied"})
    plan = spec / "plan.md"
    plan.unlink(missing_ok=True)
    assert known(pc.read_history(spec), ONE) == (1, 1)

    plan.mkdir()

    assert gaps(pc.read_history(spec), ONE) == ["plan.md can't be read"]


# --- the checksum list --------------------------------------------------------------


def change(path: Path, finding: str, **fields: object) -> None:
    """Edit one stored entry and leave a round wfctl can still read. A field set
    to None is removed, and `entry=None` removes the whole entry."""
    stored = json.loads(path.read_text())
    if "entry" in fields:
        stored["entries"] = [e for e in stored["entries"] if e["finding"] != finding]
    for e in (e for e in stored["entries"] if e["finding"] == finding):
        e.update(fields)
        for name in [name for name, value in fields.items() if value is None]:
            e.pop(name, None)
    path.write_text(json.dumps(stored))


CHANGED = "round {:03d} changed after wfctl saved it"
UNLISTED = "round {:03d} has no checksum, so nothing shows it's whole"


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("damage", [
    {"entry": None}, {"status": "fixed", "disposition": None, "evidence": None}, {"disposition": None, "evidence": None},
    {"disposition": "rejected"}, {"same_as": "plan-review.md/001/PR-002"}, {"severity": "minor"},
], ids=["entry", "status", "no decision", "decision", "link", "severity"])
def test_a_round_that_changed_makes_every_count_unknown(damage: dict, number: int, spec: Path) -> None:
    """C70 and C71. Each of these is still a round wfctl can read. Comparing it
    with the files that name its findings missed a removed decision in every
    round, and a third fix went ahead."""
    for minute in (10, 20, 30):
        review(spec, minute, {ONE: "applied", TWO: "open"})
    assert known(pc.read_history(spec), ONE) == (3, 3)

    change(round_file(spec, number), ONE, **damage)
    reassess(spec, ONE, "- Round: 003")

    for finding in (ONE, TWO):
        got = pc.count_plan(pc.read_history(spec), finding)
        assert CHANGED.format(number) in [gap.text for gap in got.missing if gap.lost]


def test_recording_the_next_round_doesnt_hide_a_changed_one(spec: Path) -> None:
    """C71. Security review s1, run 005. The next round links past the loss, and
    the next report replaces the one that would have shown it."""
    review(spec, 10, {ONE: "applied"})
    review(spec, 20, {ONE: "open", TWO: "applied"})
    change(round_file(spec, 2), TWO, entry=None)
    review(spec, 30, {ONE: "open", TWO: "open"})

    for finding in (ONE, TWO):
        assert CHANGED.format(2) in gaps(pc.read_history(spec), finding)


def test_an_older_copy_of_a_round_makes_the_count_unknown(spec: Path) -> None:
    """C74. A checksum kept inside the file matches its own older copy, which
    was saved before the fix was recorded."""
    review(spec, 10, {ONE: "applied"})
    path = round_file(spec, 1)
    later = path.read_text()
    change(path, ONE, disposition=None, evidence=None)
    older = path.read_text()
    path.write_text(later)
    assert known(pc.read_history(spec), ONE) == (1, 1)

    path.write_text(older)
    assert gaps(pc.read_history(spec), ONE) == [CHANGED.format(1)]

    path.write_text(later)
    assert known(pc.read_history(spec), ONE) == (1, 1), "restoring the file restores the count"


def test_a_listed_round_with_no_file_is_lost(spec: Path) -> None:
    """C75. With the report put back too, nothing but the list shows that a
    second round was ever saved."""
    review(spec, 10, {ONE: "applied"})
    report = (spec / "plan-review.md").read_text()
    review(spec, 20, {ONE: "applied"})
    round_file(spec, 2).unlink()
    (spec / "plan-review.md").write_text(report)

    got = pc.count_plan(pc.read_history(spec), ONE)

    assert [gap.text for gap in got.missing if gap.lost] == ["round 002 is lost: its file is missing"]


def test_a_round_saved_before_the_list_stays_unknown(spec: Path) -> None:
    """C76. Nothing shows whether an older round was already damaged, so a
    reassessment doesn't clear it and neither does a later round."""
    review(spec, 10, {ONE: "applied"}, listed=False)
    assert gaps(pc.read_history(spec), ONE) == [UNLISTED.format(1)]

    review(spec, 20, {ONE: "open", TWO: "open"})
    reassess(spec, ONE, "- Round: 002")

    for finding in (ONE, TWO):
        got = pc.count_plan(pc.read_history(spec), finding)
        assert [(gap.text, gap.lost) for gap in got.missing] == [(UNLISTED.format(1), True)]


@pytest.mark.parametrize("damage", [
    lambda p: p.unlink(), lambda p: p.write_bytes(b""), lambda p: p.write_bytes(p.read_bytes()[:-20]),
    lambda p: p.write_text("[]"), lambda p: p.write_text('{"format": "rounds 1", "rounds": []}'),
    lambda p: p.write_text('{"format": "rounds 2", "rounds": {}}'), lambda p: p.write_bytes(b"\xff"),
    lambda p: p.write_text('{"format": "rounds 1", "rounds": {"one": "abc"}}'),
    lambda p: p.write_text('{"format": "rounds 1", "rounds": {"001": 5}}'),
    lambda p: (p.unlink(), p.mkdir()),
], ids=["deleted", "empty", "cut short", "a list", "rounds a list", "another format", "not text", "a word for a number",
        "a number for a checksum", "a folder"])
def test_a_lost_list_makes_the_count_unknown(damage: object, spec: Path) -> None:
    """C77. A list nobody can read vouches for nothing, and it's never a traceback."""
    review(spec, 10, {ONE: "applied"})
    review(spec, 20, {ONE: "open"})

    damage(round_list(spec))  # type: ignore[operator]

    assert gaps(pc.read_history(spec), ONE) == [UNLISTED.format(1), UNLISTED.format(2)]


@settings(max_examples=300, deadline=None, database=None, derandomize=True,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_no_changed_byte_leaves_the_count_known(data: st.DataObject, tmp_path: Path) -> None:
    """C78. Every fix to this check so far covered one kind of damage and missed
    another, so this one tries bytes nobody picked."""
    spec = Path(tempfile.mkdtemp(dir=tmp_path))
    for minute in (10, 20, 30):
        review(spec, minute, {ONE: "applied", TWO: "open"})
    path = round_file(spec, data.draw(st.integers(1, 3)))
    whole = path.read_bytes()
    i = data.draw(st.integers(0, len(whole) - 1))
    path.write_bytes(whole[:i] if data.draw(st.booleans()) else
                     whole[:i] + bytes([whole[i] ^ data.draw(st.integers(1, 255))]) + whole[i + 1:])

    for finding in (ONE, TWO):
        assert any(gap.lost for gap in pc.count_plan(pc.read_history(spec), finding).missing)


def test_a_second_section_is_a_copy_only_when_the_first_is_incomplete(spec: Path) -> None:
    """C69, from the scan file as the command writes it."""
    review(spec, 10, {ONE: "applied"})
    scan = spec / "scans" / "plan-review.md"
    rows = "\n### Coverage\n\n| Check | Status |\n| --- | --- |\n| Deterministic checks | Clear |\n"
    short = scan.read_text()
    copy = short[short.index("## Review"):].replace("00:10Z", "00:12Z") + rows
    later = f"\n## Review 2026-12-01T00:20Z\n\n- Verdict: satisfied\n- Reviewed: plan.md {20:040x}\n{rows}"

    review(spec, 20, {ONE: "open"}, section=False)
    scan.write_text(f"{short}\n{copy}{later}")
    assert known(pc.read_history(spec), ONE) == (1, 1)

    scan.write_text(f"{short}{rows}\n{copy}{later}")
    assert gaps(pc.read_history(spec), ONE) == ["the review at 2026-12-01T00:12Z has no saved round"]


@pytest.mark.parametrize("before", [
    "- Review type: not run (spec.md missing)\n- Verdict: unsatisfied\n{rows}",
    "- Review type: not run (spec.md missing)\n{rows}",
], ids=["whole", "with no verdict"])
def test_the_copies_end_where_the_command_stops_writing_them(before: str, spec: Path) -> None:
    """C69. Code review c1, run 005. The command reads the whole file for a
    verdict and a coverage row, so two sections can complete it together."""
    rows = "\n### Coverage\n\n| Check | Status |\n| --- | --- |\n| Deterministic checks | Deferred |\n"
    review(spec, 10, {ONE: "applied"})
    scan = spec / "scans" / "plan-review.md"
    short = scan.read_text()
    again = short[short.index("## Review"):].replace("00:10Z", "00:12Z")
    skipped = "## Review 2026-12-01T00:05Z\n\n" + before.format(rows=rows)
    review(spec, 20, {ONE: "open"}, section=False)
    later = f"\n## Review 2026-12-01T00:20Z\n\n- Verdict: satisfied\n- Reviewed: plan.md {20:040x}\n"

    scan.write_text(f"{short}\n{again}{later}")
    assert known(pc.read_history(spec), ONE) == (1, 1)

    scan.write_text(f"# Plan review scan\n\n{skipped}\n{short[short.index('## Review'):]}\n{again}{later}")
    assert gaps(pc.read_history(spec), ONE) == ["the review at 2026-12-01T00:12Z has no saved round"]


def test_a_report_with_no_round_is_refused(spec: Path) -> None:
    """C12. Its findings aren't in the history yet, so any count would be old."""
    review(spec, 10, {ONE: "applied"}, recorded=False)
    with pytest.raises(pc.PlanNotRecorded):
        pc.read_history(spec)

    review(spec, 10, {ONE: "applied"}, section=False)
    review(spec, 20, {ONE: "open"}, recorded=False)
    with pytest.raises(pc.PlanNotRecorded):
        pc.read_history(spec)


# --- the command ------------------------------------------------------------------


def command(repo: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> tuple[int, str]:
    monkeypatch.chdir(repo)
    result = runner.invoke(app, ["corrections", *args])
    return result.exit_code, result.output


def copied(out: str) -> str:
    """The `Round` line the output gives to copy."""
    found = re.search(r"reassessment carries: (- Round: .*)", out)
    assert found, out
    return found.group(1).rstrip()


def test_the_command_prints_the_count(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C13. The line it prints has to work when it's copied, or the count never
    restarts."""
    links = {TWO: ONE, THREE: TWO, FOUR: THREE}
    rule = (ONE, TWO, THREE, FOUR)
    for n in range(4):
        for old in (spec / "scans", spec / "findings" / "plan-review"):
            for path in old.glob("*"):
                path.unlink()
        (spec / "plan.md").write_text("# Plan\n")
        review(spec, 10, {f: "applied" if i < n else "open" for i, f in enumerate(rule)}, links)
        before = {p: p.read_bytes() for p in spec.rglob("*") if p.is_file()}

        code, out = command(repo, monkeypatch, "--plan", FOUR)

        assert {p: p.read_bytes() for p in spec.rglob("*") if p.is_file()} == before
        noun = "correction" if n == 1 else "corrections"
        assert (code, f"PR-004: {n} earlier {noun} of this rule" in out) == (0, True), out
        assert out.count("  round 001  PR-") == n
        assert ("reassess before the next fix" in out) == (n >= 2)
        if n >= 2:
            assert copied(out) == f"- Round: 001, after {', '.join(rule[:n])}"
            reassess(spec, FOUR, copied(out))
            code, out = command(repo, monkeypatch, "--plan", FOUR)
            assert code == 0
            assert f"PR-004: 0 earlier corrections of this rule since the round 001 reassessment, {n} in all" in out


@pytest.mark.parametrize("args, said", [
    (("guard/notes-write", "--plan", ONE), "not both"),
    ((), "--plan"),
    (("--plan", ONE, "--name", "guard/x"), "--name"),
    (("--plan", ONE, "--counted", "none"), "--counted"),
    (("--plan", "TR-001"), "TR-001"),
    (("--plan", "PR-001x"), "PR-001x"),
])
def test_a_mistyped_command_names_the_mistake(
    args: tuple[str, ...], said: str, repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C42."""
    code, out = command(repo, monkeypatch, *args)

    assert (code, said in out) == (2, True), out


def test_an_unknown_count_says_what_is_missing(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C45. An unrecorded review before the latest round, which a reassessment
    settles once the maintainer answers."""
    review(spec, 10, {ONE: "applied", TWO: "open"}, {TWO: ONE})
    review(spec, 20, {ONE: "open", TWO: "open"}, {TWO: ONE}, recorded=False)
    review(spec, 30, {ONE: "open", TWO: "applied"}, {TWO: ONE})

    code, out = command(repo, monkeypatch, "--plan", TWO)

    assert code == 1
    assert "✗ PR-002: the count is unknown, at least 2. Don't read it as zero." in out
    assert "  round 001  PR-001  applied\n  round 002  PR-002  applied\n" in out
    assert "  the review at 2026-12-01T00:20Z has no saved round\n" in out
    assert "earlier correction" not in out
    assert copied(out) == "- Round: 002, after PR-002"

    reassess(spec, TWO, copied(out))
    code, out = command(repo, monkeypatch, "--plan", TWO)
    assert (code, "PR-002: 0 earlier corrections" in out, "at least 2 in all" in out) == (0, True, True), out


def test_a_missed_review_in_the_saves_minute_exits_1(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C84. The command printed `0 earlier corrections` and exited 0, which let
    the next fix go ahead. With the missed round saved, the count is known."""
    for recorded in (False, True):
        for old in [*(spec / "scans").glob("*"), *(spec / "findings" / "plan-review").glob("*"), round_list(spec)]:
            old.unlink(missing_ok=True)
        (spec / "plan.md").write_text("# Plan\n")
        review(spec, 10, {ONE: "applied"}, seconds=5)
        reassess(spec, ONE, "- Round: 001, after PR-001")
        review(spec, 10, {ONE: "applied"}, seconds=50, recorded=recorded, inputs=11)
        review(spec, 20, {ONE: "open"})

        code, out = command(repo, monkeypatch, "--plan", ONE)

        if not recorded:
            assert code == 1 and "the count is unknown, at least 0" in out
            assert "the review at 2026-12-01T00:10Z may have run after round 001 was saved" in out
            assert "✓" not in out
        else:
            # #1228: two saved reviews in one minute still cost a question.
            assert code == 1 and "at least 1" in out


def test_the_other_unknown_counts_exit_1(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C45."""
    review(spec, 10, {ONE: "applied"})

    code, out = command(repo, monkeypatch, "--plan", "PR-009")
    assert (code, "no saved round lists PR-009" in out, "earlier correction" in out) == (1, True, False), out

    reassess(spec, ONE, "- Round: two")
    code, out = command(repo, monkeypatch, "--plan", ONE)
    assert (code, "can't be read: `- Round: two`" in out, "earlier correction" in out) == (1, True, False), out

    review(spec, 20, {ONE: "open"}, recorded=False)
    code, out = command(repo, monkeypatch, "--plan", ONE)
    assert code == 1
    assert "the current plan-review.md has no saved round" in out
    assert "wfctl review findings --report plan-review --file <table>" in out
    assert "earlier correction" not in out


def test_a_report_that_cant_be_read_gives_no_count(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C68. An agent that reads a traceback has no reason it can act on."""
    review(spec, 10, {ONE: "applied"})
    (spec / "plan-review.md").unlink()

    code, out = command(repo, monkeypatch, "--plan", ONE)

    assert (code, "plan-review.md" in out, "earlier correction" in out) == (1, True, False), out
    assert "Run the plan-review first." in out
    assert out.startswith("✗ ")


def test_a_lost_round_asks_for_the_answer_already_given(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C61. The same loss would otherwise be asked about before every fix."""
    for minute in (10, 20, 30):
        review(spec, minute, {ONE: "open"})
    round_file(spec, 2).unlink()
    reassess(spec, ONE, "- Round: 003")

    code, out = command(repo, monkeypatch, "--plan", ONE)

    assert code == 1
    assert "PR-001: the count is unknown, at least 0 since the round 003 reassessment." in out
    assert "  round 002 is lost: its file is missing\n  reuse the maintainer's answer if it covers this" in out


def test_a_damaged_count_never_allows_the_next_fix(
    repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C79. The agent goes by the exit code and the ✗, so neither can read as a
    count that allows a fix."""
    review(spec, 10, {ONE: "applied"})
    review(spec, 20, {ONE: "open"})
    whole, checksums = round_file(spec, 1).read_text(), round_list(spec).read_text()

    for damage, said in ((lambda: change(round_file(spec, 1), ONE, disposition=None, evidence=None), CHANGED.format(1)),
                         (lambda: round_file(spec, 1).unlink(), "round 001 is lost: its file is missing"),
                         (lambda: round_list(spec).unlink(), UNLISTED.format(1))):
        damage()
        code, out = command(repo, monkeypatch, "--plan", ONE)
        assert (code, f"  {said}\n" in out, "✗ PR-001: the count is unknown" in out, "✓" in out, "⚠" in out) == (
            1, True, True, False, False), out
        round_file(spec, 1).write_text(whole)
        round_list(spec).write_text(checksums)

    assert command(repo, monkeypatch, "--plan", ONE)[0] == 0


def test_each_recorded_fix_raises_the_count(repo: Path, spec: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C65. Two fixes of one rule in one run. Saving both at the end would give
    the second fix a count that leaves out the first."""
    plan = spec / "plan.md"
    review(spec, 10, {ONE: "open", TWO: "open", THREE: "open"}, {TWO: ONE, THREE: TWO}, recorded=False)
    report = spec / "plan-review.md"
    report.write_text(report.read_text().replace(
        "| --- | --- | --- |\n", f"| --- | --- | --- |\n| plan.md | {identity(plan)} | plan |\n", 1))
    table = repo.parent / "table.json"

    def record(*rows: dict) -> None:
        table.write_text(json.dumps(rows))
        monkeypatch.chdir(repo)
        done = runner.invoke(app, ["review", "findings", "--report", "plan-review", "--file", str(table)])
        assert done.exit_code == 0, done.output

    def fixed(finding: str) -> dict:
        plan.write_text(plan.read_text() + f"\nFixed {finding}.\n")
        return {"id": finding, "disposition": "applied",
                "evidence": {"kind": "doc", "ref": f"plan.md {identity(plan)}"}}

    def count() -> str:
        code, out = command(repo, monkeypatch, "--plan", THREE)
        assert code == 0, out
        return out

    record()
    assert "PR-003: 0 earlier corrections" in count()
    record(fixed(ONE))
    assert "PR-003: 1 earlier correction" in count()
    second = fixed(TWO)
    assert "PR-003: 1 earlier correction" in count(), "a fix nobody recorded can't be counted"
    record(second)
    out = count()
    assert "PR-003: 2 earlier corrections" in out and "reassess before the next fix" in out
    assert "  round 001  PR-001  applied\n  round 001  PR-002  applied\n" in out
