"""Canonical source-tree SHA-256 pinning and read-only diff inspection.

Cryptographically binds every deterministic proof verdict, Verifier sign-off,
and PR receipt to the exact delivered working-tree bytes, symlink targets, and
executable bits. Any post-verification edit immediately invalidates the pin.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from autocode.proof.classify import CACHE_DIRS

EntryKind = Literal["file", "symlink"]
SnapshotKind = Literal["working_tree", "staged_index"]

_IGNORED_PREFIXES: tuple[str, ...] = (".git/", ".autocode/", ".autocode-verify-", ".venv/", "venv/", "node_modules/")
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


_SYMLINK_SKIP_PREFIXES: frozenset[str] = frozenset({".git", ".autocode", ".venv", "venv", "node_modules"})


def _raw_link_touches_dep_or_escapes(rel: str, raw_target: str) -> bool:
    if not raw_target or "\0" in raw_target or os.path.isabs(raw_target):
        return True
    rel_parts = PurePosixPath(rel).parts
    if not rel_parts or rel_parts[0] in _SYMLINK_SKIP_PREFIXES or ".." in rel_parts:
        return True
    stack: list[str] = list(rel_parts[:-1])
    for part in raw_target.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                return True
            stack.pop()
        else:
            stack.append(part)
        if stack and stack[0] in _SYMLINK_SKIP_PREFIXES:
            return True
    return not stack


def filter_index_entries(source_cwd: Path) -> tuple[list[bytes], bool] | None:
    """Read ``git ls-files --stage -z`` from ``source_cwd`` and drop unsafe/escaped ``120000`` symlinks."""
    stage_proc = run_git(source_cwd, ("ls-files", "--stage", "-z"), check=False)
    if stage_proc.returncode != 0:
        return None
    kept: list[bytes] = []
    dropped = False
    for raw in stage_proc.stdout.split(b"\0"):
        if not raw:
            continue
        meta_b, sep, path_b = raw.partition(b"\t")
        if not sep:
            return None
        meta_parts = meta_b.decode("ascii", errors="replace").split(" ")
        if len(meta_parts) != 3:
            return None
        mode, oid, _stage = meta_parts
        rel = os.fsdecode(path_b)
        parts = PurePosixPath(rel).parts
        if not parts or parts[0] in (".git", ".autocode") or ".." in parts:
            dropped = True
            continue
        if mode == "120000":
            blob = run_git(source_cwd, ("cat-file", "blob", oid), check=False)
            if blob.returncode != 0:
                return None
            if b"\0" in blob.stdout:
                dropped = True
                continue
            raw_target = os.fsdecode(blob.stdout)
            if _raw_link_touches_dep_or_escapes(rel, raw_target):
                dropped = True
                continue
            norm = posixpath.normpath(posixpath.join(posixpath.dirname(rel), raw_target))
            n_parts = PurePosixPath(norm).parts
            if not n_parts or n_parts[0] in _SYMLINK_SKIP_PREFIXES or ".." in n_parts:
                dropped = True
                continue
        kept.append(raw)
    return kept, dropped


def snapshot_staged_index(workspace: Path) -> SourceTreeSnapshot:
    """Compute canonical ``SourceTreeSnapshot`` over ``workspace``'s filtered staged Git index without mutating Git state."""
    ws = Path(workspace).resolve()
    filtered = filter_index_entries(ws)
    if filtered is None:
        raise WorktreeError(f"could not read staged Git index for workspace {ws}")
    entries, _ = filtered
    with tempfile.TemporaryDirectory(prefix="autocode-staged-pin-") as td:
        tmp_root = Path(td)
        tmp_idx = tmp_root / "index"
        tree_dir = tmp_root / "tree"
        tree_dir.mkdir(parents=True)
        idx_env = {"GIT_INDEX_FILE": str(tmp_idx)}
        run_git(ws, ("read-tree", "--empty"), env=idx_env, check=True)
        if entries:
            run_git(
                ws,
                ("update-index", "-z", "--index-info"),
                env=idx_env,
                input_bytes=b"\0".join(entries) + b"\0",
                check=True,
            )
            prefix = str(tree_dir) + os.sep
            run_git(ws, ("checkout-index", "--all", "--force", f"--prefix={prefix}"), env=idx_env, check=True)
        snap = snapshot_directory(tree_dir)
    return SourceTreeSnapshot(workspace=ws, sha256=snap.sha256, entries=snap.entries)


