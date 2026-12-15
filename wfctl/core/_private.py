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
import subprocess
from pathlib import Path
from typing import Literal

from ._paths import project_name, without_git_location

PRIVATE_FOLDER = "wfctl-private"

# `git check-ignore` reads its paths literally and exits 128 with any of these
# set, which would refuse a folder the repository does ignore.
_PATHSPEC_VARS = (
    "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS",
)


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
    """`branch`'s private folder. Creates nothing, so a command that only reads
    can ask for it."""
    return private_root() / project_name(repo_root, timeout=timeout) / branch


def open_private_folder(folder: Path, state_dir: Path, timeout: float) -> None:
    """Create `folder`, the exact folder a private file is about to go in, or
    raise `PrivateFolderRefused` when a repository could commit that file.

    The exact folder rather than the branch's, because a state repository or a
    link can sit anywhere below the branch's folder, and a check of the folder
    above it passes (both reproduced for #1175). Every link is resolved before
    anything is created, so a refusal leaves nothing behind in the state
    repository, not even the `.gitignore`.

    `timeout` limits the question to git. Running out of time is a refusal,
    since the answer that would allow the write never came.
    """
    real, root = folder.resolve(), private_root().resolve()
    for state in (state_dir.resolve(), (_state_home() / "wfctl").resolve()):
        if any(_inside(path, state) for path in (real, root)):
            raise PrivateFolderRefused(
                f"the private folder for review reports is inside the state repository: {real}",
                "Unset WFCTL_STATE_DIR, or remove the link that puts it there.",
                "inside-state-repo",
            )
    _make(root)
    # Set on every use, since a folder someone restored or made by hand has
    # the umask's mode. Everything below is closed off by the root.
    root.chmod(0o700)
    ignore = root / ".gitignore"
    if not ignore.is_file() or ignore.read_text(errors="replace") != "*\n":
        ignore.write_text("*\n")
    found = _would_be_committed(real, timeout)
    if found is not None:
        code, reason = found
        raise PrivateFolderRefused(
            f"the private folder for review reports is in a Git repository that "
            f"{reason}: {real}",
            "Move that repository, or stop it tracking the folder, then run the command again.",
            code,
        )
    _make(real)


def _inside(path: Path, state: Path) -> bool:
    """Whether `path` is `state` or a folder in it, both already resolved.

    The names alone can't say no. On a disk that ignores case, one folder has
    several spellings, and `resolve` keeps the one it was given. So each folder
    above `path` is also compared as a folder.
    """
    if path.is_relative_to(state):
        return True
    return state.exists() and any(
        p.exists() and os.path.samefile(p, state) for p in (path, *path.parents))


def _make(folder: Path) -> None:
    """Create `folder` and each missing folder above it, readable only by the
    user. `Path.mkdir` gives `mode` to the last one alone."""
    missing = [p for p in (folder, *folder.parents) if not p.exists()]
    for path in reversed(missing):
        path.mkdir(mode=0o700, exist_ok=True)


def _would_be_committed(folder: Path, timeout: float) -> tuple[RefusalCode, str] | None:
    """Why a repository above `folder` could commit a file in it, or None.

    `git check-ignore` exits 128 both outside a repository and in a broken one.
    Looking for `.git` first tells them apart, so any failure after that is a
    repository git can't read, and a refusal.

    Without `--no-index`, a folder holding a tracked file reads as not ignored.
    That's the answer wanted here, since git commits a change to a tracked file
    whatever `.gitignore` says.

    The variables that name another repository are left out. A git hook exports
    them, and `GIT_INDEX_FILE` pointing at another clone's index, or `GIT_DIR`
    and `GIT_WORK_TREE` at another repository, made the check pass on a tracked
    file (#1121).
    """
    if not any(os.path.lexists(p / ".git") for p in (folder, *folder.parents)):
        return None
    start = next(p for p in (folder, *folder.parents) if p.is_dir())
    env = {k: v for k, v in without_git_location(os.environ).items() if k not in _PATHSPEC_VARS}
    try:
        asked = subprocess.run(
            ["git", "check-ignore", "-q", "--", str(folder)],
            cwd=start, env=env, capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "timed-out", f"didn't answer within {timeout:g}s whether it ignores the folder"
    except OSError:
        return "git-failed", "wfctl couldn't ask, because git didn't run"
    if asked.returncode == 0:
        return None
    if asked.returncode == 1:
        return "not-ignored", "doesn't ignore it"
    return "git-failed", "git can't read"
