"""Evidence and derivation: what has happened, based on what the durable
artifacts prove.

Most of this context's modules still sit flat under `wfctl/`, placed here by
the import check's baseline, and move in under #768. The event log and the
approval mode moved first, because session continuity reads both and the
status code reads both, and evidence may not import session continuity.

Other contexts import from this package, never from a module inside it
(`docs/architecture/contexts-are-packages.md`). Each re-export loads on first
use. The worktree guard imports evidence modules before every shell command
an agent runs, and the restart hook runs on every reply end, so an eager import
here would add its cost to both.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._overrides import (
        OverrideError,
        Panel,
        REVIEWER_MODELS,
        Change,
        Refused,
        Request,
        change_overrides,
        apply_overrides,
        load_overrides,
        override_path,
        locking_overrides,
        save_overrides,
    )
    from ._events import (
        WAITING,
        StandingBlock,
        identity,
        last_session_id,
        last_stop,
        last_stop_event,
        logs_replies,
        open_question,
        open_question_event,
        read_events,
        record_blocked,
        record_outward_action,
        record_worktree_span,
        session_open_for,
        session_started,
        standing_blocks,
        worktree_created,
    )
    from ._timings import (
        compute_summary,
        load_branch_events,
        main_checkout_branch,
        read_open_worktrees,
        render_summary,
    )
    from ._prompted import PROMPTED, Prompted, bob_host, claude_code_shell, codex_shell, prompted_host, prompted_match
    from ._deliveries import (
        Delivery,
        DeliveryError,
        Issue,
        SignOff,
        add_rounds,
        check_number,
        earlier_name_runs,
        issue_lock,
        issue_of,
        open_delivery,
        read_deliveries,
        read_run,
        runs_by_name,
        standing,
    )
    from ._mode import (
        MODE_NAME,
        ModeChange,
        auto_approve,
        grant_auto_approve,
        holding_mode,
        last_change,
        newest_is_grant,
        revoke_auto_approve,
        revoked,
    )
    from ._pre_open import CHECKS, Problem, assess, load_result, run_checks, write_result
    from ._import_check import IMPORT_CHECK_SCRIPT
    from ._faults import faults_config_problems, list_faults, run_faults, run_probe
    from ._findings import FindingsRefused, finding_reader, record_findings
    from ._rounds import REVIEWS, record_round, undecided_majors
    from ._measure import UnknownFormat, collect, collect_if_enrolled, compact
    from ._measure._render import render
    from ._corrections import BadJudgment, CountNotRun, count_corrections

_LAZY = {
    "WAITING": "._events",
    "StandingBlock": "._events",
    "identity": "._events",
    "last_session_id": "._events",
    "last_stop": "._events",
    "last_stop_event": "._events",
    "logs_replies": "._events",
    "open_question": "._events",
    "open_question_event": "._events",
    "read_events": "._events",
    "record_blocked": "._events",
    "record_outward_action": "._events",
    "record_worktree_span": "._events",
    "session_open_for": "._events",
    "session_started": "._events",
    "standing_blocks": "._events",
    "worktree_created": "._events",
    "compute_summary": "._timings",
    "load_branch_events": "._timings",
    "main_checkout_branch": "._timings",
    "read_open_worktrees": "._timings",
    "render_summary": "._timings",
    "Delivery": "._deliveries",
    "DeliveryError": "._deliveries",
    "Issue": "._deliveries",
    "SignOff": "._deliveries",
    "add_rounds": "._deliveries",
    "check_number": "._deliveries",
    "earlier_name_runs": "._deliveries",
    "issue_lock": "._deliveries",
    "issue_of": "._deliveries",
    "open_delivery": "._deliveries",
    "read_deliveries": "._deliveries",
    "read_run": "._deliveries",
    "runs_by_name": "._deliveries",
    "standing": "._deliveries",
    "MODE_NAME": "._mode",
    "ModeChange": "._mode",
    "auto_approve": "._mode",
    "grant_auto_approve": "._mode",
    "holding_mode": "._mode",
    "last_change": "._mode",
    "newest_is_grant": "._mode",
    "revoke_auto_approve": "._mode",
    "revoked": "._mode",
    "PROMPTED": "._prompted",
    "Prompted": "._prompted",
    "bob_host": "._prompted",
    "codex_shell": "._prompted",
    "claude_code_shell": "._prompted",
    "prompted_host": "._prompted",
    "prompted_match": "._prompted",
    "CHECKS": "._pre_open",
    "Problem": "._pre_open",
    "assess": "._pre_open",
    "load_result": "._pre_open",
    "run_checks": "._pre_open",
    "write_result": "._pre_open",
    "IMPORT_CHECK_SCRIPT": "._import_check",
    "faults_config_problems": "._faults",
    "run_faults": "._faults",
    "list_faults": "._faults",
    "OverrideError": "._overrides",
    "Panel": "._overrides",
    "REVIEWER_MODELS": "._overrides",
    "Change": "._overrides",
    "Refused": "._overrides",
    "Request": "._overrides",
    "change_overrides": "._overrides",
    "apply_overrides": "._overrides",
    "load_overrides": "._overrides",
    "override_path": "._overrides",
    "locking_overrides": "._overrides",
    "save_overrides": "._overrides",
    "run_probe": "._faults",
    "FindingsRefused": "._findings",
    "record_findings": "._findings",
    "finding_reader": "._findings",
    "REVIEWS": "._rounds",
    "record_round": "._rounds",
    "undecided_majors": "._rounds",
    "collect": "._measure",
    "collect_if_enrolled": "._measure",
    "compact": "._measure",
    "UnknownFormat": "._measure",
    "render": "._measure._render",
    "BadJudgment": "._corrections",
    "CountNotRun": "._corrections",
    "count_corrections": "._corrections",
}

__all__ = [
    "OverrideError",
    "Panel",
    "REVIEWER_MODELS",
    "Change",
    "Refused",
    "Request",
    "change_overrides",
    "apply_overrides",
    "load_overrides",
    "override_path",
    "locking_overrides",
    "save_overrides",
    "WAITING",
    "StandingBlock",
    "identity",
    "last_session_id",
    "last_stop",
    "last_stop_event",
    "logs_replies",
    "open_question",
    "open_question_event",
    "read_events",
    "record_blocked",
    "record_outward_action",
    "record_worktree_span",
    "session_open_for",
    "session_started",
    "standing_blocks",
    "worktree_created",
    "compute_summary",
    "load_branch_events",
    "main_checkout_branch",
    "read_open_worktrees",
    "render_summary",
    "Delivery",
    "DeliveryError",
    "Issue",
    "SignOff",
    "add_rounds",
    "check_number",
    "earlier_name_runs",
    "issue_lock",
    "issue_of",
    "open_delivery",
    "read_deliveries",
    "read_run",
    "runs_by_name",
    "standing",
    "MODE_NAME",
    "ModeChange",
    "auto_approve",
    "grant_auto_approve",
    "holding_mode",
    "last_change",
    "newest_is_grant",
    "revoke_auto_approve",
    "revoked",
    "PROMPTED",
    "Prompted",
    "bob_host",
    "codex_shell",
    "claude_code_shell",
    "prompted_host",
    "prompted_match",
    "CHECKS",
    "Problem",
    "assess",
    "load_result",
    "run_checks",
    "write_result",
    "IMPORT_CHECK_SCRIPT",
    "faults_config_problems",
    "run_faults",
    "list_faults",
    "run_probe",
    "FindingsRefused",
    "record_findings",
    "finding_reader",
    "REVIEWS",
    "record_round",
    "undecided_majors",
    "collect",
    "collect_if_enrolled",
    "compact",
    "UnknownFormat",
    "render",
    "BadJudgment",
    "CountNotRun",
    "count_corrections",
]


def __getattr__(name: str) -> object:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return list(__all__)
