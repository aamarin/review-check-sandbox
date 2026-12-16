"""Edits to a tracked report, set aside while the state store rebases.

The commit leaves these edits out, and git refuses to rebase over a changed
file, so without this one edited report stops every store. The copy stays until
the edit is back, so a store killed partway loses nothing.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from wfctl import core
from ._protected import is_protected

if TYPE_CHECKING:
    from ._state_store import Run, StateStoreResult

# How long git may take to say whether a repository ignores the folder the
# copies go in.
_LOCAL_TIMEOUT = 15


class Edit(NamedTuple):
    """An edited report set aside: its path in the repository, and the copy."""

    path: str
    saved: Path


def _edits_folder(run: Run) -> Path:
    """Where this state repository's edits are set aside. It's in the private
    folder, since the copy is a report too."""
    own = hashlib.sha256(os.fsencode(run.top)).hexdigest()[:16]
    return core.private_root() / ".edits" / own


def _unlinked(path: Path) -> bool:
    """Whether no link below the private folder is on the way to `path`. The
    private folder itself can be one."""
    root = core.private_root()
    return path.resolve() == root.resolve() / path.relative_to(root)


def saved_edits(run: Run) -> list[Edit]:
    """Every edit still set aside, the newest first. Each save has its own
    folder, named for when it was made.

    wfctl never makes a link here, so what's behind one isn't an edit it saved.
    Putting that back would move the user's files into the state repository."""
    folder = _edits_folder(run)
    if not folder.is_dir() or not _unlinked(folder):
        return []
    return [
        Edit(str(path.relative_to(save)), path)
        for save in sorted(folder.iterdir(), reverse=True)
        for path in sorted(save.rglob("*")) if path.is_file() and _unlinked(path)
    ]


def set_edits_aside(run: Run) -> StateStoreResult | None:
    """Save each edited tracked report and put the committed version back, or
    return the outcome that stopped it. The commit leaves these edits out, and
    git refuses to rebase over a changed file."""
    changed = run.paths("diff", "--name-only", "--no-renames", "-z")
    if isinstance(changed, subprocess.CompletedProcess):
        return run.failure(changed)
    edited = [
        p for p in changed
        if is_protected(p) and os.path.isfile(os.path.join(run.top, p))
    ]
    if not edited:
        return None
    folder = _edits_folder(run)
    if not _unlinked(folder):
        # `saved_edits` wouldn't find the copy again.
        return run.result("rebase_stopped", reason=f"a link is in the way of {folder}")
    save = folder / f"{time.time_ns():020d}-{secrets.token_hex(3)}"
    try:
        for path in edited:
            copy = save / path
            core.open_private_folder(copy.parent, Path(run.top), _LOCAL_TIMEOUT)
            shutil.copy2(os.path.join(run.top, path), copy)
    except (core.PrivateFolderRefused, OSError) as e:
        shutil.rmtree(save, ignore_errors=True)
        return run.result("rebase_stopped", reason=str(e))
    back = run.paths(
        "--literal-pathspecs", "checkout", "-q", "--pathspec-from-file=-", "--pathspec-file-nul",
        given=edited,
    )
    if isinstance(back, subprocess.CompletedProcess):
        return run.failure(back)
    return None


def restore_edits(run: Run) -> None:
    """Put back each edit that's set aside, unless the report has been edited
    since. Both are the user's then, so the older one stays where it is, and
    the store prints its path.

    It also stays when a link is in the way. The rebase checks out what the
    remote sent, and writing through its link would overwrite a file outside
    the repository, or put the report where the next store would push it."""
    top = Path(run.top).resolve()
    for edit in saved_edits(run):
        report = Path(run.top, edit.path)
        if report.is_symlink() or report.parent.resolve() != (top / edit.path).parent:
            continue
        if report.exists():
            unchanged = run("--literal-pathspecs", "diff", "--quiet", "HEAD", "--", edit.path)
            tracked = run("--literal-pathspecs", "ls-files", "--error-unmatch", "--", edit.path)
            if unchanged.returncode or tracked.returncode:
                continue
        report.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(edit.saved, report)
        edit.saved.unlink()
        for folder in edit.saved.parents:
            if folder == _edits_folder(run) or any(folder.iterdir()):
                break
            folder.rmdir()
