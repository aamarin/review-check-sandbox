"""The branch's ID, which ties an approval to the branch it was given to.

A state folder is named after its branch and outlives it, so a new branch with
the same name finds the old one's approvals there. The ID lives in git's own
settings for the branch, so git deletes it with the branch.

A forced rename or copy keeps the replaced branch's settings, though, so the ID
alone doesn't show which branch it's for. The setting also holds a fingerprint of
the branch's newest reflog entry, and the ID counts only while the branch's
reflog still has that entry (`approvals-need-branch-history`).
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

# What a reader is told about an approval that doesn't count. `status --json`
# prints these words, so they're part of its contract.
EARLIER_BRANCH = "earlier-branch"
NO_BRANCH_ID = "no-branch-id"

# What `git branch -m` and `git branch -c` write to the new name's reflog, with
# or without force. The rename tests run these commands, so they fail if git
# rewords them.
RENAME_ENTRY = re.compile(r"Branch: (renamed|copied) refs/heads/(\S+) to refs/heads/\S+")

# `git config` fails at once when another writer holds the settings' lock, and
# creating several worktrees together makes each of them write there.
_TRIES = 10
_WAIT = 0.05


class BranchIdError(Exception):
    """Why a branch has no ID and wfctl couldn't save one."""


def _git(
    repo_root: Path, *args: str, timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    # A commit's subject is in the reflog, and it can hold bytes that aren't UTF-8.
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True,
        encoding="utf-8", errors="surrogateescape", timeout=timeout,
    )


def _key(branch: str) -> str:
    return f"branch.{branch}.wfctl-id"


def _history(
    repo_root: Path, branch: str, timeout: float | None = None,
) -> list[tuple[str, str]]:
    """The branch's reflog, newest first, as each entry's message and fingerprint.
    Empty when git has none or can't read it.

    The fingerprint covers the commit, the time, and the message. The commit alone
    isn't enough, since another branch's reflog can hold the same one.
    """
    shown = _git(
        repo_root, "-c", "log.showSignature=false", "reflog", "show", "--date=raw",
        "--format=%H %gD %gs", f"refs/heads/{branch}", "--", timeout=timeout,
    )
    if shown.returncode:
        return []
    return [
        (
            line.partition("} ")[2].strip(),
            hashlib.sha256(line.encode("utf-8", "surrogateescape")).hexdigest(),
        )
        for line in shown.stdout.split("\n") if line
    ]


def _same_branch(history: list[tuple[str, str]], saved: str) -> bool:
    """Whether the branch with this `history` is the one that had the entry
    `saved`.

    The entry is looked at before its message, since an approval given right after
    a rename saves the rename's own entry.
    """
    for message, entry in history:
        if entry == saved:
            return True
        if RENAME_ENTRY.fullmatch(message):
            return False
    return False


def branch_id(repo_root: Path, branch: str, timeout: float | None = None) -> str | None:
    """The branch's ID, or None when it has none, git can't say, or the branch's
    reflog doesn't show that it's the branch the ID was saved for.

    None makes no approval count, so a failed read asks the user again. It never
    gives back a review round, since the rounds used are counted without the ID. A
    `timeout` that expires raises, since the Stop hook has to say why it let
    the stop through. It limits each of the two git commands.
    """
    try:
        found = _git(repo_root, "config", "--local", "--get", _key(branch), timeout=timeout)
        own_id, _, entry = found.stdout.strip().partition(" ")
        if found.returncode or not own_id or not entry:
            return None
        return own_id if _same_branch(_history(repo_root, branch, timeout), entry) else None
    except OSError:
        return None


def ensure_branch_id(repo_root: Path, branch: str) -> str:
    """The branch's ID, saving a new one when it has none that counts.

    An ID that counts is saved again with the newest reflog entry. Git deletes old
    entries, and a new approval would otherwise end with the first one's.

    Call it while holding `evidence.holding_mode`. Two first approvals on one
    branch would otherwise each save an ID, and the approval saved with the
    first one would stop counting.

    The branch has to exist. Git saves a setting for one that doesn't, and a
    branch made later with that name would start with the approval. It has to have
    a reflog too, since an ID saved without an entry never counts.
    """
    existing = branch_id(repo_root, branch)
    try:
        if _git(repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode:
            raise BranchIdError(f"this repository has no branch named {branch}")
        history = _history(repo_root, branch)
        if not history:
            raise BranchIdError(
                f"git has no history for {branch}, so wfctl couldn't tell later that it's "
                "the same branch. Make a commit on it and try again. If that doesn't help, "
                "run `git config core.logAllRefUpdates true` first."
            )
        own_id = existing or uuid4().hex
        for attempt in range(_TRIES):
            if attempt:
                time.sleep(_WAIT)
            # `--replace-all` because a forced rename can leave two IDs here, and
            # git won't overwrite two with a plain save.
            saved = _git(
                repo_root, "config", "--local", "--replace-all", _key(branch),
                f"{own_id} {history[0][1]}",
            )
            if saved.returncode == 0:
                return own_id
    except OSError as e:
        raise BranchIdError(str(e)) from e
    if existing is not None:
        # The entry saved before still shows it's the same branch.
        return existing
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
