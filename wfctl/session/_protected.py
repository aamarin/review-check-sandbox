"""What may never be in a commit on the state repository's branch.

A report that reaches a remote can't be taken back, so the store leaves these
paths out of every commit it makes, and pushes nothing when an unpushed commit
already holds one (`review-report-sync-opt-in`). It's a separate list from what
the store can send, since a bundle is never sent at all.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from wfctl.evidence import is_sensitive

# A bundle holds review commits a rebase discarded (#1121). The second half of
# the pattern covers a state dir pinned onto `kept-review-heads/` itself.
_BUNDLE = re.compile(r"(?:.*/)?kept-review-heads/heads\.bundle[^/]*|heads\.bundle[^/]*", re.DOTALL)


def _is_bundle(path: str) -> bool:
    return _BUNDLE.fullmatch(path) is not None


_RULES: tuple[Callable[[str], bool], ...] = (is_sensitive, _is_bundle)


def is_protected(path: str) -> bool:
    return any(rule(path) for rule in _RULES)
