"""Whether a walkthrough ran before the code last changed."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from wfctl._record_gate import GitSession
    from wfctl.evidence._pre_open import Problem


def stale_walkthroughs(
    session: "GitSession", branch: str, head: str, trunk: str,
) -> list["Problem"]:
    from wfctl.evidence._pre_open import Problem

    return [Problem("stale-walkthrough", "fix", "stub", ("stub",))]
