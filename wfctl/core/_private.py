"""The private folder: where wfctl keeps files that mustn't reach a remote on
their own, such as review reports (`review-report-single-destination`)."""
from __future__ import annotations

import os
from pathlib import Path

from ._paths import project_name

PRIVATE_FOLDER = "wfctl-private"


class PrivateFolderRefused(Exception):
    """wfctl won't write in the private folder. `hint` says what to change."""

    def __init__(self, message: str, hint: str) -> None:
        super().__init__(message)
        self.hint = hint


def private_root() -> Path:
    """`$XDG_STATE_HOME/wfctl-private`. `WFCTL_STATE_DIR` doesn't move it."""
    base = os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")
    return Path(base) / PRIVATE_FOLDER


def private_dir(repo_root: Path, branch: str, timeout: float | None = None) -> Path:
    """`branch`'s private folder. Creates nothing."""
    return private_root() / project_name(repo_root, timeout=timeout) / branch


def open_private_folder(folder: Path, state_dir: Path, timeout: float) -> None:
    """Create `folder`, the exact folder a private file is about to go in."""
    folder.mkdir(parents=True, exist_ok=True)
