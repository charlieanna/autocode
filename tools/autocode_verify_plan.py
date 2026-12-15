"""Approved-plan loading and file-type routing for `autocode verify --plan RUN` (Track A2).

Reads a saved AutoCode run directory (or its ``state.json``), enforces authenticated approval
status via recorded user approval events before trusting any ``supersedes`` or ``guard:``
declarations (refusing self-signed exported Markdown plan files), and classifies diffs by file
type so pure documentation diffs drop only the "no test shows the change" gap while still running
existing project tests (such as doctests and doc-example suites).

Layer: runtime helper over contract identity, project kinds, superseded tests and
test-case markers; imports nothing from the runner or controller.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import posixpath
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_build_worktree as build_worktree
    from . import autocode_contract_identity as contracts
    from . import autocode_project_kinds as project_kinds
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_test_cases as test_cases
except ImportError:
    import autocode_build_worktree as build_worktree
    import autocode_contract_identity as contracts
    import autocode_project_kinds as project_kinds
    import autocode_superseded_tests as superseded_tests
    import autocode_test_cases as test_cases

# Pure documentation / prose suffixes. Config, scripts, and data fixtures (.json, .yaml, .sh, .txt)
# are intentionally excluded so changes that product code or tests load still run the test suite.
DOC_SUFFIXES: Final = frozenset({".md", ".markdown", ".mdx", ".rst", ".adoc", ".asciidoc"})


def is_doc_path(path: str) -> bool:
    """True for pure documentation files (never test files)."""
    return PurePosixPath(path).suffix.lower() in DOC_SUFFIXES and not project_kinds.is_test_path(path)


def classify_diff(changes: dict[str, str]) -> dict[str, Any]:
    """Partition changed paths into code/non-doc vs pure documentation files.

    Returns ``{"kind": "empty"|"docs_only"|"mixed"|"code", "doc_files": [...], "code_files": [...]}``.
    """
    if not changes:
        return {"kind": "empty", "doc_files": [], "code_files": []}
    doc_files: list[str] = []
    code_files: list[str] = []
    for path in sorted(changes):
        if is_doc_path(path):
            doc_files.append(path)
        else:
            code_files.append(path)
    if doc_files and not code_files:
        kind = "docs_only"
    elif doc_files and code_files:
        kind = "mixed"
    else:
        kind = "code"
    return {"kind": kind, "doc_files": doc_files, "code_files": code_files}


def _extract_criteria(body: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[str, ...], tuple[str, ...], bool]:
    rows = body.get("acceptance_criteria") if isinstance(body, dict) else None
    criteria: list[dict[str, Any]] = []
    guards: list[str] = []
    guard_commands: list[str] = []
    has_test = False
    has_guard = False
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        method = str(row.get("verification_method") or "").strip()
        marker = test_cases.mark(method)
        command_guard = test_cases.guard_command(method)
        if marker == test_cases.MARK:
            has_test = True
            kind = "test"
        elif marker == test_cases.GUARD_MARK or command_guard is not None:
            has_guard = True
            kind = "guard"
            if command_guard is not None:
                guard_commands.append(command_guard)
            else:
                rest = method[len(test_cases.GUARD_MARK) :].strip()
                declared = (
                    test_cases.declared_test_name(rest)
                    or test_cases._named_test(rest)
                    or test_cases.native_test_name(rest)
                    or rest
                    or str(row.get("id") or method)
                )
                if declared:
                    guards.append(declared)
        else:
            kind = "other"
        criteria.append(
            {
                "id": str(row.get("id") or ""),
                "criterion": str(row.get("criterion") or "").strip(),
                "verification_method": method,
                "kind": kind,
                "supersedes": [
                    {"file": str(item.get("file") or ""), "test": str(item.get("test") or "")}
                    for item in (row.get(superseded_tests.KEY) or [])
                    if isinstance(item, dict) and item.get("file") and item.get("test")
                ],
            }
        )
    return criteria, tuple(dict.fromkeys(guards)), tuple(dict.fromkeys(guard_commands)), (has_guard and not has_test)


def _format_review_section(
    intended_outcome: str,
    criteria: list[dict[str, Any]],
    superseded: list[dict[str, Any]],
    exclusions: list[str],
    guard_only: bool,
) -> str:
    lines = ["## Approved Plan", ""]
    if intended_outcome:
        lines += [f"Intended outcome: {intended_outcome}", ""]
    if guard_only:
        lines += [
            "Mode: behavior-preserving refactor (`guard:` pass-to-pass criteria; proven by existing and guard tests "
            "without altering external behavior).",
            "",
        ]
    if criteria:
        lines.append("Acceptance criteria:")
        for row in criteria:
            suffix = f" ({row['verification_method']})" if row["verification_method"] else ""
            lines.append(f"- {row['id']}: {row['criterion']}{suffix}")
        lines.append("")
    if superseded:
        lines.append("Approved superseded original tests:")
        for entry in superseded:
            lines.append(f"- {entry['file']}::{entry['test']} (criterion {entry.get('criterion') or '?'})")
        lines.append("")
    if exclusions:
        lines.append("Scope exclusions:")
        lines.extend(f"- {item}" for item in exclusions)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n\n"


def _replaced_matcher(entries: list[dict[str, Any]]):
    if not entries:
        return None

    def matches_approved(test_id, *, file=None):
        return any(
            (file is None or entry["file"] == file) and superseded_tests.matches(entry, test_id) for entry in entries
        )

    return matches_approved


def _has_symlink_component(path: Path) -> bool:
    """True if ``path`` or its immediate parent directory is a symlink (before resolving)."""
    cur = path if path.is_absolute() else (Path.cwd() / path)
    if cur.is_symlink():
        return True
    parent = cur.parent
    return parent != cur and parent.is_symlink()


def _from_run_state(state_path: Path) -> dict[str, Any]:
    if state_path.is_symlink() or state_path.parent.is_symlink():
        raise ValueError(f"refusing symlinked plan state path: {state_path}")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read plan run state {state_path}: {error}") from None
    if not isinstance(state, dict):
        raise ValueError(f"plan run state {state_path} is not a JSON object")
    run_state = cast("RunState", state)
    if build_worktree.moved(run_state) and isinstance(state.get("workspace"), str):
        resolved = build_worktree.resolve(state["workspace"], state_path.parent, run_state)
        if resolved is not None:
            _tree, child_dir, saved_state = resolved
            state_path = child_dir / "state.json"
            state = dict(saved_state)
            run_state = saved_state
    try:
        is_approved = contracts.approved(run_state)
    except (KeyError, TypeError, ValueError):
        is_approved = False
    if not is_approved:
        raise ValueError(
            f"plan in {state_path.parent} is not approved; accept the plan first before verifying against it"
        )
    contract = state.get("goal_contract") or {}
    body = contract.get("body")
    if not isinstance(body, dict):
        raise ValueError(f"approved plan in {state_path.parent} has no contract body")
    entries = superseded_tests.approved(run_state, retired=True)
    criteria, guards, guard_commands, guard_only = _extract_criteria(body)
    guard_cases = [case for case in test_cases.plan_cases(body) if case.get("kind") == "preserve"]
    outcome = str(body.get("intended_outcome") or "").strip()
    exclusions = [str(item).strip() for item in (body.get("scope_exclusions") or []) if str(item).strip()]
    base_commit = state.get("base_commit")
    saved_workspace = state.get("workspace")
    return {
        "source": str(state_path.parent),
        "kind": "run",
        "revision": contract.get("revision"),
        "goal_hash": str(contract.get("hash") or ""),
        "intended_outcome": outcome,
        "criteria": criteria,
        "superseded": entries,
        "replaced": _replaced_matcher(entries),
        "guards": guards,
        "guard_cases": guard_cases,
        "guard_commands": guard_commands,
        "guard_only": guard_only,
        "base_commit": base_commit if isinstance(base_commit, str) and base_commit.strip() else None,
        "workspace": saved_workspace if isinstance(saved_workspace, str) and saved_workspace.strip() else None,
        "review_prompt_section": _format_review_section(outcome, criteria, entries, exclusions, guard_only),
    }


def _from_export_file(path: Path) -> dict[str, Any]:
    raise ValueError(
        f"exported plan file {path} cannot prove independent approval (its approval fields are self-signed); "
        "pass the saved AutoCode run directory or its state.json to --plan instead"
    )


def load(plan_ref: str | Path) -> dict[str, Any]:
    """Load and validate an approved plan from a saved AutoCode run directory or its ``state.json``."""
    raw_path = Path(plan_ref).expanduser()
    if _has_symlink_component(raw_path):
        raise ValueError(f"refusing symlinked plan path: {raw_path}")
    path = raw_path.resolve()
    if path.is_dir():
        state_path = path / "state.json"
        if state_path.is_symlink():
            raise ValueError(f"refusing symlinked plan state.json: {state_path}")
        if not state_path.is_file():
            raise ValueError(f"{path} is not an AutoCode run directory (missing state.json)")
        return _from_run_state(state_path)
    if not path.is_file():
        raise ValueError(f"plan path does not exist: {path}")
    if path.name == "state.json":
        return _from_run_state(path)
    return _from_export_file(path)


_GUARD_DEP_DIRS: Final = (".venv", "venv", "node_modules")
_GUARD_SKIP_ROOTS: Final = frozenset({".git", ".autocode"})


def _is_dep_rel(rel: PurePosixPath | Path) -> bool:
    """Return True iff ``rel`` starts with one of the live-linked dependency directories."""
    return bool(rel.parts and rel.parts[0] in _GUARD_DEP_DIRS)


def _unlink_or_rmtree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _ensure_real_parent_dirs(root: Path, dst: Path) -> None:
    """Create ``dst.parent`` under ``root``, replacing any symlink or file ancestor so overlay writes never escape."""
    rel_parent = dst.parent.relative_to(root)
    cur = root
    for part in rel_parent.parts:
        cur = cur / part
        if cur.is_symlink() or cur.is_file():
            cur.unlink()
        cur.mkdir(exist_ok=True)


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _raw_target_touches_dep_or_escapes(rel: str, raw_target: str) -> bool:
    """True iff walking ``raw_target`` from ``rel``'s parent ever escapes repo root or enters dep/skip prefixes."""
    if not raw_target or "\0" in raw_target or os.path.isabs(raw_target):
        return True
    rel_parts = PurePosixPath(rel).parts
    if not rel_parts or rel_parts[0] in _GUARD_SKIP_ROOTS or rel_parts[0] in _GUARD_DEP_DIRS or ".." in rel_parts:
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
        if stack and (stack[0] in _GUARD_DEP_DIRS or stack[0] in _GUARD_SKIP_ROOTS):
            return True
    return not stack


