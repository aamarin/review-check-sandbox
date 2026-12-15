"""The private folder: where wfctl keeps files that mustn't reach a remote on
their own, such as review reports (`review-report-single-destination`).

`WFCTL_STATE_DIR` doesn't move it. The state dir can be a repository the store
pushes, or one the user's own script pushes, so a file that has to stay on the
machine can't be anywhere inside it. wfctl works the folder out itself and
refuses a bad one, since an agent that chose the folder could choose one that
syncs (#1167).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal


PRIVATE_FOLDER = "wfctl-private"

RefusalCode = Literal["inside-state-repo", "not-ignored", "timed-out", "git-failed"]


class PrivateFolderRefused(Exception):
    """wfctl won't write in the private folder. `hint` says what to change, and
    `code` is a fixed name for the reason, for a caller that saves it."""

    def __init__(self, message: str, hint: str, code: RefusalCode) -> None:
        super().__init__(message)
        self.hint = hint
        self.code = code


def _state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))


def private_root() -> Path:
    """`$XDG_STATE_HOME/wfctl-private`."""
    return _state_home() / PRIVATE_FOLDER


def private_dir(repo_root: Path, branch: str, timeout: float | None = None) -> Path:
    """`branch`'s private folder."""
    return private_root()


def open_private_folder(folder: Path, state_dir: Path, timeout: float) -> None:
    """Create `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
