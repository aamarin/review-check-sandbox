"""Which review reports the state store sends, and the commit that holds them.

The reports are in the private folder, outside the state repository
(`review-report-single-destination`). The store builds the commit beside the
branch and moves the branch only after the push works, so a push that fails
leaves no report in a commit another project's store could send
(`1175-reports-join-after-push`).
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from wfctl import _review, core
from wfctl.evidence import branch_folder_of, branch_folders_of, is_private_report, run_record_of
from ._protected import is_bundle
from ._release import Lookup, refusal

if TYPE_CHECKING:
    from ._state_store import Run

STAYED = "review reports stayed on this machine: "

# How long git may take to read the setting.
_LOCAL_TIMEOUT = 15


class Report(NamedTuple):
    """A private file, and its path in the state repository."""

    path: str
    file: Path


class ReportSync:
    """One store's reports: the ones it can send, and what it says about them.

    `warned` is set when the user asked for sync and some reports stayed, which
    makes the command exit 1."""

    def __init__(self, run: Run, repo_root: Path | None, lookup: Lookup) -> None:
        self._run = run
        self._repo_root = repo_root
        self._lookup = lookup
        self._differ = 0
        self._waiting = 0
        self._lines: list[str] = []
        self.pending: list[Report] = []
        self.warned = False
        # With `GIT_DIR` or a variable like it set, git answers for another
        # repository, whose trunk may allow what this project's doesn't.
        self._elsewhere = core.inherited_git_location()
        known = repo_root is not None and self._elsewhere is None
        self.project = core.project_name(repo_root) if repo_root and known else None
        self.setting = (
            _review.trunk_allows(repo_root, _review.SYNC_FINDINGS, _LOCAL_TIMEOUT)
            if repo_root and known else _review.TrunkAnswer("off")
        )

    @property
    def lines(self) -> list[str]:
        """What to print after the store's usual line."""
        lines = list(self._lines)
        if self._waiting:
            said = (
                "1 review report is waiting for its" if self._waiting == 1
                else f"{self._waiting} review reports are waiting for their"
            )
            lines.append(f"ℹ {said} run to finish")
        if self._differ:
            said = (
                "1 review report differs from the version" if self._differ == 1
                else f"{self._differ} review reports differ from the versions"
            )
            lines.append(f"ℹ {said} in the state repository")
        return lines

    def stay(self, reason: str, *more: str) -> None:
        """Keep every report that was going to be sent, and say why."""
        kept, self.pending = self.pending, []
        self._warn(reason, kept, *more)

    def _say(self, mark: str, reason: str, kept: list[Report]) -> None:
        """One line for the reason, and one that counts the reports and names
        one of them."""
        self._lines.append(f"{mark} {STAYED}{reason}")
        if kept:
            files = "1 file" if len(kept) == 1 else f"{len(kept)} files"
            self._lines.append(f"  {files}, such as {min(r.path for r in kept)}")

    def _warn(self, reason: str, kept: list[Report], *more: str) -> None:
        self._say("⚠", reason, kept)
        self._lines += more
        self.warned = True

    def sent(self, commit: str) -> None:
        n = len(self.pending)
        self._lines.append(
            f"✓ pushed {n} review report{'' if n == 1 else 's'} to {self._run.upstream} "
            f"({self._run.short(commit)})"
        )

    def refusal(self, push: tuple[str, ...], called: str) -> str | None:
        """Why the reports can't go to these addresses, asked again on every
        call, since the setting and GitHub's answer can change in between."""
        assert self._repo_root is not None
        return refusal(self._repo_root, push, called, self._lookup, _LOCAL_TIMEOUT)

    def find(self, commit: str) -> None:
        """List the reports to send on top of `commit`, "" for a branch with no
        commit yet."""
        self.pending, self._lines, self.warned = [], [], False
        self._differ = self._waiting = 0
        if self._repo_root is not None and self._elsewhere is not None:
            everyones = _private_reports()
            if everyones:
                self._say("ℹ", f"{self._elsewhere} is set, so wfctl can't tell which project "
                          "this is", everyones)
            return
        if self.project is None or self.setting.state == "off":
            return
        reports = _private_reports(self.project)
        if not reports:
            return
        if self._run.names_projects:
            new = self._new(reports, commit)
            if isinstance(new, subprocess.CompletedProcess):
                self._warn(f"git couldn't read the state repository ({self._run.reason(new)})",
                           reports)
                return
            reports = new
        if not self.setting.allowed:
            if reports:
                self._say("ℹ", str(self.setting.reason), reports)
            self._differ = self._waiting = 0
        elif self._run.names_projects:
            self.pending = self._own(reports)
        elif os.environ.get(core.STATE_DIR_OVERRIDE):
            self._warn(f"{core.STATE_DIR_OVERRIDE} is set, so wfctl can't tell which project they "
                       "belong to", reports)
        else:
            self._warn("the state repository holds one branch's files, so wfctl can't tell which "
                       "project they belong to", reports)

    def _new(
        self, reports: list[Report], commit: str,
    ) -> list[Report] | subprocess.CompletedProcess[str]:
        """The reports from completed runs that the state repository has never
        held. It also counts the ones whose version there is different.

        One that's there may be newer, from another machine, and one that was
        deleted is one the user took back, so neither is sent again."""
        top = self._run.top
        past = self._history(commit, reports[0].path.split("/", 1)[0])
        if isinstance(past, subprocess.CompletedProcess):
            return past
        new = []
        for report in reports:
            there = Path(top, report.path)
            # Git won't move a branch over an untracked file either.
            if report.path in past or os.path.lexists(there):
                self._differ += _is_different(report.file, there)
            elif _run_is_complete(top, report.path):
                new.append(report)
            else:
                self._waiting += 1
        if not new:
            return []
        # `--no-index`, since a tracked path counts as not ignored without it.
        # It exits 1 when it ignores none of them.
        ignored = self._run.paths(
            "check-ignore", "--no-index", "--stdin", "-z", given=[r.path for r in new],
        )
        if isinstance(ignored, subprocess.CompletedProcess):
            if ignored.returncode != 1:
                return ignored
            ignored = []
        return [r for r in new if r.path not in set(ignored)]

    def _history(self, commit: str, project: str) -> set[str] | subprocess.CompletedProcess[str]:
        """Every path under `project` that a commit up to `commit` changed.

        Git leaves out a side branch's file that the merge dropped without
        `--full-history`. The options before `log` are the ones
        `_outgoing_files` needs, for the same reasons."""
        if not commit:
            return set()
        found = self._run.paths(
            "--no-replace-objects", "--literal-pathspecs", "-c", "log.showRoot=true",
            "-c", "log.showSignature=false", "log", "--full-history", "-m", "--no-renames",
            "--format=", "--name-only", "-z", commit, "--", f"{project}/",
        )
        if isinstance(found, subprocess.CompletedProcess):
            return found
        return {path.removeprefix("\n") for path in found}

    def _own(self, reports: list[Report]) -> list[Report]:
        """The reports only this checkout can have written. Two checkouts with
        one folder name share a private folder, and the other one may not allow
        sync.

        Every folder that could be the branch's has to hold this checkout's
        mark and no other, since the path doesn't show which one is. If only
        the outermost does, the rest are folders inside the branch's reviews,
        such as a reviewer's copy of the source. Those stay too, but they don't
        fail the store, since a reviewer leaves one in any review."""
        assert self._repo_root is not None
        own = core.checkout_id(self._repo_root, create=True)
        here = str(core.main_checkout(self._repo_root) or self._repo_root)
        by: dict[str, list[Report]] = {}
        for report in reports:
            by.setdefault(branch_folder_of(report.path) or "", []).append(report)
        kept: list[Report] = []
        nested: list[Report] = []
        for folder, its in sorted(by.items()):
            wrote = [core.recorded_checkouts(core.private_root() / f)
                     for f in branch_folders_of(its[0].path)]
            ours = [own is not None and [found for found, _ in marks] == [own] for marks in wrote]
            if all(ours):
                kept += its
                continue
            if ours[-1]:
                nested += its
                continue
            # This checkout's own path can be there under another ID, or under
            # none, and calling that another checkout would mislead.
            others = [path for marks in wrote for found, path in marks
                      if found != own and path not in ("", here)]
            branch = folder.split("/", 1)[-1]
            self._warn(
                f"another checkout, {others[0]}, also wrote to {branch}'s private folder" if others
                else f"nothing says which checkout wrote to {branch}'s private folder",
                its,
            )
        if nested:
            self._say("ℹ", "they're in a folder inside a branch's reviews, and wfctl can't tell "
                      "whose they are", nested)
        return kept

    def commit(self, parent: str, message: str) -> str | subprocess.CompletedProcess[str]:
        """Commit the pending reports on top of `parent`, and return the commit,
        or the call that failed. The user's index, files, and branch don't
        change."""
        signs = self._run("config", "--type=bool", "--get", "commit.gpgSign").stdout.strip()
        with tempfile.TemporaryDirectory(prefix="wfctl-index-") as folder:
            index = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
            read = self._run.plumbing("read-tree", parent, env=index)
            if read.returncode:
                return read
            entries = []
            for report in self.pending:
                # `--path` applies the filters `git add` would, such as one
                # that encrypts the file.
                blob = self._run.plumbing(
                    "hash-object", "-w", f"--path={report.path}", "--", str(report.file),
                )
                if blob.returncode:
                    return blob
                entries.append(f"100644 {blob.stdout.strip()}\t{report.path}\0")
            added = self._run.plumbing(
                "update-index", "--add", "-z", "--index-info", env=index, given="".join(entries),
            )
            if added.returncode:
                return added
            tree = self._run.plumbing("write-tree", env=index)
            if tree.returncode:
                return tree
        # `git commit-tree` ignores `commit.gpgSign`.
        made = self._run.plumbing(
            "commit-tree", *(["-S"] if signs == "true" else []), "-p", parent, "-m", message,
            tree.stdout.strip(),
        )
        return made if made.returncode else made.stdout.strip()