def _sanitize_worktree_symlinks(workspace: Path, tree: Path, *, skip_dep_roots: bool = False) -> None:
    """Ensure no repo symlink in ``tree`` escapes ``tree`` or traverses live-linked dependency dirs."""
    ws = workspace.resolve()
    root = tree.resolve()
    dep_roots = frozenset(_GUARD_DEP_DIRS)
    for cur_dir, dirnames, filenames in os.walk(root, followlinks=False):
        cur_path = Path(cur_dir)
        is_root = cur_path == root
        # Prune .git everywhere and root-level .autocode, plus root-level dep dirs after linking.
        skip_dirs = (
            {".git"} | ({".autocode"} if is_root else set()) | (dep_roots if (skip_dep_roots and is_root) else set())
        )
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in [*dirnames, *filenames]:
            if skip_dep_roots and is_root and name in dep_roots:
                continue
            item = cur_path / name
            if not item.is_symlink():
                continue
            rel_item = item.relative_to(root).as_posix()
            try:
                raw_target = os.readlink(item)
            except OSError:
                item.unlink()
                continue
            resolved = _safe_resolve(item)
            if resolved is None:
                item.unlink()
                continue
            if not os.path.isabs(raw_target):
                if _raw_target_touches_dep_or_escapes(rel_item, raw_target):
                    item.unlink()
                    continue
                if resolved.is_relative_to(root):
                    if _is_dep_rel(resolved.relative_to(root)):
                        item.unlink()
                    continue
                item.unlink()
                continue
            item.unlink()
            if resolved.is_relative_to(ws):
                rel_ws = resolved.relative_to(ws)
                if not _is_dep_rel(rel_ws) and not (rel_ws.parts and rel_ws.parts[0] in _GUARD_SKIP_ROOTS):
                    target_in_tree = root / rel_ws
                    os.symlink(os.path.relpath(target_in_tree, start=item.parent), item)


