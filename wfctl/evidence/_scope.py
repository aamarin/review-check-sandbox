"""The branch's agreed scope, and whether the issue still says the same thing.

The issue is edited on the tracker, and the work on a branch was agreed from one
version of it. This module keeps that version in the branch's spec folder, with
a row for each edit someone has settled, so a later session can tell a new
requirement from a typo fix it has already judged
(`docs/architecture/agreed-scope-kept-with-specs.md`).

Three files rather than one, so an editorial edit adds a row and leaves the text
the test plan read unchanged
(`docs/architecture/design/1183-agreed-text-apart-from-changes.md`):

1. `agreed-scope.md` is the issue text the branch delivers, as the tracker
   printed it. It has no header, since a header would change its id.
2. `judged-scope.md` is the text the newest row covers, so the check can show
   only what's new since then.
3. `scope-changes.md` has one row for each outcome. It's written last, so a
   command that stops partway leaves files that don't agree, and the next check
   reports it.

wfctl detects a change and records what someone decided. It never decides
whether an edit changed a requirement.

Only the standard library is imported at the top. `difflib` and the tracker load
where they're used, so a command that compares nothing doesn't load them.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from wfctl.evidence._plan_tables import plan_table

if TYPE_CHECKING:
    from wfctl._record_gate import GitSession
    from wfctl.evidence._coverage import Coverage
    from wfctl.evidence._pre_open import Problem

AGREED = "agreed-scope.md"
JUDGED = "judged-scope.md"
CHANGES = "scope-changes.md"

# The rows that set what the branch delivers. Any other row covers an issue text
# without changing the scope.
_SETS_SCOPE = ("agreed", "amended")
_OUTCOMES = ("agreed", "editorial", "amended", "declined")

_AGENT = "agent"

# The name of each reason `save` refuses. A test writes the same list out from
# the command's contract, so a refusal added here without a case fails it.
PLAN_READ_ANOTHER_TEXT = "plan-read-another-text"
PLAN_LISTS_A_SCOPE = "plan-lists-a-scope"
RECORD_DAMAGED = "record-damaged"
DECISION_INCOMPLETE = "decision-incomplete"
DECISION_PLACEHOLDER = "decision-placeholder"
DECIDED_BY_AGENT = "decided-by-agent"
ISSUE_TEXT_CHANGED = "issue-text-changed"
SAVE_REFUSALS = (
    PLAN_READ_ANOTHER_TEXT, PLAN_LISTS_A_SCOPE, RECORD_DAMAGED,
    DECISION_INCOMPLETE, DECISION_PLACEHOLDER, DECIDED_BY_AGENT, ISSUE_TEXT_CHANGED,
)

_HEADER = (
    "# Scope changes\n\n"
    "| Date | Issue text | Outcome | Decided by | Where | Reason |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
)
_PLACEHOLDER = re.compile(r"<[^>]*>")
_SETTLE = "settle it: resolving-engineering-findings, references/agreed-scope.md"
_REPLACE = 'wfctl scope save --by <name> --where "<place>" --reason "<what was lost>"'

# The same for `record`.
UNKNOWN_OUTCOME = "unknown-outcome"
EDITORIAL_NAMES_A_DECISION = "editorial-names-a-decision"
NOTHING_CHANGED = "nothing-changed"
NOTHING_RECORDED = "nothing-recorded"
SCOPE_MISMATCHED = "scope-mismatched"
ALREADY_DECLINED = "already-declined"
RECORD_REFUSALS = (
    UNKNOWN_OUTCOME, DECISION_INCOMPLETE, DECISION_PLACEHOLDER, DECIDED_BY_AGENT,
    EDITORIAL_NAMES_A_DECISION, ISSUE_TEXT_CHANGED, NOTHING_CHANGED, NOTHING_RECORDED,
    SCOPE_MISMATCHED, RECORD_DAMAGED, ALREADY_DECLINED,
)


class Row(NamedTuple):
    """One settled issue text."""

    date: str
    text_id: str
    outcome: str
    by: str
    where: str
    reason: str


class Scope(NamedTuple):
    """What the check found.

    `state` is `matches`, `settled`, `changed`, `unrecorded`, `unknown`, or
    `not-applicable`. `detail` finishes the line for the last two, and
    `decide` says what the maintainer chooses between when the files
    themselves are the problem. `code` is the tracker's reason when the issue
    couldn't be read. `damaged` is a lost file or an unreadable row, which no
    outcome may be recorded over. `row` is the row that settled this text, or the
    newest one for a change. `new` holds the lines that differ from the last
    judged text, and `takes_in` every line that differs from the agreed scope
    when that's more.
    """

    state: str
    issue: str | None = None
    text: str | None = None
    text_id: str | None = None
    row: Row | None = None
    detail: str = ""
    decide: str = ""
    code: str = ""
    damaged: bool = False
    new: tuple[str, ...] = ()
    takes_in: tuple[str, ...] = ()


class Result(NamedTuple):
    """How a command that writes ended: its exit code, its lines, and the name
    of the refusal when it refused."""

    exit_code: int
    lines: list[str]
    refusal: str | None = None


class _Damaged(Exception):
    """The saved files can't be trusted. The message names the file."""


