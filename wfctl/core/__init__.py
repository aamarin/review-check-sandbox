"""The shared core: the repo, branch, and trunk lookups every context needs.

This package holds the lookups for the repo, the branch, the trunk, the spec
and state dirs, and the arch root, along with atomic writes, the event log's
append helper, the install manifest, and the markdown fence walker. It belongs
to no context, so any context may import it, and it imports no context
(`docs/architecture/contexts-are-packages.md`). It may import `wfctl.tracker`,
the other shared package.

Callers import from this package, never from a module inside it. Each
re-export loads on first use, because the worktree guard imports this package
on every shell command an agent runs, and an eager import here would load all
four modules for each of those commands.

A few names are re-exported under a longer name than the module gives them.
`walk_markdown` is `_md.walk`, `walk_markdown_lines` is `_md.walk_lines`, and
`MarkdownLine` is `_md.Line`, since `walk` and `Line` alone don't say what they
walk.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._io import append_event, write_atomic
    from ._manifest import BASE_SKILL_ROOT, MANIFEST_PATH, load_manifest, save_manifest
    from ._md import Line as MarkdownLine
    from ._md import closes_fence, opens_fence
    from ._md import walk as walk_markdown
    from ._md import walk_lines as walk_markdown_lines
    from ._paths import (
        DEFAULT_KEY_PATTERN,
        DESIGN_DIR,
        DOMAIN_DIR,
        DRAWINGS_DIR,
        IMPLEMENTATION_DIR,
        SAVED_WORK_DIR,
        SAVED_WORK_STAGING_DIR,
        SPEC_DIR_OVERRIDE,
        SECURITY_FINDINGS_KEY,
        STATE_DIR_OVERRIDE,
        TRUNK_KEY,
        VIEWS_DIR,
        arch_location,
        arch_root,
        blob_text,
        claim_conflicts,
        decided_on_this_branch,
        declared_trunk,
        declared_trunk_problems,
        design_record_checks,
        design_record_checks_problems,
        extract_issue_key,
        feature_dir,
        get_repo_root,
        is_bare_layout,
        is_detached,
        is_in_tree,
        is_main_checkout,
        is_moved_save,
        security_findings_problems,
        is_own_spec_dir,
        main_checkout,
        moved_save_name,
        non_record_subtrees,
        offline_git,
        base_copy_of,
        inherited_git_location,
        without_git_location,
        names_in_tree,
        on_trunk_at_base,
        project_name,
        records_on_this_branch,
        resolve_agent_dir,
        resolve_branch,
        resolve_declared,
        resolve_round_dir,
        resolve_spec_dir,
        spec_root,
        spec_root_declaration,
        spec_scan,
        state_dir_pinned,
        state_root,
        touched_on_this_branch,
        trunk_branch,
        trunk_merge_base,
        uncommitted_records,
        worktree_branches,
    )
    from ._private import (
        MARKS_FOLDER,
        SYNC_FINDINGS_KEY,
        PrivateFolderRefused,
        checkout_id,
        open_private_folder,
        private_dir,
        private_root,
        record_checkout,
        recorded_checkouts,
        sync_findings_problems,
    )

# Each public name, and the module and attribute it comes from.
_LAZY = {
    "append_event": ("._io", "append_event"),
    "write_atomic": ("._io", "write_atomic"),
    "BASE_SKILL_ROOT": ("._manifest", "BASE_SKILL_ROOT"),
    "MANIFEST_PATH": ("._manifest", "MANIFEST_PATH"),
    "load_manifest": ("._manifest", "load_manifest"),
    "save_manifest": ("._manifest", "save_manifest"),
    "MarkdownLine": ("._md", "Line"),
    "closes_fence": ("._md", "closes_fence"),
    "opens_fence": ("._md", "opens_fence"),
    "walk_markdown": ("._md", "walk"),
    "walk_markdown_lines": ("._md", "walk_lines"),
    "DEFAULT_KEY_PATTERN": ("._paths", "DEFAULT_KEY_PATTERN"),
    "DESIGN_DIR": ("._paths", "DESIGN_DIR"),
    "DOMAIN_DIR": ("._paths", "DOMAIN_DIR"),
    "DRAWINGS_DIR": ("._paths", "DRAWINGS_DIR"),
    "IMPLEMENTATION_DIR": ("._paths", "IMPLEMENTATION_DIR"),
    "SAVED_WORK_DIR": ("._paths", "SAVED_WORK_DIR"),
    "SAVED_WORK_STAGING_DIR": ("._paths", "SAVED_WORK_STAGING_DIR"),
    "SPEC_DIR_OVERRIDE": ("._paths", "SPEC_DIR_OVERRIDE"),
    "SECURITY_FINDINGS_KEY": ("._paths", "SECURITY_FINDINGS_KEY"),
    "STATE_DIR_OVERRIDE": ("._paths", "STATE_DIR_OVERRIDE"),
    "TRUNK_KEY": ("._paths", "TRUNK_KEY"),
    "VIEWS_DIR": ("._paths", "VIEWS_DIR"),
    "arch_location": ("._paths", "arch_location"),
    "arch_root": ("._paths", "arch_root"),
    "blob_text": ("._paths", "blob_text"),
    "claim_conflicts": ("._paths", "claim_conflicts"),
    "decided_on_this_branch": ("._paths", "decided_on_this_branch"),
    "declared_trunk": ("._paths", "declared_trunk"),
    "security_findings_problems": ("._paths", "security_findings_problems"),
    "declared_trunk_problems": ("._paths", "declared_trunk_problems"),
    "design_record_checks": ("._paths", "design_record_checks"),
    "design_record_checks_problems": ("._paths", "design_record_checks_problems"),
    "extract_issue_key": ("._paths", "extract_issue_key"),
    "feature_dir": ("._paths", "feature_dir"),
    "get_repo_root": ("._paths", "get_repo_root"),
    "is_bare_layout": ("._paths", "is_bare_layout"),
    "is_detached": ("._paths", "is_detached"),
    "is_in_tree": ("._paths", "is_in_tree"),
    "is_main_checkout": ("._paths", "is_main_checkout"),
    "is_moved_save": ("._paths", "is_moved_save"),
    "is_own_spec_dir": ("._paths", "is_own_spec_dir"),
    "main_checkout": ("._paths", "main_checkout"),
    "moved_save_name": ("._paths", "moved_save_name"),
    "non_record_subtrees": ("._paths", "non_record_subtrees"),
    "offline_git": ("._paths", "offline_git"),
    "project_name": ("._paths", "project_name"),
    "base_copy_of": ("._paths", "base_copy_of"),
    "inherited_git_location": ("._paths", "inherited_git_location"),
    "without_git_location": ("._paths", "without_git_location"),
    "names_in_tree": ("._paths", "names_in_tree"),
    "on_trunk_at_base": ("._paths", "on_trunk_at_base"),
    "records_on_this_branch": ("._paths", "records_on_this_branch"),
    "resolve_agent_dir": ("._paths", "resolve_agent_dir"),
    "resolve_branch": ("._paths", "resolve_branch"),
    "resolve_declared": ("._paths", "resolve_declared"),
    "resolve_round_dir": ("._paths", "resolve_round_dir"),
    "resolve_spec_dir": ("._paths", "resolve_spec_dir"),
    "spec_root": ("._paths", "spec_root"),
    "spec_root_declaration": ("._paths", "spec_root_declaration"),
    "spec_scan": ("._paths", "spec_scan"),
    "state_dir_pinned": ("._paths", "state_dir_pinned"),
    "state_root": ("._paths", "state_root"),
    "touched_on_this_branch": ("._paths", "touched_on_this_branch"),
    "trunk_branch": ("._paths", "trunk_branch"),
    "trunk_merge_base": ("._paths", "trunk_merge_base"),
    "uncommitted_records": ("._paths", "uncommitted_records"),
    "worktree_branches": ("._paths", "worktree_branches"),
    "PrivateFolderRefused": ("._private", "PrivateFolderRefused"),
    "open_private_folder": ("._private", "open_private_folder"),
    "private_dir": ("._private", "private_dir"),
    "private_root": ("._private", "private_root"),
    "MARKS_FOLDER": ("._private", "MARKS_FOLDER"),
    "checkout_id": ("._private", "checkout_id"),
    "record_checkout": ("._private", "record_checkout"),
    "recorded_checkouts": ("._private", "recorded_checkouts"),
    "SYNC_FINDINGS_KEY": ("._private", "SYNC_FINDINGS_KEY"),
    "sync_findings_problems": ("._private", "sync_findings_problems"),
}

__all__ = [
    "append_event",
    "write_atomic",
    "BASE_SKILL_ROOT",
    "MANIFEST_PATH",
    "load_manifest",
    "save_manifest",
    "MarkdownLine",
    "closes_fence",
    "opens_fence",
    "walk_markdown",
    "walk_markdown_lines",
    "DEFAULT_KEY_PATTERN",
    "DESIGN_DIR",
    "DOMAIN_DIR",
    "DRAWINGS_DIR",
    "IMPLEMENTATION_DIR",
    "SAVED_WORK_DIR",
    "SAVED_WORK_STAGING_DIR",
    "SPEC_DIR_OVERRIDE",
    "SECURITY_FINDINGS_KEY",
    "STATE_DIR_OVERRIDE",
    "TRUNK_KEY",
    "VIEWS_DIR",
    "arch_location",
    "arch_root",
    "blob_text",
    "claim_conflicts",
    "decided_on_this_branch",
    "declared_trunk",
    "declared_trunk_problems",
    "security_findings_problems",
    "design_record_checks",
    "design_record_checks_problems",
    "extract_issue_key",
    "feature_dir",
    "get_repo_root",
    "is_bare_layout",
    "is_detached",
    "is_in_tree",
    "is_main_checkout",
    "is_moved_save",
    "is_own_spec_dir",
    "main_checkout",
    "moved_save_name",
    "non_record_subtrees",
    "offline_git",
    "project_name",
    "base_copy_of",
    "inherited_git_location",
    "without_git_location",
    "names_in_tree",
    "on_trunk_at_base",
    "records_on_this_branch",
    "resolve_agent_dir",
    "resolve_branch",
    "resolve_declared",
    "resolve_round_dir",
    "resolve_spec_dir",
    "spec_root",
    "spec_root_declaration",
    "spec_scan",
    "state_dir_pinned",
    "state_root",
    "touched_on_this_branch",
    "trunk_branch",
    "trunk_merge_base",
    "uncommitted_records",
    "worktree_branches",
    "PrivateFolderRefused",
    "open_private_folder",
    "private_dir",
    "private_root",
    "MARKS_FOLDER",
    "checkout_id",
    "record_checkout",
    "recorded_checkouts",
    "SYNC_FINDINGS_KEY",
    "sync_findings_problems",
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
