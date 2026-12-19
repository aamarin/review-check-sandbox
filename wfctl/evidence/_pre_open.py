"""The pre-open step: the checks that need the final branch, run after review
and before the PR opens.

`wfctl pre-open` runs every check against HEAD and records what each one found
in `pre-open.json`, beside `verify.json` in the branch's state dir. The step
reads that file, never the agent's report, since the agent would be grading its
own work (`docs/architecture/pre-open-is-pipeline-step.md`).

The worktree guard imports `_record_gate` before every shell command an agent
runs, and `_record_gate` imports `Problem` from here. That's why this module's
top level loads only the standard library, `_record_gate`, and `_import_check`,
whose own top levels are standard library too. Everything else loads inside the
function that needs it.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, NamedTuple

from wfctl import _record_gate
from wfctl.evidence import _import_check


class Problem(NamedTuple):
    """One thing a check found.

    `kind` decides who acts on it. The agent fixes a `fix` problem and runs the
    step again. A `person` problem waits on the user, or goes in the PR body
    under auto-approve.

    `subject` is what `check-body` looks for in the PR body, a record's slug for
    every record check. `lines` holds only this problem's own text, with no
    group header or trailer, so the guard and the step can each lay the same
    problems out their own way.
    """

    check: str
    kind: Literal["fix", "person"]
    subject: str
    lines: tuple[str, ...]


# A check takes the session, the branch, HEAD, and the trunk ref, and returns
# every problem it finds. A plain function, since a check varies only in that
# one call (`docs/architecture/design/809-check-returns-every-result.md`).
Check = Callable[[_record_gate.GitSession, str, str, str], list[Problem]]


def _agreed_scope(
    session: _record_gate.GitSession, branch: str, head: str, trunk: str,
) -> list[Problem]:
    """Load `_scope` when the check runs, since the guard imports this module and
    never calls this check."""
    from wfctl.evidence import _scope

    return _scope.agreed_scope(session, branch, head, trunk)


def _acceptance_coverage(
    session: _record_gate.GitSession, branch: str, head: str, trunk: str,
) -> list[Problem]:
    """Loaded when the check runs, for the reason `_agreed_scope` gives."""
    from wfctl.evidence import _scope

    return _scope.acceptance_coverage(session, branch, head, trunk)


def _stale_walkthrough(
    session: _record_gate.GitSession, branch: str, head: str, trunk: str,
) -> list[Problem]:
    """Loaded when the check runs, for the reason `_agreed_scope` gives."""
    from wfctl.evidence import _walkthrough

    return _walkthrough.stale_walkthroughs(session, branch, head, trunk)


# Every check the step runs, by the name its result records. Adding a check is
# one function and one entry here. The guard calls the three record checks
# itself, so an entry added here never reaches the guard.
CHECKS: tuple[tuple[str, Check], ...] = (
    (_record_gate.CONTRADICTION, _record_gate.contradictions),
    (_record_gate.UNLOGGED_EDIT, _record_gate.unlogged_edits),
    (_record_gate.UNACCEPTED, _record_gate.unaccepted),
    ("import-rules", _import_check.import_rules),
    ("import-approval", _import_check.import_approval),
    ("agreed-scope", _agreed_scope),
    ("acceptance-coverage", _acceptance_coverage),
    ("stale-walkthrough", _stale_walkthrough),
)

RESULT_NAME = "pre-open.json"
_RESULT_FIELDS = ("sha", "dirty", "at", "checks", "problems")


# The spec folder's files the checks read. The folder can sit outside the
# checkout, where an edit changes neither HEAD nor the tree.
_SPEC_INPUTS = ("agreed-scope.md", "scope-changes.md", "test-plan.md")


def _spec_identity(repo_root: Path, branch: str) -> str:
    """One id for the current content of the spec files the checks read."""
    from wfctl._plan_review import blob_id
    from wfctl.core import feature_dir

    folder = feature_dir(branch, repo_root)
    parts = []
    for name in _SPEC_INPUTS:
        try:
            parts.append(f"{name} {blob_id((folder / name).read_bytes())}")
        except OSError:
            parts.append(f"{name} -")
    return blob_id("\n".join(parts).encode("utf-8"))


def mark_moved_specs(result: dict | None, repo_root: Path, branch: str) -> dict | None:
    """`result`, marked when the spec files changed after the run that wrote it,
    for `assess()` to read. A result that recorded no id reads as changed."""
    if result is None or result.get("specs") == _spec_identity(repo_root, branch):
        return result
    return {**result, "specs_moved": True}


def write_result(agent_dir: Path, result: dict) -> None:
    """Write atomically, since `status` can read the file while a run writes it."""
    from wfctl.core import write_atomic

    write_atomic(agent_dir / RESULT_NAME, json.dumps(result, indent=2))


def load_result(agent_dir: Path) -> dict | None:
    """The last run's result, or None when it's missing or can't be read.

    A result missing a field is treated as no result, as `verify.json` is. A
    re-run regenerates it, and trusting a result whose provenance can't be read
    could leave the step done on the wrong commit.
    """
    # `ValueError` covers a file that isn't UTF-8 as well as one that isn't
    # JSON, since both decode errors derive from it.
    try:
        data = json.loads((agent_dir / RESULT_NAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or any(f not in data for f in _RESULT_FIELDS):
        return None
    if not _well_typed(data):
        return None
    return data


def _well_typed(data: dict) -> bool:
    """Whether every field has the type `assess()` reads it as. The agent can
    write the state dir by hand, so a field of the wrong type is read as no
    result rather than left to raise inside `status` and `check-body`."""
    def is_problem(p: object) -> bool:
        return (
            isinstance(p, dict)
            and all(isinstance(p.get(k), str) for k in ("check", "subject"))
            and p.get("kind") in ("fix", "person")
            and isinstance(p.get("lines"), list)
            and all(isinstance(line, str) for line in p["lines"])
            and set(p) == set(Problem._fields)
        )

    return (
        isinstance(data["sha"], str)
        and isinstance(data["dirty"], bool)
        and isinstance(data["at"], str)
        and isinstance(data["checks"], list)
        and all(isinstance(name, str) for name in data["checks"])
        and isinstance(data["problems"], list)
        and all(is_problem(p) for p in data["problems"])
        and isinstance(data.get("error", ""), str)
    )


def _subjects(problems: list[Problem]) -> str:
    return ", ".join(p.subject for p in problems)


def assess(
    result: dict | None, sha: str, dirty: bool, shipped: tuple[str, ...], auto_approve: bool,
) -> tuple[Literal["done", "in_progress"], str | None, str | None]:
    """The step's (state, reason, display) for `result`, read against HEAD's
    `sha`, whether the tree is `dirty`, the names of the checks wfctl ships,
    and the approval mode.

    A plain tuple rather than an `Assessment`, so this module never imports
    `_evidence`, which the guard can't afford to load. The conditions are
    checked in order, and the first that holds decides. Only a state that a
    re-run can't clear carries a reason, since a reason blocks the step, and
    every other in-progress state sends an unattended run back to `/pre-open`.
    """
    if result is None:
        return "in_progress", None, f"not run on {sha[:7]}"
    checked = result["sha"][:7]
    # An error at an older commit belongs to a tree the branch has moved off,
    # so it reads stale below and a re-run clears it without a person.
    if "error" in result and result["sha"] == sha:
        return "in_progress", f"the pre-open checks couldn't finish: {result['error']}", None
    if result["sha"] != sha:
        return "in_progress", None, f"stale — checked at {checked}, HEAD is {sha[:7]}"
    if dirty:
        return "in_progress", None, (
            f"stale — checked at {checked}, tree has uncommitted changes; commit first"
        )
    # Clean now, so the change was committed or dropped and a re-run is all
    # that's left to do.
    if result["dirty"]:
        return "in_progress", None, f"stale — checked at {checked} on a tree with uncommitted changes"
    if result.get("specs_moved"):
        return "in_progress", None, f"stale — spec files changed since the check at {checked}"
    missing = [name for name in shipped if name not in result["checks"]]
    if missing:
        return "in_progress", None, f"stale — {', '.join(missing)} didn't run"
    problems = [Problem(**{**p, "lines": tuple(p["lines"])}) for p in result["problems"]]
    fix = [p for p in problems if p.kind == "fix"]
    if fix:
        return "in_progress", None, f"{len(fix)} to fix: {_subjects(fix)}"
    person = [p for p in problems if p.kind == "person"]
    if person and not auto_approve:
        return "in_progress", f"waiting on you: {_subjects(person)}", None
    if person:
        return "done", None, f"{len(person)} for the PR body"
    return "done", None, None


class _Git:
    """The session the record checks read the branch through, the shape the
    guard's own session has. Any git failure raises, so a check that can't
    read the branch records an error rather than finding nothing."""

    def __init__(self, root: Path, timeout: float) -> None:
        self.root = root
        self._timeout = timeout

    def run(self, *args: str, keep_cr: bool = False) -> str:
        r = subprocess.run(list(args), cwd=self.root, capture_output=True, timeout=self._timeout)
        if r.returncode != 0:
            stderr = r.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"{' '.join(args[:2])} failed: {stderr or f'exit {r.returncode}'}")
        out = r.stdout.decode()
        return out if keep_cr else out.replace("\r\n", "\n").replace("\r", "\n")


def run_checks(repo_root: Path, branch: str) -> dict:
    """Run every check against HEAD and return the result to record.

    The trunk is the first ref `trunk_refs` returns, the one the guard's
    coverage check diffs against, so the step and the guard read the same
    range. `CHECKS` is read when this runs, not when the module loads, so a
    test that adds a check sees it run. Any exception from the trunk lookup or
    a check becomes the result's `error`, with no problems, since a partial
    list would read as everything the checks found.
    """
    from wfctl import _review, _verify
    from wfctl._review_gate import TIMEOUT

    sha, dirty = _verify.code_identity(repo_root)
    result: dict = {
        "sha": sha,
        "dirty": dirty,
        "specs": _spec_identity(repo_root, branch),
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "checks": [],
        "problems": [],
    }
    session = _Git(repo_root, TIMEOUT)
    try:
        trunk = _review.trunk_refs(repo_root, TIMEOUT, branch=branch)[0]
        found = [(name, check(session, branch, sha, trunk)) for name, check in CHECKS]
    except Exception as exc:
        return {**result, "error": str(exc)}
    result["checks"] = [name for name, _ in found]
    result["problems"] = [
        {**p._asdict(), "lines": list(p.lines)} for _, problems in found for p in problems
    ]
    return result
