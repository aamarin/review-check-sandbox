"""The branch's ID, which ties an approval to the branch it was given to.

A state folder is named after its branch and outlives it, so a new branch with
the same name finds the old one's approvals there. The ID lives in git's own
settings for the branch, so git deletes it with the branch and moves it with a
rename (`approvals-carry-branch-id`).
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from uuid import uuid4

# What a reader is told about an approval that doesn't count. `status --json`
# prints these words, so they're part of its contract.
EARLIER_BRANCH = "earlier-branch"
NO_BRANCH_ID = "no-branch-id"

# `git config` fails at once when another writer holds the settings' lock, and
# creating several worktrees together makes each of them write there.
_TRIES = 10
_WAIT = 0.05


class BranchIdError(Exception):
    """Why a branch has no ID and wfctl couldn't save one."""


def _git(
    repo_root: Path, *args: str, timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, timeout=timeout,
    )


def _key(branch: str) -> str:
    return f"branch.{branch}.wfctl-id"


def branch_id(repo_root: Path, branch: str, timeout: float | None = None) -> str | None:
    """The branch's ID, or None when it has none or git can't say.

    None makes no approval count, so a failed read asks the user again. A
    `timeout` that expires raises, since the Stop hook has to say why it let
    the stop through.
    """
    try:
        found = _git(repo_root, "config", "--local", "--get", _key(branch), timeout=timeout)
    except OSError:
        return None
    return found.stdout.strip() or None if found.returncode == 0 else None


def ensure_branch_id(repo_root: Path, branch: str) -> str:
    """The branch's ID, saving a new one when it has none.

    Call it while holding `evidence.holding_mode`. Two first approvals on one
    branch would otherwise each save an ID, and the approval saved with the
    first one would stop counting.

    The branch has to exist. Git saves a setting for one that doesn't, and a
    branch made later with that name would start with the approval.
    """
    existing = branch_id(repo_root, branch)
    if existing is not None:
        return existing
    try:
        if _git(repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode:
            raise BranchIdError(f"this repository has no branch named {branch}")
        new = uuid4().hex
        for attempt in range(_TRIES):
            if attempt:
                time.sleep(_WAIT)
            saved = _git(repo_root, "config", "--local", _key(branch), new)
            if saved.returncode == 0:
                return new
    except OSError as e:
        raise BranchIdError(str(e)) from e
    raise BranchIdError(saved.stderr.strip() or f"git config exited {saved.returncode}")


def uncounted(saved: object, branch_id: str | None) -> str | None:
    """Why an approval that saved `saved` as its branch's ID doesn't count for
    the branch whose ID is `branch_id`, or None when it counts.

    Auto-approve and the sign-off both ask here, so they can't disagree about
    which branch an approval belongs to. A saved value that isn't a non-empty
    string is no ID, so a `null` never matches a branch that has none.
    """
    if not isinstance(saved, str) or not saved:
        return NO_BRANCH_ID
    return None if saved == branch_id else EARLIER_BRANCH
