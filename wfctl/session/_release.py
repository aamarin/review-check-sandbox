"""Whether review reports may leave the machine (`review-report-sync-opt-in`)."""
from __future__ import annotations

from typing import NamedTuple


class Visibility(NamedTuple):
    """What GitHub said about the repository at a push address. `reason` says
    why it isn't confirmed private."""

    private: bool
    reason: str = ""


def github_visibility(address: str) -> Visibility:
    """Whether GitHub confirms that the repository at `address` is private."""
    return Visibility(False, "wfctl didn't ask GitHub")
