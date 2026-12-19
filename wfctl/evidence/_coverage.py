"""Whether every agreed criterion has a test plan obligation.

On #1212 and #1181 a criterion went missing from the plan even though every
planned task had a test. wfctl numbers the criteria the branch agreed to and
asks that an obligation name each one, so the agent doesn't grade its own plan
(`docs/architecture/plan-covers-agreed-criteria.md`). Which obligation covers a
criterion, and whether it does so well, stays the agent's and the testing
reviewer's call.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, NamedTuple

from wfctl.evidence._plan_tables import closes, plan_table

if TYPE_CHECKING:
    from wfctl.evidence._pre_open import Problem

CHECK = "acceptance-coverage"

# A list item's text when it starts with a task box, which CommonMark reads as
# plain text.
_ITEM = re.compile(r"\[[ xX]\]\s+(.*)")
# `AC2` and not `AC20`, and not the middle of a longer word.
_NAMED = re.compile(r"\bAC(\d+)\b")
# A heading whose title is the criteria, rather than one that mentions them.
_TITLED = re.compile(r"acceptance criteria\s*($|[:(\[\u2013\u2014-])")
# The plan contract's dispositions that cover a criterion. `escalated` and
# `withdrawn` are read on their own, and any other word covers nothing.
_COVERS = re.compile(r"(planned|reused|exemption claimed)\b")
# The two of those that need a case. The others say why no test runs.
_TESTED = re.compile(r"(planned|reused)\b")
_CASE = re.compile(r"\bC\d+\b")

# How much of a criterion a line quotes, so one long sentence stays one line.
_QUOTED = 80


class Criterion(NamedTuple):
    """One agreed criterion and the obligations that name it.

    `withdrawn` holds (obligation, reason), and `escalated` the obligations
    that wait on the maintainer.
    """

    number: int
    text: str
    covered: bool
    withdrawn: tuple[tuple[str, str], ...] = ()
    escalated: tuple[str, ...] = ()

    @property
    def waiting(self) -> bool:
        """True beside `covered` too, since one planned obligation doesn't
        settle another that's held."""
        return bool(self.escalated)


class Coverage(NamedTuple):
    """What the check found.

    `state` is `no-scope`, `no-criteria`, `no-plan`, `earlier-scope`, or
    `counted`. `unknown` holds (obligation, number) for a number the agreed
    scope doesn't have, and `unreadable` holds (obligation, why) for a row that
    names a criterion and can't cover it.
    """

    state: str
    criteria: tuple[Criterion, ...] = ()
    unknown: tuple[tuple[str, int], ...] = ()
    unreadable: tuple[tuple[str, str], ...] = ()


def agreed_criteria(text: str) -> list[str]:
    """The checkbox items under the first heading titled acceptance criteria
    that has any, up to the next heading at its level or above. With no such
    heading, the first one that mentions them.

    Read with a Markdown parser, so headings, fences, indented code, and list
    markers mean what they mean on the issue's page. Line patterns missed one of
    these after each fix.
    """
    return (
        _items_under(text, lambda title: bool(_TITLED.match(title)))
        or _items_under(text, lambda title: "acceptance criteria" in title)
    )


def _items_under(text: str, opens: Callable[[str], bool]) -> list[str]:
    from markdown_it import MarkdownIt

    found: list[str] = []
    level = quoted = 0
    tokens = MarkdownIt("commonmark").parse(text)
    for index, token in enumerate(tokens):
        if token.type in ("blockquote_open", "blockquote_close"):
            quoted += token.nesting
        elif quoted:
            continue
        elif token.type == "heading_open" and token.level == 0:
            depth = int(token.tag[1:])
            if level and depth <= level:
                if found:
                    break
                level = 0
            title = tokens[index + 1].content.lower().strip("*_ ")
            if not level and opens(title):
                level = depth
        elif level and token.type == "list_item_open":
            # The item's first block, which holds its own text and no sub-item's.
            inline = tokens[index + 2] if index + 2 < len(tokens) else token
            if inline.type == "inline" and (item := _ITEM.match(inline.content)):
                found.append(item[1].strip())
    return found


