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
import json
import re
import shutil
import tempfile
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from .tree_sha import (
    WorktreeError,
    run_git,
    snapshot_source_tree,
    stage_verified_snapshot_tree,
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


def _escape_gitignore_pattern(rel_posix: str) -> str:
    """Escape Git ignore metacharacters so a custom worktree root rule matches literally."""
    out: list[str] = []
    for ch in rel_posix:
        if ch in ("\\", "*", "?", "[", "]"):
            out.append("\\" + ch)
        else:
            out.append(ch)
    escaped = "".join(out)
    if escaped.startswith(("#", "!")):
        escaped = "\\" + escaped
    return escaped


def _ensure_local_git_exclude(repo_root: Path, wt_root: Path) -> None:
    """Keep local worktree storage invisible to ``git status`` via a root-anchored ``info/exclude`` rule."""
    if not wt_root.is_relative_to(repo_root) or wt_root == repo_root:
        return
    rel = wt_root.relative_to(repo_root)
    if not rel.parts:
        return
    # Default `.autocode/worktrees` excludes `/.autocode/`; custom roots exclude ONLY their exact path.
    if wt_root == default_worktrees_root(repo_root):
        rel_target = ".autocode"
    else:
        rel_target = rel.as_posix()
    probe = f"{rel_target}/"
    ignored = run_git(repo_root, ("check-ignore", "-q", probe), check=False)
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
    entry = f"/{_escape_gitignore_pattern(rel_target)}/"
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
    existing_lines = {ln.strip() for ln in existing.splitlines()}
    if entry not in existing_lines:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        with exclude_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}{entry}\n")
    # Verify Git actually honors the exclude rule (catches overriding negation rules in .gitignore).
    recheck = run_git(repo_root, ("check-ignore", "-q", probe), check=False)
    if recheck.returncode != 0:
        raise WorktreeError(
            f"worktree directory {probe!r} is still not ignored by Git (possible negation rule in .gitignore)"
        )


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
    raw_wt_root = worktrees_root if worktrees_root is not None else default_worktrees_root(repo_root)
    if raw_wt_root.is_symlink() or (worktrees_root is None and (repo_root / ".autocode").is_symlink()):
        raise WorktreeError(f"refusing symlinked worktrees root: {raw_wt_root}")
    wt_root = raw_wt_root.resolve()
    _ensure_local_git_exclude(repo_root, wt_root)
    wt_root.mkdir(parents=True, exist_ok=True)
    chosen_slug = slug if slug is not None else slugify_task(task, suffix_seed=suffix_seed)
    wt_path = _validate_managed_path(wt_root, chosen_slug)
    if wt_path.exists():
        raise WorktreeError(f"task worktree path already exists: {wt_path}")

    branch_name = f"autocode/{chosen_slug}"
    run_git(repo_root, ("worktree", "add", "--detach", str(wt_path), base_commit))
    resolved_wt = wt_path.resolve()
    _mark_managed_worktree(resolved_wt, slug=chosen_slug, branch_name=branch_name)
    _link_ignored_project_deps(repo_root, resolved_wt)
    return TaskWorktree(
        project_root=repo_root,
        worktree_path=resolved_wt,
        branch_name=branch_name,
        base_commit=base_commit,
        slug=chosen_slug,
    )


def _is_populated_dep_dir(name: str, path: Path) -> bool:
    if not path.is_dir():
        return False
    if name in (".venv", "venv"):
        return (
            (path / "bin" / "python").is_file()
            or (path / "bin" / "python3").is_file()
            or (path / "Scripts" / "python.exe").is_file()
        )
    if name == "node_modules":
        if (path / ".bin").is_dir():
            return True
        try:
            return any(not child.name.startswith(".") for child in path.iterdir())
        except OSError:
            return False
    return True


def _ensure_local_exclude_entry(repo_root: Path, entry: str) -> None:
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
    if entry not in existing_lines:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        with exclude_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}{entry}\n")


