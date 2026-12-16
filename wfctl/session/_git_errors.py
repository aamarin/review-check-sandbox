"""Why a git or gh call failed, in wfctl's words."""
from __future__ import annotations

import re

UNKNOWN = "wfctl can't tell why"
REMOTE: tuple[tuple[re.Pattern[str], str], ...] = ()
LOCAL: tuple[tuple[re.Pattern[str], str], ...] = ()


def remote_failure(said: str) -> str:
    return UNKNOWN


def local_failure(said: str) -> str:
    return UNKNOWN


def gh_failure(said: str) -> str:
    return UNKNOWN
