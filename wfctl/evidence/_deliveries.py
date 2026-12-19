"""An issue's deliveries, and how many review rounds each one has left.

A delivery is a piece of work on an issue that the user authorized, and a merge
doesn't close it. Each one gets its own rounds, and only the user opens the next
one or adds rounds to the open one (`delivery-rounds-limit-agent-sign-off`). The
issue's tally keeps counting up across deliveries, and `deliveries.json` beside
it records each group's count when a delivery opened
(`1207-delivery-records-start-counts`).

A record that's lost or broken raises `DeliveryError` instead of reading as
delivery 1, since counting from 0 would give 4 new rounds to anyone who damaged
the file.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from wfctl import core
from wfctl.core import write_atomic
from wfctl.evidence._folders import (
    delivery_file_path,
    folders_with_reviews,
    run_numbers,
    runs_naming_no_delivery,
)

RECORD_FILE = "deliveries.json"

# In a tally folder, naming the round's delivery and branch.
ROUND_FILE = "round.json"

_RESTORE_RECORD = (
    "Ask the user to restore it from the review-authorize events in this issue's event logs"
)
_REPAIR_LOG = (
    "Ask the user to repair that log, or to restore the record if they authorized rounds for "
    "this issue"
)

# What decoding puts in place of a byte that isn't UTF-8.
_LOST_BYTE = "\N{REPLACEMENT CHARACTER}"
# The issue in an event line that isn't valid JSON, when no byte of it was lost.
_LEGIBLE_ISSUE = re.compile(f'"issue": "([^"{_LOST_BYTE}]+)"')


class DeliveryError(Exception):
    """The issue's rounds can't be counted. `remedy` is the step that fixes it."""

    def __init__(self, message: str, remedy: str = "") -> None:
        self.remedy = remedy
        super().__init__(message)


@dataclass(frozen=True)
class Issue:
    """An issue whose rounds are counted by delivery, and the state folder its
    branches share."""

    key: str
    folder: Path

    @property
    def name(self) -> str:
        return f"#{self.key}" if self.key.isdigit() else self.key

    @property
    def record(self) -> Path:
        return self.folder / RECORD_FILE


@dataclass(frozen=True)
class Added:
    """Rounds the user added to a delivery. `authorization` counts up across
    the issue, shared with openings."""

    authorization: int
    rounds: int
    at: str


@dataclass(frozen=True)
class Delivery:
    number: int
    opened_at: str
    started: Mapping[str, int] = field(default_factory=dict)
    # None for delivery 1, which nobody authorized.
    authorization: int | None = None
    branch: str | None = None
    earlier: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    added: tuple[Added, ...] = ()

    @property
    def last_authorization(self) -> int:
        return max([self.authorization or 0, *(a.authorization for a in self.added)])


@dataclass(frozen=True)
class SignOff:
    """The user's latest sign-off for every group. `authorization` is the
    issue's latest one when they signed, so the rounds it added no longer apply.

    `in_tally` says the issue's tally held every round in `rounds` when they
    signed. Only then does each later round, on any branch, get a number above the
    ones this sign-off covers."""

    sha: str
    rounds: Mapping[str, int] | None = None
    authorization: int = 0
    earlier: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    in_tally: bool = False


@dataclass(frozen=True)
class Standing:
    """Where one group stands against the round cap. `count` is every round it
    started, `start` is where its window begins, and `used` and `limit` are what
    a start compares. `used` includes the rounds in `earlier`, by the name this
    branch had when it ran them."""

    count: int
    start: int
    used: int
    limit: int
    earlier: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class EarlierName:
    """A name this branch had before, and the runs each group started under it.

    `same_issue` runs are already in the issue's tally. `renamed` is False for a
    name on the far side of a copy, since that branch can still be in use.
    """

    name: str
    runs: Mapping[str, int]
    same_issue: bool
    renamed: bool


def issue_of(
    repo_root: Path, branch: str | None, *, timeout: float | None = None,
) -> Issue | None:
    """The issue `branch` names, or None when its rounds have no deliveries.

    A branch has none while `WFCTL_STATE_DIR` is set, since no delivery record
    is kept there (`state-folder-per-branch`).
    """
    # Local for the reason `resolve_round_dir` gives (#901).
    from wfctl import tracker

    if branch is None or core.unattributed_state_dir() is not None:
        return None
    key = core.extract_issue_key(branch, tracker.load_key_pattern(repo_root))
    if key == "unknown":
        return None
    return Issue(key, core.resolve_round_dir(repo_root, branch, create=False, timeout=timeout))


# --- the branch's earlier names -------------------------------------------------------


def _rename_entries(repo_root: Path, branch: str, timeout: float | None) -> list[tuple[str, str]]:
    """Each rename or copy that led to `branch`, newest first, as what git did
    and the name it did it from.

    A name with no local branch has none, such as a detached HEAD. Git prints
    nothing and exits 0 for a reflog it can't open, so a file that isn't empty
    has to have printed something.
    """
    from wfctl import _review

    ref = f"refs/heads/{branch}"
    remedy = f"Fix what `git reflog show {branch}` reports"
    try:
        exists = _review.git(
            repo_root, "show-ref", "--verify", "--quiet", ref, timeout=timeout, answers=(0, 1),
        )
        if exists.returncode:
            return []
        shown = _review.git(repo_root, "reflog", "show", "--format=%gs", ref, "--", timeout=timeout)
        if not shown.stdout.strip():
            named = _review.git(repo_root, "rev-parse", "--git-path", f"logs/{ref}", timeout=timeout)
            log = repo_root / named.stdout.strip()
            if log.exists() and log.read_bytes().strip():
                raise OSError(f"git read no entries from {log}")
    except (_review.ReviewError, OSError) as e:
        raise DeliveryError(f"can't read the earlier names of {branch}: {e}", remedy) from e
    found = (core.RENAME_ENTRY.fullmatch(line.strip()) for line in shown.stdout.splitlines())
    return [(m.group(1), m.group(2)) for m in found if m]


def earlier_name_runs(
    repo_root: Path, branch: str | None, *, timeout: float | None = None,
) -> tuple[EarlierName, ...]:
    """Every name `branch` had before, with the runs stored under it.

    Skips the current name, which a rename back can leave in the reflog, and any
    name that shares the current branch's state folder, since those runs are
    already counted.
    """
    from wfctl import _review, tracker

    if branch is None:
        return ()
    pattern = tracker.load_key_pattern(repo_root)
    issue = core.extract_issue_key(branch, pattern)
    own = core.resolve_agent_dir(repo_root, branch, create=False, timeout=timeout)
    found: dict[str, EarlierName] = {}
    renamed = True
    for change, name in _rename_entries(repo_root, branch, timeout):
        # Everything older than a copy belongs to the branch it was copied from.
        renamed = renamed and change == "renamed"
        folder = core.resolve_agent_dir(repo_root, name, create=False, timeout=timeout)
        if name == branch or name in found or folder == own:
            continue
        found[name] = EarlierName(
            name,
            _review.runs_under_name(
                folder, name, core.resolve_round_dir(repo_root, name, create=False, timeout=timeout),
            ),
            same_issue=issue != "unknown" and core.extract_issue_key(name, pattern) == issue,
            renamed=renamed,
        )
    return tuple(found.values())


def runs_by_name(names: Sequence[EarlierName]) -> dict[str, dict[str, int]]:
    """What a sign-off or an opening records as `earlier`."""
    return {n.name: dict(n.runs) for n in names if n.runs}


def runs_still_counted(
    group: str, branch: str | None, names: Sequence[EarlierName], *,
    deliveries: Sequence[Delivery], signed: SignOff | None,
) -> dict[str, int]:
    """`group`'s runs under each earlier name that no decision by the user has
    ended, leaving out those the issue's tally holds.

    The user's sign-off ends the runs it recorded, and so does every delivery
    this branch opened, under this name or one it was renamed from.
    """
    own_names = {branch, *(n.name for n in names if n.renamed)}
    ended = [d.earlier for d in deliveries if d.branch in own_names]
    if signed is not None:
        ended.append(signed.earlier)
    left = {
        n.name: n.runs.get(group, 0) - max((e.get(n.name, {}).get(group, 0) for e in ended), default=0)
        for n in names if not n.same_issue
    }
    return {name: runs for name, runs in left.items() if runs > 0}


# --- the record -----------------------------------------------------------------------


def issue_lock(issue: Issue) -> AbstractContextManager[None]:
    """Hold `deliveries.lock` in the issue's folder while a round starts or a
    delivery changes, so each round belongs to exactly one delivery."""
    return folder_lock(issue.folder)


@contextmanager
def folder_lock(folder: Path) -> Iterator[None]:
    """Hold `deliveries.lock` in `folder`, which counts an issue's rounds.

    A start takes its group's lock first and then this one. Nothing takes them
    in the other order, so two commands can't wait on each other. `fcntl.flock`
    for the reason `_spec_store._lock` gives.
    """
    # Imported here because `fcntl` is POSIX only.
    import fcntl

    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / "deliveries.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        # Closing the descriptor is what releases the lock.
        os.close(fd)


class _Broken(Exception):
    """A rule the record breaks."""


def _whole(value: object, least: int, what: str) -> int:
    # `True` is an int in Python, and a hand-edited file can hold one.
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        raise _Broken(f"{what} isn't a whole number of {least} or more")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise _Broken(f"{what} isn't text")
    return value


def _counts(value: object, what: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise _Broken(f"{what} isn't an object")
    return {g: _whole(n, 0, f"{what} for {g}") for g, n in value.items()}


def _named_counts(value: object, what: str) -> dict[str, dict[str, int]]:
    if not isinstance(value, dict):
        raise _Broken(f"{what} isn't an object")
    return {name: _counts(counts, f"{what} for {name}") for name, counts in value.items()}


def _parse_delivery(entry: object, number: int) -> Delivery:
    if not isinstance(entry, dict):
        raise _Broken(f"delivery {number} isn't an object")
    where = f"delivery {number}'s"
    if _whole(entry.get("number"), 1, f"{where} number") != number:
        raise _Broken(f"delivery {number} is numbered {entry['number']}")
    added = entry.get("added")
    if not isinstance(added, list) or not all(isinstance(a, dict) for a in added):
        raise _Broken(f"{where} added isn't a list of objects")
    opened_by_user = number > 1
    return Delivery(
        number,
        _text(entry.get("opened_at"), f"{where} opened_at"),
        _counts(entry.get("started"), f"{where} started"),
        _whole(entry.get("authorization"), 1, f"{where} authorization") if opened_by_user else None,
        _text(entry.get("branch"), f"{where} branch") if opened_by_user else None,
        _named_counts(entry.get("earlier", {}), f"{where} earlier"),
        tuple(
            Added(
                _whole(a.get("authorization"), 1, f"{where} added authorization"),
                _whole(a.get("rounds"), 1, f"{where} added rounds"),
                _text(a.get("at"), f"{where} added at"),
            )
            for a in added
        ),
    )


def _parse(text: str) -> tuple[Delivery, ...]:
    try:
        record = json.loads(text)
    except ValueError as e:
        raise _Broken("it isn't valid JSON") from e
    entries = record.get("deliveries") if isinstance(record, dict) else None
    if not isinstance(entries, list) or not entries:
        raise _Broken("it lists no deliveries")
    found = tuple(_parse_delivery(entry, n) for n, entry in enumerate(entries, start=1))
    numbers = [
        n for d in found
        for n in (*([d.authorization] if d.authorization else []), *(a.authorization for a in d.added))
    ]
    if any(later <= before for before, later in zip(numbers, numbers[1:])):
        raise _Broken("its authorization numbers don't count up")
    for before, after in zip(found, found[1:]):
        if any(after.started.get(g, 0) < n for g, n in before.started.items()):
            raise _Broken(f"delivery {after.number} starts below delivery {before.number}")
    return found


def _as_json(delivery: Delivery) -> dict[str, Any]:
    opened_by_user = (
        {
            "authorization": delivery.authorization,
            "branch": delivery.branch,
            "earlier": {name: dict(counts) for name, counts in delivery.earlier.items()},
        }
        if delivery.authorization is not None else {}
    )
    return {
        "number": delivery.number,
        "opened_at": delivery.opened_at,
        "started": dict(delivery.started),
        **opened_by_user,
        "added": [
            {"authorization": a.authorization, "rounds": a.rounds, "at": a.at}
            for a in delivery.added
        ],
    }


def _write(issue: Issue, deliveries: tuple[Delivery, ...]) -> None:
    issue.folder.mkdir(parents=True, exist_ok=True)
    record = {"deliveries": [_as_json(d) for d in deliveries]}
    write_atomic(issue.record, json.dumps(record, indent=2) + "\n")


def _authorized(issue: Issue) -> tuple[str, str] | None:
    """What shows that the user may have authorized rounds for `issue`, from
    every branch's event log, and the step that fixes it. None when nothing does.

    The search stays inside the project's state folder. The issue's own is below
    it, at `.issues/<key>` (`resolve_round_dir`), and a tracker's keys can hold a
    slash. An event with no `issue` is from a wfctl that also wrote the record
    first, so it can't show a loss.

    A log or an authorization it can't read counts too. Skipping one would start
    the issue again in delivery 1 without the rounds the user authorized. A
    damaged line counts only while it still reads `review-authorize` and names no
    other issue, since every new issue's first round reads these logs.
    """
    project = issue.folder.parents[len(Path(issue.key).parts)]
    unread = None
    for log in project.rglob("events.jsonl"):
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue  # Its worktree was removed during the search.
        except OSError as e:
            unread = f"wfctl can't read {log}: {e.strerror or e}", _REPAIR_LOG
            continue
        for line in text.splitlines():
            if '"review-authorize"' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                named = _LEGIBLE_ISSUE.search(line)
                if named is None or named[1] == issue.key:
                    unread = f"{log} has an authorization wfctl can't read", _REPAIR_LOG
                continue
            if not isinstance(event, dict) or event.get("event") != "review-authorize":
                continue
            if event.get("issue") == issue.key:
                return "the user authorized rounds in it", _RESTORE_RECORD
            if _LOST_BYTE in str(event.get("issue")):
                unread = f"{log} has an authorization wfctl can't read", _REPAIR_LOG
    return unread


def _rounds_naming_a_delivery(issue: Issue) -> int:
    """How many tally folders hold a `round.json` that names a delivery. A
    malformed one counts, since it may have named one.

    A file with a branch and no delivery comes from a shared `WFCTL_STATE_DIR`,
    which keeps no record, so it's no sign that one was lost.
    """
    def names_one(path: Path) -> bool:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return not isinstance(record, dict) or "delivery" in record or "branch" not in record

    return sum(
        1 for p in (issue.folder / "rounds").glob(f"*/*/{ROUND_FILE}")
        if p.parent.name.isdigit() and names_one(p)
    )


def read_deliveries(issue: Issue) -> tuple[Delivery, ...]:
    """Every delivery of `issue`, the open one last.

    With no record and no round that names a delivery, every round on the issue
    ran before deliveries existed, and they all belong to delivery 1.
    """
    from wfctl import _review

    cannot = f"can't count the rounds of {issue.name}:"
    try:
        found = _parse(issue.record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        named = _rounds_naming_a_delivery(issue)
        authorized = None if named else _authorized(issue)
        if issue.record.exists():
            # Another branch's first start or authorization wrote it since the read.
            return read_deliveries(issue)
        if named:
            rounds = "1 round names" if named == 1 else f"{named} rounds name"
            raise DeliveryError(
                f"{cannot} {issue.record} is missing, and {rounds} a delivery", _RESTORE_RECORD,
            ) from None
        if authorized:
            raise DeliveryError(
                f"{cannot} {issue.record} is missing, and {authorized[0]}", authorized[1],
            ) from None
        return (Delivery(1, _review.utc_now()),)
    except (OSError, UnicodeDecodeError) as e:
        raise DeliveryError(f"{cannot} can't read {issue.record}: {e}", _RESTORE_RECORD) from e
    except _Broken as e:
        raise DeliveryError(f"{cannot} can't read {issue.record}: {e}", _RESTORE_RECORD) from e
    for group, started in found[-1].started.items():
        tallied = _review.rounds_tallied(issue.folder, group)
        if tallied < started:
            folder = issue.folder / "rounds" / group
            raise DeliveryError(
                f"{cannot} {folder} holds {tallied} rounds, and delivery {found[-1].number} "
                f"started at {started}",
                f"Ask the user to restore the missing folders in {folder}",
            )
    return found


def open_first(issue: Issue) -> Delivery:
    """The open delivery, after writing the record when the issue has none.

    The caller holds the issue's lock and writes its round next, so no round
    names a delivery the record doesn't hold.
    """
    deliveries = read_deliveries(issue)
    if not issue.record.exists():
        _write(issue, deliveries)
    return deliveries[-1]


def check_number(issue: Issue, deliveries: Sequence[Delivery], number: int, *, opens: bool) -> None:
    """Refuse an authorization for a delivery other than the one it can apply
    to: the next one when it opens a delivery, else the open one.

    The user named the number, so a different one means they read a state that
    no longer holds.
    """
    last = deliveries[-1].number
    if opens and number != last + 1:
        raise DeliveryError(f"delivery {last} of {issue.name} is open, so the next one is {last + 1}")
    if not opens and number != last:
        raise DeliveryError(
            f"delivery {last} of {issue.name} is open, so rounds can't go to delivery {number}"
        )


def _next_authorization(deliveries: Sequence[Delivery]) -> int:
    return max(d.last_authorization for d in deliveries) + 1


def _note(repo_root: Path, issue: Issue, delivery: Delivery) -> None:
    """Write the authorization just given to `delivery` on HEAD's note.

    It writes the local note before the rounds are saved, so this clone's notes
    never miss an authorization the state folder holds. Origin gets the note
    only once it's sent, and a failed send leaves the authorization in effect
    here until `wfctl store reviews` sends it. No wfctl check reads these lines
    since the agent's sign-off was removed. They keep each issue's delivery
    history on origin for a later check that counts rounds
    (`delivery-rounds-limit-agent-sign-off`).
    """
    from wfctl import _review, _review_notes

    line = _review_notes.authorization_lines(issue.key, delivery, None)[-1]
    try:
        _review_notes.record(repo_root, _review.head_commit(repo_root), line)
    except _review.ReviewError as e:
        cause = " ".join(str(e).split())
        raise DeliveryError(
            f"couldn't write the review note: {cause}. Nothing was authorized",
            "Run the command again once that's fixed",
        ) from e


def add_rounds(
    repo_root: Path, branch: str, number: int, rounds: int, reason: str = "", approved: str = "",
) -> tuple[Delivery, dict[str, int]]:
    """Add `rounds` to the open delivery `number`. Returns it with each group's
    count at that moment, which the event log keeps for a restore."""
    from wfctl import _review

    issue = issue_of(repo_root, branch)
    if issue is None:
        raise ValueError(f"{branch!r} has no deliveries")
    agent_dir = core.resolve_agent_dir(repo_root, branch)
    with issue_lock(issue):
        deliveries = read_deliveries(issue)
        check_number(issue, deliveries, number, opens=False)
        added = Added(_next_authorization(deliveries), rounds, _review.utc_now())
        extended = replace(deliveries[-1], added=(*deliveries[-1].added, added))
        counts = _review.round_counts(agent_dir, issue.folder)
        # The log goes first, since a record with no event is rounds nobody can
        # explain, while a repeated event only repeats its number. The record
        # has to exist before it, or a failed write would read as a lost record.
        # The rounds go last, for the reason `_note` gives.
        open_first(issue)
        core.append_event(
            agent_dir, "review-authorize", issue=issue.key, authorization=added.authorization,
            delivery=number, added=rounds, counts=counts, reason=reason, approved=approved, branch=branch,
        )
        _note(repo_root, issue, extended)
        _write(issue, (*deliveries[:-1], extended))
        return extended, counts


def open_delivery(
    repo_root: Path, branch: str, number: int, reason: str = "", approved: str = "",
) -> Delivery:
    """Open delivery `number` of the issue `branch` names, starting at each
    group's count now, and ending the rounds it ran under earlier names.

    The tally is brought up to those counts first. A branch reviewed before the
    tally existed has more runs than the tally shows, and the next start would
    read the difference as lost tally folders.
    """
    from wfctl import _review

    issue = issue_of(repo_root, branch)
    if issue is None:
        raise ValueError(f"{branch!r} has no deliveries")
    agent_dir = core.resolve_agent_dir(repo_root, branch)
    names = earlier_name_runs(repo_root, branch)
    with issue_lock(issue):
        deliveries = read_deliveries(issue)
        check_number(issue, deliveries, number, opens=True)
        counts = _review.bring_tally_to_counts(agent_dir, issue.folder)
        opened = Delivery(
            number, _review.utc_now(), counts,
            authorization=_next_authorization(deliveries), branch=branch,
            earlier=runs_by_name(names),
        )
        open_first(issue)  # for the reason `add_rounds` gives
        core.append_event(
            agent_dir, "review-authorize", issue=issue.key, authorization=opened.authorization,
            delivery=number, added=0, counts=dict(opened.started), earlier=dict(opened.earlier),
            reason=reason, approved=approved, branch=branch,
        )
        _note(repo_root, issue, opened)
        _write(issue, (*deliveries, opened))
    return opened


# --- which branch ran a delivery's rounds ---------------------------------------------


def _round_branch(folder: Path) -> str | None:
    """The branch a round names, "" when its file names none, or None when there
    is no file, as in every round an older wfctl counted."""
    try:
        record = json.loads((folder / ROUND_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""
    branch = record.get("branch") if isinstance(record, dict) else None
    return branch if isinstance(branch, str) else ""


def rounds_on_branch(
    repo_root: Path, issue: Issue, group: str, branch: str, names: Sequence[EarlierName],
    stands: Standing,
) -> tuple[int, int, int]:
    """How many of the rounds `stands` counts ran on `branch`, under this name
    or an earlier one, how many of those are matched to an older run, and how
    many of the rounds name no branch.

    A round an older wfctl counted names no branch, so the branch's own runs
    from then stand in for those rounds, and never for more than there are. Some
    of those runs can be from before the rounds `stands` counts, so with any
    match the first number is the most this branch can have run. Only runs
    stored under this issue's names can stand in, since `stands.earlier` already
    counts the others.
    """

    own = {branch, *(n.name for n in names)}
    ran_by = [
        _round_branch(issue.folder / "rounds" / group / f"{n:03d}")
        for n in range(stands.start + 1, stands.count + 1)
    ]
    unnamed = 0
    for name in (branch, *(n.name for n in names if n.same_issue)):
        unnamed += runs_naming_no_delivery(
            core.resolve_agent_dir(repo_root, name, create=False), group,
        )
    nameless = ran_by.count(None)
    matched = min(unnamed, nameless)
    here = sum(1 for b in ran_by if b in own) + matched + sum(stands.earlier.values())
    return here, matched, nameless


def branch_with_older_runs(
    repo_root: Path, group: str, branch: str, own: Sequence[str],
) -> str | None:
    """Another branch for `branch`'s issue with a run of `group` from an older
    wfctl, or None. `own` is the branch's earlier names.

    An older run has no `delivery.json`. Before the tally existed, nothing counted
    these runs for the issue, so the run folders are the only sign of them. A
    branch's folder path is its full name, slashes included, so the issue is read
    from that path the way `issue_of` reads it from the name.
    """
    from wfctl import tracker

    pattern = tracker.load_key_pattern(repo_root)
    key = core.extract_issue_key(branch, pattern)
    root = core.project_state_dir(repo_root)
    for folder in folders_with_reviews(root):
        name = folder.relative_to(root).as_posix()
        if name in (branch, *own) or core.extract_issue_key(name, pattern) != key:
            continue
        if any(
            not delivery_file_path(folder, group, n).exists() for n in run_numbers(folder, group)
        ):
            return name
    return None


# --- what a round and a run name ----------------------------------------------------


def name_round(folder: Path, delivery: Delivery | None, branch: str) -> None:
    """Say which branch ran the round in `folder`, and its delivery when the
    issue keeps one. A shared `WFCTL_STATE_DIR` keeps none."""
    record: dict[str, object] = {"branch": branch, "run_names_round": True}
    if delivery is not None:
        record["delivery"] = delivery.number
    write_atomic(folder / ROUND_FILE, json.dumps(record) + "\n")


def rounds_owned(tally: Path, branch: str) -> dict[int, bool]:
    """Each round in `tally` that `branch` ran, and whether its run would name
    the round's number.

    A round file that can't be read counts for every name asked about, so a
    damaged one never gives a round back. A round with no file names nobody, as
    in the ones an older wfctl counted in a shared folder.
    """
    if not tally.is_dir():
        return {}
    owned: dict[int, bool] = {}
    for p in tally.iterdir():
        if not p.name.isdigit():
            continue
        try:
            record = json.loads((p / ROUND_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict) or not isinstance(record.get("branch"), str):
            owned[int(p.name)] = False
        elif record["branch"] == branch:
            owned[int(p.name)] = record.get("run_names_round") is True
    return owned


def name_run(path: Path, issue: Issue, delivery: Delivery) -> None:
    record = {"issue": issue.key, "delivery": delivery.number}
    write_atomic(path, json.dumps(record) + "\n")


def read_run(path: Path) -> tuple[str, int] | None:
    """The issue and delivery a run belongs to, or None when it names neither, as
    one started by an older wfctl does."""
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise _Broken("it isn't an object")
        return _text(record.get("issue"), "issue"), _whole(record.get("delivery"), 1, "delivery")
    except (OSError, ValueError, _Broken) as e:
        raise DeliveryError(f"can't read {path}") from e


# --- where a group stands -----------------------------------------------------------


def standing(
    group: str, count: int, cap: int, *, delivery: Delivery | None, signed: SignOff | None,
    earlier: Mapping[str, int] | None = None,
) -> Standing:
    """Where `group` stands after `count` rounds. `delivery` is the open one, or
    None for a branch with no deliveries, which counts every round it started.
    `earlier` is what `runs_still_counted` returns.

    A sign-off count above `count` is ignored. No path in wfctl writes one, since
    both only grow, and read as written it would give the group a window the cap
    never closes.

    A cap of 0 stays 0 whatever was added, since it means no review runs.
    """
    opened_at = delivery.started.get(group, 0) if delivery else 0
    signed_at = (signed.rounds or {}).get(group, 0) if signed else 0
    start = max(opened_at, signed_at if signed_at <= count else 0)
    ended = signed.authorization if signed else 0
    added = sum(a.rounds for a in delivery.added if a.authorization > ended) if delivery else 0
    earlier = earlier or {}
    used = count - start + sum(earlier.values())
    return Standing(count, start, used, cap + added if cap else 0, earlier)
