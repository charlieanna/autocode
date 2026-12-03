"""Carry what a stopped attempt already executed into its recovery context (#3309).

A provider stream stall archives a Tester attempt whose tool calls did run: the
commands, reads and their outcomes sit in the saved event log. The recovery
instruction already says to inspect retained partial work, but the relaunch got
no concrete record of it, so the model either re-read a multi-thousand-line log
or redid a 40-minute stage from nothing. ``executed`` lists the archived
attempt's completed tool calls, bounded and redacted, as context across both
OpenCode/Kilo ``tool_use`` parts and Codex/Claude ``item.completed`` items.
Every row is unverified and none is citable evidence: the new report still
binds its own executed checks, and this packet grants no verification or
completion authority.

Leaf module: reads one event log and depends only on ``autocode_util``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from typing import Any

try:
    from . import autocode_roles as roles
    from . import autocode_util as util
except ImportError:
    import autocode_roles as roles
    import autocode_util as util

READ_ONLY_STAGES = frozenset(
    {
        *roles.ALL_PLANNING_STAGES,
        "review_completion",
        "review_checkpoint",
        "check_design",
        "write_wrong_implementations",
        "investigate_stuck",
        "resolve_repair",
    }
)

MAX_CALLS = 40
MAX_STALLED_CALLS = 10
MAX_RAW_COMMAND = 128 * 1024
MAX_DETAIL = 200
MAX_OUTPUT = 200
MAX_LINES = 100_000
REDACT_MARGIN = 1024
ITEM_TOOLS = frozenset(
    {
        "command_execution",
        "file_change",
        "tool_call",
        "function_call",
        "mcp_tool_call",
        "web_search",
        "collab_agent_tool_call",
    }
)

# ``stall_phase`` of an attempt that stopped without one provider event: it ran no tool and reported nothing.
BEFORE_FIRST_EVENT = "before_first_event"

INSTRUCTION = (
    "The executed_work packet lists the archived attempt's completed tool calls and their "
    "outputs, unverified: use it to see what was already run and focus this attempt instead "
    "of re-exploring. It is context, never citable evidence; this report still binds its own "
    "executed checks."
)


def _rows(path: object) -> list[dict[str, Any]] | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = list(islice(handle, MAX_LINES))
    except OSError:
        return None
    rows: list[dict[str, Any]] = []
    for line in lines:  # a malformed or scalar line is skipped; the log as a whole still summarises
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def _head(text: object, limit: int) -> str:
    raw = str(text or "").strip()
    value = util.redact(raw[: limit + REDACT_MARGIN])
    return value[:limit] + ("…" if len(raw) > limit or len(value) > limit else "")


def _tail(value: object) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    text = util.redact(raw[-(MAX_OUTPUT + REDACT_MARGIN) :])
    return ("…" + text[-MAX_OUTPUT:]) if len(raw) > MAX_OUTPUT or len(text) > MAX_OUTPUT else text


def _command_exit(part_state: dict[str, Any]) -> int | None:
    """Integer exit code from OpenCode 1.x metadata or OpenCode 2's nested metadata."""
    metadata = part_state.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if "exit" in metadata:
        code = metadata["exit"]
        return code if type(code) is int else None
    nested = metadata.get("metadata")
    if isinstance(nested, dict) and type(nested.get("exit")) is int:
        return nested["exit"]
    return None


def _raw_command_input(value: object) -> str | None:
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            value = parsed
    if isinstance(value, dict) and isinstance(value.get("command"), str):
        command = value["command"].strip()
        if command:
            return command[:MAX_RAW_COMMAND]
    return None


def _detail(tool: object, value: object) -> str:
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            value = parsed
    if isinstance(value, dict):
        if isinstance(value.get("command"), str) and value["command"].strip():
            return _head(value["command"], MAX_DETAIL)
        if isinstance(value.get("filePath"), str):
            where = f"{value.get('offset', '')}:{value.get('limit', '')}"
            return _head(f"{value['filePath']} @{where}", MAX_DETAIL)
        path = (
            value.get("file_path")
            if isinstance(value.get("file_path"), str)
            else value.get("path")
            if isinstance(value.get("path"), str)
            else None
        )
        if path:
            if "offset" in value or "limit" in value:
                return _head(f"{path} @{value.get('offset', '')}:{value.get('limit', '')}", MAX_DETAIL)
            return _head(path, MAX_DETAIL)
    return _head(json.dumps(value, default=str) if value is not None else tool, MAX_DETAIL)


