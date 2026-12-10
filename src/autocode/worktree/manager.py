"""Clean, isolated Git worktree lifecycle and crash-safe branch delivery.

- Every unattended task starts in an isolated detached worktree under
  ``<project_root>/.autocode/worktrees/<slug>`` at committed ``base_commit``,
  leaving the user's primary checkout completely untouched.
- ``deliver_to_branch`` builds a commit strictly through a private scratch
  ``GIT_INDEX_FILE`` and updates ``refs/heads/<branch>`` atomically without
  moving the worktree's detached ``HEAD`` (crash-repeatable and idempotent).
- ``remove_task_worktree`` refuses to touch the primary checkout or escape
  ``worktrees_root``, optionally archiving ``.autocode/`` run logs first.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .tree_sha import (
    WorktreeError,
    run_git,
    should_ignore_source_rel,
    snapshot_source_tree,
    validate_workspace_rel,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")
_DEP_DIRS: tuple[str, ...] = ("node_modules", ".venv", "venv", "vendor", "target")

DEFAULT_GIT_IDENTITY: dict[str, str] = {
    "GIT_AUTHOR_NAME": "AutoCode",
    "GIT_AUTHOR_EMAIL": "autocode@localhost",
    "GIT_COMMITTER_NAME": "AutoCode",
    "GIT_COMMITTER_EMAIL": "autocode@localhost",
}


@dataclass(frozen=True, slots=True)
class TaskWorktree:
    """Descriptor for one isolated task worktree."""

    project_root: Path
    worktree_path: Path
    branch_name: str
    base_commit: str
    slug: str


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """Result of committing a verified worktree snapshot onto its task branch."""

    branch_name: str
    commit_sha: str
    parent_commit: str
    source_tree_sha256: str
    changed_file_count: int


@dataclass(frozen=True, slots=True)
class WorktreeInfo:
    """Read-only status of an existing managed task worktree."""

    slug: str
    worktree_path: Path
    branch_name: str
    head_commit: str
    branch_commit: str | None
    source_tree_sha256: str


def default_worktrees_root(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".autocode" / "worktrees"


def slugify_task(task: str, *, suffix_seed: str = "") -> str:
    """Create a deterministic, filesystem- and Git-ref-safe slug for ``task``."""
    base = _SLUG_CLEAN_RE.sub("-", (task or "").strip().lower()).strip("-")
    if not base:
        base = "task"
    base = base[:40].rstrip("-") or "task"
    seed = f"{task}\0{suffix_seed}".encode()
    digest = hashlib.sha256(seed).hexdigest()[:10]
    return f"{base}-{digest}"


def _resolve_repo_root(path: Path) -> Path:
    raw = run_git(Path(path).resolve(), ("rev-parse", "--show-toplevel")).stdout.decode("utf-8").strip()
    if not raw:
        raise WorktreeError(f"not inside a git repository: {path}")
    return Path(raw).resolve()


def _validate_managed_path(worktrees_root: Path, slug: str) -> Path:
    if not _SAFE_SLUG_RE.fullmatch(slug) or ".." in slug:
        raise WorktreeError(f"unsafe worktree slug: {slug!r}")
    root_resolved = worktrees_root.resolve()
    candidate = root_resolved / slug
    if candidate.is_symlink() or not candidate.is_relative_to(root_resolved):
        raise WorktreeError(f"worktree path escapes worktrees root: {candidate}")
    return candidate


def _ensure_local_git_exclude(repo_root: Path, wt_root: Path) -> None:
    """Keep local worktree storage invisible to ``git status`` without modifying tracked ``.gitignore``."""
    if not wt_root.is_relative_to(repo_root) or wt_root == repo_root:
        return
    rel_parts = wt_root.relative_to(repo_root).parts
    if not rel_parts:
        return
    entry = f"{rel_parts[0]}/"
    ignored = run_git(repo_root, ("check-ignore", "-q", entry), check=False)
    if ignored.returncode == 0:
        return
    raw_common = run_git(repo_root, ("rev-parse", "--git-common-dir")).stdout.decode("utf-8").strip()
    if not raw_common:
        return
    common_dir = Path(raw_common)
    if not common_dir.is_absolute():
        common_dir = (repo_root / common_dir).resolve()
    exclude_path = common_dir / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    existing_lines = {ln.strip() for ln in existing.splitlines()}
    if entry in existing_lines or rel_parts[0] in existing_lines:
        return
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    with exclude_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{prefix}{entry}\n")


def create_task_worktree(
    project_root: Path,
    task: str,
    *,
    base_ref: str = "HEAD",
    worktrees_root: Path | None = None,
    slug: str | None = None,
    suffix_seed: str = "",
) -> TaskWorktree:
    """Create an isolated detached Git worktree at ``base_ref`` without touching ``project_root``."""
    repo_root = _resolve_repo_root(project_root)
    base_commit = run_git(repo_root, ("rev-parse", "--verify", f"{base_ref}^{{commit}}")).stdout.decode("ascii").strip()
    wt_root = worktrees_root.resolve() if worktrees_root is not None else default_worktrees_root(repo_root)
    _ensure_local_git_exclude(repo_root, wt_root)
    wt_root.mkdir(parents=True, exist_ok=True)
    chosen_slug = slug if slug is not None else slugify_task(task, suffix_seed=suffix_seed)
    wt_path = _validate_managed_path(wt_root, chosen_slug)
    if wt_path.exists():
        raise WorktreeError(f"task worktree path already exists: {wt_path}")

    branch_name = f"autocode/{chosen_slug}"
    run_git(repo_root, ("worktree", "add", "--detach", str(wt_path), base_commit))
    return TaskWorktree(
        project_root=repo_root,
        worktree_path=wt_path.resolve(),
        branch_name=branch_name,
        base_commit=base_commit,
        slug=chosen_slug,
    )


def deliver_to_branch(
    worktree: TaskWorktree,
    message: str,
    *,
    expected_tree_sha256: str | None = None,
    git_identity: dict[str, str] | None = None,
) -> DeliveryResult:
    """Commit the worktree's exact verified files onto ``worktree.branch_name`` via a private index.

    - Fails closed if ``expected_tree_sha256`` does not match the live worktree snapshot.
    - Leaves the worktree's detached ``HEAD`` untouched at ``worktree.base_commit``.
    - Excludes ``.autocode/``, ``.git/``, and cache/dependency directories from the branch commit.
    """
    ws = worktree.worktree_path.resolve()
    snap = snapshot_source_tree(ws)
    if expected_tree_sha256 is not None and snap.sha256 != expected_tree_sha256.strip().lower():
        raise WorktreeError(
            f"cannot deliver worktree: source_tree_sha256 drifted "
            f"(expected {expected_tree_sha256}, actual {snap.sha256})"
        )
    commit_msg = (message or "").strip()
    if not commit_msg:
        raise WorktreeError("delivery commit message must be non-empty")

    base_snap_raw = run_git(ws, ("ls-tree", "-r", "-z", "--name-only", worktree.base_commit)).stdout
    base_names = {os.fsdecode(part) for part in base_snap_raw.split(b"\0") if part}

    with tempfile.TemporaryDirectory(prefix="autocode-deliver-idx-") as tmp_str:
        index_file = Path(tmp_str) / "index"
        idx_env = {**DEFAULT_GIT_IDENTITY, **(git_identity or {}), "GIT_INDEX_FILE": str(index_file)}
        run_git(ws, ("read-tree", worktree.base_commit), env=idx_env)

        # Remove tracked files that were deleted in the worktree (excluding ignored metadata paths).
        removed = sorted(name for name in base_names if not should_ignore_source_rel(name) and name not in snap.entries)
        if removed:
            run_git(
                ws,
                ("update-index", "--force-remove", "-z", "--stdin"),
                env=idx_env,
                input_bytes=b"\0".join(os.fsencode(r) for r in removed) + b"\0",
            )

        # Stage every verified file/symlink entry from the live worktree using explicit blob/link hashes.
        for rel, entry in sorted(snap.entries.items()):
            target = validate_workspace_rel(ws, rel)
            if entry.kind == "symlink":
                link_bytes = os.fsencode(os.readlink(target))
                blob_sha = (
                    run_git(ws, ("hash-object", "-w", "--stdin"), env=idx_env, input_bytes=link_bytes)
                    .stdout.decode("ascii")
                    .strip()
                )
                mode = "120000"
            else:
                blob_sha = (
                    run_git(ws, ("hash-object", "-w", "--", str(target)), env=idx_env).stdout.decode("ascii").strip()
                )
                mode = "100755" if entry.executable else "100644"
            run_git(ws, ("update-index", "--add", "--cacheinfo", f"{mode},{blob_sha},{rel}"), env=idx_env)

        tree_sha = run_git(ws, ("write-tree",), env=idx_env).stdout.decode("ascii").strip()

        # Check if branch already points to an existing commit with the exact same tree + parent (idempotent!).
        ref_name = f"refs/heads/{worktree.branch_name}"
        existing_ref = run_git(worktree.project_root, ("rev-parse", "--verify", "-q", ref_name), check=False)
        parent_commit = worktree.base_commit
        if existing_ref.returncode == 0 and existing_ref.stdout.strip():
            prev_commit = existing_ref.stdout.decode("ascii").strip()
            prev_tree = (
                run_git(worktree.project_root, ("rev-parse", f"{prev_commit}^{{tree}}")).stdout.decode("ascii").strip()
            )
            if prev_tree == tree_sha:
                return DeliveryResult(
                    branch_name=worktree.branch_name,
                    commit_sha=prev_commit,
                    parent_commit=parent_commit,
                    source_tree_sha256=snap.sha256,
                    changed_file_count=len(snap.entries),
                )
            parent_commit = prev_commit

        commit_sha = (
            run_git(
                worktree.project_root,
                ("commit-tree", tree_sha, "-p", parent_commit, "-m", commit_msg),
                env=idx_env,
            )
            .stdout.decode("ascii")
            .strip()
        )
        run_git(worktree.project_root, ("update-ref", ref_name, commit_sha), env=idx_env)

    return DeliveryResult(
        branch_name=worktree.branch_name,
        commit_sha=commit_sha,
        parent_commit=parent_commit,
        source_tree_sha256=snap.sha256,
        changed_file_count=len(snap.entries),
    )


def list_task_worktrees(
    project_root: Path,
    *,
    worktrees_root: Path | None = None,
) -> list[WorktreeInfo]:
    """List managed AutoCode task worktrees under ``worktrees_root``."""
    repo_root = _resolve_repo_root(project_root)
    wt_root = worktrees_root.resolve() if worktrees_root is not None else default_worktrees_root(repo_root)
    if not wt_root.is_dir():
        return []
    found: list[WorktreeInfo] = []
    for child in sorted(wt_root.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        if not (child / ".git").exists():
            continue
        slug = child.name
        branch_name = f"autocode/{slug}"
        head_proc = run_git(child, ("rev-parse", "HEAD"), check=False)
        head_sha = head_proc.stdout.decode("ascii").strip() if head_proc.returncode == 0 else ""
        ref_proc = run_git(repo_root, ("rev-parse", "--verify", "-q", f"refs/heads/{branch_name}"), check=False)
        branch_sha = ref_proc.stdout.decode("ascii").strip() if ref_proc.returncode == 0 else None
        snap = snapshot_source_tree(child)
        found.append(
            WorktreeInfo(
                slug=slug,
                worktree_path=child.resolve(),
                branch_name=branch_name,
                head_commit=head_sha,
                branch_commit=branch_sha,
                source_tree_sha256=snap.sha256,
            )
        )
    return found


def remove_task_worktree(
    project_root: Path,
    worktree_path: Path,
    *,
    worktrees_root: Path | None = None,
    archive_dir: Path | None = None,
) -> None:
    """Safely remove one managed task worktree, optionally archiving its ``.autocode/`` run records first."""
    repo_root = _resolve_repo_root(project_root)
    wt_root = worktrees_root.resolve() if worktrees_root is not None else default_worktrees_root(repo_root)
    target = Path(worktree_path).resolve()
    if target in (repo_root, wt_root) or not target.is_relative_to(wt_root):
        raise WorktreeError(f"refusing to remove path outside managed worktrees root {wt_root}: {target}")

    if archive_dir is not None:
        meta_src = target / ".autocode"
        if meta_src.is_dir() and not meta_src.is_symlink():
            dest = Path(archive_dir).resolve() / target.name
            if dest.exists():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(meta_src, dest, symlinks=True)

    # Unlink symlinked dependency directories so removal never touches shared caches.
    if target.is_dir():
        for dep_name in _DEP_DIRS:
            dep = target / dep_name
            if dep.is_symlink():
                dep.unlink()

    run_git(repo_root, ("worktree", "remove", "--force", str(target)), check=False)
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    with contextlib.suppress(WorktreeError):
        run_git(repo_root, ("worktree", "prune"))
