"""Extract read-only sandbox write rejections from a stage's raw event log (#4309).

Read-only stages (Requirements, Planner, Plan Reviewer, Investigator, Design Reviewer,
and report-only repairs) should never attempt file writes or patches. When a model does
attempt a write and the sandbox or tool policy rejects it (for example Codex's
``ERROR codex_core::tools::router: error=patch rejected: writing is blocked by read-only sandbox``
or a failed/declined ``file_change`` / edit ``tool_use`` item), record bounded structured
evidence so the prompt or provider setup can be fixed rather than leaving a lone stderr
line buried in ``.jsonl``.

Observation-only: recording rejections here never changes pass/fail admission or weakens
the ``before["revision"] != after["revision"]`` source-integrity check.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MAX_REJECTIONS = 20
MAX_REASON_CHARS = 300
MAX_PATHS = 10

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CODEX_WRITE_REJECT = re.compile(
    r"(?:codex_core::tools::router:.*(?:patch\s+rejected|read-only\s+sandbox|write.*(?:blocked|denied|rejected))"
    r"|writing\s+is\s+blocked\s+by\s+read-only\s+sandbox"
    r"|patch\s+rejected:\s*writing\s+is\s+blocked)",
    re.IGNORECASE,
)
_WRITE_TOOLS = frozenset({"edit", "write", "patch", "multiedit", "apply_patch", "applypatch", "notebookedit"})
_REJECTED_STATUSES = frozenset({"failed", "declined", "error", "denied", "rejected"})


def _trim(text: str, limit: int = MAX_REASON_CHARS) -> str:
    cleaned = " ".join(_ANSI.sub("", text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _paths_from_changes(changes: Any) -> list[str]:
    if not isinstance(changes, list):
        return []
    found: list[str] = []
    for entry in changes:
        path = entry.get("path") if isinstance(entry, dict) else entry
        if isinstance(path, str) and path.strip() and path not in found:
            found.append(path.strip())
            if len(found) >= MAX_PATHS:
                break
    return found


def _paths_from_input(raw: Any) -> list[str]:
    if not isinstance(raw, dict):
        return []
    found: list[str] = []
    for key in ("filePath", "file_path", "path", "target", "TargetFile"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip() and value not in found:
            found.append(value.strip())
    return found[:MAX_PATHS]


def _from_json_row(row: dict[str, Any], line_no: int) -> dict[str, Any] | None:
    if row.get("type") == "item.completed":
        item = row.get("item")
        if not isinstance(item, dict):
            return None
        if item.get("type") == "file_change" and str(item.get("status") or "").lower() in _REJECTED_STATUSES:
            record: dict[str, Any] = {
                "source": "file_change",
                "line": line_no,
                "tool": "file_change",
                "status": str(item.get("status") or "").lower(),
            }
            if isinstance(item.get("id"), str) and item["id"]:
                record["event_id"] = item["id"]
            paths = _paths_from_changes(item.get("changes"))
            if paths:
                record["paths"] = paths
            reason = item.get("error") or item.get("message") or item.get("aggregated_output")
            if isinstance(reason, str) and reason.strip():
                record["reason"] = _trim(reason)
            return record
        return None

    if row.get("type") == "tool_use":
        part = row.get("part")
        if not isinstance(part, dict):
            return None
        tool = str(part.get("tool") or "").strip().lower()
        if tool not in _WRITE_TOOLS:
            return None
        state = part.get("state")
        if not isinstance(state, dict):
            return None
        status = str(state.get("status") or "").lower()
        if status not in _REJECTED_STATUSES:
            return None
        record = {
            "source": "tool_use",
            "line": line_no,
            "tool": tool,
            "status": status,
        }
        paths = _paths_from_input(state.get("input"))
        if paths:
            record["paths"] = paths
        reason = state.get("error") or state.get("output")
        if isinstance(reason, str) and reason.strip():
            record["reason"] = _trim(reason)
        return record

    return None


def extract(events_path: str | Path) -> list[dict[str, Any]]:
    """Return bounded structured records for rejected file-write/patch attempts in ``events_path``."""
    path = Path(events_path)
    if not path.is_file():
        return []
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("{"):
            try:
                row = json.loads(stripped)
            except ValueError:
                row = None
            if isinstance(row, dict):
                entry = _from_json_row(row, line_no)
                if entry is not None:
                    found.append(entry)
                    if len(found) >= MAX_REJECTIONS:
                        break
                continue
        clean = _ANSI.sub("", stripped)
        if _CODEX_WRITE_REJECT.search(clean):
            tool = "apply_patch" if "patch" in clean.lower() else "file_write"
            found.append(
                {
                    "source": "codex_stderr",
                    "line": line_no,
                    "tool": tool,
                    "status": "rejected",
                    "reason": _trim(clean),
                }
            )
            if len(found) >= MAX_REJECTIONS:
                break
    return found