def verify_tree_pin(
    workspace: Path,
    expected_sha256: str,
    *,
    snapshot_kind: SnapshotKind = "working_tree",
) -> bool:
    """Return True iff ``workspace``'s live working tree or staged index matches ``expected_sha256``."""
    cleaned = expected_sha256.strip().lower()
    if not cleaned:
        return False
    if snapshot_kind == "staged_index":
        try:
            return snapshot_staged_index(workspace).sha256 == cleaned
        except WorktreeError:
            return False
    if snapshot_kind == "working_tree":
        return snapshot_source_tree(workspace).sha256 == cleaned
    return False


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


def snapshot_directory(directory: Path) -> SourceTreeSnapshot:
    """Compute canonical ``SourceTreeSnapshot`` over a materialized directory tree (no Git index required)."""
    root = Path(directory).resolve()
    rels: list[str] = []
    for cur_dir, dirnames, filenames in os.walk(root, followlinks=False):
        cur_path = Path(cur_dir)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = cur_path / d
            rel_d = full_d.relative_to(root).as_posix()
            if should_ignore_source_rel(rel_d):
                continue
            if full_d.is_symlink():
                rels.append(rel_d)
            else:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            rel_f = (cur_path / fname).relative_to(root).as_posix()
            if not should_ignore_source_rel(rel_f):
                rels.append(rel_f)

    entries: dict[str, SourceEntry] = {}
    tree_hash = hashlib.sha256()
    tree_hash.update(b"autocode-source-tree-v1\n")
    for rel in sorted(set(rels)):
        target = validate_workspace_rel(root, rel)
        if not target.exists() and not target.is_symlink():
            continue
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
    return SourceTreeSnapshot(workspace=root, sha256=tree_hash.hexdigest(), entries=entries)


def parse_git_ls_tree(raw: bytes) -> dict[str, tuple[str, str]]:
    """Parse ``git ls-tree -r -z`` output into ``{rel_path: (mode, object_sha)}``."""
    out: dict[str, tuple[str, str]] = {}
    for entry in raw.split(b"\0"):
        if not entry or b"\t" not in entry:
            continue
        meta_b, path_b = entry.split(b"\t", 1)
        parts = meta_b.decode("ascii", errors="strict").split()
        if len(parts) < 3:
            continue
        mode, _kind, obj_sha = parts[0], parts[1], parts[2]
        out[os.fsdecode(path_b)] = (mode, obj_sha)
    return out


