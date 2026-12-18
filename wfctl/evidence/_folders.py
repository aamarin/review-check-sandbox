"""Every path under `reviews/`, and the one value that finds a review run's
files (`1175-review-folders-value`).

    reviews/sign-off.json                  the person's sign-off
    reviews/first-sign-off.json            a sign-off of the first group alone
    reviews/agent-sign-off.json            auto-approve's sign-off
    reviews/<group>/last-reviewed.json     the group's last reviewed commit
    reviews/<group>/start.lock             held while a run is numbered
    reviews/<group>/runs/<NNN>/run.json    a run's expected reviewers and commits
    reviews/<group>/runs/<NNN>/delivery.json  the issue and delivery the run is in
    reviews/<group>/runs/<NNN>/<id>.md     one report per reviewer, and the files
                                           wfctl builds from the reports

No other module joins or globs a path here, and a test fails when one does. A
reader that built a report's path itself would look in one folder, miss a report
in the other, and say "no report" for a review that finished.
"""
from __future__ import annotations

import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from wfctl import core

RUN_FILE = "run.json"
# Names the run's issue and delivery. A run an older wfctl started has none.
DELIVERY_FILE = "delivery.json"
FINDINGS_FILE = "findings.json"
# The branch's security findings the project wouldn't let wfctl file.
HELD_FOLDER = "held-findings"

# The bundle of commits a worktree removal kept, and its lock (`_kept_heads`).
KEPT_HEADS_FOLDER = "kept-review-heads"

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
    (`review-reports-stay-local`). `repo` is the checkout that writes
    there. Without it, a write leaves no mark, and the store sends nothing
    from a folder that has none.
    """

    state: Path
    private: Path
    repo: Path | None = None

    def run_dir(self, group: str, number: int) -> Path:
        """The folder in the state dir that holds the run's `run.json`."""
        return runs_dir(self.state, group) / f"{number:03d}"

    def run_file(self, group: str, number: int) -> Path:
        return run_file_path(self.state, group, number)

    def delivery_file(self, group: str, number: int) -> Path:
        return delivery_file_path(self.state, group, number)

    def report_dir(self, group: str, number: int) -> Path:
        """The folder the run's new reports are written to."""
        return runs_dir(self.private, group) / f"{number:03d}"

    def new_file(self, group: str, number: int, name: str) -> Path:
        """Where a report, or a file built from one, is written."""
        return self.report_dir(group, number) / name

    def open_runs(self, group: str) -> None:
        """Create the folder `group`'s private runs go in. `PrivateFolderRefused`
        when a repository could commit a report written there."""
        self._open(runs_dir(self.private, group))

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
        if self.repo is None:
            return
        # The store can't tell which part of a name like `a/reviews/b` is the
        # branch's, so it looks for a mark in each folder the path could name.
        root = core.private_root()
        inside = folder.relative_to(root).as_posix()
        for at in branch_folders_of(f"{inside}/x"):
            marked = root / at
            core.record_checkout(self.repo, marked, has_reports=self._has_reports(marked))

    def _has_reports(self, private: Path) -> bool:
        """Whether the branch whose folder is `private` has reports. Another
        branch's folder can be inside this one, and a commit bundle isn't a
        report."""
        root = core.private_root()
        ours = private.relative_to(root).as_posix()
        found = (
            path.relative_to(root).as_posix()
            for top in (reviews_dir(private), private / HELD_FOLDER)
            for path in top.rglob("*") if path.is_file()
        )
        return any(is_private_report(path) and branch_folder_of(path) == ours for path in found)

    def next_number(self, group: str) -> int:
        """The number after the highest one either folder holds.

        The state dir can be deleted while the reports stay, and a run that
        took an earlier number would find that run's reports and complete with
        no reviewer having written one.
        """
        taken = [
            int(p.name) for base in (self.state, self.private)
            for p in runs_dir(base, group).glob("[0-9][0-9][0-9]*") if p.name.isdigit()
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
    r"|[^/]+/runs/[0-9]+/(?:run|delivery)\.json"
)


def _review_parts(path: str, first: int) -> tuple[list[str], list[int]]:
    """The parts of `path`, and where each `reviews` or `held-findings` folder
    is, from the part at `first` on. The case is ignored, since a disk that
    ignores it can give back either one."""
    parts = path.split("/")
    return parts, [
        i for i in range(first, len(parts) - 1)
        if parts[i].casefold() in ("reviews", HELD_FOLDER)
    ]


