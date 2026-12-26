"""Living per-repository (CONTEXT.md) and shared cross-repository (SYSTEM.md) context.

A repository may keep its current purpose, behavioral invariants, architecture boundaries
and confirmed decisions in ``CONTEXT.md`` (or ``.autocode/CONTEXT.md`` / ``docs/CONTEXT.md``),
and share cross-repository ownership, wire contracts and system decisions in ``SYSTEM.md``
(in-repo or referenced via ``system-context = "../peer/SYSTEM.md"`` in ``.autocode/config.toml``).

External ``system-context`` paths are admitted only when they resolve inside a repository or
source root that the operator registered in ``source-catalog.json`` (never from untrusted model
text or arbitrary host paths), and are staged read-only into ``.autocode/cache/system-context.md``
under ``private_source_exceptions`` so contained stages, ``autocode verify`` and ``autocode simplify``
read them within the workspace boundary.

Utility/domain layer: imports only stdlib and ``autocode_util``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

KEY = "system-context"
SETTING = "system_context"
SOURCE_ID = "living-system-context"
CACHE_REL_PATH = ".autocode/cache/system-context.md"
REPO_CONTEXT_PATHS: tuple[str, ...] = ("CONTEXT.md", ".autocode/CONTEXT.md", "docs/CONTEXT.md")
REPO_SYSTEM_PATHS: tuple[str, ...] = ("SYSTEM.md", ".autocode/SYSTEM.md", "docs/SYSTEM.md")
MAX_REPO_CONTEXT_BYTES = 24_576
MAX_SYSTEM_CONTEXT_BYTES = 32_768

STAGE_RULE = """
LIVING CONTEXT (CONTEXT.md / SYSTEM.md). When CURRENT/STABLE HANDOFF DATA includes living_context:
- Treat repo_context (CONTEXT.md) and system_context (SYSTEM.md) as the authoritative record of
  this project's current behavioral invariants, architecture boundaries, cross-repository contracts
  and human-confirmed decisions. Do not silently break or remove a behavior or guard protected by
  an invariant or decision.
- When the user's request or confirmed answer intentionally alters a behavioral invariant, module
  boundary, cross-repository contract or architectural decision, update CONTEXT.md (and in-repo
  SYSTEM.md when present) IN PLACE in the same change—replacing superseded rules rather than
  appending a run diary—and record only human-confirmed decisions, never unverified assumptions.
- During reviews and completion checks, treat silent doc-code drift (changing a documented contract,
  invariant or boundary without updating CONTEXT.md / SYSTEM.md, or breaking a recorded cross-repo
  contract) as a blocking finding.
"""

VERIFY_INSTRUCTION = (
    "Check the diff against the behavioral invariants, architecture boundaries, cross-repository "
    "contracts and confirmed decisions below. Report a `blocking` finding if the change violates an "
    "active invariant or decision, breaks a cross-repository contract, or alters a documented public "
    "behavior or architecture boundary without updating the corresponding context file in the diff."
)

SIMPLIFY_INSTRUCTION = (
    "Preserve every behavioral invariant, architecture boundary, cross-repository contract and "
    "decision-protected guard recorded below. Never remove an edge-case check, fallback or boundary "
    "that a recorded invariant or decision protects."
)


def checked(value: object, source: str) -> str:
    """Validate ``system-context`` in ``.autocode/config.toml`` or ``[tool.autocode]``."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{source}: {KEY} must be a non-empty .md file path")
    cleaned = value.strip()
    if not cleaned.lower().endswith(".md"):
        raise ValueError(f"{source}: {KEY} must name a Markdown (.md) file")
    return cleaned


def _catalog_file() -> Path:
    selected = os.environ.get("AUTOCODE_SOURCE_CATALOG_HOME") or os.environ.get("AUTOCODE_HOME")
    base = Path(selected).expanduser() if selected and selected.strip() else (Path.home() / ".autocode")
    return base / "source-catalog.json"


def _catalog_roots() -> list[Path]:
    """Operator-registered directories from ``source-catalog.json`` permitted for external SYSTEM.md."""
    path = _catalog_file()
    try:
        if path.is_symlink() or not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return []
    roots: list[Path] = []
    for key in ("roots", "repositories"):
        entries = payload.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            raw = entry.get("path") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                candidate = Path(raw).expanduser()
                if candidate.is_dir():
                    roots.append(candidate.resolve())
            except OSError:
                continue
    return roots


