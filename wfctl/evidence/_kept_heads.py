"""The review commits a worktree removal keeps (`review-commits-kept-in-bundle`)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

FOLDER = "kept-review-heads"
BUNDLE_FILE = "heads.bundle"
LOCK_FILE = "heads.lock"
LIST_FILE = "kept-review-heads.json"
REF_PREFIX = "refs/kept-review-heads/"

# Seconds for every git call of one removal together, and for the lock.
_GIT_TIMEOUT = 60.0
_LOCK_TIMEOUT = 10.0

State = Literal["on-main", "kept", "missing", "not-kept"]
Reason = Literal[
    "no-remote-main", "inside-state-repo", "not-ignored", "old-bundle-unreadable", "incomplete",
    "cannot-write", "timed-out", "git-failed", "bundle-elsewhere", "bundle-in-use",
]


@dataclass(frozen=True)
class Head:
    sha: str
    state: State
    reason: Reason | None = None


@dataclass(frozen=True)
class KeptHeads:
    heads: tuple[Head, ...]
    bundle: Path
    unreadable_records: int
    list_path: Path
    list_written: bool


def keep_review_heads(repo_root: Path, agent_dir: Path, branch: str) -> KeptHeads | None:
    return None


def kept_heads_lines(result: KeptHeads) -> list[str]:
    return []