def _part_call(row: dict[str, Any]) -> tuple[tuple[str, object, str] | None, dict[str, Any]] | None:
    part = row.get("part")
    if row.get("type") != "tool_use" or not isinstance(part, dict):
        return None
    state = part.get("state")
    if not isinstance(state, dict):
        return None
    raw_status = state.get("status")
    if raw_status not in ("completed", "error", "failed", "declined"):
        return None
    code = _command_exit(state)
    status = "failed" if raw_status == "completed" and code is not None and code != 0 else str(raw_status)
    call: dict[str, Any] = {
        "tool": part.get("tool"),
        "detail": _detail(part.get("tool"), state.get("input")),
        "status": status,
        "output_tail": _tail(state.get("output")),
    }
    if code is not None:
        call["exit_code"] = code
    part_id = part.get("id")
    key = ("part", row.get("sessionID"), part_id) if isinstance(part_id, str) and part_id else None
    return key, call


def _item_summary(
    item: dict[str, Any], *, kind: str, status: str, code: int | None = None
) -> tuple[dict[str, Any], str | None]:
    raw_cmd: str | None = None
    if kind == "command_execution":
        tool: object = "command_execution"
        raw_cmd = (
            item["command"].strip()[:MAX_RAW_COMMAND]
            if isinstance(item.get("command"), str) and item["command"].strip()
            else None
        )
        detail = _head(item.get("command") or kind, MAX_DETAIL)
    elif kind == "file_change":
        tool = "file_change"
        paths = [
            change["path"]
            for change in (item.get("changes") or [])
            if isinstance(change, dict) and isinstance(change.get("path"), str) and change["path"]
        ]
        detail = _head(", ".join(paths) if paths else kind, MAX_DETAIL)
    elif kind == "web_search":
        tool = "web_search"
        detail = _head(item.get("query") or kind, MAX_DETAIL)
    else:
        tool = (
            item["name"]
            if isinstance(item.get("name"), str) and item["name"]
            else item["tool"]
            if isinstance(item.get("tool"), str) and item["tool"]
            else kind
        )
        given = (
            item["display_input"]
            if isinstance(item.get("display_input"), dict)
            else item.get("arguments")
            if "arguments" in item
            else item.get("input")
        )
        raw_cmd = _raw_command_input(item.get("arguments") if "arguments" in item else item.get("input"))
        detail = _detail(tool, given)
    raw_output = item.get("aggregated_output") if isinstance(item.get("aggregated_output"), str) else item.get("output")
    call: dict[str, Any] = {
        "tool": tool,
        "detail": detail,
        "status": status,
        "output_tail": _tail(raw_output),
    }
    if code is not None:
        call["exit_code"] = code
    return call, raw_cmd


def _item_call(row: dict[str, Any]) -> tuple[tuple[str, object, str] | None, dict[str, Any]] | None:
    item = row.get("item")
    if row.get("type") != "item.completed" or not isinstance(item, dict):
        return None
    kind = item.get("type")
    if not isinstance(kind, str) or kind not in ITEM_TOOLS:
        return None
    raw_status = item.get("status")
    if raw_status in ("in_progress", "pending", "running"):
        return None
    raw_code = item.get("exit_code")
    code = raw_code if type(raw_code) is int else None
    failed = raw_status in ("failed", "declined", "error") or (code is not None and code != 0)
    status = "failed" if failed else "completed"
    call, _ = _item_summary(item, kind=kind, status=status, code=code)
    item_id = item.get("id")
    key = (
        ("item", None, str(item_id))
        if isinstance(item_id, (str, int)) and not isinstance(item_id, bool) and str(item_id)
        else None
    )
    return key, call


