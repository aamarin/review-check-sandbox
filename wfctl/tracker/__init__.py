"""The tracker package: wfctl's issue and change verbs in each tracker's terms.

This package translates wfctl's issue and change verbs into the commands each
tracker backend runs, and reads their output back. It belongs to no context,
so any context may import it, and it imports no context
(`docs/architecture/contexts-are-packages.md`). It may import `wfctl.core`,
the other shared package.

Callers import from this package, never from the module inside it. Each
re-export loads on first use, because the core's branch lookups reach the
issue key pattern through this package, and the worktree guard imports the
core on every shell command an agent runs.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._attach import (
        AttachResult,
        Drawing,
        attach,
        attach_to,
        check_drawing,
        placeholder,
        preflight,
        prepare,
    )
    from ._tracker import (
        SearchResult,
        change_state,
        config_path,
        configured_key_pattern,
        dispatch,
        dispatch_output,
        edit,
        load_key_pattern,
        read_fields,
        read_state,
        read_text,
        run_verb,
        search,
        validate_config,
    )

# Each public name, and the module and attribute it comes from.
_LAZY = {
    "AttachResult": ("._attach", "AttachResult"),
    "Drawing": ("._attach", "Drawing"),
    "attach": ("._attach", "attach"),
    "attach_to": ("._attach", "attach_to"),
    "check_drawing": ("._attach", "check_drawing"),
    "placeholder": ("._attach", "placeholder"),
    "preflight": ("._attach", "preflight"),
    "prepare": ("._attach", "prepare"),
    "SearchResult": ("._tracker", "SearchResult"),
    "change_state": ("._tracker", "change_state"),
    "config_path": ("._tracker", "config_path"),
    "configured_key_pattern": ("._tracker", "configured_key_pattern"),
    "dispatch": ("._tracker", "dispatch"),
    "dispatch_output": ("._tracker", "dispatch_output"),
    "edit": ("._tracker", "edit"),
    "load_key_pattern": ("._tracker", "load_key_pattern"),
    "read_fields": ("._tracker", "read_fields"),
    "read_state": ("._tracker", "read_state"),
    "read_text": ("._tracker", "read_text"),
    "run_verb": ("._tracker", "run_verb"),
    "search": ("._tracker", "search"),
    "validate_config": ("._tracker", "validate_config"),
}

__all__ = [
    "AttachResult",
    "Drawing",
    "SearchResult",
    "attach",
    "attach_to",
    "change_state",
    "check_drawing",
    "config_path",
    "configured_key_pattern",
    "dispatch",
    "dispatch_output",
    "edit",
    "load_key_pattern",
    "placeholder",
    "preflight",
    "prepare",
    "read_fields",
    "read_state",
    "read_text",
    "run_verb",
    "search",
    "validate_config",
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