class _Record(NamedTuple):
    """The saved files, once they've been read without damage."""

    agreed: str
    agreed_id: str
    judged: str | None
    rows: list[Row]


def _text_id(text: str) -> str:
    from wfctl._plan_review import blob_id

    return blob_id(text.encode("utf-8"))


def _read(path: Path) -> str | None:
    """The file's text with nothing translated, or None when it's missing."""
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise _Damaged(f"{path.name} can't be read") from e


def _rows(text: str) -> list[Row]:
    """Every row of `scope-changes.md`, or `_Damaged` on a line that isn't one.

    Strict rather than skipping a line it can't read, because the line it
    skipped could be the one that declined a requirement.
    """
    bad = _Damaged(f"{CHANGES} can't be read")
    if not text.startswith(_HEADER):
        raise bad
    found = []
    for line in text[len(_HEADER):].split("\n"):
        if not line.strip():
            continue
        if not (line.startswith("| ") and line.endswith(" |")):
            raise bad
        cells = [
            cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line)[1:-1]
        ]
        if len(cells) != len(Row._fields) or not all(cells):
            raise bad
        row = Row(*cells)
        if (
            not re.fullmatch(r"\d{4}-\d\d-\d\d", row.date)
            or not re.fullmatch(r"[0-9a-f]{40}", row.text_id)
            or row.outcome not in _OUTCOMES
        ):
            raise bad
        found.append(row)
    if not found or found[0].outcome != "agreed":
        raise bad
    return found


def _record(folder: Path) -> _Record | None:
    """The branch's saved scope, None when nothing is saved, or `_Damaged`.

    A missing `judged-scope.md` isn't damage. It only shortens the difference,
    and `agreed-scope.md` is still there to compare with.
    """
    agreed, changes = _read(folder / AGREED), _read(folder / CHANGES)
    if agreed is None and changes is None:
        return None
    if agreed is None or changes is None:
        raise _Damaged(f"{AGREED if agreed is None else CHANGES} is missing")
    try:
        judged = _read(folder / JUDGED)
    except _Damaged:
        judged = None
    return _Record(agreed, _text_id(agreed), judged, _rows(changes))


