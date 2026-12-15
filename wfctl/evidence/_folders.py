"""Every path under `reviews/`, and the one value that finds a review run's
files (`1175-review-folders-value`).

    reviews/sign-off.json                  the person's sign-off
    reviews/first-sign-off.json            a sign-off of the first group alone
    reviews/agent-sign-off.json            auto-approve's sign-off
    reviews/<group>/last-reviewed.json     the group's last reviewed commit
    reviews/<group>/start.lock             held while a run is numbered
    reviews/<group>/runs/<NNN>/run.json    a run's expected reviewers and commits
    reviews/<group>/runs/<NNN>/<id>.md     one report per reviewer, and the files
                                           wfctl builds from the reports

No other module joins or globs a path here, and a test fails when one does. A
reader that built a report's path itself would look in one folder, miss a report
in the other, and say "no report" for a review that finished.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from wfctl import core

RUN_FILE = "run.json"
FINDINGS_FILE = "findings.json"
# The branch's security findings the project wouldn't let wfctl file.
HELD_FOLDER = "held-findings"
# wfctl's log of a branch's steps, which every branch's state dir has.
_EVENTS_FILE = "events.jsonl"

# How long git may take to say whether a repository ignores the private folder.
_IGNORE_CHECK_TIMEOUT = 10


def report_name(reviewer: str) -> str:
    """The file a reviewer's report is saved as."""
    return f"{reviewer}.md"


def kept_report_name(reviewer: str) -> str:
    """The copy of a report kept before its format is corrected."""
    return f"{reviewer}.before-format.md"


@dataclass(frozen=True)
class ReviewFolders:
    """Where one branch's review files are.

    `state` is the branch's state dir, which holds `run.json` and the files that
    hold only commits and counts. `private` holds the reports and every file
    built from one, outside any repository that could push them
    (`review-report-single-destination`). `repo` is the checkout that writes
    there. Without it, a write records no checkout, and the store sends nothing
    from a folder that names none.
    """

    state: Path
    private: Path
    repo: Path | None = None

    def run_dir(self, group: str, number: int) -> Path:
        """The folder in the state dir that holds the run's `run.json`."""
        return _runs(self.state, group) / f"{number:03d}"

    def run_file(self, group: str, number: int) -> Path:
        return run_file_path(self.state, group, number)

    def report_dir(self, group: str, number: int) -> Path:
        """The folder the run's new reports are written to."""
        return _runs(self.private, group) / f"{number:03d}"

    def new_file(self, group: str, number: int, name: str) -> Path:
        """Where a report, or a file built from one, is written."""
        return self.report_dir(group, number) / name

    def open_runs(self, group: str) -> None:
        """Create the folder `group`'s private runs go in. `PrivateFolderRefused`
        when a repository could commit a report written there."""
        self._open(_runs(self.private, group))

    def open_reports(self, group: str, number: int) -> None:
        """Create the folder the run's reports go in, or refuse as `open_runs`
        does. Every writer calls it first, and no reader does, since the
        worktree guard reads the last run in repositories that never ran one."""
        self._open(self.report_dir(group, number))

    def new_held_file(self) -> Path:
        """Where the next held finding goes, once its folder is open. Refuses
        as `open_runs` does.

        The number is this machine's next one, and two machines on one branch
        can both reach it. The store never replaces a file the state repository
        has, so the random part keeps it from dropping the second machine's
        finding.
        """
        folder = self.private / HELD_FOLDER
        self._open(folder)
        numbers = [p.name.split("-", 1)[0] for p in folder.iterdir()]
        number = max((int(n) for n in numbers if n.isdigit()), default=0) + 1
        return folder / f"{number:03d}-{secrets.token_hex(3)}.md"

    def _open(self, folder: Path) -> None:
        core.open_private_folder(folder, self.state, _IGNORE_CHECK_TIMEOUT)
        if self.repo is not None:
            core.record_checkout(self.repo, self.private, has_reports=self._has_reports())

    def _has_reports(self) -> bool:
        """Whether this branch has private reports. Another branch's folder can
        be inside this one, and a commit bundle isn't a report."""
        root = core.private_root()
        ours = self.private.relative_to(root).as_posix()
        return any(
            branch_folder_of(path.relative_to(root).as_posix()) == ours
            for top in (reviews_dir(self.private), self.private / HELD_FOLDER)
            for path in top.rglob("*") if path.is_file()
        )

    def next_number(self, group: str) -> int:
        """The number after the highest one either folder holds.

        The state dir can be deleted while the reports stay, and a run that
        took an earlier number would find that run's reports and complete with
        no reviewer having written one.
        """
        taken = [
            int(p.name) for base in (self.state, self.private)
            for p in _runs(base, group).glob("[0-9][0-9][0-9]*") if p.name.isdigit()
        ]
        return max(taken, default=0) + 1

    def find(self, group: str, number: int, name: str) -> Path | None:
        """The run's file called `name`, or None when neither folder has one.

        The private folder first. A run from before the reports moved keeps its
        own in the state dir, and a file rewritten since then is newer in the
        private one.
        """
        for folder in (self.report_dir(group, number), self.run_dir(group, number)):
            path = folder / name
            if path.is_file():
                return path
        return None

    def recorded_runs(self) -> list[tuple[str, int]]:
        """The group and number of every run with a `run.json`, sorted."""
        return [(g, n) for g in groups_run(self.state) for n in run_numbers(self.state, g)]