def _git_ls_files_set(cwd: Path, args: tuple[str, ...]) -> set[str] | None:
    proc = subprocess.run(["git", "ls-files", "-z", *args], cwd=cwd, capture_output=True, check=False)
    if proc.returncode != 0:
        return None
    out: set[str] = set()
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        rel = os.fsdecode(raw)
        parts = PurePosixPath(rel).parts
        if not parts or parts[0] in _GUARD_SKIP_ROOTS or ".." in parts:
            continue
        out.add(rel)
    return out


def staged_index_changes(workspace: Path, base_commit: str) -> dict[str, str] | None:
    """Return ``{path: status}`` for live Git index entries differing from ``base_commit``, or ``None`` on Git error."""
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-status", "--no-renames", "-z", base_commit],
        cwd=workspace,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    tokens = proc.stdout.split(b"\0")
    out: dict[str, str] = {}
    status_map = {"A": "added", "D": "deleted", "M": "modified", "T": "modified"}
    idx = 0
    while idx + 1 < len(tokens):
        code_b = tokens[idx]
        path_b = tokens[idx + 1]
        idx += 2
        if not code_b or not path_b:
            continue
        rel = os.fsdecode(path_b)
        parts = PurePosixPath(rel).parts
        if not parts or parts[0] in _GUARD_SKIP_ROOTS or ".." in parts:
            continue
        code = code_b.decode("ascii", errors="replace")[:1]
        out[rel] = status_map.get(code, "modified")
    return out