def stage_verified_snapshot_tree(
    git_cwd: Path,
    source_root: Path,
    snap: SourceTreeSnapshot,
    *,
    env: Mapping[str, str],
    preserve_gitlinks_from: str | None = None,
    preserve_ignored_tracked: bool = False,
) -> str:
    """Stage ``snap``'s exact verified bytes & modes into a private index (``--no-filters``) and return tree SHA."""
    ws = Path(source_root).resolve()
    index_entries = bytearray()
    preserved_gitlinks: dict[str, str] = {}
    base_entries: dict[str, tuple[str, str]] = {}
    if preserve_gitlinks_from is not None:
        base_entries = parse_git_ls_tree(run_git(git_cwd, ("ls-tree", "-r", "-z", preserve_gitlinks_from)).stdout)
        for rel, (mode, obj_sha) in sorted(base_entries.items()):
            if rel in snap.entries:
                continue
            if mode == "160000" or (preserve_ignored_tracked and should_ignore_source_rel(rel)):
                if mode == "120000":
                    link_proc = run_git(git_cwd, ("cat-file", "blob", obj_sha), check=False)
                    if link_proc.returncode == 0 and os.path.isabs(os.fsdecode(link_proc.stdout)):
                        raise WorktreeError(
                            f"refusing absolute symlink in preserved base entry: {rel} -> {os.fsdecode(link_proc.stdout)}"
                        )
                preserved_gitlinks[rel] = obj_sha
                index_entries.extend(os.fsencode(f"{mode} {obj_sha}\t{rel}\0"))

    for rel, entry in sorted(snap.entries.items()):
        target = validate_workspace_rel(ws, rel)
        if entry.kind == "symlink":
            if not target.is_symlink():
                raise WorktreeError(f"verified snapshot drifted during staging (expected symlink): {rel}")
            raw_link = os.readlink(target)
            if os.path.isabs(raw_link):
                raise WorktreeError(f"refusing absolute symlink in verified snapshot/delivery: {rel} -> {raw_link}")
            raw_bytes = os.fsencode(raw_link)
            mode = "120000"
        else:
            if target.is_symlink() or not target.is_file():
                raise WorktreeError(f"verified snapshot drifted during staging (expected file): {rel}")
            raw_bytes = target.read_bytes()
            is_exec = bool(target.lstat().st_mode & 0o111)
            if is_exec != entry.executable:
                raise WorktreeError(f"verified snapshot mode drifted during staging: {rel}")
            mode = "100755" if entry.executable else "100644"
        actual_digest = hashlib.sha256(raw_bytes).hexdigest()
        if actual_digest != entry.sha256:
            raise WorktreeError(
                f"verified snapshot content drifted during staging for {rel} "
                f"(expected {entry.sha256}, actual {actual_digest})"
            )
        reused_oid: str | None = None
        if preserve_gitlinks_from is not None and rel in base_entries:
            base_mode, base_oid = base_entries[rel]
            if base_mode == mode:
                raw_git_sha1 = hashlib.sha1(f"blob {len(raw_bytes)}\0".encode("ascii") + raw_bytes).hexdigest()
                if raw_git_sha1 == base_oid:
                    reused_oid = base_oid
            if reused_oid is None and mode != "120000" and base_mode != "120000":
                # Preserve untouched Git LFS pointers even if mode changed (e.g. +x) when cryptographic
                # sha256 + byte size match the live file exactly (never fooled by --assume-unchanged).
                sz_proc = run_git(git_cwd, ("cat-file", "-s", base_oid), check=False)
                if sz_proc.returncode == 0:
                    try:
                        ptr_size = int(sz_proc.stdout.decode("ascii").strip())
                    except ValueError:
                        ptr_size = -1
                    if 0 < ptr_size <= 1024:
                        ptr_proc = run_git(git_cwd, ("cat-file", "blob", base_oid), check=False)
                        if ptr_proc.returncode == 0 and ptr_proc.stdout.startswith(
                            b"version https://git-lfs.github.com/spec/v1\n"
                        ):
                            ptr_lines = ptr_proc.stdout.splitlines()
                            oid_lines = [ln for ln in ptr_lines if ln.startswith(b"oid ")]
                            size_lines = [ln for ln in ptr_lines if ln.startswith(b"size ")]
                            expected_oid_line = f"oid sha256:{actual_digest}".encode("ascii")
                            expected_size_line = f"size {len(raw_bytes)}".encode("ascii")
                            if oid_lines == [expected_oid_line] and size_lines == [expected_size_line]:
                                reused_oid = base_oid
        if reused_oid is not None:
            blob_sha = reused_oid
        else:
            blob_sha = (
                run_git(
                    git_cwd,
                    ("hash-object", "-w", "--no-filters", "--stdin"),
                    env=env,
                    input_bytes=raw_bytes,
                )
                .stdout.decode("ascii")
                .strip()
            )
        index_entries.extend(os.fsencode(f"{mode} {blob_sha}\t{rel}\0"))

    # Write the private index once. NUL framing preserves tabs and newlines in paths.
    run_git(git_cwd, ("update-index", "-z", "--index-info"), env=env, input_bytes=bytes(index_entries))

    tree_sha = run_git(git_cwd, ("write-tree",), env=env).stdout.decode("ascii").strip()
    written = parse_git_ls_tree(run_git(git_cwd, ("ls-tree", "-r", "-z", tree_sha), env=env).stdout)
    expected_paths = set(snap.entries) | set(preserved_gitlinks)
    if set(written) != expected_paths:
        raise WorktreeError(
            f"staged tree path mismatch: extra={sorted(set(written) - expected_paths)}, "
            f"missing={sorted(expected_paths - set(written))}"
        )
    return tree_sha


