"""The Claude Code reader: session logs into measurement records."""
from __future__ import annotations

from pathlib import Path


def log_folders(projects: Path, worktrees: list[tuple[Path, str | None]],
                branch: str) -> list[tuple[Path, bool]]:
    return []


def read_logs(folders: list[tuple[Path, bool]], branch: str) -> tuple[list[dict], dict[str, int]]:
    return [], {}