def staged_index_diff(
    workspace: Path,
    base_commit: str,
    *,
    files: Sequence[str] | None = None,
) -> str | None:
    """Return unified staged Git diff against ``base_commit``, or ``None`` on Git error."""
    cmd = ["git", "diff", "--cached", "--no-color", "--no-ext-diff", base_commit]
    if files:
        cmd.extend(["--", *files])
    proc = subprocess.run(
        cmd,
        cwd=workspace,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def staged_index_signature(workspace: Path) -> str | None:
    """Return a SHA-256 digest of ``workspace``'s live Git index entries without mutating ``.git/objects``."""
    proc = subprocess.run(["git", "ls-files", "--stage", "-z"], cwd=workspace, capture_output=True, check=False)
    if proc.returncode != 0:
        return None
    return hashlib.sha256(proc.stdout).hexdigest()


def _is_safe_index_symlink(ws: Path, tree_root: Path, rel: str, raw_target: str) -> bool:
    """True iff staged symlink ``rel -> raw_target`` stays safely inside repo and never traverses dependency prefixes."""
    if _raw_target_touches_dep_or_escapes(rel, raw_target):
        return False
    joined = posixpath.join(posixpath.dirname(rel), raw_target)
    norm = posixpath.normpath(joined)
    if norm in ("", ".") or norm.startswith("/") or norm == ".." or norm.startswith("../"):
        return False
    parts = PurePosixPath(norm).parts
    if not parts or parts[0] in _GUARD_SKIP_ROOTS or ".." in parts or _is_dep_rel(PurePosixPath(norm)):
        return False
    ws_resolved = _safe_resolve((ws / rel).parent / raw_target)
    if ws_resolved is None or not ws_resolved.is_relative_to(ws) or _is_dep_rel(ws_resolved.relative_to(ws)):
        return False
    tree_resolved = _safe_resolve((tree_root / rel).parent / raw_target)
    if tree_resolved is None or not tree_resolved.is_relative_to(tree_root):
        return False
    return not _is_dep_rel(tree_resolved.relative_to(tree_root))


def _filter_index_entries(source_cwd: Path, ws: Path, target_root: Path) -> tuple[list[bytes], bool] | None:
    """Read ``git ls-files --stage -z`` from ``source_cwd`` and filter unsafe ``120000`` symlinks."""
    staged = subprocess.run(["git", "ls-files", "--stage", "-z"], cwd=source_cwd, capture_output=True, check=False)
    if staged.returncode != 0:
        return None
    kept: list[bytes] = []
    dropped_any = False
    for raw in staged.stdout.split(b"\0"):
        if not raw:
            continue
        meta_b, sep, path_b = raw.partition(b"\t")
        if not sep:
            return None
        try:
            meta_parts = meta_b.decode("ascii").split(" ")
        except UnicodeDecodeError:
            return None
        if len(meta_parts) != 3:
            return None
        mode, oid, _stage = meta_parts
        rel = os.fsdecode(path_b)
        parts = PurePosixPath(rel).parts
        if not parts or parts[0] in _GUARD_SKIP_ROOTS or ".." in parts:
            dropped_any = True
            continue
        if mode == "120000":
            blob = subprocess.run(["git", "cat-file", "blob", oid], cwd=source_cwd, capture_output=True, check=False)
            if blob.returncode != 0:
                return None
            if b"\0" in blob.stdout or not _is_safe_index_symlink(ws, target_root, rel, os.fsdecode(blob.stdout)):
                dropped_any = True
                continue
        kept.append(raw)
    return kept, dropped_any


def _write_worktree_index(target_root: Path, entries: list[bytes]) -> bool:
    """Replace ``target_root``'s Git index with ``entries`` and refresh stat cache."""
    empty = subprocess.run(["git", "read-tree", "--empty"], cwd=target_root, capture_output=True, check=False)
    if empty.returncode != 0:
        return False
    if entries:
        payload = b"\0".join(entries) + b"\0"
        upd = subprocess.run(
            ["git", "update-index", "-z", "--index-info"],
            cwd=target_root,
            input=payload,
            capture_output=True,
            check=False,
        )
        if upd.returncode != 0:
            return False
        ref = subprocess.run(
            ["git", "update-index", "-q", "--ignore-submodules", "--refresh"],
            cwd=target_root,
            capture_output=True,
            check=False,
        )
        if ref.returncode not in (0, 1):
            return False
    return True


def _sanitize_worktree_index(workspace: Path, tree: Path) -> bool:
    """Strip any unsafe ``120000`` symlinks from ``tree``'s own Git index so ``git checkout`` cannot recreate them."""
    ws = workspace.resolve()
    tree_root = tree.resolve()
    filtered = _filter_index_entries(tree_root, ws, tree_root)
    if filtered is None:
        return False
    kept, dropped_any = filtered
    if not dropped_any:
        return True
    return _write_worktree_index(tree_root, kept)


def _sync_candidate_index(
    ws: Path,
    cand_root: Path,
    *,
    stage_working_tree: bool = False,
    live_paths: set[str] | None = None,
) -> bool:
    """Replicate either sanitized working-tree bytes (``stage_working_tree``) or filtered live index into ``cand_root``."""
    if stage_working_tree:
        paths = (
            live_paths
            if live_paths is not None
            else (_git_ls_files_set(ws, ("--cached", "--others", "--exclude-standard")) or set())
        )
        entries: list[bytes] = []
        for rel in sorted(paths):
            parts = PurePosixPath(rel).parts
            if not parts or parts[0] in _GUARD_SKIP_ROOTS or ".." in parts:
                continue
            dst = cand_root / rel
            if dst.is_symlink():
                raw_link = os.fsencode(os.readlink(dst))
                blob = subprocess.run(
                    ["git", "hash-object", "-w", "--no-filters", "--stdin"],
                    cwd=cand_root,
                    input=raw_link,
                    capture_output=True,
                    check=False,
                )
                if blob.returncode != 0:
                    return False
                entries.append(f"120000 {blob.stdout.decode('ascii').strip()} 0\t{rel}".encode())
            elif dst.is_file():
                blob = subprocess.run(
                    ["git", "hash-object", "-w", "--no-filters", "--stdin"],
                    cwd=cand_root,
                    input=dst.read_bytes(),
                    capture_output=True,
                    check=False,
                )
                if blob.returncode != 0:
                    return False
                mode = "100755" if (os.lstat(dst).st_mode & 0o111) else "100644"
                entries.append(f"{mode} {blob.stdout.decode('ascii').strip()} 0\t{rel}".encode())
        return _write_worktree_index(cand_root, entries)
    filtered = _filter_index_entries(ws, ws, cand_root)
    if filtered is None:
        return False
    kept, _dropped_any = filtered
    return _write_worktree_index(cand_root, kept)


def _sync_candidate_worktree(
    workspace: Path,
    cand_wt: Path,
    *,
    stage_working_tree: bool = False,
    materialize_staged_index: bool = False,
) -> bool:
    """Overlay ``workspace``'s live files, deletions, and Git index state onto detached worktree ``cand_wt``."""
    ws = workspace.resolve()
    cand_root = cand_wt.resolve()
    live_paths = _git_ls_files_set(ws, ("--cached", "--others", "--exclude-standard"))
    cand_cached = _git_ls_files_set(cand_root, ("--cached",))
    if live_paths is None or cand_cached is None:
        return False

    # Sanitize HEAD symlinks before any overlay write so tracked directory symlinks cannot be traversed.
    _sanitize_worktree_symlinks(ws, cand_root)

    if materialize_staged_index and not stage_working_tree:
        if not _sync_candidate_index(ws, cand_root, stage_working_tree=False):
            return False
        cand_indexed = _git_ls_files_set(cand_root, ("--cached",))
        if cand_indexed is None:
            return False
        for rel in sorted(cand_cached - cand_indexed):
            dst = cand_root / rel
            if dst.exists() or dst.is_symlink():
                _unlink_or_rmtree(dst)
        chk = subprocess.run(
            ["git", "checkout-index", "--all", "--force"],
            cwd=cand_root,
            capture_output=True,
            check=False,
        )
        if chk.returncode != 0:
            return False
        _sanitize_worktree_symlinks(ws, cand_root)
        return True

    for rel in sorted(cand_cached):
        src = ws / rel
        if rel not in live_paths or (not src.exists() and not src.is_symlink()):
            dst = cand_root / rel
            if dst.exists() or dst.is_symlink():
                _unlink_or_rmtree(dst)

    for rel in sorted(live_paths):
        src = ws / rel
        dst = cand_root / rel
        if not src.exists() and not src.is_symlink():
            if dst.exists() or dst.is_symlink():
                _unlink_or_rmtree(dst)
            continue
        _ensure_real_parent_dirs(cand_root, dst)
        if src.is_symlink():
            if dst.exists() or dst.is_symlink():
                _unlink_or_rmtree(dst)
            try:
                raw_target = os.readlink(src)
            except OSError:
                continue
            if not os.path.isabs(raw_target) and _raw_target_touches_dep_or_escapes(rel, raw_target):
                continue
            resolved = _safe_resolve(src)
            if resolved is not None and resolved.is_relative_to(ws):
                rel_ws = resolved.relative_to(ws)
                if not _is_dep_rel(rel_ws) and not (rel_ws.parts and rel_ws.parts[0] in _GUARD_SKIP_ROOTS):
                    target_in_cand = cand_root / rel_ws
                    os.symlink(os.path.relpath(target_in_cand, start=dst.parent), dst)
        elif src.is_dir():
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            dst.mkdir(exist_ok=True)
        elif src.is_file():
            if dst.is_symlink() or dst.is_dir():
                _unlink_or_rmtree(dst)
            shutil.copy2(src, dst)

    _sanitize_worktree_symlinks(ws, cand_root)

    # Replicate either working tree bytes or workspace's staged Git index into cand_wt.
    return _sync_candidate_index(ws, cand_root, stage_working_tree=stage_working_tree, live_paths=live_paths)


@contextlib.contextmanager
def staged_worktree(workspace: Path, *, base_commit: str = "HEAD") -> Iterator[Path]:
    """Yield an isolated detached Git worktree whose index and disk materialize ``workspace``'s filtered staged index."""
    with tempfile.TemporaryDirectory(prefix="autocode-staged-replay-") as td:
        staged_wt = Path(td) / "staged"
        added = subprocess.run(
            ["git", "worktree", "add", "--detach", "--quiet", str(staged_wt), base_commit],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        if added.returncode != 0:
            raise ValueError(f"could not prepare scratch worktree for staged index: {added.stderr.strip()}")
        try:
            if not _sync_candidate_worktree(
                workspace,
                staged_wt,
                stage_working_tree=False,
                materialize_staged_index=True,
            ):
                raise ValueError("could not materialize staged Git index into scratch worktree")
            yield staged_wt
        finally:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(staged_wt)],
                cwd=workspace,
                capture_output=True,
                check=False,
            )


