"""The context names a repo's records can govern, and the ones a branch lists.

The domain page holds the name list in header lines beside its `State` line, and
a branch's `design.md` holds the contexts it changes in one header line of its
own. Only the header, the lines above the first `## ` heading, is read, never
the body. A page or a design can quote the other's lines in a code block below
that heading, and reading a quoted line would answer for a branch that never
wrote one. The scan doesn't track code fences, so a quote above the first
heading is read.

A name is lowercase letters and digits joined by single hyphens. Each name
becomes a folder under the branch's `exceptions/`, so a name like `../x` would
point outside it. `names` leaves anything else off the list, and `malformed`
reports it.

This module imports `_records`, so `_records` can't import it back. That's why
the list is passed to `_records.validate` as an argument and why `split_names`
lives in `_records`.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from wfctl.core import DOMAIN_DIR

from . import _records

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")

# The domain page keeps contexts and outside parties on separate lines because
# they are different kinds of thing. A record can govern either, so they are
# one list here.
_CONTEXTS = "Contexts"
_OUTSIDE = "Outside parties"


def _header(path: Path) -> dict[str, str]:
    """The `key: value` lines above the first `## ` heading, read with the same
    line scan `_records` uses for frontmatter. Empty when the file can't be read."""
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    found: dict[str, str] = {}
    for line in lines:
        if line.startswith("## "):
            break
        pair = _records._key_value(line)
        if pair is not None:
            found[pair[0]] = pair[1]
    return found


def _accepted_pages(arch: Path) -> list[tuple[str, dict[str, str]]]:
    """Each accepted domain page that lists contexts or outside parties, as
    (stem, header)."""
    pages = []
    for path in sorted((arch / DOMAIN_DIR).glob("*.md"), key=lambda p: p.stem):
        header = _header(path)
        if header.get("State") == "accepted" and (_CONTEXTS in header or _OUTSIDE in header):
            pages.append((path.stem, header))
    return pages


def _entries(header: dict[str, str]) -> tuple[str, ...]:
    return _records.split_names(header.get(_CONTEXTS, "")) + _records.split_names(
        header.get(_OUTSIDE, "")
    )


def names(arch: Path) -> frozenset[str] | None:
    """The combined name list of every accepted domain page, or None when no
    accepted page has one.

    None and an empty set mean different things. None is a repo that never
    named its contexts, and it keeps the check it had. An empty set would pause
    every branch. A name on two pages counts once.
    """
    pages = _accepted_pages(arch)
    if not pages:
        return None
    return frozenset(
        entry
        for _, header in pages
        for entry in _entries(header)
        if _NAME.fullmatch(entry)
    )


def contexts(arch: Path) -> tuple[str, ...] | None:
    """The names on the `Contexts` lines of every accepted domain page, in the
    order written, or None when no accepted page has such a line.

    Separate from `names` for two reasons. An outside party gets no component
    view, since it isn't part of the system, and `names` joins it in because a
    record can govern one. And the views print in this order, which a frozenset
    would shuffle from run to run.
    """
    pages = [header for _, header in _accepted_pages(arch) if _CONTEXTS in header]
    if not pages:
        return None
    found = (
        entry
        for header in pages
        for entry in _records.split_names(header[_CONTEXTS])
        if _NAME.fullmatch(entry)
    )
    return tuple(dict.fromkeys(found))


def malformed(arch: Path) -> list[tuple[str, str]]:
    """Each domain-page entry that isn't a valid name, as (page stem, entry)."""
    return [
        (stem, entry)
        for stem, header in _accepted_pages(arch)
        for entry in _entries(header)
        if not _NAME.fullmatch(entry)
    ]


def listed(spec_dir: Path) -> tuple[str, ...] | None:
    """The contexts a branch lists in its `design.md`, in the order written and
    without duplicates. None when there is no `design.md` or no such line. An
    empty line gives `()`, a branch that says it changes no context."""
    header = _header(spec_dir / "design.md")
    if _CONTEXTS not in header:
        return None
    return tuple(dict.fromkeys(_records.split_names(header[_CONTEXTS])))


class Selection(NamedTuple):
    """The accepted records that bind a branch, and why the set wasn't narrowed
    when it wasn't.

    `contexts` is set only when the branch's list was used to select. `unlisted`
    and `unknown` are the two reasons every record printed, kept apart because
    the remedy differs: list the contexts, or fix a misspelled one. A repo with
    no name list sets neither, since it never adopted contexts and its output
    stays as it was.
    """

    records: tuple[_records.Record, ...]
    left_out: int
    contexts: tuple[str, ...]
    unlisted: bool
    unknown: str | None

    @property
    def narrowed(self) -> bool:
        return self.left_out > 0

    @property
    def total(self) -> int:
        """Every accepted record, printed or left out."""
        return len(self.records) + self.left_out


def binds_every_change(names: frozenset[str] | None, record: _records.Record) -> bool:
    """Whether `record` applies to every branch, whatever contexts it lists.

    True when the record has no `governs` field, which is how its author says
    it binds every change, and when wfctl can't tell which context it belongs
    to: the repo has no name list, or the field names something off the domain
    page. `select` keeps these records on every branch, and `arch context
    --index` prints their decisions in full rather than as an index entry,
    since a record nobody can place is the one a title is least likely to
    describe. Both call this function so they can't disagree about a record.
    """
    return names is None or not record.governs or not names.issuperset(record.governs)


def select(
    names: frozenset[str] | None,
    listed: tuple[str, ...] | None,
    accepted: Iterable[_records.Record],
) -> Selection:
    """The accepted records that apply to a branch listing `listed`.

    A record applies when its `governs` field shares a name with the list, or
    when it has no `governs` field, which is how a record says it binds every
    change. It also applies when its `governs` field names something off the
    domain page, since nobody can tell which context a misspelled or renamed
    name meant. Whenever the list can't be trusted, every record applies: leaving
    out a record that binds the branch is worse than printing one that doesn't.
    The checks run in the order the brainstorm gate's `pause` uses, a missing
    list before an unknown name, so a session start and the brainstorm gate
    agree about what a branch lists.

    Reads no files. `_evidence.records_for_branch` gathers the three inputs.
    """
    held = tuple(accepted)
    if names is None:
        return Selection(held, 0, (), False, None)
    if not listed:
        return Selection(held, 0, (), True, None)
    unknown = next((name for name in listed if name not in names), None)
    if unknown is not None:
        return Selection(held, 0, (), False, unknown)
    wanted = set(listed)
    kept = tuple(
        r for r in held if binds_every_change(names, r) or wanted.intersection(r.governs)
    )
    return Selection(kept, len(held) - len(kept), listed, False, None)
