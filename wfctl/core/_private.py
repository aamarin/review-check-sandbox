"""The private folder: where wfctl keeps files that mustn't reach a remote on
their own, such as review reports (`review-reports-stay-local`).

`WFCTL_STATE_DIR` doesn't move it. The state dir can be a repository the store
pushes, or one the user's own script pushes, so a file that has to stay on the
machine can't be anywhere inside it. wfctl works the folder out itself and
refuses a bad one, since an agent that chose the folder could choose one that
syncs (#1167).
"""
from __future__ import annotations

import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from ._paths import (
    boolean_setting_problems,
    main_checkout,
    project_name,
    unattributed_state_dir,
    without_git_location,
)

PRIVATE_FOLDER = "wfctl-private"

# Records that a project wants its reports synced. The store sends none yet,
# whatever it's set to (`review-reports-stay-local`).
SYNC_FINDINGS_KEY = "sync_security_findings"

# `git check-ignore` reads its paths literally and exits 128 with any of these
# set, which would refuse a folder the repository does ignore.
_PATHSPEC_VARS = (
    "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS",
)


RefusalCode = Literal[
    "inside-state-repo", "outside-private-folder", "not-ignored", "timed-out", "git-failed",
    "gitignore-in-use",
]


class PrivateFolderRefused(Exception):
    """wfctl won't write in the private folder. `hint` says what to change, and
    `code` is a fixed name for the reason, for a caller that saves it."""

    def __init__(self, message: str, hint: str, code: RefusalCode) -> None:
        super().__init__(message)
        self.hint = hint
        self.code = code


def _state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))


def sync_findings_problems(repo_root: Path) -> list[str]:
    """What's wrong with the working tree's setting, for `check config`."""
    return boolean_setting_problems(repo_root, SYNC_FINDINGS_KEY)


def private_root() -> Path:
    """`$XDG_STATE_HOME/wfctl-private`."""
    return _state_home() / PRIVATE_FOLDER


def private_dir(repo_root: Path, branch: str, timeout: float | None = None) -> Path:
    """`branch`'s private folder. Creates nothing, so a command that only reads
    can ask for it."""
    return private_root() / project_name(repo_root, timeout=timeout) / branch


def open_private_folder(folder: Path, state_dir: Path, timeout: float) -> None:
    """Create `folder`, the exact folder a private file is about to go in, or
    raise `PrivateFolderRefused` when a repository could commit that file or another
    user could read it.

    The exact folder rather than the branch's, because a state repository or a
    link can sit anywhere below the branch's folder, and a check of the folder
    above it passes (both reproduced for #1175). Every link is resolved before
    anything is created, so a refusal leaves nothing behind in the state
    repository, not even the `.gitignore`.

    `timeout` limits the question to git. Running out of time is a refusal,
    since the answer that would allow the write never came.
    """
    real, root = folder.resolve(), private_root().resolve()
    # The top of `WFCTL_STATE_DIR` as well as the branch's folder in it, since the
    # top is the state repository and the private folder can be beside the branch's.
    shared = unattributed_state_dir()
    states = (state_dir, _state_home() / "wfctl", *([shared] if shared else []))
    for state in (path.resolve() for path in states):
        if any(_inside(path, state) for path in (real, root)):
            raise PrivateFolderRefused(
                f"the private folder for review reports is inside the state repository: {real}",
                "Unset WFCTL_STATE_DIR, or remove the link that puts it there.",
                "inside-state-repo",
            )
    # Only the root is closed to other users, so a link out of it can lead to a
    # folder they can read. The root itself can be a link, such as to another
    # disk, since the mode is set on the folder it leads to.
    if not real.is_relative_to(root):
        raise PrivateFolderRefused(
            f"a link takes the private folder for review reports out of {root}: {real}",
            f"Remove the link. To keep the reports somewhere else, make {private_root()} the link.",
            "outside-private-folder",
        )
    # Moving the root with a link can lead to a folder the user already had. An
    # empty file is one wfctl was interrupted writing.
    ignore = root / ".gitignore"
    written = ignore.read_bytes() if ignore.is_file() else b""
    if written not in (b"", b"*\n"):
        raise PrivateFolderRefused(
            f"the private folder for review reports has a .gitignore wfctl didn't write: {ignore}",
            f"Make {private_root()} a link to an empty folder, or move that file.",
            "gitignore-in-use",
        )
    _make(root)
    # Set on every use, since a folder someone restored or made by hand has
    # the umask's mode. Everything below is closed off by the root.
    root.chmod(0o700)
    if not written:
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


