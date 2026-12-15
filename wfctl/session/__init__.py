"""Session continuity: carry work from one agent session to the next.

This context holds the handoff a session leaves for the next one, the restart
hook, the check that a session's issue is open, the session-start report, and
saving the spec dir, unsaved work, and the state dir before a worktree is
removed. Where the pipeline stands and the event log belong to evidence, and
this context reads both from `wfctl.evidence`.

Other contexts and the wiring import from this package, never from a module
inside it (`docs/architecture/contexts-are-packages.md`). Each re-export loads
on first use, because the restart hook reaches `hook_main` through this package
on every reply end, and none of the other modules is used there.

A few names are re-exported under a longer name than the module gives them,
such as `check_unsaved` for `_archive.check`, since `check`, `save`, `decide`,
and `end` alone don't say which part of this context they belong to.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._archive import SaveFailed, UnsavedCheck, declared_paths, is_inside
    from ._archive import check as check_unsaved
    from ._archive import save as save_unsaved
    from ._issue_check import decide as decide_issue_check
    from ._issue_check import gather as gather_issue_facts
    from ._issue_check import names_no_issue
    from ._auto_continue import hook_main as auto_continue_main
    from ._auto_continue import QUESTION_MAX, question_line, record_question
    from ._restart import hook_main
    from ._session import (
        Observations,
        end_refuses,
        in_flight_unfilled,
        names_no_first_action,
        presented_identity,
        stale_handoff_since,
    )
    from ._session import end as end_session
    from ._session_report import (
        build_session_report,
        default_readers,
        render_session_report,
        trunk_label,
    )
    from ._spec_copy import CopyResult, copy_out, difference_rows
    from ._release import Visibility
    from ._state_store import StateStoreResult, report_line, store_state

# Each public name, and the module and attribute it comes from.
_LAZY = {
    "SaveFailed": ("._archive", "SaveFailed"),
    "UnsavedCheck": ("._archive", "UnsavedCheck"),
    "check_unsaved": ("._archive", "check"),
    "declared_paths": ("._archive", "declared_paths"),
    "is_inside": ("._archive", "is_inside"),
    "save_unsaved": ("._archive", "save"),
    "decide_issue_check": ("._issue_check", "decide"),
    "gather_issue_facts": ("._issue_check", "gather"),
    "names_no_issue": ("._issue_check", "names_no_issue"),
    "hook_main": ("._restart", "hook_main"),
    "auto_continue_main": ("._auto_continue", "hook_main"),
    "QUESTION_MAX": ("._auto_continue", "QUESTION_MAX"),
    "question_line": ("._auto_continue", "question_line"),
    "record_question": ("._auto_continue", "record_question"),
    "Observations": ("._session", "Observations"),
    "end_session": ("._session", "end"),
    "end_refuses": ("._session", "end_refuses"),
    "in_flight_unfilled": ("._session", "in_flight_unfilled"),
    "names_no_first_action": ("._session", "names_no_first_action"),
    "presented_identity": ("._session", "presented_identity"),
    "stale_handoff_since": ("._session", "stale_handoff_since"),
    "build_session_report": ("._session_report", "build_session_report"),
    "default_readers": ("._session_report", "default_readers"),
    "render_session_report": ("._session_report", "render_session_report"),
    "trunk_label": ("._session_report", "trunk_label"),
    "CopyResult": ("._spec_copy", "CopyResult"),
    "copy_out": ("._spec_copy", "copy_out"),
    "difference_rows": ("._spec_copy", "difference_rows"),
    "Visibility": ("._release", "Visibility"),
    "StateStoreResult": ("._state_store", "StateStoreResult"),
    "report_line": ("._state_store", "report_line"),
    "store_state": ("._state_store", "store_state"),
}

__all__ = [
    "SaveFailed",
    "UnsavedCheck",
    "check_unsaved",
    "declared_paths",
    "is_inside",
    "save_unsaved",
    "decide_issue_check",
    "gather_issue_facts",
    "names_no_issue",
    "hook_main",
    "auto_continue_main",
    "QUESTION_MAX",
    "question_line",
    "record_question",
    "Observations",
    "end_session",
    "end_refuses",
    "in_flight_unfilled",
    "names_no_first_action",
    "presented_identity",
    "stale_handoff_since",
    "build_session_report",
    "default_readers",
    "render_session_report",
    "trunk_label",
    "CopyResult",
    "copy_out",
    "difference_rows",
    "Visibility",
    "StateStoreResult",
    "report_line",
    "store_state",
]


def __getattr__(name: str) -> object:
    source = _LAZY.get(name)
    if source is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attribute = source
    value = getattr(import_module(module, __name__), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return list(__all__)