def is_sensitive(path: str) -> bool:
    """Whether the file at `path` can hold what a review found.

    Only the path decides. What's on disk can change after a report is
    committed, and an answer read from there once let reports be pushed.

    Every folder in the path counts, the first included. A `WFCTL_STATE_DIR`
    can put `reviews/` at any depth, so a rule that took the first two folders
    for a project and a branch missed the reports there. As a result, the state
    of a project or branch called `reviews` stays, and so does a saved
    `src/reviews/`. The store lists those files, since a file that stays can
    still be sent and a pushed report can't be taken back.

    It lists what's safe rather than what isn't, so a file nobody thought of,
    such as a reviewer's probe script, stays on the machine too."""
    parts, found = _review_parts(path, 0)
    if not found:
        return False
    at = found[0]
    return (parts[at].casefold() == HELD_FOLDER
            or _NOT_SENSITIVE.fullmatch("/".join(parts[at + 1:])) is None)


def branch_folders_of(path: str) -> list[str]:
    """Each folder that can be the branch's, for a file in the private folder,
    the deepest first.

    A branch's name and a reviewer's copy of the source can both hold a
    `reviews` folder, so the path alone can name more than one. The right one is
    always among them."""
    parts, found = _review_parts(path, 2)
    return ["/".join(parts[:i]) for i in reversed(found)]


def branch_folder_of(path: str) -> str | None:
    """The deepest of `branch_folders_of`, or None if the file isn't under a
    review folder. Branch `a/b`'s folder is inside branch `a`'s, so the deepest
    keeps one branch's reports apart from the other's."""
    return next(iter(branch_folders_of(path)), None)


def is_private_report(path: str) -> bool:
    """Whether a file in the private folder is a report or a held finding. On a
    branch called `a/reviews/b`, the checkouts' marks and the kept commits are
    under `reviews` too. The private folder always starts with a project and a
    branch, so a file with no review folder after those belongs to no review."""
    parts = path.split("/")
    return (core.MARKS_FOLDER not in parts and parts[-2:-1] != [KEPT_HEADS_FOLDER]
            and branch_folder_of(path) is not None and is_sensitive(path))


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
    return sorted(p.name for p in groups.iterdir() if runs_dir(state, p.name).is_dir())


def runs_dir(base: Path, group: str) -> Path:
    """The folder that holds one folder per run of `group`."""
    return group_dir(base, group) / "runs"


def run_numbers(state: Path, group: str) -> list[int]:
    """The numbers of `group`'s runs, lowest first.

    A folder with no `run.json` is a start that was interrupted, or one still
    writing, and isn't a run. `latest_run` and `runs_started` share this rule,
    so the count and the next run number can't disagree about how many runs
    there have been.
    """
    runs = runs_dir(state, group)
    if not runs.is_dir():
        return []
    return sorted(
        int(p.name) for p in runs.glob("[0-9][0-9][0-9]*")
        if p.name.isdigit() and (p / RUN_FILE).is_file()
    )


def readable_runs(state: Path) -> tuple[list[tuple[str, int]], int]:
    """Every run wfctl can open, sorted, and how many folders it couldn't.

    For a worktree removal, which has to save what it can, since nobody runs it
    again. `groups_run` and `run_numbers` raise on the first folder another
    account owns, which is right where a run left out would give a wrong round
    count. A closed folder counts once, however many runs are in it.
    """
    runs: list[tuple[str, int]] = []
    closed = 0

    def names(folder: Path) -> list[str]:
        nonlocal closed
        try:
            return sorted(p.name for p in folder.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError:
            closed += 1
            return []

    for group in names(reviews_dir(state)):
        for number in names(runs_dir(state, group)):
            # `isdigit` alone also accepts `²²²`, which `int` refuses.
            if not (number.isascii() and number.isdigit()) or len(number) < 3:
                continue
            try:
                # `is_file` hides a closed folder on Python 3.14.
                mode = run_file_path(state, group, int(number)).stat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                closed += 1
                continue
            if stat.S_ISREG(mode):
                runs.append((group, int(number)))
    return runs, closed


def run_file_path(state: Path, group: str, number: int) -> Path:
    return runs_dir(state, group) / f"{number:03d}" / RUN_FILE


def delivery_file_path(state: Path, group: str, number: int) -> Path:
    return runs_dir(state, group) / f"{number:03d}" / DELIVERY_FILE


def runs_naming_no_delivery(state: Path, group: str) -> int:
    """How many of `group`'s run folders have no `delivery.json`. An interrupted
    start counts, since it used a round too."""
    runs = runs_dir(state, group)
    if not runs.is_dir():
        return 0
    return sum(
        1 for p in runs.iterdir() if p.name.isdigit() and not (p / DELIVERY_FILE).exists()
    )


def folders_with_reviews(project: Path) -> list[Path]:
    """Every branch folder under `project` that holds a `reviews` folder, sorted."""
    return sorted(p.parent for p in project.rglob("reviews"))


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
