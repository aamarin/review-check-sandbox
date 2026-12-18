"""The one reader for the tables in a branch's `test-plan.md`.

The scope check reads `Inputs`, the coverage check reads `Obligations`, and the
stale walkthrough check reads `Case evidence`. Each had the same table shape to
parse, so they share this rather than disagree about what a row is.
"""
from __future__ import annotations


def _cells(line: str) -> list[str]:
    return [cell.strip().replace("`", "") for cell in line.strip().strip("|").split("|")]


def plan_table(text: str, heading: str) -> list[dict[str, str]]:
    """The rows of the first table under the `##` or `###` heading `heading`,
    keyed by the header cells, with backticks removed.

    A row with fewer cells than the header is left out, so a half-written row
    never reads as one that says something.
    """
    inside = False
    header: list[str] = []
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        if line.startswith(("## ", "### ")):
            if header:
                break
            inside = line.lstrip("#").strip() == heading
        elif not inside:
            continue
        elif line.startswith("|"):
            cells = _cells(line)
            if not header:
                header = cells
            elif not all(set(cell) <= set("-: ") for cell in cells):
                if len(cells) >= len(header):
                    rows.append(dict(zip(header, cells)))
        elif header:
            break
    return rows
