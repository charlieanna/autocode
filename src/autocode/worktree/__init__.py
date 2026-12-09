"""Clean-core Git worktree management, source-tree SHA pinning, and verified PR receipts.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

from .manager import (
    DEFAULT_GIT_IDENTITY,
    DeliveryResult,
    TaskWorktree,
    WorktreeInfo,
    create_task_worktree,
    default_worktrees_root,
    deliver_to_branch,
    list_task_worktrees,
    remove_task_worktree,
    slugify_task,
)
from .receipt import (
    GapWaiver,
    PRReceipt,
    ReceiptError,
    ReceiptMode,
    build_pr_receipt,
    render_pr_markdown,
    write_pr_receipt,
)
from .tree_sha import (
    DiffSummary,
    EntryKind,
    SourceEntry,
    SourceTreeSnapshot,
    WorktreeError,
    changed_paths_between,
    clean_git_env,
    diff_workspace_against_commit,
    run_git,
    should_ignore_source_rel,
    snapshot_source_tree,
    validate_workspace_rel,
    verify_tree_pin,
)

__all__ = [
    "DEFAULT_GIT_IDENTITY",
    "DeliveryResult",
    "DiffSummary",
    "EntryKind",
    "GapWaiver",
    "PRReceipt",
    "ReceiptError",
    "ReceiptMode",
    "SourceEntry",
    "SourceTreeSnapshot",
    "TaskWorktree",
    "WorktreeError",
    "WorktreeInfo",
    "build_pr_receipt",
    "changed_paths_between",
    "clean_git_env",
    "create_task_worktree",
    "default_worktrees_root",
    "deliver_to_branch",
    "diff_workspace_against_commit",
    "list_task_worktrees",
    "remove_task_worktree",
    "render_pr_markdown",
    "run_git",
    "should_ignore_source_rel",
    "slugify_task",
    "snapshot_source_tree",
    "validate_workspace_rel",
    "verify_tree_pin",
    "write_pr_receipt",
]
