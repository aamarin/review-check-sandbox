"""Which review reports stayed on this machine, and what the state store says
about them.

The reports are in the private folder, outside the state repository
(`review-reports-stay-local`). The store sends none of them, even for a
project that sets `sync_security_findings`. Its push runs under the user's own
git and ssh settings, so wfctl can't guarantee that it reaches only an address
it checked.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import NamedTuple

from wfctl import _review, core
from wfctl.evidence import is_private_report
from ._protected import is_bundle

STAYED = "review reports stayed on this machine: "
_NOT_SENT = (
    f"{core.SYNC_FINDINGS_KEY} is on, but this version of wfctl doesn't send review reports"
)

# How long git may take to read the setting.
_LOCAL_TIMEOUT = 15


class Report(NamedTuple):
    """A private file, and the path it would have in the state repository."""

    path: str
    file: Path


class ReportSync:
    """What one store says about the reports that stay.

    `warned` is set when the project turned sync on, which makes the command
    exit 1, since the user asked for something the store didn't do."""

    def __init__(self, repo_root: Path | None) -> None:
        # With `GIT_DIR` or a variable like it set, git answers for another
        # repository, whose trunk may hold a setting this project's doesn't.
        self._elsewhere = core.inherited_git_location() if repo_root is not None else None
        known = repo_root is not None and self._elsewhere is None
        self.project = core.project_name(repo_root) if repo_root and known else None
        self.setting = (
            _review.trunk_allows(repo_root, _review.SYNC_FINDINGS, _LOCAL_TIMEOUT)
            if repo_root and known else _review.TrunkAnswer("off")
        )
        self.lines: list[str] = []
        self.warned = False

    def check(self) -> None:
        """Say why the reports stayed, unless the project never asked to sync
        them."""
        if self._elsewhere is not None:
            self._say("ℹ", f"{self._elsewhere} is set, so wfctl can't tell which project this is",
                      _private_reports())
        elif self.project is None or self.setting.state == "off":
            return
        elif self.setting.allowed:
            self.warned = self._say("⚠", _NOT_SENT, _private_reports(self.project))
        else:
            self._say("ℹ", str(self.setting.reason), _private_reports(self.project))

    def _say(self, mark: str, reason: str, kept: list[Report]) -> bool:
        """Add one line for the reason, and one that counts the reports and
        names one of them. With no reports, add nothing and return False."""
        if not kept:
            return False
        files = "1 file" if len(kept) == 1 else f"{len(kept)} files"
        self.lines += [f"{mark} {STAYED}{reason}",
                       f"  {files}, such as {min(r.path for r in kept)}"]
        return True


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
