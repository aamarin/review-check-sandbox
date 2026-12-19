"""Whether a walkthrough ran before the code last changed.

A test plan's `Case evidence` row records the commit a walkthrough ran at, and
nothing compared it with later commits, so a PR could claim to close an issue on
evidence from code that no longer existed (#1276). wfctl compares the two, so
the agent doesn't judge its own evidence
(`docs/architecture/walkthrough-evidence-goes-stale.md`).
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from wfctl.evidence._plan_tables import plan_table

if TYPE_CHECKING:
    from wfctl._record_gate import GitSession
    from wfctl.evidence._pre_open import Problem

CHECK = "stale-walkthrough"

# Changes under these can't change what a walkthrough saw.
_NOT_CODE = (".", ":!tests", ":!docs", ":!changes")
# A repository's `diff.ignoreSubmodules` would otherwise hide a dependency change.
_SUBMODULES = "--ignore-submodules=none"
_RAN_AT = re.compile(r"\bran at\s+(\S+)", re.IGNORECASE)
_COMMIT = re.compile(r"[0-9a-fA-F]{7,40}")
# How many commits a line lists before it counts the rest.
_LISTED = 2
_RERUN = (
    "  rerun the walkthrough and update its row, or say in the row, without `ran at`, "
    "why it wasn't rerun and who decides"
)


def _printable(text: str) -> str:
    """A plan row and a commit subject are both text someone else can write."""
    from wfctl.evidence._scope import escaped

    return escaped(text)


def _stale(case: str, value: str, what: str) -> str:
    return f"✗ {CHECK}: {_printable(case)} ran at {_printable(value)}, {what}"


def _resolve(session: "GitSession", value: str) -> str:
    """The full id of the commit `value` names, or "" when it names none.

    `rev-list --ignore-missing` rather than `rev-parse --verify`, since the
    session raises on any non-zero exit, and "no such commit" is an answer.
    """
    if not _COMMIT.fullmatch(value):
        return ""
    return session.run("git", "rev-list", "--no-walk", "--ignore-missing", value).strip()


def _stale_lines(session: "GitSession", case: str, value: str, head: str) -> list[str]:
    """What to report for one row, or nothing when it's still current."""
    full = _resolve(session, value)
    if not full or session.run("git", "rev-list", full, "--not", head).strip():
        return [_stale(case, value, "which isn't in this branch's history")]
    if not session.run("git", "diff", "--name-only", _SUBMODULES, full, head, "--", *_NOT_CODE).strip():
        return []
    # `--full-history`, so a merge that brought code onto the branch is listed.
    commits = session.run(
        "git", "log", "--full-history", _SUBMODULES, "--format=%h %s", f"{full}..{head}", "--", *_NOT_CODE,
    ).splitlines()
    noun = "commit changes" if len(commits) == 1 else "commits change"
    lines = [_stale(case, value, f"and {len(commits)} later {noun} code")]
    lines += [f"    {_printable(commit)}" for commit in commits[:_LISTED]]
    if len(commits) > _LISTED:
        lines.append(f"    …and {len(commits) - _LISTED} more")
    return lines


def stale_walkthroughs(
    session: "GitSession", branch: str, head: str, trunk: str,
) -> list["Problem"]:
    """The pre-open check: one problem for each row that ran on older code."""
    from wfctl import core
    from wfctl.evidence._pre_open import Problem

    try:
        plan = (core.feature_dir(branch, session.root) / "test-plan.md").read_text(
            encoding="utf-8", errors="replace",
        )
    except OSError:
        return []
    found = []
    for row in plan_table(plan, "Case evidence"):
        case, ran = row.get("Case", ""), _RAN_AT.search(row.get("Evidence", ""))
        if ran is None:
            continue
        lines = _stale_lines(session, case, ran[1].rstrip(".,;:)"), head)
        if lines:
            found.append(Problem(
                CHECK, "fix", f"{_printable(case)} walkthrough is stale", (*lines, _RERUN),
            ))
    return found