def _ephemeral_git_object_env(git_cwd: Path, scratch_dir: Path) -> dict[str, str]:
    """Private scratch object dir + index so read-only diffs never mutate ``.git/objects``."""
    raw_common = run_git(git_cwd, ("rev-parse", "--git-common-dir")).stdout.decode("utf-8").strip()
    common_dir = Path(raw_common)
    if not common_dir.is_absolute():
        common_dir = (git_cwd / common_dir).resolve()
    obj_dir = scratch_dir / "objects"
    obj_dir.mkdir(parents=True, exist_ok=True)
    return {
        "GIT_OBJECT_DIRECTORY": str(obj_dir),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(common_dir / "objects"),
        "GIT_INDEX_FILE": str(scratch_dir / "index"),
    }


def _diff_two_trees(
    git_cwd: Path,
    base_tree: str,
    cand_tree: str,
    *,
    base_commit_label: str,
    env: Mapping[str, str],
) -> DiffSummary:
    raw_names = run_git(
        git_cwd,
        ("diff-tree", "-r", "-z", "--name-status", "--no-renames", base_tree, cand_tree),
        env=env,
    ).stdout
    parts = [os.fsdecode(tok) for tok in raw_names.split(b"\0") if tok]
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

    diff_text = run_git(
        git_cwd,
        (
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base_tree,
            cand_tree,
        ),
        env=env,
    ).stdout.decode("utf-8", errors="replace")

    return DiffSummary(
        base_commit=base_commit_label,
        added=tuple(sorted(set(added))),
        modified=tuple(sorted(set(modified))),
        deleted=tuple(sorted(set(deleted))),
        unified_diff=diff_text,
    )


def diff_workspace_against_commit(workspace: Path, base_commit: str) -> DiffSummary:
    """Compute exact Git diff of verified ``workspace`` bytes/modes against ``base_commit`` (bypassing live index)."""
    ws = Path(workspace).resolve()
    resolved_base = run_git(ws, ("rev-parse", "--verify", f"{base_commit}^{{commit}}")).stdout.decode("ascii").strip()
    snap = snapshot_source_tree(ws)

    with tempfile.TemporaryDirectory(prefix="autocode-diff-") as tmp_str:
        tmp = Path(tmp_str)
        env = _ephemeral_git_object_env(ws, tmp)
        cand_tree = stage_verified_snapshot_tree(
            ws,
            ws,
            snap,
            env=env,
            preserve_gitlinks_from=resolved_base,
        )
        # Filter ignored metadata paths out of base_commit into an ephemeral base tree for exact parity.
        base_idx_env = {**env, "GIT_INDEX_FILE": str(tmp / "base-index")}
        base_entries = parse_git_ls_tree(run_git(ws, ("ls-tree", "-r", "-z", resolved_base)).stdout)
        for rel, (mode, obj_sha) in sorted(base_entries.items()):
            if should_ignore_source_rel(rel):
                continue
            run_git(ws, ("update-index", "--add", "--cacheinfo", f"{mode},{obj_sha},{rel}"), env=base_idx_env)
        base_tree = run_git(ws, ("write-tree",), env=base_idx_env).stdout.decode("ascii").strip()
        return _diff_two_trees(ws, base_tree, cand_tree, base_commit_label=resolved_base, env=env)


def diff_directory_against_workspace(
    base_dir: Path,
    candidate_workspace: Path,
    *,
    base_commit_label: str = "",
) -> DiffSummary:
    """Compute exact Git diff between materialized ``base_dir`` (e.g. effective base) and ``candidate_workspace``."""
    ws = Path(candidate_workspace).resolve()
    bdir = Path(base_dir).resolve()
    base_snap = snapshot_directory(bdir)
    cand_snap = snapshot_source_tree(ws)
    label = base_commit_label
    if not label:
        head_proc = run_git(ws, ("rev-parse", "HEAD"), check=False)
        label = head_proc.stdout.decode("ascii").strip() if head_proc.returncode == 0 else "effective-base"

    with tempfile.TemporaryDirectory(prefix="autocode-eb-diff-") as tmp_str:
        tmp = Path(tmp_str)
        env = _ephemeral_git_object_env(ws, tmp)
        base_env = {**env, "GIT_INDEX_FILE": str(tmp / "base-index")}
        cand_env = {**env, "GIT_INDEX_FILE": str(tmp / "cand-index")}
        base_tree = stage_verified_snapshot_tree(ws, bdir, base_snap, env=base_env)
        cand_tree = stage_verified_snapshot_tree(ws, ws, cand_snap, env=cand_env)
        return _diff_two_trees(ws, base_tree, cand_tree, base_commit_label=label, env=env)