def _escaped(text: str) -> str:
    """`text` with every non-printing character as an escape, since an issue
    anyone can edit reaches a terminal here."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def _difference(old: str, new: str) -> tuple[str, ...]:
    """The lines removed from `old` and added in `new`, in order.

    Split on newlines alone, so a trailing newline that came or went is a line
    too. Otherwise a change could print no lines at all.
    """
    import difflib

    lines = difflib.unified_diff(old.split("\n"), new.split("\n"), n=0, lineterm="")
    return tuple(
        f"{line[0]} {_escaped(line[1:])}" for at, line in enumerate(lines)
        if at > 1 and not line.startswith("@@")
    )


def _issue_of(repo_root: Path, branch: str) -> tuple[Path, str | None, str]:
    """The branch's spec folder, its issue's key, and why there's no key.

    The key comes from the folder rather than the branch, because a sub-feature
    branch shares its parent's folder, and the scope in it is the parent's. It's
    read from the folder's path under the spec root, since a branch such as
    `42-feature/part` has a folder of two levels and the key is in the first.
    """
    from wfctl import core, tracker

    folder = core.feature_dir(branch, repo_root)
    if not core.load_manifest(repo_root).get("tracker"):
        return folder, None, "this repository has no tracker"
    root = core.spec_root(repo_root)
    name = folder.relative_to(root).as_posix() if folder.is_relative_to(root) else folder.name
    key = core.extract_issue_key(name, tracker.load_key_pattern(repo_root))
    if key == "unknown":
        return folder, None, "this branch names no issue"
    return folder, key, ""


def _live(repo_root: Path, issue: str) -> tuple[str | None, str]:
    """The issue's title and body as the tracker printed them, and the reason
    there's none. `read_text` would strip the trailing newlines, and with them
    the id a test plan recorded."""
    from wfctl import tracker

    code, text, _ = tracker.run_verb(repo_root, "verbs", "content", {"id": issue})
    if code != "ok":
        return None, code
    if text is None or not text.strip():
        return None, "none"
    return text, "ok"


def scope_state(repo_root: Path, branch: str) -> Scope:
    """Compare the issue with the branch's agreed scope. Writes nothing, and
    never raises on a damaged file or an unreachable tracker.

    The rules run in the order `data-model.md` gives for #1183, and the first
    that holds decides. The files are checked before the issue is read, so a
    scope edited by hand is reported even when it matches the live text.
    """
    folder, issue, why = _issue_of(repo_root, branch)
    if issue is None:
        return Scope("not-applicable", detail=why)
    try:
        record = _record(folder)
    except _Damaged as e:
        return Scope("unknown", issue, detail=str(e), damaged=True, decide=(
            f"the maintainer decides: restore the files from the spec store, or run {_REPLACE}"
        ))
    if record is None:
        return Scope("unrecorded", issue)

    text, code = _live(repo_root, issue)
    text_id = None if text is None else _text_id(text)
    at = max(i for i, row in enumerate(record.rows) if row.outcome in _SETS_SCOPE)
    if record.agreed_id != record.rows[at].text_id:
        return Scope(
            "unknown", issue, text, text_id, code=code,
            detail=f"{AGREED} doesn't match its record in {CHANGES}",
            decide="the maintainer decides, and only `wfctl scope record amended` clears it",
        )
    if text is None or text_id is None:
        return Scope("unknown", issue, detail=f"couldn't read issue #{issue} ({code})", code=code)
    if text_id == record.agreed_id:
        return Scope("matches", issue, text, text_id)
    for row in reversed(record.rows[at + 1:]):
        if row.text_id == text_id:
            return Scope("settled", issue, text, text_id, row)

    newest = record.rows[-1]
    judged = record.judged
    if judged is None or _text_id(judged) != newest.text_id:
        judged = record.agreed
    return Scope(
        "changed", issue, text, text_id, newest,
        new=_difference(judged, text),
        takes_in=() if judged == record.agreed else _difference(record.agreed, text),
    )


def checked_scope(repo_root: Path, branch: str) -> Scope:
    """`scope_state`, with the issue's id on a branch that saved nothing.

    Only `wfctl scope check` needs that id, to tie the save to the text the agent
    reads next. `resume` and the session report call `scope_state`, so a branch
    with no saved scope doesn't wait on the tracker at every step.
    """
    found = scope_state(repo_root, branch)
    if found.state != "unrecorded" or found.issue is None:
        return found
    text, _ = _live(repo_root, found.issue)
    return found if text is None else found._replace(text_id=_text_id(text))


def scope_exit_code(scope: Scope) -> int:
    """0 only when the issue matches or the change is settled, so nothing that
    wasn't compared reads as a success."""
    return {"matches": 0, "settled": 0, "changed": 1}.get(scope.state, 2)


