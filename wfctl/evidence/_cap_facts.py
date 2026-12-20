"""The facts the maintainer needs at the round cap that wfctl can read itself:
the findings still open, and what another round costs. wfctl prints them in the
cap message, so the agent doesn't have to go looking for them.
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from wfctl import _review
from wfctl._review_config import Group
from wfctl.evidence._brief import Finding, flat_text, quoted
from wfctl.evidence._findings import finding_reader
from wfctl.evidence._folders import ReviewFolders, report_name

# A finding with one of these has no fix on the branch and no check that
# showed it wrong.
_OPEN = ("unverified", "deferred", "escalated")

# A summary is printed to a terminal, where an escape sequence can hide the
# lines after it.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def open_findings(
    folders: ReviewFolders, repo_root: Path, groups: Sequence[Group], signed: Sequence[str],
) -> list[str]:
    """Each finding still open in a run the maintainer's sign-off doesn't cover,
    and each such run whose findings nobody recorded.

    Every run since the sign-off is read, not the last one, since a round reviews
    only the commits after the round before it and doesn't repeat an earlier
    finding. A run with nothing recorded is named, so it can't read as clean.
    """
    read = finding_reader(folders)
    tips = _review.present_tips(repo_root, signed)
    seen: list[tuple[Group, Finding]] = []
    # `same_as` links the decisions on one finding, and a later one may name the
    # first of them rather than the one before it, so they group by the chain.
    linked: dict[str, str] = {}

    def first(name: str) -> str:
        while name in linked:
            name = linked[name]
        return name

    unread: list[str] = []
    for group in groups:
        for run in _review.earlier_runs(folders, group.name):
            if run.readable and tips and _covered(folders, repo_root, group.name, run.number, tips):
                continue
            recorded = read(group.name, run.number) if run.readable else None
            where = folders.report_dir(group.name, run.number)
            if recorded is None:
                unread.append(
                    f"    {group.name} run {run.number:03d} has no recorded decisions. "
                    f"Read its reports in {where}."
                )
                continue
            if recorded.partial:
                unread.append(
                    f"    {group.name} run {run.number:03d} has a report that changed after "
                    f"its decisions were recorded. Read its reports in {where}."
                )
            for finding in recorded.findings:
                if finding.same_as and first(finding.id) != first(finding.same_as):
                    linked[first(finding.id)] = first(finding.same_as)
                seen.append((group, finding))
    found: dict[str, tuple[Group, Finding]] = {}
    for group, finding in seen:
        # A later run replaces an earlier decision. Within one run, an open row
        # stands over a settled one, since the two contradict each other.
        held = found.get(first(finding.id))
        if (held and held[1].run == finding.run and held[1].disposition in _OPEN
                and finding.disposition not in _OPEN):
            continue
        found[first(finding.id)] = (group, finding)
    lines = [
        _line(folders, group, finding)
        for group, finding in found.values() if finding.disposition in _OPEN
    ]
    return lines + unread


def _covered(
    folders: ReviewFolders, repo_root: Path, group: str, number: int, tips: Sequence[str],
) -> bool:
    run = _review.run_at(folders, group, number)
    head = None if run is None else run.record.get("head")
    return isinstance(head, str) and _review.is_under(repo_root, head, tips)


def _line(folders: ReviewFolders, group: Group, finding: Finding) -> str:
    """The finding's own summary, quoted since a reviewer's words are data, or
    the report to read when the record holds no text, as for a security finding
    the project doesn't let wfctl record."""
    if finding.summary:
        said = quoted(" ".join(_CONTROL.sub(" ", flat_text(finding.summary)).split()))
    else:
        slot, n = finding.id.split("/")[-2:]
        report = (folders.find(group.name, finding.run, report_name(slot))
                  or folders.report_dir(group.name, finding.run))
        said = f"no summary recorded; read finding {n} in {report}"
    return f"    {finding.id} · {finding.severity} · {finding.disposition} · {said}"


def round_cost(spec_dir: Path | None, groups: Sequence[str]) -> str:
    """What another round of `groups` is likely to cost, from each group's last
    measured round in `measurement.json`, or that it's unknown.

    A figure missing for any group makes the whole cost unknown, since a sum of
    the others would read as the price of the round.
    """
    measured: dict[str, str] = {}
    try:
        assert spec_dir is not None
        reviews = json.loads((spec_dir / "measurement.json").read_text(encoding="utf-8"))["reviews"]
        for review in reviews:
            tokens, seconds = review["tokens"]["value"], review["seconds"]["value"]
            if isinstance(tokens, int):
                time = f", {round(seconds / 60)} min" if isinstance(seconds, (int, float)) else ""
                measured[review["group"]] = f"{tokens:,} output tokens{time}"
    # The file is a report anyone can edit, and no shape of it may cost the
    # maintainer the rest of the message.
    except Exception:
        measured = {}
    if not groups or any(g not in measured for g in groups):
        return "  Cost of another round: unknown."
    each = "; ".join(f"{g}: {measured[g]}" for g in groups)
    return f"  Cost of another round, from each group's last measured round: {each}."
