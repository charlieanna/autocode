"""Canonical source-tree SHA-256 pinning and read-only diff inspection.

Cryptographically binds every deterministic proof verdict, Verifier sign-off,
and PR receipt to the exact delivered working-tree bytes, symlink targets, and
executable bits. Any post-verification edit immediately invalidates the pin.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from autocode.proof.classify import CACHE_DIRS

EntryKind = Literal["file", "symlink"]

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


class WorktreeError(RuntimeError):
    """Raised when a Git worktree operation, path check, or tree-SHA pin fails closed."""


@dataclass(frozen=True, slots=True)
class SourceEntry:
    """One canonical tracked or untracked non-ignored file entry in a workspace."""

    path: str
    kind: EntryKind
    executable: bool
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class SourceTreeSnapshot:
    """Immutable canonical digest of every source file in a workspace."""

    workspace: Path
    sha256: str
    entries: Mapping[str, SourceEntry]

    def file_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.entries))


@dataclass(frozen=True, slots=True)
class DiffSummary:
    """Compact summary of working-tree changes relative to a base commit."""

    base_commit: str
    added: tuple[str, ...]
    modified: tuple[str, ...]
    deleted: tuple[str, ...]
    unified_diff: str

    @property
    def all_changed(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.added) | set(self.modified) | set(self.deleted)))

    def change_map(self) -> dict[str, Literal["added", "modified", "deleted"]]:
        out: dict[str, Literal["added", "modified", "deleted"]] = {}
        for p in self.added:
            out[p] = "added"
        for p in self.modified:
            out[p] = "modified"
        for p in self.deleted:
            out[p] = "deleted"
        return out


def clean_git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return process environment stripped of redirecting ``GIT_*`` variables."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}
    if extra:
        env.update(extra)
    return env


def run_git(
    cwd: Path,
    args: tuple[str, ...],
    *,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    """Execute ``git`` in ``cwd`` with redirecting ``GIT_*`` variables stripped."""
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=clean_git_env(env),
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip() or proc.stdout.decode("utf-8", errors="replace")
        raise WorktreeError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc


def should_ignore_source_rel(rel_path: str) -> bool:
    """True when ``rel_path`` belongs to Git/AutoCode metadata or local dependency caches."""
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if not norm:
        return True
    if any(norm == p.rstrip("/") or norm.startswith(p) for p in _IGNORED_PREFIXES):
        return True
    parts = PurePosixPath(norm).parts
    return any(part in CACHE_DIRS for part in parts)


def validate_workspace_rel(workspace: Path, rel_path: str) -> Path:
    """Validate that ``rel_path`` stays strictly inside ``workspace`` with no symlinked parent dirs."""
    p = PurePosixPath(rel_path)
    if p.is_absolute() or not p.parts or ".." in p.parts:
        raise WorktreeError(f"invalid relative workspace path: {rel_path!r}")
    root = workspace.resolve()
    current = root
    for part in p.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise WorktreeError(f"symlinked parent directory rejected inside workspace: {current}")
    target = current / p.parts[-1]
    if not target.is_relative_to(root):
        raise WorktreeError(f"path escapes workspace root: {rel_path!r}")
    if target.is_symlink():
        resolved_link = target.resolve()
        if not resolved_link.is_relative_to(root):
            raise WorktreeError(f"symlink escapes workspace root: {target} -> {resolved_link}")
    return target


def snapshot_source_tree(workspace: Path) -> SourceTreeSnapshot:
    """Compute the canonical ``SourceTreeSnapshot`` over all tracked and untracked non-ignored files."""
    ws = Path(workspace).resolve()
    raw = run_git(ws, ("ls-files", "-z", "--cached", "--others", "--exclude-standard")).stdout
    names = sorted({os.fsdecode(part) for part in raw.split(b"\0") if part})

    entries: dict[str, SourceEntry] = {}
    tree_hash = hashlib.sha256()
    tree_hash.update(b"autocode-source-tree-v1\n")

    for rel in names:
        if should_ignore_source_rel(rel):
            continue
        target = validate_workspace_rel(ws, rel)
        if not target.exists() and not target.is_symlink():
            continue  # deleted in worktree
        if target.is_symlink():
            link_bytes = os.fsencode(os.readlink(target))
            digest = hashlib.sha256(link_bytes).hexdigest()
            entry = SourceEntry(path=rel, kind="symlink", executable=False, sha256=digest, size=len(link_bytes))
        elif target.is_file():
            data = target.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            is_exec = bool(target.lstat().st_mode & 0o111)
            entry = SourceEntry(path=rel, kind="file", executable=is_exec, sha256=digest, size=len(data))
        else:
            continue
        entries[rel] = entry
        mode_tag = "l" if entry.kind == "symlink" else ("x" if entry.executable else "f")
        tree_hash.update(f"{mode_tag}\t{entry.sha256}\t{entry.path}\0".encode())

    return SourceTreeSnapshot(workspace=ws, sha256=tree_hash.hexdigest(), entries=entries)


def verify_tree_pin(workspace: Path, expected_sha256: str) -> bool:
    """Return True iff the live workspace's canonical ``source_tree_sha256`` matches ``expected_sha256``."""
    cleaned = expected_sha256.strip().lower()
    if not cleaned:
        return False
    return snapshot_source_tree(workspace).sha256 == cleaned