def _read_bounded_in_root(root: Path, rel_path: str, max_bytes: int) -> tuple[Path, str, str] | None:
    """Read a non-symlink UTF-8 Markdown file at ``rel_path`` strictly inside ``root``."""
    try:
        resolved_root = root.resolve()
        current = root
        for part in PurePosixPath(rel_path).parts:
            if part in ("", ".", ".."):
                return None
            current = current / part
            if current.is_symlink():
                return None
        if not current.is_file():
            return None
        resolved = current.resolve()
        if not resolved.is_relative_to(resolved_root):
            return None
        size = resolved.stat().st_size
        if size <= 0 or size > max_bytes:
            return None
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not text.strip():
        return None
    return resolved, text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_external_registered_md(
    candidate: Path, allowed_roots: list[Path], max_bytes: int
) -> tuple[Path, str, str] | None:
    """Read an external ``.md`` file only when it resolves inside an operator-registered catalog root."""
    if not allowed_roots:
        return None
    try:
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        if resolved.suffix.lower() != ".md" or not resolved.is_file():
            return None
        matched_root = next((cat_root for cat_root in allowed_roots if resolved.is_relative_to(cat_root)), None)
        if matched_root is None:
            return None
        # Ensure no symlink component sits between matched_root and resolved.
        check_cur = matched_root
        for part in resolved.relative_to(matched_root).parts:
            check_cur = check_cur / part
            if check_cur.is_symlink():
                return None
        size = resolved.stat().st_size
        if size <= 0 or size > max_bytes:
            return None
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not text.strip():
        return None
    return resolved, text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _configured_system_path(workspace: Path, explicit: str | None = None) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    config = workspace / ".autocode" / "config.toml"
    pyproject = workspace / "pyproject.toml"
    found: str | None = None
    if pyproject.is_file() and not pyproject.is_symlink():
        try:
            table = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("autocode")
            if isinstance(table, dict) and isinstance(table.get(KEY), str):
                found = checked(table[KEY], str(pyproject))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
            pass
    if config.is_file() and not config.is_symlink():
        try:
            table = tomllib.loads(config.read_text(encoding="utf-8"))
            if isinstance(table, dict) and isinstance(table.get(KEY), str):
                found = checked(table[KEY], str(config))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
            pass
    return found


def read_repo_context(workspace: str | Path | None) -> dict[str, str] | None:
    """Discover and read per-repository ``CONTEXT.md``, if present and valid."""
    if not workspace:
        return None
    root = Path(workspace)
    if not root.is_dir():
        return None
    for rel in REPO_CONTEXT_PATHS:
        loaded = _read_bounded_in_root(root, rel, MAX_REPO_CONTEXT_BYTES)
        if loaded is not None:
            _, text, digest = loaded
            return {"path": rel, "sha256": digest, "text": text}
    return None


def resolve_system_context(workspace: str | Path | None, configured: str | None = None) -> dict[str, Any] | None:
    """Resolve shared ``SYSTEM.md`` (in-workspace or operator-registered external path)."""
    if not workspace:
        return None
    root = Path(workspace)
    if not root.is_dir():
        return None
    raw = _configured_system_path(root, configured)
    if raw:
        raw_path = Path(raw).expanduser()
        candidate = raw_path if raw_path.is_absolute() else (root / raw_path)
        try:
            resolved_root = root.resolve()
            resolved_candidate = candidate.resolve()
            inside = resolved_candidate.is_relative_to(resolved_root)
        except OSError:
            inside = False
        if inside:
            rel = resolved_candidate.relative_to(resolved_root).as_posix()
            loaded = _read_bounded_in_root(root, rel, MAX_SYSTEM_CONTEXT_BYTES)
            if loaded is not None:
                resolved, text, digest = loaded
                return {
                    "canonical_path": str(resolved),
                    "workspace_path": rel,
                    "in_workspace": True,
                    "sha256": digest,
                    "text": text,
                }
            return None
        loaded = _read_external_registered_md(candidate, _catalog_roots(), MAX_SYSTEM_CONTEXT_BYTES)
        if loaded is not None:
            resolved, text, digest = loaded
            return {
                "canonical_path": str(resolved),
                "workspace_path": CACHE_REL_PATH,
                "in_workspace": False,
                "sha256": digest,
                "text": text,
            }
        return None
    for rel in (*REPO_SYSTEM_PATHS, CACHE_REL_PATH):
        loaded = _read_bounded_in_root(root, rel, MAX_SYSTEM_CONTEXT_BYTES)
        if loaded is not None:
            resolved, text, digest = loaded
            return {
                "canonical_path": str(resolved),
                "workspace_path": rel,
                "in_workspace": True,
                "sha256": digest,
                "text": text,
            }
    return None


def stage_cache(workspace: str | Path, system_info: dict[str, Any]) -> dict[str, str]:
    """Write ``system_info`` into ``.autocode/cache/system-context.md`` and return its exception record."""
    root = Path(workspace)
    target = root / CACHE_REL_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(str(system_info["text"]), encoding="utf-8")
    os.replace(tmp, target)
    return {
        "sourceId": SOURCE_ID,
        "workspacePath": CACHE_REL_PATH,
        "canonicalPath": str(system_info["canonical_path"]),
        "sha256": str(system_info["sha256"]),
        "access": "READ_ONLY_PRIVATE_CACHE",
    }