def _merge_dep_dir(src_dir: Path, dst_dir: Path) -> None:
    """Link missing non-symlink children recursively when a tracked dir occupies a dependency prefix."""
    for child in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if child.is_symlink():
            continue
        child_dst = dst_dir / child.name
        if not child_dst.exists() and not child_dst.is_symlink():
            os.symlink(child, child_dst)
        elif child.is_dir() and child_dst.is_dir() and not child_dst.is_symlink():
            _merge_dep_dir(child, child_dst)


def _link_guard_dependencies(workspace: Path, target_tree: Path) -> None:
    """Symlink non-symlink workspace dependency dirs (or missing children when tracked dirs exist) into scratch tree."""
    ws = workspace.resolve()
    for name in _GUARD_DEP_DIRS:
        src = ws / name
        dst = target_tree / name
        if not (src.is_dir() and not src.is_symlink()):
            continue
        if not dst.exists() and not dst.is_symlink():
            os.symlink(src, dst)
        elif dst.is_dir() and not dst.is_symlink():
            _merge_dep_dir(src, dst)


def run_guard_commands(
    workspace: Path,
    base_commit: str,
    guard_commands: tuple[str, ...],
    *,
    timeout: int = 300,
    link_dependencies: bool = True,
    stage_working_tree: bool = False,
    materialize_staged_index: bool = False,
) -> tuple[list[str], list[str]]:
    """Run approved ``guard: run ...`` commands in isolated detached Git worktrees of ``base_commit`` and ``workspace``."""
    if not guard_commands:
        return [], []
    preserved: list[str] = []
    missing: list[str] = []
    with tempfile.TemporaryDirectory(prefix="autocode-guard-replay-") as td:
        tmp_dir = Path(td)
        base_wt = tmp_dir / "base"
        cand_wt = tmp_dir / "candidate"
        added_base = subprocess.run(
            ["git", "worktree", "add", "--detach", "--quiet", str(base_wt), base_commit],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        if added_base.returncode != 0:
            for gcmd in guard_commands:
                missing.append(f"Approved guard command could not prepare base checkout ({base_commit[:12]}): {gcmd}")
            return [], missing
        added_cand_ok = False
        try:
            _sanitize_worktree_symlinks(workspace, base_wt)
            if not _sanitize_worktree_index(workspace, base_wt):
                for gcmd in guard_commands:
                    missing.append(
                        f"Approved guard command could not sanitize base scratch index ({base_commit[:12]}): {gcmd}"
                    )
                return [], missing
            added_cand = subprocess.run(
                ["git", "worktree", "add", "--detach", "--quiet", str(cand_wt), base_commit],
                cwd=workspace,
                capture_output=True,
                text=True,
                check=False,
            )
            if added_cand.returncode != 0:
                for gcmd in guard_commands:
                    missing.append(f"Approved guard command could not prepare candidate scratch worktree: {gcmd}")
                return [], missing
            added_cand_ok = True
            if not _sync_candidate_worktree(
                workspace,
                cand_wt,
                stage_working_tree=stage_working_tree,
                materialize_staged_index=materialize_staged_index,
            ):
                for gcmd in guard_commands:
                    missing.append(f"Approved guard command could not sync candidate scratch worktree: {gcmd}")
                return [], missing
            if link_dependencies:
                _link_guard_dependencies(workspace, base_wt)
                _link_guard_dependencies(workspace, cand_wt)
                # Re-validate repo symlinks against the final post-link dependency layout without traversing dep roots.
                _sanitize_worktree_symlinks(workspace, base_wt, skip_dep_roots=True)
                _sanitize_worktree_symlinks(workspace, cand_wt, skip_dep_roots=True)
            for gcmd in guard_commands:
                try:
                    base_res = subprocess.run(
                        gcmd,
                        shell=True,
                        cwd=base_wt,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    missing.append(f"Approved guard command timed out on base: {gcmd}")
                    continue
                try:
                    cand_res = subprocess.run(
                        gcmd,
                        shell=True,
                        cwd=cand_wt,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    missing.append(f"Approved guard command timed out on candidate: {gcmd}")
                    continue
                if cand_res.returncode != 0:
                    missing.append(f"Approved guard command failed on candidate (exit {cand_res.returncode}): {gcmd}")
                elif base_res.returncode != 0:
                    missing.append(f"Approved guard command did not pass on base (exit {base_res.returncode}): {gcmd}")
                else:
                    preserved.append(gcmd)
        finally:
            if added_cand_ok:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(cand_wt)],
                    cwd=workspace,
                    capture_output=True,
                    check=False,
                )
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(base_wt)],
                cwd=workspace,
                capture_output=True,
                check=False,
            )
    return preserved, missing


