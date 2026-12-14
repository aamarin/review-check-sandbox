"""Finding records: wfctl numbers each finding in a review run and checks that
every one has a record (#1159)."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures.measure import builders as b
from wfctl import _review
from wfctl.evidence._measure import _sources

# The report texts the measure tests use, and the severity counts measure gave
# for each before the parser moved out of `_sources.py`.
REPORTS = {
    "rubric-bullets": (
        "Reviewed: f00\n\n### A\n- Severity: MAJOR\n\n- MINOR: b\n\nVerdict: Request changes\n",
        {"major": 1, "minor": 1},
    ),
    "relayed": (
        "Relayed: write denied\nRelayed-at: x\n\nBLOCKER: c\n\nVerdict: Request changes\n",
        {"blocker": 1},
    ),
    "code-rubric": (
        "Reviewed: f00\n\n| Severity | Location |\n|---|---|\n"
        "WARNING  cli.py:L20 — parses any int\nNIT      util.py:L5 — name\n"
        "- Severity: whatever\n\nVerdict: Request changes\n",
        {"warning": 1, "nit": 1},
    ),
    "security-rubric": (
        "Reviewed: f00\n\n# Vuln 1: x\n\n* Severity: High\n\n# Finding 1: y\n\n* Severity: Medium\n\n"
        "Warning: this note is prose\nNit: so is this\n\nVerdict: Request changes\n",
        {"high": 1, "medium": 1},
    ),
    "quoted-in-a-fence": (
        "Reviewed: f00\n\n```\nBLOCKER quoted from an earlier report\n```\n\n"
        "| Severity | critical |\n\nVerdict: Approve\n",
        {"blocker": 1, "critical": 1},
    ),
}


@pytest.mark.parametrize("name", REPORTS)
def test_measure_counts_each_report_as_it_did_before_the_parser_moved(
    name: str, tmp_path: Path,
) -> None:
    """C16. Historical counts are compared across releases, so moving the parser
    mustn't change one of them."""
    text, counts = REPORTS[name]
    b.write_run(tmp_path, "code", 1, reports={"c1": text}, head="f00", reviewers=[{"id": "c1", "model": "claude"}])

    [report] = [r for r in _sources.run_records(tmp_path) if r["kind"] == "review-report"]

    assert report["severities"] == counts


def test_a_run_can_be_read_by_its_number(tmp_path: Path) -> None:
    """The finding command records an earlier run too, and `latest_run` only
    reaches the last one."""
    for number in (1, 2, 3):
        b.write_run(tmp_path, "code", number, head=f"h{number}", reviewers=[])

    found = _review.run_at(tmp_path, "code", 2)

    assert found is not None and (found.number, found.head) == (2, "h2")
    assert _review.run_at(tmp_path, "code", 4) is None