def _extract_open(rows: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """Open/stalled tool calls still active when the event log ended, with bounded raw commands."""
    if not rows:
        return [], []
    completed_slots: set[tuple[str, object, str]] = set()
    open_calls: dict[tuple[str, object, str], dict[str, Any]] = {}
    raw_cmds: dict[tuple[str, object, str], str] = {}
    for index, row in enumerate(rows):
        event_type = row.get("type")
        part = row.get("part")
        if event_type == "tool_use" and isinstance(part, dict) and isinstance(part.get("state"), dict):
            state = part["state"]
            raw_status = state.get("status")
            part_id = _slot_id(part.get("id")) or _slot_id(part.get("callID"))
            slot = ("part", row.get("sessionID"), part_id) if part_id else ("anon", None, str(index))
            if raw_status in ("pending", "running", "in_progress"):
                if slot not in completed_slots:
                    open_calls[slot] = {
                        "tool": part.get("tool"),
                        "detail": _detail(part.get("tool"), state.get("input")),
                        "status": str(raw_status),
                        "output_tail": _tail(state.get("output")),
                    }
                    if raw := _raw_command_input(state.get("input")):
                        raw_cmds[slot] = raw
            elif raw_status in ("completed", "error", "failed", "declined"):
                open_calls.pop(slot, None)
                raw_cmds.pop(slot, None)
                completed_slots.add(slot)
            continue
        item = row.get("item")
        if (
            event_type in ("item.started", "item.updated", "item.completed")
            and isinstance(item, dict)
            and isinstance(item.get("type"), str)
            and item["type"] in ITEM_TOOLS
        ):
            item_id = _slot_id(item.get("id"))
            slot = ("item", None, item_id) if item_id else ("anon", None, str(index))
            raw_status = item.get("status")
            is_open = event_type == "item.started" or (
                event_type == "item.updated" and raw_status in ("in_progress", "pending", "running")
            )
            if is_open:
                if slot not in completed_slots:
                    open_call, raw = _item_summary(
                        item,
                        kind=item["type"],
                        status=str(raw_status) if isinstance(raw_status, str) and raw_status else "running",
                    )
                    open_calls[slot] = open_call
                    if raw:
                        raw_cmds[slot] = raw
            elif (event_type == "item.completed" and raw_status not in ("in_progress", "pending", "running")) or (
                event_type == "item.updated" and raw_status in ("completed", "failed", "error", "declined")
            ):
                open_calls.pop(slot, None)
                raw_cmds.pop(slot, None)
                completed_slots.add(slot)
    calls = list(open_calls.values())[-MAX_STALLED_CALLS:]
    cmds = [cmd for slot, cmd in raw_cmds.items() if slot in open_calls]
    return calls, cmds


def stalled_calls(record: object) -> list[dict[str, Any]]:
    """Bounded, redacted summary of tool calls still open at timeout/stall."""
    rows = _rows(record.get("events") if isinstance(record, dict) else None)
    return _extract_open(rows)[0]


def raw_stalled_commands(record: object) -> list[str]:
    """Raw (length-preserved) command strings for open command calls at timeout/stall."""
    rows = _rows(record.get("events") if isinstance(record, dict) else None)
    return _extract_open(rows)[1]


def executed(record: object) -> dict[str, Any]:
    """The archived attempt's executed tool calls, bounded and redacted; never evidence."""
    rows = _rows(record.get("events") if isinstance(record, dict) else None)
    if rows is None:
        return {"available": False, "reason": "The archived event log is missing or unreadable"}
    seen: dict[tuple[str, object, str], dict[str, Any]] = {}
    more = False
    for index, row in enumerate(rows):
        parsed = _part_call(row) or _item_call(row)
        if parsed is None:
            continue
        key, call = parsed
        slot = key if key is not None else ("anon", None, str(index))
        if slot not in seen and len(seen) == MAX_CALLS:
            more = True
            continue
        seen[slot] = call
    calls = list(seen.values())
    if not calls:
        return {"available": False, "reason": "The archived event log holds no completed tool calls"}
    packet: dict[str, Any] = {
        "available": True,
        "verification": "unverified",
        "calls": calls,
        "truncated": more,
        "instruction": INSTRUCTION,
    }
    if open_calls := _extract_open(rows)[0]:
        packet["stalled_calls"] = open_calls
    return packet


def _attempt_id(row: Mapping[str, Any]) -> str | None:
    """Attempt identifier matching ``autocode_run_records.attempt_id``."""
    attempt_id = row.get("attempt_id")
    if isinstance(attempt_id, str) and attempt_id:
        return attempt_id
    iteration = row.get("iteration")
    output = row.get("output")
    if type(iteration) is int and isinstance(output, str) and output:
        return f"{iteration:03d}/{Path(output).stem}"
    return None


def _covered_by_recovery(row: Mapping[str, Any], recovery: Mapping[str, Any]) -> bool:
    events = recovery.get("events")
    if isinstance(events, str) and events and row.get("events") == events:
        return True
    rec_attempt = recovery.get("attempt_id")
    if isinstance(rec_attempt, str) and rec_attempt and _attempt_id(row) == rec_attempt:
        return True
    stage_attempt = recovery.get("stage_attempt")
    return stage_attempt is not None and row.get("iteration") == stage_attempt


def attempt_revision(row: object) -> str | None:
    """Source revision associated with an archived stage attempt record, or None."""
    if not isinstance(row, dict):
        return None
    for key in ("after_ref", "before_ref"):
        ref = row.get(key)
        if isinstance(ref, str) and ref:
            try:
                snap = util.read(Path(ref))
            except (OSError, ValueError, TypeError):
                continue
            if isinstance(snap, dict) and isinstance(snap.get("revision"), str) and snap["revision"]:
                return snap["revision"]
    rev = row.get("source_revision")
    return rev if isinstance(rev, str) and rev else None


def pending(state: Mapping[str, Any], stage: str, current_revision: str | None) -> dict[str, Any] | None:
    """Retain unverified tool calls from earlier interrupted attempts on unchanged source_revision.

    Used when an intervening recovery (content-filter refusal, route switch, Stop now) replaces
    ``state['recovery_context']`` without carrying prior attempts' ``executed_work``.
    """
    if not isinstance(current_revision, str) or not current_revision or not carries_executed_work(stage, stage):
        return None
    contract_hash = (state.get("goal_contract") or {}).get("hash")
    if stage == "tester":
        validation = state.get("validation")
        if (
            isinstance(validation, dict)
            and validation.get("source_revision") == current_revision
            and validation.get("contract_hash") == contract_hash
        ):
            return None
    stages = state.get("stages") or []
    cutoff = 0
    for index, row in enumerate(stages):
        if (
            isinstance(row, dict)
            and row.get("stage") == stage
            and not row.get("runner_owned")
            and not row.get("report_only")
            and not row.get("timed_out")
            and not row.get("abandoned")
            and not row.get("rejected")
            and row.get("exit_code") == 0
        ):
            cutoff = index + 1
    recovery = state.get("recovery_context") or {}
    active_covered = (
        isinstance(recovery, Mapping)
        and recovery.get("next_stage", recovery.get("stage")) == stage
        and bool((recovery.get("executed_work") or {}).get("available"))
    )
    retained_calls: list[dict[str, Any]] = []
    retained_stalled: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    truncated = False
    for row in stages[cutoff:]:
        if not isinstance(row, dict) or row.get("stage") != stage or row.get("runner_owned") or row.get("report_only"):
            continue
        if not (
            row.get("timed_out") or row.get("abandoned") or row.get("rejected") or row.get("exit_code") not in (0, None)
        ):
            continue
        if attempt_revision(row) != current_revision:
            continue
        row_hash = row.get("contract_hash")
        if isinstance(contract_hash, str) and contract_hash and isinstance(row_hash, str) and row_hash != contract_hash:
            continue
        if active_covered and _covered_by_recovery(row, recovery):
            continue
        pkt = executed(row)
        calls = list(pkt.get("calls") or ())
        open_calls = stalled_calls(row)
        if not calls and not open_calls:
            continue
        if pkt.get("truncated"):
            truncated = True
        retained_calls.extend(calls)
        retained_stalled.extend(open_calls)
        attempts.append(
            {
                "stage_attempt": row.get("iteration"),
                "completed_tool_calls": len(calls),
                "timed_out": bool(row.get("timed_out")),
            }
        )
    if not attempts:
        return None
    if len(retained_calls) > MAX_CALLS:
        truncated = True
        retained_calls = retained_calls[-MAX_CALLS:]
    retained_stalled = retained_stalled[-MAX_STALLED_CALLS:]
    result: dict[str, Any] = {
        "verification": "unverified",
        "source_revision": current_revision,
        "attempts": attempts,
        "calls": retained_calls,
        "truncated": truncated,
        "instruction": (
            "Unverified completed and open tool calls retained from earlier interrupted attempts on this "
            "unchanged source_revision across intervening retries. Context only, never citable evidence; "
            "focus this attempt and capture fresh checks."
        ),
    }
    if retained_stalled:
        result["stalled_calls"] = retained_stalled
    return result


def carries_executed_work(semantic_stage: object, next_stage: object, *, report_only: bool = False) -> bool:
    """Whether an automatic timeout relaunch should receive read-only/Tester ``executed_work``."""
    if report_only:
        return False
    if semantic_stage == "tester" and next_stage == "tester":
        return True
    return isinstance(semantic_stage, str) and semantic_stage in READ_ONLY_STAGES and next_stage == semantic_stage


def _slot_id(value: object) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value)
        return text or None
    return None