# What may sync from a `reviews/` folder: commits, counts, and locks. Matched
# against the rest of the path, so `runs/s1-scratch/run.json`, a file a reviewer
# left, isn't taken for a run's record.
_NOT_SENSITIVE = re.compile(
    r"(?:agent-|first-)?sign-off\.json"
    r"|[^/]+/(?:last-reviewed\.json|start\.lock)"
    r"|[^/]+/runs/[0-9]+/run\.json"
)


# A run's folder, or the held findings, inside a copy of a worktree's files.
_IN_SAVED_WORK = re.compile(rf"(?:.*/)?(?:reviews/[^/]+/runs/[0-9]+|{HELD_FOLDER})/.*", re.DOTALL)


def _review_folder_at(parts: list[str], root: Path | None) -> int | None:
    """Where in a path the branch's review folder is.

    Under `root`, a project and a branch come before it, and any part of those
    names can be `reviews`. Git gives every branch at least one part, so the
    first two are never the review folder."""
    at = 2 if root else 0
    while at < len(parts) - 1:
        if parts[at] in ("reviews", HELD_FOLDER):
            end = _branch_end(parts, at, root) if root else None
            if end is None:
                return at
            at = end
        else:
            at += 1
    return None


def _branch_end(parts: list[str], at: int, root: Path) -> int | None:
    """Where the branch's name ends, if `parts[at]` is in the name, or None if
    it's a review folder.

    Every branch's state dir has an `events.jsonl`. A reviewer's probe can leave
    one in a review folder too, so a folder that belongs to a branch above it,
    or that holds a run, is a review folder whatever is in it."""
    above = root.joinpath(*parts[:at])
    if (above / _EVENTS_FILE).exists() or any((above / parts[at]).glob("*/runs")):
        return None
    if "runs" in parts[at + 2:at + 3]:
        return None
    return next(
        (end for end in range(at + 1, len(parts))
         if root.joinpath(*parts[:end], _EVENTS_FILE).is_file()),
        None,
    )


def is_sensitive(path: str, root: Path | None = None) -> bool:
    """Whether the file at `path`, relative to any folder above `reviews/`, can
    hold what a review found. With `root`, the path is relative to it, and
    starts with a project and then a branch.

    It lists what's safe rather than what isn't, so a file nobody thought of,
    such as a reviewer's probe script, stays on the machine. If nothing on disk
    shows that `a/reviews/b` is a branch, its files stay too, and the store
    lists them.

    The files a worktree's removal saves are the user's own, and a folder
    called `reviews` among them is usually source code. The removal deletes the
    original, so leaving one out could lose it. A branch can be called
    `feat/unsaved` too, so `_holds_saved_work` looks for proof on disk.
    """
    parts = path.split("/")
    first = 2 if root else 0
    if _is_finding_by_shape(parts, first):
        return True
    at = _review_folder_at(parts, root)
    if at is None:
        return False
    saved = next((i for i in range(first, at) if _holds_saved_work(parts, i, at, root)), None)
    if saved is not None:
        return _IN_SAVED_WORK.fullmatch("/".join(parts[saved + 1:])) is not None
    if HELD_FOLDER in parts[at:-1]:
        return True
    return _NOT_SENSITIVE.fullmatch("/".join(parts[at + 1:])) is None


def _is_finding_by_shape(parts: list[str], first: int) -> bool:
    """Whether the path alone shows a file in a numbered run's folder or a held
    finding. Asked before anything on disk, since a reviewer's probe can leave
    an `events.jsonl` beside a report."""
    if parts[-2:-1] == [HELD_FOLDER] and len(parts) - 2 >= first:
        return True
    return any(
        parts[i] == "reviews" and parts[i + 2] == "runs" and re.fullmatch("[0-9]+", parts[i + 3])
        and not _NOT_SENSITIVE.fullmatch("/".join(parts[i + 1:]))
        for i in range(first, len(parts) - 4)
    )