def install(state: RunState, workspace: str | Path, configured: str | None = None) -> None:
    """Stage external ``SYSTEM.md`` at run launch and register its ``private_source_exceptions`` record."""
    system_info = resolve_system_context(workspace, configured)
    if system_info is None or system_info["in_workspace"]:
        return
    try:
        record = stage_cache(workspace, system_info)
    except OSError:
        return
    existing = [
        row
        for row in (state.get("private_source_exceptions") or [])
        if isinstance(row, dict) and row.get("sourceId") != SOURCE_ID
    ]
    existing.append(record)
    state["private_source_exceptions"] = existing


def _load_staged_system_for_state(state: RunState, workspace: Path) -> dict[str, Any] | None:
    entry = next(
        (
            row
            for row in (state.get("private_source_exceptions") or [])
            if isinstance(row, dict) and row.get("sourceId") == SOURCE_ID
        ),
        None,
    )
    if entry is not None:
        cached = _read_bounded_in_root(workspace, CACHE_REL_PATH, MAX_SYSTEM_CONTEXT_BYTES)
        if cached is not None and cached[2] == entry.get("sha256"):
            return {
                "canonical_path": str(entry.get("canonicalPath") or cached[0]),
                "workspace_path": CACHE_REL_PATH,
                "sha256": cached[2],
                "text": cached[1],
            }
        # Re-materialize into a fresh task worktree if the canonical registered file still matches launch sha256.
        canonical = entry.get("canonicalPath")
        if isinstance(canonical, str) and canonical:
            loaded = _read_external_registered_md(Path(canonical), _catalog_roots(), MAX_SYSTEM_CONTEXT_BYTES)
            if loaded is not None and loaded[2] == entry.get("sha256"):
                with contextlib.suppress(OSError):
                    stage_cache(
                        workspace,
                        {"canonical_path": str(loaded[0]), "sha256": loaded[2], "text": loaded[1]},
                    )
                return {
                    "canonical_path": str(loaded[0]),
                    "workspace_path": CACHE_REL_PATH,
                    "sha256": loaded[2],
                    "text": loaded[1],
                }
    resolved = resolve_system_context(workspace)
    if resolved is None:
        return None
    if not resolved["in_workspace"]:
        with contextlib.suppress(OSError):
            stage_cache(workspace, resolved)
    return {
        "canonical_path": resolved["canonical_path"],
        "workspace_path": resolved["workspace_path"],
        "sha256": resolved["sha256"],
        "text": resolved["text"],
    }


def for_stage(state: RunState) -> dict[str, Any] | None:
    """Return the ``living_context`` handoff block for a run stage, or None when neither file exists."""
    raw_ws = state.get("workspace")
    if not isinstance(raw_ws, str) or not raw_ws:
        return None
    workspace = Path(raw_ws)
    if not workspace.is_dir():
        return None
    repo_ctx = read_repo_context(workspace)
    sys_ctx = _load_staged_system_for_state(state, workspace)
    if repo_ctx is None and sys_ctx is None:
        return None
    payload: dict[str, Any] = {"rule": STAGE_RULE.strip()}
    if repo_ctx is not None:
        payload["repo_context"] = repo_ctx
    if sys_ctx is not None:
        payload["system_context"] = sys_ctx
    return payload


def prompt_block(workspace: str | Path | None, *, mode: str = "verify") -> str:
    """Formatted ``CONTEXT.md`` + ``SYSTEM.md`` section for ``autocode verify`` or ``autocode simplify``."""
    if not workspace:
        return ""
    root = Path(workspace)
    if not root.is_dir():
        return ""
    repo_ctx = read_repo_context(root)
    sys_ctx = resolve_system_context(root)
    if repo_ctx is None and sys_ctx is None:
        return ""
    if sys_ctx is not None and not sys_ctx["in_workspace"]:
        with contextlib.suppress(OSError):
            stage_cache(root, sys_ctx)
    instruction = SIMPLIFY_INSTRUCTION if mode == "simplify" else VERIFY_INSTRUCTION
    parts = ["## Living project and system context", "", instruction]
    if repo_ctx is not None:
        parts += ["", f"### Repository context (`{repo_ctx['path']}`)", "", repo_ctx["text"].strip()]
    if sys_ctx is not None:
        parts += ["", f"### Shared system context (`{sys_ctx['workspace_path']}`)", "", sys_ctx["text"].strip()]
    return "\n".join(parts) + "\n\n"