def _link_ignored_project_deps(repo_root: Path, worktree_path: Path) -> None:
    """Symlink populated gitignored dependency dirs (``.venv``, ``node_modules``) into the new worktree."""
    for name in ("node_modules", ".venv", "venv"):
        src = repo_root / name
        dst = worktree_path / name
        if dst.exists() or dst.is_symlink() or not _is_populated_dep_dir(name, src):
            continue
        # Only link inside the worktree when Git already ignores this dependency directory.
        ignored_dir = run_git(repo_root, ("check-ignore", "-q", f"{name}/"), check=False).returncode == 0
        ignored_name = run_git(repo_root, ("check-ignore", "-q", name), check=False).returncode == 0
        if not (ignored_dir or ignored_name):
            continue
        with contextlib.suppress(OSError):
            dst.symlink_to(src.resolve())
        # A `.gitignore` pattern with trailing slash (e.g. `.venv/`) ignores directories but NOT symlinks;
        # verify the symlink is ignored inside the worktree and add a local non-tracked `/{name}` exclude if needed.
        if dst.is_symlink() and run_git(worktree_path, ("check-ignore", "-q", name), check=False).returncode != 0:
            _ensure_local_exclude_entry(repo_root, f"/{name}")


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

    with tempfile.TemporaryDirectory(prefix="autocode-deliver-idx-") as tmp_str:
        index_file = Path(tmp_str) / "index"
        idx_env = {**DEFAULT_GIT_IDENTITY, **(git_identity or {}), "GIT_INDEX_FILE": str(index_file)}

        # Stage ONLY verified raw bytes (--no-filters) & modes, preserving unchanged 160000 submodule gitlinks
        # and any pre-existing git-tracked files under ignored prefixes (e.g. tracked venv/ files).
        tree_sha = stage_verified_snapshot_tree(
            ws,
            ws,
            snap,
            env=idx_env,
            preserve_gitlinks_from=worktree.base_commit,
            preserve_ignored_tracked=True,
        )

        # Compare-and-swap branch publication: check current ref OID and enforce expected old OID on update-ref.
        ref_name = f"refs/heads/{worktree.branch_name}"
        existing_ref = run_git(worktree.project_root, ("rev-parse", "--verify", "-q", ref_name), check=False)
        parent_commit = worktree.base_commit
        expected_old_oid = "0" * 40
        if existing_ref.returncode == 0 and existing_ref.stdout.strip():
            prev_commit = existing_ref.stdout.decode("ascii").strip()
            expected_old_oid = prev_commit
            prev_tree = (
                run_git(worktree.project_root, ("rev-parse", f"{prev_commit}^{{tree}}")).stdout.decode("ascii").strip()
            )
            parents_line = (
                run_git(worktree.project_root, ("rev-list", "--parents", "-n", "1", prev_commit))
                .stdout.decode("ascii")
                .strip()
                .split()
            )
            prev_parents = parents_line[1:]
            if prev_tree == tree_sha and prev_parents == [worktree.base_commit]:
                return DeliveryResult(
                    branch_name=worktree.branch_name,
                    commit_sha=prev_commit,
                    parent_commit=worktree.base_commit,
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
        run_git(worktree.project_root, ("update-ref", ref_name, commit_sha, expected_old_oid), env=idx_env)

    return DeliveryResult(
        branch_name=worktree.branch_name,
        commit_sha=commit_sha,
        parent_commit=parent_commit,
        source_tree_sha256=snap.sha256,
        changed_file_count=len(snap.entries),
    )


def _worktree_git_dir(worktree_path: Path) -> Path | None:
    proc = run_git(worktree_path, ("rev-parse", "--git-dir"), check=False)
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    gd = Path(raw)
    return gd.resolve() if gd.is_absolute() else (worktree_path / gd).resolve()


def _mark_managed_worktree(worktree_path: Path, *, slug: str, branch_name: str) -> None:
    """Record positive AutoCode ownership inside Git's private worktree admin directory (zero working-tree dirt)."""
    gd = _worktree_git_dir(worktree_path)
    if gd is None or not gd.is_dir():
        return
    marker = gd / "autocode-managed"
    payload = json.dumps({"schema_version": 1, "slug": slug, "branch_name": branch_name}, sort_keys=True) + "\n"
    marker.write_text(payload, encoding="utf-8")


def has_managed_ownership(
    repo_root: Path,
    target: Path,
    *,
    known_run_workspaces: Collection[Path] = (),
) -> bool:
    """Return True only when ``target`` has positive AutoCode ownership (never an ordinary user linked worktree)."""
    resolved = target.resolve()
    gd = _worktree_git_dir(resolved)
    if gd is not None:
        marker = gd / "autocode-managed"
        if marker.is_file() and not marker.is_symlink():
            return True
    if resolved.parent == default_worktrees_root(repo_root):
        return True
    if resolved in {Path(p).resolve() for p in known_run_workspaces}:
        return True
    ref_proc = run_git(repo_root, ("rev-parse", "--verify", "-q", f"refs/heads/autocode/{resolved.name}"), check=False)
    return ref_proc.returncode == 0 and bool(ref_proc.stdout.strip())


def is_worktree_dirty(worktree_path: Path) -> bool:
    """Return True when ``worktree_path`` has uncommitted tracked or untracked changes (excluding ``.autocode/``)."""
    proc = run_git(worktree_path, ("status", "--porcelain", "--untracked-files=normal"), check=False)
    if proc.returncode != 0:
        return True
    for raw_line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        path_part = raw_line[3:].strip() if len(raw_line) >= 4 else raw_line.strip()
        if path_part == ".autocode" or path_part.startswith(".autocode/"):
            continue
        return True
    return False


def validate_clean_worktree_target(
    project_root: Path,
    worktree_path: Path,
    *,
    worktrees_root: Path | None = None,
    archive_dir: Path | None = None,
    known_run_workspaces: Collection[Path] = (),
    active_run_workspaces: Collection[Path] = (),
    allow_dirty: bool = False,
) -> Path:
    """Single canonical eligibility check used by BOTH ``--dry-run`` preview and real worktree removal (B3-06/B3-07)."""
    repo_root = _resolve_repo_root(project_root)
    raw_wt_root = worktrees_root if worktrees_root is not None else default_worktrees_root(repo_root)
    if raw_wt_root.is_symlink() or (worktrees_root is None and (repo_root / ".autocode").is_symlink()):
        raise WorktreeError(f"refusing symlinked worktrees root: {raw_wt_root}")
    wt_root = raw_wt_root.resolve()
    raw_target = Path(worktree_path)
    if raw_target.is_symlink():
        raise WorktreeError(f"refusing to remove symlinked worktree path: {raw_target}")
    target = raw_target.resolve()
    if (
        target in (repo_root, wt_root)
        or repo_root.is_relative_to(target)
        or target.parent != wt_root
        or not _SAFE_SLUG_RE.fullmatch(target.name)
    ):
        raise WorktreeError(f"refusing to remove path outside managed worktrees root {wt_root}: {target}")
    registered = _registered_linked_worktrees(repo_root)
    if target not in registered:
        raise WorktreeError(f"refusing to remove unregistered worktree path: {target}")
    if not has_managed_ownership(repo_root, target, known_run_workspaces=known_run_workspaces):
        raise WorktreeError(f"refusing to remove non-AutoCode linked worktree: {target}")
    active_set = {Path(p).resolve() for p in active_run_workspaces}
    if target in active_set:
        raise WorktreeError(f"refusing to remove active worktree with live worker lease: {target}")
    if not allow_dirty and is_worktree_dirty(target):
        raise WorktreeError(
            f"refusing to remove dirty worktree {target} (uncommitted changes present); pass --force to override"
        )
    if archive_dir is not None:
        raw_arch = Path(archive_dir)
        if raw_arch.is_symlink():
            raise WorktreeError(f"refusing symlinked archive_dir: {raw_arch}")
        arch_root = raw_arch.resolve()
        if arch_root == target or arch_root.is_relative_to(target):
            raise WorktreeError(f"refusing archive_dir inside worktree slated for removal: {arch_root}")
    return target


def list_task_worktrees(
    project_root: Path,
    *,
    worktrees_root: Path | None = None,
    known_run_workspaces: Collection[Path] = (),
) -> list[WorktreeInfo]:
    """List registered, positively owned managed AutoCode task worktrees under ``worktrees_root``."""
    repo_root = _resolve_repo_root(project_root)
    raw_wt_root = worktrees_root if worktrees_root is not None else default_worktrees_root(repo_root)
    if raw_wt_root.is_symlink() or (worktrees_root is None and (repo_root / ".autocode").is_symlink()):
        raise WorktreeError(f"refusing symlinked worktrees root: {raw_wt_root}")
    wt_root = raw_wt_root.resolve()
    if not wt_root.is_dir():
        return []
    registered = _registered_linked_worktrees(repo_root)
    found: list[WorktreeInfo] = []
    for child in sorted(wt_root.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        if not (child / ".git").exists():
            continue
        resolved_child = child.resolve()
        if resolved_child not in registered:
            continue
        if not has_managed_ownership(repo_root, resolved_child, known_run_workspaces=known_run_workspaces):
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
                worktree_path=resolved_child,
                branch_name=branch_name,
                head_commit=head_sha,
                branch_commit=branch_sha,
                source_tree_sha256=snap.sha256,
            )
        )
    return found