def _holds_saved_work(parts: list[str], i: int, at: int, root: Path | None) -> bool:
    """Whether `parts[i]` is a folder that a worktree's removal saved files in,
    rather than part of a branch's name.

    A removal saves them beside the branch's `events.jsonl`. A branch called
    `feat/unsaved` or `feat/unsaved/x` has its own, at or below that folder.
    With neither on disk it can't be told, and the files stay, since a pushed
    report can't be taken back."""
    name = parts[i]
    if name not in (core.SAVED_WORK_DIR, core.SAVED_WORK_STAGING_DIR) and not core.is_moved_save(name):
        return False
    if root is None:
        return True

    def has_events(end: int) -> bool:
        return root.joinpath(*parts[:end], _EVENTS_FILE).is_file()

    return has_events(i) and not any(has_events(end) for end in range(i + 1, at + 1))


def branch_folder_of(path: str) -> str | None:
    """The branch folder that a file in the private folder belongs to, as part
    of the same path, or None if it isn't under a review folder.

    It's the folder above the last `reviews` or `held-findings`. Branch `a/b`'s
    folder is inside branch `a`'s, so going by the files on disk let one
    branch's reports be judged by who wrote to the other. The path alone can
    still name a folder too deep, such as a clone a reviewer left in a run's
    folder. Nothing lists a checkout there, so its files stay."""
    parts = path.split("/")
    at = _last_review_folder(parts)
    return None if at is None else "/".join(parts[:at])


def is_private_report(path: str) -> bool:
    """Whether a file in the private folder is a report or a held finding. The
    folder also holds files that never sync, such as the list of checkouts."""
    parts = path.split("/")
    at = _last_review_folder(parts)
    if at is None or parts[-1] == core.CHECKOUTS_FILE:
        return False
    return _NOT_SENSITIVE.fullmatch("/".join(parts[at + 1:])) is None


def _last_review_folder(parts: list[str]) -> int | None:
    """The first two parts are a project and the start of a branch's name."""
    return next(
        (i for i in range(len(parts) - 2, 1, -1) if parts[i] in ("reviews", HELD_FOLDER)), None,
    )


def run_record_of(path: str) -> str | None:
    """The path of the `run.json` for the run `path` is in, or None when it
    isn't in a numbered run's folder."""
    found = re.match(r"(?:.*?/)??reviews/[^/]+/runs/[0-9]+/", path)
    return f"{found.group()}{RUN_FILE}" if found else None


def review_folders(
    repo_root: Path, branch: str, state: Path, timeout: float | None = None,
) -> ReviewFolders:
    """`branch`'s review folders, given the state dir the caller resolved.
    Creates nothing."""
    return ReviewFolders(state, core.private_dir(repo_root, branch, timeout), repo_root)


def reviews_dir(state: Path) -> Path:
    return state / "reviews"


def group_dir(state: Path, group: str) -> Path:
    return reviews_dir(state) / group


def groups_run(state: Path) -> list[str]:
    """Every group with a runs folder, sorted."""
    groups = reviews_dir(state)
    if not groups.is_dir():
        return []
    return sorted(p.name for p in groups.iterdir() if _runs(state, p.name).is_dir())


def _runs(base: Path, group: str) -> Path:
    return group_dir(base, group) / "runs"


def run_numbers(state: Path, group: str) -> list[int]:
    """The numbers of `group`'s runs, lowest first.

    A folder with no `run.json` is a start that was interrupted, or one still
    writing, and isn't a run. `latest_run` and `runs_started` share this rule,
    so the count and the next run number can't disagree about how many runs
    there have been.
    """
    runs = _runs(state, group)
    if not runs.is_dir():
        return []
    return sorted(
        int(p.name) for p in runs.glob("[0-9][0-9][0-9]*")
        if p.name.isdigit() and (p / RUN_FILE).is_file()
    )


def run_file_path(state: Path, group: str, number: int) -> Path:
    return _runs(state, group) / f"{number:03d}" / RUN_FILE


def last_reviewed_path(state: Path, group: str) -> Path:
    return group_dir(state, group) / "last-reviewed.json"


def start_lock_path(state: Path, group: str) -> Path:
    return group_dir(state, group) / "start.lock"


def sign_off_path(state: Path) -> Path:
    return reviews_dir(state) / "sign-off.json"


def first_sign_off_path(state: Path) -> Path:
    return reviews_dir(state) / "first-sign-off.json"


def agent_sign_off_path(state: Path) -> Path:
    return reviews_dir(state) / "agent-sign-off.json"