def scope_lines(scope: Scope) -> list[str]:
    """What the check prints. Print it with markup off, since it quotes the issue."""
    issue = f"issue #{scope.issue}"
    if scope.state == "matches":
        return [f"✓ scope: {issue} matches the agreed scope"]
    if scope.state == "not-applicable":
        return [f"ℹ scope: {scope.detail}, so there is nothing to compare"]
    if scope.state == "unrecorded":
        read = f" --issue-text {scope.text_id}" if scope.text_id else ""
        return [
            "⚠ scope: no agreed scope is recorded for this branch",
            f"  run: wfctl scope save{read}",
        ]

    lines = []
    if scope.state == "unknown":
        lines.append(f"⚠ scope: {scope.detail}, so a change is unknown")
        if scope.decide:
            lines.append(f"  {scope.decide}")
    elif scope.row is not None and scope.state == "settled":
        lines.append(
            f"✓ scope: {issue} changed, recorded as {scope.row.outcome} on {scope.row.date}"
        )
    elif scope.row is not None:
        lines.append(f"✗ scope: {issue} changed since {scope.row.date}")
        lines += [f"    {line}" for line in scope.new]
        if scope.takes_in:
            lines.append("  an amendment takes in all of this:")
            lines += [f"    {line}" for line in scope.takes_in]
    if scope.text_id is not None:
        lines.append(f"  issue text: {scope.text_id}")
    if scope.state == "changed":
        lines.append(f"  {_SETTLE}")
    return lines


def _coverage_of(repo_root: Path, branch: str) -> "Coverage":
    """Coverage for the branch, read from the spec folder the scope is read
    from, so both commands count the same plan
    (`docs/architecture/design/1278-coverage-prints-with-scope-check.md`)."""
    from wfctl.evidence._coverage import Coverage, coverage

    folder, issue, _ = _issue_of(repo_root, branch)
    return Coverage("no-scope") if issue is None else coverage(folder)


def coverage_report(repo_root: Path, branch: str) -> list[str]:
    """The `acceptance-coverage` lines `wfctl scope check` adds after its own."""
    from wfctl.evidence._coverage import coverage_lines

    return coverage_lines(_coverage_of(repo_root, branch))


def acceptance_coverage(
    session: "GitSession", branch: str, head: str, trunk: str,
) -> list["Problem"]:
    """The pre-open `acceptance-coverage` check."""
    from wfctl.evidence._coverage import coverage_problems

    return coverage_problems(_coverage_of(session.root, branch))


def agreed_scope(
    session: "GitSession", branch: str, head: str, trunk: str,
) -> list["Problem"]:
    """The pre-open check. The agent can settle a change, so that one is a fix.
    A scope nobody saved or compared needs a person, or a line in the PR body
    under auto-approve.

    Each subject is a phrase of its own, because `check-body` looks for it in
    the PR body, and a body that only mentions the agreed scope shouldn't count
    as naming the problem.

    The changed lines are left out. The result is saved in the state folder,
    which can be pushed, and nobody has checked those lines for private data.
    """
    from wfctl.evidence._pre_open import Problem

    found = scope_state(session.root, branch)
    lines = tuple(scope_lines(found._replace(new=(), takes_in=())))
    if found.state == "changed":
        lines += ("  see what changed: wfctl scope check",)
        return [Problem("agreed-scope", "fix", "agreed scope changed", lines)]
    if found.state == "unrecorded":
        return [Problem("agreed-scope", "person", "agreed scope not recorded", lines)]
    if found.state == "unknown":
        return [Problem("agreed-scope", "person", "agreed scope not checked", lines)]
    return []


def scope_reasons(spec_dir: Path) -> list[tuple[str, str]]:
    """(outcome, reason) for each decision the PR body has to repeat.

    An ordinary first save has nothing to disagree with, so an `agreed` row
    counts only when a person decided it. A newer row for the same text replaces
    an older one, except an amendment, which changed what the branch delivered
    until the next one. A record that can't be read gives none, since pre-open
    already reports it.
    """
    try:
        text = _read(spec_dir / CHANGES)
        rows = [] if text is None else _rows(text)
    except _Damaged:
        return []
    newest = {row.text_id: row for row in rows}
    return [
        (row.outcome, row.reason) for row in rows
        if (row is newest[row.text_id] or row.outcome == "amended")
        and (row.outcome != "agreed" or row.by.lower() != _AGENT)
    ]