def changed_paths_between(
    before: SourceTreeSnapshot,
    after: SourceTreeSnapshot,
) -> dict[str, Literal["added", "modified", "deleted"]]:
    """Exact per-path change map between two ``SourceTreeSnapshot`` instances."""
    changes: dict[str, Literal["added", "modified", "deleted"]] = {}
    for rel in sorted(set(before.entries) | set(after.entries)):
        b_ent = before.entries.get(rel)
        a_ent = after.entries.get(rel)
        if b_ent is None and a_ent is not None:
            changes[rel] = "added"
        elif b_ent is not None and a_ent is None:
            changes[rel] = "deleted"
        elif b_ent is not None and a_ent is not None and b_ent != a_ent:
            changes[rel] = "modified"
    return changes


def diff_workspace_against_commit(workspace: Path, base_commit: str) -> DiffSummary:
    """Compute tracked + untracked changes and unified diff of ``workspace`` against ``base_commit``."""
    ws = Path(workspace).resolve()
    resolved_base = run_git(ws, ("rev-parse", "--verify", f"{base_commit}^{{commit}}")).stdout.decode("ascii").strip()

    # Build base entry map from committed tree using git ls-tree + git cat-file? Simpler & exact:
    # git status/diff against base_commit for tracked, plus ls-files --others for untracked!
    tracked_raw = run_git(ws, ("diff", "--name-status", "-z", "--no-renames", resolved_base)).stdout
    parts = [os.fsdecode(tok) for tok in tracked_raw.split(b"\0") if tok]
    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    idx = 0
    while idx + 1 < len(parts):
        code, rel = parts[idx], parts[idx + 1]
        idx += 2
        if should_ignore_source_rel(rel):
            continue
        if code.startswith("A"):
            added.append(rel)
        elif code.startswith("D"):
            deleted.append(rel)
        else:
            modified.append(rel)

    untracked_raw = run_git(ws, ("ls-files", "-z", "--others", "--exclude-standard")).stdout
    for raw_rel in untracked_raw.split(b"\0"):
        if not raw_rel:
            continue
        rel = os.fsdecode(raw_rel)
        if should_ignore_source_rel(rel):
            continue
        if rel not in added and rel not in modified:
            added.append(rel)

    diff_text = run_git(
        ws,
        ("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", resolved_base),
    ).stdout.decode("utf-8", errors="replace")

    # Append synthetic unified hunks for untracked text files so diff-coverage & review see them.
    extra_chunks: list[str] = []
    for rel in sorted(set(added)):
        if f"+++ b/{rel}\n" in diff_text:
            continue
        target = validate_workspace_rel(ws, rel)
        if target.is_file() and not target.is_symlink():
            raw_bytes = target.read_bytes()
            if b"\0" not in raw_bytes:
                lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
                body = "\n".join(f"+{ln}" for ln in lines)
                extra_chunks.append(
                    f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n"
                    f"@@ -0,0 +1,{len(lines)} @@\n{body}\n"
                )
    if extra_chunks:
        sep = "" if (not diff_text or diff_text.endswith("\n")) else "\n"
        diff_text = diff_text + sep + "".join(extra_chunks)

    return DiffSummary(
        base_commit=resolved_base,
        added=tuple(sorted(set(added))),
        modified=tuple(sorted(set(modified))),
        deleted=tuple(sorted(set(deleted))),
        unified_diff=diff_text,
    )