def _infer_guard_framework(test_ids: Sequence[str]) -> str | None:
    for tid in test_ids:
        if ".rs::" in tid or tid.startswith("Doc-tests "):
            return "cargo"
        if any(ext in tid for ext in (".js::", ".jsx::", ".mjs::", ".cjs::", ".ts::", ".tsx::")):
            return "node"
        if ".rb::" in tid:
            return "rspec"
    return None


def _guard_case_entries(
    guards: tuple[str, ...], guard_cases: Sequence[dict[str, Any]] | None
) -> list[tuple[str, dict[str, Any]]]:
    entries: list[tuple[str, dict[str, Any]]] = []
    if guard_cases:
        for idx, case in enumerate(guard_cases):
            label = str(
                case.get("test_name") or case.get("native_name") or case.get("title") or case.get("id") or f"G{idx + 1}"
            )
            entries.append((label, dict(case)))
        covered = {label for label, _ in entries}
        for idx, guard_name in enumerate(guards):
            if guard_name in covered:
                continue
            declared = test_cases.declared_test_name(guard_name) or test_cases._named_test(guard_name)
            native = None if declared else test_cases.native_test_name(guard_name)
            entries.append(
                (
                    guard_name,
                    {
                        "id": f"guard_{idx + 1}",
                        "kind": "preserve",
                        **({"test_name": declared} if declared else {}),
                        **({"native_name": native} if native else {}),
                        **({"title": guard_name} if guard_name and not declared else {}),
                    },
                )
            )
        return entries
    for idx, guard_name in enumerate(guards):
        declared = test_cases.declared_test_name(guard_name) or test_cases._named_test(guard_name)
        native = None if declared else test_cases.native_test_name(guard_name)
        entries.append(
            (
                guard_name,
                {
                    "id": f"guard_{idx + 1}",
                    "kind": "preserve",
                    **({"test_name": declared} if declared else {}),
                    **({"native_name": native} if native else {}),
                    **({"title": guard_name} if guard_name and not declared else {}),
                },
            )
        )
    return entries