def _registered_linked_worktrees(repo_root: Path) -> set[Path]:
    """Return resolved paths of all linked worktrees registered for ``repo_root`` (excluding primary checkout)."""
    raw = run_git(repo_root, ("worktree", "list", "--porcelain")).stdout.decode("utf-8", errors="replace")
    registered: set[Path] = set()
    for line in raw.splitlines():
        if line.startswith("worktree "):
            wt = Path(line[len("worktree ") :].strip()).resolve()
            if wt != repo_root:
                registered.add(wt)
    return registered


def remove_task_worktree(
    project_root: Path,
    worktree_path: Path,
    *,
    worktrees_root: Path | None = None,
    archive_dir: Path | None = None,
    known_run_workspaces: Collection[Path] = (),
    active_run_workspaces: Collection[Path] = (),
    allow_dirty: bool = True,
) -> None:
    """Safely remove one registered managed task worktree, optionally archiving its ``.autocode/`` records first."""
    repo_root = _resolve_repo_root(project_root)
    target = validate_clean_worktree_target(
        repo_root,
        worktree_path,
        worktrees_root=worktrees_root,
        archive_dir=archive_dir,
        known_run_workspaces=known_run_workspaces,
        active_run_workspaces=active_run_workspaces,
        allow_dirty=allow_dirty,
    )

    if archive_dir is not None:
        raw_arch = Path(archive_dir)
        if raw_arch.is_symlink():
            raise WorktreeError(f"refusing symlinked archive_dir: {raw_arch}")
        arch_root = raw_arch.resolve()
        if arch_root == target or arch_root.is_relative_to(target):
            raise WorktreeError(f"refusing archive_dir inside worktree slated for removal: {arch_root}")
        meta_src = target / ".autocode"
        if meta_src.is_dir() and not meta_src.is_symlink():
            arch_root.mkdir(parents=True, exist_ok=True)
            dest = arch_root / target.name
            # Stage archive in a sibling temp dir first so a copy failure never erases an existing archive (B3-07).
            stage_dir = Path(tempfile.mkdtemp(dir=arch_root, prefix=f".{target.name}-archive-"))
            staged_copy = stage_dir / target.name
            backup_dir: Path | None = None
            try:
                shutil.copytree(meta_src, staged_copy, symlinks=True)
                if dest.exists():
                    backup_dir = Path(tempfile.mkdtemp(dir=arch_root, prefix=f".{target.name}-old-")) / target.name
                    dest.replace(backup_dir)
                staged_copy.replace(dest)
                if backup_dir is not None and backup_dir.parent.exists():
                    shutil.rmtree(backup_dir.parent, ignore_errors=True)
            except BaseException:
                if backup_dir is not None and backup_dir.exists() and not dest.exists():
                    with contextlib.suppress(OSError):
                        backup_dir.replace(dest)
                raise
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)

    # Unlink symlinked dependency directories so removal never touches shared caches.
    if target.is_dir():
        for dep_name in _DEP_DIRS:
            dep = target / dep_name
            if dep.is_symlink():
                dep.unlink()

    run_git(repo_root, ("worktree", "remove", "--force", str(target)), check=True)
    with contextlib.suppress(WorktreeError):
        run_git(repo_root, ("worktree", "prune"))