# Holds one file for each checkout that wrote to the folder it's in.
MARKS_FOLDER = ".written-by"
# Stands in for the ID of a checkout wfctl couldn't identify. No real ID matches
# it, since each of those ends in an inode number.
_UNKNOWN_CHECKOUT = "unknown"
_CHECKOUT_ID_FILE = "wfctl-checkout-id"


def checkout_id(repo_root: Path, *, create: bool = False) -> str | None:
    """The ID of this checkout, or None when it has none.

    wfctl names a project after its main checkout's folder, so `~/work/api` and
    `~/oss/api` share one private folder, and the path can't show which of them
    wrote a report. The ID is in the Git folder every worktree of one checkout
    shares, so they all have the same one, and it moves with the checkout.

    It's a random value from a file there, then the folder's inode number. A
    checkout copied with `cp` has the same file, and its trunk may allow sync
    when the original's doesn't, but its folder has its own inode. A snapshot
    of a whole filesystem keeps the inode, so it isn't told apart. A move to
    another disk changes the inode, and the older reports then stay local.

    Only sync needs the ID, so one that can't be written is None rather than an
    error that stops the review. `record_checkout` then marks it as unknown.
    """
    found = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], cwd=repo_root, capture_output=True, text=True,
        env=without_git_location(os.environ),
    )
    if found.returncode != 0 or not found.stdout.strip():
        return None
    path = (repo_root / found.stdout.strip()).resolve() / _CHECKOUT_ID_FILE
    try:
        if create and not path.exists():
            _write_checkout_id(path)
        value = path.read_text().strip()
        return f"{value}-{path.parent.stat().st_ino}" if value else None
    except OSError:
        return None


def _write_checkout_id(path: Path) -> None:
    """Linked into place whole, so two first writes agree on one ID and neither
    reads half of it."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f"{_CHECKOUT_ID_FILE}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(16) + "\n")
        os.link(name, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(name)


def record_checkout(repo_root: Path, folder: Path, *, has_reports: bool) -> None:
    """Leave this checkout's mark in `folder`: a file in `.written-by`, named by
    the checkout's ID. Its path is inside, for the line the store prints, and
    only the name is compared. Each checkout has a file of its own, so no edit
    to one can hide another.

    Call it before anything is written. Nothing reads the marks yet. Once reports can
    sync, a folder's go only if the one mark is this checkout's, so a writer
    that left none would have its reports sent by the other one. A checkout with no ID is marked as
    unknown, and so are reports that were there with no mark, which the caller
    says with `has_reports`. If the mark can't be written, the `OSError` stops
    the write."""
    here = str(main_checkout(repo_root) or repo_root)
    own = checkout_id(repo_root, create=True) or _UNKNOWN_CHECKOUT
    marks = folder / MARKS_FOLDER
    if has_reports and not recorded_checkouts(folder):
        _mark(marks / _UNKNOWN_CHECKOUT, "")
    _mark(marks / own, here)


def _mark(mark: Path, text: str) -> None:
    mark.parent.mkdir(mode=0o700, exist_ok=True)
    if not mark.exists():
        mark.write_text(text + "\n", encoding="utf-8")


def recorded_checkouts(folder: Path) -> list[tuple[str, str]]:
    """The ID and path of each checkout that wrote to `folder`. Every file there
    counts, even one wfctl can't read, since a mark that's skipped would send
    the reports of the checkout it stands for."""
    try:
        marks = sorted((folder / MARKS_FOLDER).iterdir())
    except OSError:
        return []
    return [(mark.name, _path_in(mark)) for mark in marks]


def _path_in(mark: Path) -> str:
    try:
        return mark.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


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