def check_guards(
    base_suite: dict | None,
    result: dict,
    guards: tuple[str, ...],
    *,
    suppress_suite_fallback: bool = False,
    plan_guard_command: str | None = None,
    framework: Any = None,
    guard_cases: Sequence[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(preserved_tests, missing_guard_failures)`` for a plan's ``guard:`` criteria."""
    checks = result.get("checks") or {}
    base_receipt = (base_suite or {}).get("receipt") or {}
    cand_receipt = checks.get("suite_on_candidate") or {}
    base_passed = set((base_receipt.get("results") or {}).get("passed") or [])
    cand_passed = set((cand_receipt.get("results") or {}).get("passed") or [])
    pass_to_pass = sorted(base_passed & cand_passed)
    if not pass_to_pass:
        pass_to_pass = list(result.get("suite_pass_to_pass") or [])
    fw_name = getattr(framework, "name", framework) if framework is not None else _infer_guard_framework(pass_to_pass)
    missing: list[str] = []
    matched: list[str] = []
    entries = _guard_case_entries(guards, guard_cases)
    bound_cases = (
        test_cases.titled(test_cases.bound([case for _, case in entries], fw_name), fw_name, pass_to_pass)
        if entries
        else []
    )
    for (label, _raw_case), bound_case in zip(entries, bound_cases, strict=True):
        hits: list[str] = []
        bound_name = bound_case.get("test_name")
        if bound_name:
            hits = list(test_cases.match_cases([bound_case], pass_to_pass, framework=fw_name).get(bound_case["id"], ()))
            if not hits:
                hits = [test_id for test_id in pass_to_pass if superseded_tests._names_the_test(test_id, bound_name)]
        if hits:
            matched.extend(hits)
        else:
            missing.append(f"Approved guard test did not pass on both base and candidate: {label}")
    if plan_guard_command:
        base_rc = base_receipt.get("exit_code")
        cand_rc = cand_receipt.get("exit_code")
        if cand_rc != 0:
            missing.append(f"Approved guard command failed on candidate (exit {cand_rc}): {plan_guard_command}")
        elif base_rc != 0:
            missing.append(f"Approved guard command did not pass on base (exit {base_rc}): {plan_guard_command}")
    has_named_guards = bool(entries)
    if suppress_suite_fallback and not has_named_guards:
        preserved: list[str] = []
    elif has_named_guards:
        preserved = sorted(dict.fromkeys(matched))
    else:
        preserved = sorted(dict.fromkeys(pass_to_pass))
    if (
        not preserved
        and not has_named_guards
        and not suppress_suite_fallback
        and base_receipt.get("exit_code") == 0
        and cand_receipt.get("exit_code") == 0
        and not result.get("failures")
        and not result.get("unverified")
    ):
        suite_cmd = plan_guard_command or (result.get("commands") or {}).get("suite") or cand_receipt.get("command")
        if suite_cmd:
            preserved = [str(suite_cmd)]
    return preserved, missing