def _text_id(text: bytes) -> str:
    from wfctl._plan_review import blob_id

    return blob_id(text)


def _predates_scope(plan: str, agreed: bytes) -> bool:
    """Whether the plan read a different agreed scope than the saved one.

    A plan written before the scope was saved has an `issue #<n>` row instead,
    holding the id of the issue text it read. The saved scope is that text, so
    the ids match until an amendment changes it. A plan with neither row can't
    show which text it read, so it isn't counted.
    """
    rows = plan_table(plan, "Inputs")
    read = {row.get("Input", "").lower(): row.get("Identity", "") for row in rows}
    if "agreed-scope.md" in read:
        return read["agreed-scope.md"] != _text_id(agreed)
    issue = [identity for name, identity in read.items() if name.startswith("issue #")]
    return _text_id(agreed) not in issue


def coverage(folder: Path) -> Coverage:
    """The coverage of the branch whose spec folder is `folder`."""
    try:
        agreed = (folder / "agreed-scope.md").read_bytes()
    except OSError:
        return Coverage("no-scope")
    texts = agreed_criteria(agreed.decode("utf-8", errors="replace"))
    if not texts:
        return Coverage("no-criteria")
    try:
        plan = (folder / "test-plan.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return Coverage("no-plan")
    if _predates_scope(plan, agreed):
        return Coverage("earlier-scope")

    covered: set[int] = set()
    withdrawn: dict[int, list[tuple[str, str]]] = {}
    escalated: dict[int, list[str]] = {}
    unknown: list[tuple[str, int]] = []
    unreadable: list[tuple[str, str]] = []
    for row in plan_table(plan, "Obligations"):
        name, disposition = row.get("ID", ""), row.get("Disposition", "")
        plain = disposition.replace("*", "").strip()
        word = plain.lower()
        for number in (int(n) for n in _NAMED.findall(row.get("Source", ""))):
            if not 1 <= number <= len(texts):
                # A withdrawn row keeps naming a criterion the maintainer
                # removed, and nothing about it is left to fix.
                if not word.startswith("withdrawn"):
                    unknown.append((name, number))
            elif word.startswith("withdrawn"):
                reason = plain[len("withdrawn"):].strip().strip("()")
                withdrawn.setdefault(number, []).append((name, reason))
            elif word.startswith("escalated"):
                escalated.setdefault(number, []).append(name)
            elif word.startswith("accepted risk") and closes(disposition):
                covered.add(number)
            elif not _COVERS.match(word):
                why = f"has the disposition '{disposition}', which covers nothing"
                if word.startswith("accepted risk"):
                    why += ". An accepted risk reads `accepted risk (<person>, <where>)`"
                unreadable.append((name, why))
            elif _TESTED.match(word) and not _CASE.search(row.get("Cases", "")):
                unreadable.append((name, "names a criterion and lists no case"))
            else:
                covered.add(number)
    return Coverage("counted", tuple(
        Criterion(
            n, text, n in covered,
            tuple(withdrawn.get(n, ())), tuple(escalated.get(n, ())),
        )
        for n, text in enumerate(texts, start=1)
    ), tuple(unknown), tuple(dict.fromkeys(unreadable)))


def _unknown_line(result: Coverage, obligation: str, number: int) -> str:
    count = len(result.criteria)
    noun = "criterion" if count == 1 else "criteria"
    return (
        f"✗ {CHECK}: {_printable(obligation)} names AC{number}, "
        f"and the agreed scope has {count} {noun}"
    )


def _unreadable_line(obligation: str, why: str) -> str:
    return f"✗ {CHECK}: {_printable(obligation)} {_printable(why)}"


def _printable(text: str) -> str:
    """Anyone who can edit the issue reaches this terminal."""
    from wfctl.evidence._scope import escaped

    return escaped(text)


def _quoted(criterion: Criterion) -> str:
    return f"    AC{criterion.number}  {_printable(criterion.text[:_QUOTED])}"


def _uncovered_block(criterion: Criterion) -> list[str]:
    name = f"AC{criterion.number}"
    return [
        _quoted(criterion),
        *(f"         {_printable(obligation)} named it and is withdrawn ({_printable(reason)})"
          for obligation, reason in criterion.withdrawn),
        f"  add an obligation whose Source names {name}, or ask the maintainer to amend the issue",
    ]


def _waiting_block(criterion: Criterion) -> list[str]:
    return [
        _quoted(criterion),
        *(f"         {_printable(obligation)} is escalated. Decides: maintainer"
          for obligation in criterion.escalated),
    ]


def _unquoted(mark: str, subject: str, block: list[str]) -> list[str]:
    """`block` with the criterion's own line replaced by the check, the subject
    `check-body` asks the PR body for, and where to read the criterion."""
    return [f"{mark} {CHECK}: {subject}, shown by: wfctl scope check", *block[1:]]


def coverage_lines(result: Coverage) -> list[str]:
    """What `wfctl scope check` prints. Print it with markup off, since it
    quotes the issue."""
    if result.state == "no-scope":
        return []
    if result.state == "no-criteria":
        return [f"ℹ {CHECK}: the agreed scope lists no acceptance criteria, "
                "so there is nothing to cover"]
    if result.state == "no-plan":
        return [f"ℹ {CHECK}: no test plan yet, so there is nothing to check"]
    if result.state == "earlier-scope":
        return [f"⚠ {CHECK}: the test plan was written against an earlier agreed scope, "
                "so coverage isn't checked", "  run: /test-planning"]

    total = len(result.criteria)
    uncovered = [c for c in result.criteria if not c.covered and not c.waiting]
    waiting = [c for c in result.criteria if c.waiting]
    lines = [_unknown_line(result, *found) for found in result.unknown]
    lines += [_unreadable_line(*found) for found in result.unreadable]
    if uncovered:
        has = "has" if len(uncovered) == 1 else "have"
        lines.append(
            f"✗ {CHECK}: {len(uncovered)} of {total} agreed criteria {has} "
            "no obligation in the test plan"
        )
        lines += [line for c in uncovered for line in _uncovered_block(c)]
    if waiting:
        covered = sum(c.covered for c in result.criteria)
        has = "has" if covered == 1 else "have"
        waits = "waits" if len(waiting) == 1 else "wait"
        lines.append(
            f"⚠ {CHECK}: {covered} of {total} agreed criteria {has} an obligation; "
            f"{len(waiting)} {waits} on the maintainer"
        )
        lines += [line for c in waiting for line in _waiting_block(c)]
    if not lines:
        has = "has" if total == 1 else "have"
        lines.append(
            f"✓ {CHECK}: {total} of {total} agreed criteria {has} an obligation in the test plan"
        )
    return lines


def coverage_problems(result: Coverage) -> list["Problem"]:
    """The pre-open view of the same result. A criterion only the maintainer can
    settle is a `person` problem, so `check-body` asks the PR body to name it.

    The criterion's text is left out, as `agreed_scope` leaves out the issue's
    lines, since the result is saved in the state folder, which can be pushed.
    """
    from wfctl.evidence._pre_open import Problem

    def problem(kind: Literal["fix", "person"], subject: str, lines: list[str]) -> Problem:
        return Problem(CHECK, kind, subject, tuple(lines))

    if result.state == "no-plan":
        return [problem("fix", "no test plan", coverage_lines(result))]
    if result.state == "earlier-scope":
        return [problem("fix", "test plan predates the agreed scope", coverage_lines(result))]
    found = [
        problem(
            "fix", f"{_printable(obligation)} names AC{number}",
            [_unknown_line(result, obligation, number)],
        )
        for obligation, number in result.unknown
    ]
    found += [
        problem("fix", f"{_printable(obligation)} covers nothing", [_unreadable_line(obligation, why)])
        for obligation, why in result.unreadable
    ]
    for c in result.criteria:
        if c.waiting:
            subject = f"AC{c.number} waits on the maintainer"
            found.append(problem("person", subject, _unquoted("⚠", subject, _waiting_block(c))))
        elif not c.covered:
            subject = f"AC{c.number} has no obligation"
            found.append(problem("fix", subject, _unquoted("✗", subject, _uncovered_block(c))))
    return found