def classify_stall(record: object, *, last_event_offset_seconds: object = None) -> dict[str, Any]:
    """Classify where a timed-out attempt stalled and how many tool calls completed."""
    activity = record.get("activity") if isinstance(record, dict) else None
    offset = last_event_offset_seconds
    if offset is None and isinstance(activity, dict):
        offset = activity.get("last_event_offset_seconds")
    clean_offset: float | None = (
        round(float(offset), 3)
        if isinstance(offset, (int, float)) and not isinstance(offset, bool) and math.isfinite(offset) and offset >= 0
        else None
    )
    first_observed = bool(isinstance(activity, dict) and activity.get("first_event_observed"))
    raw_rows = _rows(record.get("events") if isinstance(record, dict) else None)
    only_start_failed = (
        raw_rows is not None
        and bool(raw_rows)
        and all(
            isinstance(row.get("error"), dict) and row["error"].get("code") == "provider_start_failed"
            for row in raw_rows
        )
    )
    startup_limit_stop = isinstance(record, dict) and str(record.get("timeout_reason") or "").startswith(
        "Provider emitted no initial stream event before startup stream-liveness limit"
    )
    if only_start_failed or (not raw_rows and startup_limit_stop):
        return {
            "stall_phase": BEFORE_FIRST_EVENT,
            "completed_tool_calls": 0,
            "last_event_offset_seconds": None,
        }
    rows = raw_rows
    if not rows:
        if first_observed or clean_offset is not None:
            return {
                "stall_phase": "during_reasoning_or_output",
                "completed_tool_calls": 0,
                "last_event_offset_seconds": clean_offset,
            }
        return {
            "stall_phase": BEFORE_FIRST_EVENT,
            "completed_tool_calls": 0,
            "last_event_offset_seconds": None,
        }
    open_slots: set[tuple[str, object, str]] = set()
    completed_slots: set[tuple[str, object, str]] = set()
    for index, row in enumerate(rows):
        event_type = row.get("type")
        part = row.get("part")
        if event_type == "tool_use" and isinstance(part, dict) and isinstance(part.get("state"), dict):
            raw_status = part["state"].get("status")
            part_id = _slot_id(part.get("id")) or _slot_id(part.get("callID"))
            slot = ("part", row.get("sessionID"), part_id) if part_id else ("anon", None, str(index))
            if raw_status in ("pending", "running"):
                if slot not in completed_slots:
                    open_slots.add(slot)
            elif raw_status in ("completed", "error", "failed", "declined"):
                open_slots.discard(slot)
                completed_slots.add(slot)
            continue
        item = row.get("item")
        if (
            event_type in ("item.started", "item.updated", "item.completed")
            and isinstance(item, dict)
            and isinstance(item.get("type"), str)
            and item["type"] in ITEM_TOOLS
        ):
            item_id = _slot_id(item.get("id"))
            slot = ("item", None, item_id) if item_id else ("anon", None, str(index))
            raw_status = item.get("status")
            if event_type == "item.started" or (
                event_type == "item.updated" and raw_status in ("in_progress", "pending", "running")
            ):
                if slot not in completed_slots:
                    open_slots.add(slot)
            elif (event_type == "item.completed" and raw_status not in ("in_progress", "pending", "running")) or (
                event_type == "item.updated" and raw_status in ("completed", "failed", "error", "declined")
            ):
                open_slots.discard(slot)
                completed_slots.add(slot)
    phase = "during_tool_call" if open_slots else "during_reasoning_or_output"
    return {
        "stall_phase": phase,
        "completed_tool_calls": len(completed_slots),
        "last_event_offset_seconds": clean_offset,
    }