def _cell(value: str) -> str:
    """One table cell: a newline becomes a space and a pipe is escaped."""
    return " ".join(value.split()).replace("|", r"\|")


def _line(row: Row) -> str:
    return "| " + " | ".join(_cell(value) for value in row) + " |\n"


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _write(path: Path, text: str) -> None:
    from wfctl.core import write_atomic

    # Both named, because the file's id is compared with the issue's: the
    # locale's encoding or a translated line ending would change it.
    write_atomic(path, text, newline="", encoding="utf-8")


def _refused(name: str, *lines: str) -> Result:
    return Result(1, [f"✗ scope: {lines[0]}", *(f"  {line}" for line in lines[1:])], name)


def _unread(issue: str, code: str) -> Result:
    return Result(2, [f"⚠ scope: couldn't read issue #{issue} ({code}), so nothing was written"])


def _decision_problem(given: dict[str, str | None]) -> Result | None:
    """Why these options, by name, don't record who decided what, or None."""
    missing = [option for option, value in given.items() if value is None or not value.strip()]
    if missing:
        return _refused(
            DECISION_INCOMPLETE,
            f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing or empty",
            f"give {', '.join(given)}, since the record needs each one",
        )
    for option, value in given.items():
        if value is not None and _PLACEHOLDER.fullmatch(value.strip()):
            return _refused(DECISION_PLACEHOLDER, f"{option} is a placeholder: {_escaped(value)}")
    if (given.get("--by") or "").strip().lower() == _AGENT:
        return _refused(DECIDED_BY_AGENT, "--by names the agent, and the maintainer decides this")
    return None


def _plan_inputs(folder: Path) -> list[tuple[str, str]]:
    """The test plan's `Inputs` rows as (input, id), and none without a plan."""
    try:
        text = (folder / "test-plan.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        (row["Input"], row["Identity"]) for row in plan_table(text, "Inputs")
        if "Input" in row and "Identity" in row
    ]


def save_scope(
    repo_root: Path, branch: str, *, by: str | None = None,
    where: str | None = None, reason: str | None = None, issue_text: str | None = None,
) -> Result:
    """Save the live issue as the agreed scope, unless one is already saved.

    With nothing to contradict it, a first save needs nobody's decision. When
    the test plan was written from another text, or an earlier record is
    damaged or lost, saving the live issue could agree to a requirement nobody
    was asked about, so it needs the maintainer's name, place, and reason.

    `issue_text` is the id of the text the agent read. An edit made since then
    would be saved with nobody having read it, so a different id is refused.
    """
    folder, issue, why = _issue_of(repo_root, branch)
    if issue is None:
        return Result(0, [f"ℹ scope: {why}, so there is nothing to compare and nothing to save"])
    damage = ""
    try:
        if _record(folder) is not None:
            return Result(0, ["ℹ scope: an agreed scope is already saved, and it stays as it is"])
    except _Damaged as e:
        damage = str(e)

    decided = any(value is not None for value in (by, where, reason))
    if decided:
        problem = _decision_problem({"--by": by, "--where": where, "--reason": reason})
        if problem is not None:
            return problem
    elif damage:
        return _refused(
            RECORD_DAMAGED, damage,
            f"the maintainer decides: restore the files from the spec store, or run {_REPLACE}",
        )
    inputs = _plan_inputs(folder)
    if not decided and any(name == AGREED for name, _ in inputs):
        return _refused(
            PLAN_LISTS_A_SCOPE, f"the test plan lists {AGREED}, so an earlier record was lost",
            f"the maintainer decides: restore the files from the spec store, or run {_REPLACE}",
        )

    text, code = _live(repo_root, issue)
    if text is None:
        return _unread(issue, code)
    text_id = _text_id(text)
    if issue_text is not None and issue_text.strip() != text_id:
        return _refused(
            ISSUE_TEXT_CHANGED, f"issue #{issue} no longer has the text you read",
            "run `wfctl scope check` again, and read the issue before you save it",
        )
    if not decided and any(
        name.lower() == f"issue #{issue}".lower() and plan_id != text_id
        for name, plan_id in inputs
    ):
        return _refused(
            PLAN_READ_ANOTHER_TEXT,
            f"issue #{issue} changed since the test plan was written from it",
            "the maintainer decides: take what isn't wanted out of the issue, or agree to it with",
            'wfctl scope save --by <name> --where "<place>" --reason "<what they decided>"',
        )

    row = Row(
        _today(), text_id, "agreed", by or _AGENT, where or f"issue #{issue}",
        reason or "first recording",
    )
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / AGREED, text)
    _write(folder / JUDGED, text)
    _write(folder / CHANGES, _HEADER + _line(row))
    return Result(0, [f"✓ scope: saved issue #{issue} as the agreed scope", f"  {folder / AGREED}"])