def _private_reports(project: str = "") -> list[Report]:
    """Every sensitive file in `project`'s private folder, or in every
    project's, that no link leads to or through. Sorted by path.

    It skips the temporary file `write_atomic` writes first, and one that's
    gone by the time it looks, since a review command can run beside a store."""
    root = core.private_root()
    if (root / project).is_symlink():
        return []
    found = []
    for folder, _, names in os.walk(root / project):
        for name in names:
            file = Path(folder, name)
            path = file.relative_to(root).as_posix()
            if name.endswith(".tmp") or not is_private_report(path) or is_bundle(path):
                continue
            try:
                regular = stat.S_ISREG(file.lstat().st_mode)
            except FileNotFoundError:
                continue
            if regular:
                found.append(Report(path, file))
    return sorted(found)


def _run_is_complete(top: str, path: str) -> bool:
    """Whether the report's run has finished. A reviewer can still be writing
    while another worktree's removal runs the store, and a half-written report
    would never be replaced. A file outside a run's folder has no run to wait
    for."""
    record = run_record_of(path)
    if record is None:
        return True
    try:
        data = json.loads(Path(top, record).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("completed_at"))


def _is_different(ours: Path, there: Path) -> bool:
    """Whether the state repository's file has other content. One that was
    deleted there doesn't count."""
    try:
        return ours.read_bytes() != there.read_bytes()
    except OSError:
        return False
