"""Zero-``.zip`` Effective Baseline engine built on Git ``base_commit`` + SHA-256-pinned ``base_patch``.

Retires legacy ``tools/autocode_protected_store.py`` (``.zip`` archives) completely:
- Materializes ``git read-tree <base_commit>`` plus optional SHA-256-verified
  ``git apply --cached base_patch`` inside a private scratch Git index, leaving the
  caller's Git index and working tree completely untouched.
- Produces clean, isolated replay trees for both fail-to-pass regression replay
  (``base_with_candidate_tests``) and immutable original-test preservation replay
  (``candidate_with_base_tests``).
- Fails closed on hash mismatch, corrupt patch, or symlink escape outside the workspace.
- Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .classify import ALL_TEST_PREREQUISITES, CACHE_DIRS, is_test_path, project_roots

ChangeStatus = Literal["added", "modified", "deleted"]

_IGNORED_PREFIXES: tuple[str, ...] = (".git/", ".autocode/", ".autocode-verify-", ".venv/", "node_modules/")
_GIT_ENV_STRIP: frozenset[str] = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_GRAFT_FILE",
        "GIT_SHALLOW_FILE",
        "GIT_PREFIX",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIFF_OPTS",
    }
)


class BaselineError(ValueError):
    """Raised when ``base_commit`` or ``base_patch`` cannot be verified or materialized."""


@dataclass(frozen=True, slots=True)
class EffectiveBaseline:
    """Materialized effective baseline (``base_commit`` + optional pinned ``base_patch``)."""

    workspace: Path
    base_commit: str
    base_tree: Path
    base_patch_sha256: str | None
    files: Mapping[str, bytes]
    test_files: frozenset[str]
    roots: frozenset[str]

    def text_of(self, rel_path: str) -> str | None:
        raw = self.files.get(rel_path)
        return raw.decode("utf-8", errors="replace") if raw is not None else None


@dataclass(frozen=True, slots=True)
class ReplayTrees:
    """The three deterministic replay trees derived from one effective baseline and candidate."""

    effective_base: Path
    candidate: Path
    base_with_candidate_tests: Path
    candidate_with_base_tests: Path
    changes: Mapping[str, ChangeStatus]


def _clean_git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}
    if extra:
        env.update(extra)
    return env


def _run_git(
    workspace: Path,
    args: tuple[str, ...],
    *,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    timeout: float = 60.0,
) -> bytes:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=workspace,
            env=dict(_clean_git_env(env)),
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BaselineError(f"git {' '.join(args)} failed: {error}") from error
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise BaselineError(f"git {' '.join(args)} failed (exit {completed.returncode}): {detail[:500]}")
    return completed.stdout


def _should_ignore_rel(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    if not norm:
        return True
    if any(norm.startswith(prefix) or norm == prefix.rstrip("/") for prefix in _IGNORED_PREFIXES):
        return True
    parts = Path(norm).parts
    return any(part in CACHE_DIRS for part in parts)


def _assert_inside_root(root: Path, target: Path) -> None:
    resolved_root = root.resolve()
    if target.is_symlink():
        resolved_target = target.resolve()
        if not resolved_target.is_relative_to(resolved_root):
            raise BaselineError(f"symlink escapes workspace root: {target} -> {resolved_target}")
    elif target.exists():
        resolved_target = target.resolve()
        if not resolved_target.is_relative_to(resolved_root):
            raise BaselineError(f"path escapes workspace root: {target}")


def _copy_entry(src: Path, dst: Path, *, workspace_root: Path) -> None:
    _assert_inside_root(workspace_root, src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy2(src, dst)


def _read_tree_files(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    resolved_root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in CACHE_DIRS and d != ".git" and not d.startswith(".autocode")
        )
        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            rel = full.relative_to(resolved_root).as_posix()
            if _should_ignore_rel(rel):
                continue
            if full.is_symlink():
                _assert_inside_root(resolved_root, full)
                files[rel] = os.fsencode(os.readlink(full))
            elif full.is_file():
                files[rel] = full.read_bytes()
    return files


def materialize_effective_base(
    workspace: Path,
    base_commit: str,
    scratch_dir: Path,
    *,
    base_patch: bytes | None = None,
    base_patch_sha256: str | None = None,
) -> EffectiveBaseline:
    """Materialize ``base_commit`` + optional SHA-256-pinned ``base_patch`` into ``scratch_dir / 'effective_base'``.

    Uses a private scratch ``GIT_INDEX_FILE`` so the caller's repository index and working
    tree are never modified. Raises ``BaselineError`` on SHA-256 mismatch or invalid patch.
    """
    ws = Path(workspace).resolve()
    resolved_commit = _run_git(ws, ("rev-parse", "--verify", f"{base_commit}^{{commit}}")).decode("ascii").strip()

    actual_patch_sha: str | None = None
    if base_patch is not None:
        actual_patch_sha = hashlib.sha256(base_patch).hexdigest()
        if base_patch_sha256 is not None and actual_patch_sha != base_patch_sha256.strip().lower():
            raise BaselineError(f"base_patch SHA-256 mismatch: expected {base_patch_sha256}, got {actual_patch_sha}")
    elif base_patch_sha256 is not None:
        raise BaselineError("base_patch_sha256 was provided without base_patch bytes")

    scratch = Path(scratch_dir).resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    index_file = scratch / ".effective-base.index"
    if index_file.exists():
        index_file.unlink()
    base_tree = scratch / "effective_base"
    if base_tree.exists():
        shutil.rmtree(base_tree)
    base_tree.mkdir(parents=True)

    idx_env = {"GIT_INDEX_FILE": str(index_file)}
    try:
        _run_git(ws, ("read-tree", resolved_commit), env=idx_env)
        if base_patch:
            _run_git(ws, ("apply", "--cached", "--whitespace=nowarn", "-"), env=idx_env, input_bytes=base_patch)
        prefix = str(base_tree) + os.sep
        _run_git(ws, ("checkout-index", "--all", "--force", f"--prefix={prefix}"), env=idx_env)
    finally:
        index_file.unlink(missing_ok=True)

    files = _read_tree_files(base_tree)
    roots = project_roots(files.keys())
    test_files = frozenset(rel for rel in files if is_test_path(rel, roots))
    return EffectiveBaseline(
        workspace=ws,
        base_commit=resolved_commit,
        base_tree=base_tree,
        base_patch_sha256=actual_patch_sha,
        files=files,
        test_files=test_files,
        roots=roots,
    )


def _list_candidate_files(workspace: Path) -> dict[str, bytes]:
    """All tracked + untracked (non-ignored) candidate files currently in ``workspace``."""
    ws = Path(workspace).resolve()
    raw = _run_git(ws, ("ls-files", "-z", "--cached", "--others", "--exclude-standard"))
    names = sorted({os.fsdecode(part) for part in raw.split(b"\0") if part})
    files: dict[str, bytes] = {}
    for rel in names:
        if _should_ignore_rel(rel):
            continue
        target = ws / rel
        if not target.exists() and not target.is_symlink():
            continue  # deleted in worktree
        _assert_inside_root(ws, target)
        if target.is_symlink():
            files[rel] = os.fsencode(os.readlink(target))
        elif target.is_file():
            files[rel] = target.read_bytes()
    return files


def diff_against_effective_base(
    baseline: EffectiveBaseline,
    candidate_workspace: Path | None = None,
) -> dict[str, ChangeStatus]:
    """Compute exact ``{rel_path: 'added' | 'modified' | 'deleted'}`` vs ``baseline``.

    Includes committed, staged, unstaged, and untracked non-ignored changes in ``candidate_workspace``.
    """
    ws = Path(candidate_workspace or baseline.workspace).resolve()
    candidate_files = _list_candidate_files(ws)
    changes: dict[str, ChangeStatus] = {}
    all_paths = sorted(set(baseline.files) | set(candidate_files))
    for rel in all_paths:
        in_base = rel in baseline.files
        in_cand = rel in candidate_files
        if not in_base and in_cand:
            changes[rel] = "added"
        elif in_base and not in_cand:
            changes[rel] = "deleted"
        elif in_base and in_cand and baseline.files[rel] != candidate_files[rel]:
            changes[rel] = "modified"
    return changes


def _link_dependencies(source: Path, dest: Path) -> None:
    """Link pre-installed read-only dependency directories (e.g. ``node_modules``) into a scratch tree."""
    for name in ("node_modules", ".venv", "venv"):
        src = source / name
        dst = dest / name
        if src.is_dir() and not dst.exists() and not dst.is_symlink():
            os.symlink(src, dst)


def build_replay_trees(
    baseline: EffectiveBaseline,
    scratch_dir: Path,
    *,
    candidate_workspace: Path | None = None,
    dependencies_from: Path | None = None,
) -> ReplayTrees:
    """Materialize isolated ``candidate``, ``base_with_candidate_tests``, and ``candidate_with_base_tests`` trees.

    - ``candidate``: full candidate state (product + test edits).
    - ``base_with_candidate_tests``: effective-base product files overlaid with candidate's test/support
      edits (and test prerequisites like ``go.mod``/``go.sum`` when modified) for fail-to-pass replay.
    - ``candidate_with_base_tests``: candidate product files with effective-base original test files
      held strictly immutable (unapproved test deletion, rename, or weakening cannot hide!).
    """
    ws = Path(candidate_workspace or baseline.workspace).resolve()
    scratch = Path(scratch_dir).resolve()
    changes = diff_against_effective_base(baseline, ws)
    all_roots = project_roots(set(baseline.files) | set(changes))

    candidate_tree = scratch / "candidate"
    base_with_cand_tests = scratch / "base_with_candidate_tests"
    cand_with_base_tests = scratch / "candidate_with_base_tests"

    for tree in (candidate_tree, base_with_cand_tests, cand_with_base_tests):
        if tree.exists():
            shutil.rmtree(tree)
        shutil.copytree(baseline.base_tree, tree, symlinks=True)

    for rel, status in changes.items():
        is_test = is_test_path(rel, all_roots)
        is_prereq = Path(rel).name in ALL_TEST_PREREQUISITES
        src = ws / rel

        # 1. candidate tree gets EVERY change.
        if status == "deleted":
            target = candidate_tree / rel
            if target.exists() or target.is_symlink():
                target.unlink()
        else:
            _copy_entry(src, candidate_tree / rel, workspace_root=ws)

        # 2. base_with_candidate_tests overlays ONLY test/support/prerequisite changes onto effective base.
        if is_test or is_prereq:
            if status == "deleted":
                target = base_with_cand_tests / rel
                if target.exists() or target.is_symlink():
                    target.unlink()
            else:
                _copy_entry(src, base_with_cand_tests / rel, workspace_root=ws)

        # 3. candidate_with_base_tests overlays ONLY non-test product changes; effective-base tests stay immutable!
        if not is_test:
            if status == "deleted":
                target = cand_with_base_tests / rel
                if target.exists() or target.is_symlink():
                    target.unlink()
            else:
                _copy_entry(src, cand_with_base_tests / rel, workspace_root=ws)

    if dependencies_from is not None:
        dep_root = Path(dependencies_from).resolve()
        for tree in (baseline.base_tree, candidate_tree, base_with_cand_tests, cand_with_base_tests):
            _link_dependencies(dep_root, tree)

    return ReplayTrees(
        effective_base=baseline.base_tree,
        candidate=candidate_tree,
        base_with_candidate_tests=base_with_cand_tests,
        candidate_with_base_tests=cand_with_base_tests,
        changes=changes,
    )


def remove_tree(tree: Path) -> None:
    """Safely remove a scratch tree without following symlinked dependency directories."""
    path = Path(tree)
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)