def record_scope(
    repo_root: Path, branch: str, outcome: str, *, issue_text: str, reason: str,
    by: str | None = None, where: str | None = None,
) -> Result:
    """Record what was decided about the issue text with the id `issue_text`.

    The id has to be the live text's, so a decision about one text never covers
    a requirement added after it was read. The issue is read again here for that
    reason. The row is written last: if this stops partway, the next check still
    reports the change, and running the same command again finishes it.
    """
    if outcome not in _OUTCOMES or outcome == "agreed":
        return _refused(
            UNKNOWN_OUTCOME, f"{_escaped(outcome)} isn't an outcome",
            "use editorial, amended, or declined",
        )
    decided = {"--by": by, "--where": where}
    if outcome == "editorial":
        extra = [option for option, value in decided.items() if value is not None]
        if extra:
            return _refused(
                EDITORIAL_NAMES_A_DECISION,
                f"an editorial edit is the agent's call, so leave out {', '.join(extra)}",
                "if the maintainer decided it, record it as amended or declined",
            )
        decided = {}
    problem = _decision_problem({"--issue-text": issue_text, **decided, "--reason": reason})
    if problem is not None:
        return problem

    found = scope_state(repo_root, branch)
    issue = found.issue
    if issue is None:
        return Result(scope_exit_code(found), scope_lines(found))
    if found.state == "unrecorded":
        return _refused(
            NOTHING_RECORDED, "no agreed scope is recorded for this branch",
            "run: wfctl scope save",
        )
    if found.damaged:
        return _refused(RECORD_DAMAGED, found.detail, found.decide)
    if found.text is None:
        return _unread(issue, found.code)
    if found.text_id != issue_text.strip():
        return _refused(
            ISSUE_TEXT_CHANGED, f"issue #{issue} no longer has the text this outcome is for",
            "run `wfctl scope check` again, and judge the text it prints",
        )
    if found.state == "matches":
        return _refused(NOTHING_CHANGED, f"issue #{issue} matches the agreed scope")
    if found.state == "unknown" and outcome != "amended":
        return _refused(SCOPE_MISMATCHED, found.detail, found.decide)
    folder, _, _ = _issue_of(repo_root, branch)
    if outcome == "editorial":
        # `found.row` covers only the rows since the last amendment, and the
        # maintainer's decision about a text holds after one too.
        record = _record(folder)
        rows = record.rows if record is not None else ()
        last = next((row for row in reversed(rows) if row.text_id == found.text_id), None)
        if last is not None and last.by != _AGENT:
            return _refused(
                ALREADY_DECLINED,
                f"the maintainer recorded this text as {last.outcome} on {last.date}",
                "only the maintainer can decide it again, as amended or declined",
            )

    row = Row(
        _today(), found.text_id, outcome, by or _AGENT, where or "session", reason,
    )
    if outcome == "amended":
        _write(folder / AGREED, found.text)
    _write(folder / JUDGED, found.text)
    # Read and rewritten whole rather than appended to, since the file is
    # replaced in one step and a stop can't leave half a row.
    _write(folder / CHANGES, (_read(folder / CHANGES) or _HEADER).rstrip("\n") + "\n" + _line(row))
    lines = [f"✓ scope: recorded issue #{issue} as {outcome}"]
    if outcome == "amended":
        lines.append(
            "  the agreed scope changed, so check the test plan and whatever was built from it"
        )
    return Result(0, lines)
