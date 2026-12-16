"""Sanitized provider-exit evidence shared by launch, recovery and public views (#4621).

Observes an attempt's event log and stage record once into a closed-vocabulary dict
(no raw provider messages, stderr, credentials, or CLI flags), distinguishing exits
before dispatch from uncertain exits after dispatch, silent exits, and missing final
output. Imports only stdlib and ``autocode_provider_error_lines``.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_provider_error_lines as provider_error_lines
except ImportError:
    import autocode_provider_error_lines as provider_error_lines

MAX_PRE_DISPATCH_BYTES = 65536
OPENCODE_TOOL_CALLS_STOP = (
    "OpenCode stopped after a step that requested tool calls, before the model "
    "finished its turn (finish reason: tool-calls). The attempt is incomplete; "
    "review saved work before recovery."
)
PHASES = frozenset({"before_dispatch", "after_dispatch", "missing_final_output", "no_events"})
_DISPATCH_TYPES = frozenset(
    {
        "thread.started",
        "turn.started",
        "item.started",
        "item.completed",
        "turn.completed",
        "usage.partial",
        "step_start",
        "step_finish",
        "tool_use",
        "text",
        "reasoning",
        "tool_call",
    }
)
_TOOL_ITEMS = frozenset({"command_execution", "tool_call", "mcp_tool_call", "file_change"})
_TOKEN_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
_DISPATCH_KEYS = frozenset(
    {
        "sessionID",
        "session_id",
        "thread_id",
        "usage",
        "first_request_usage",
        "cost_usd",
        "cost_state",
        "provider_requests",
        "compaction",
        "context_window",
    }
)
_TRANSLATOR_KEYS = ("claude", "agy", "gemini")
_SERVER_RESPONSE = re.compile(
    r"\b50[0-4]\b|bad gateway|service unavailable|internal server error",
    re.I,
)
_PRE_DISPATCH_CONFLICT = re.compile(
    r"quota|credits?|rate.?limit|\b429\b|authenticat|unauthori|forbidden|\b40[0134]\b|\b413\b|\b422\b|\b50[0-4]\b|"
    r"content.?filter|output(?:.?token)?.?limit|billing_route|invalid_request|bad_request|bad gateway|"
    r"service unavailable|internal server error",
    re.I,
)
_RETRYABLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ECONNREFUSED", re.compile(r"\bECONNREFUSED\b|connection refused", re.I)),
    ("ECONNRESET", re.compile(r"\bECONNRESET\b|connection reset", re.I)),
    ("ETIMEDOUT", re.compile(r"\bETIMEDOUT\b|connect(?:ion)? timed? ?out", re.I)),
    ("EPIPE", re.compile(r"\bEPIPE\b|broken pipe", re.I)),
    ("certificate", re.compile(r"certificate", re.I)),
    (
        "network",
        re.compile(
            r"error sending request for url|failed to connect|dns error|network connection (?:was )?(?:lost|failed)",
            re.I,
        ),
    ),
)
_NON_RETRYABLE_CODES = frozenset({"incomplete_turn", "billing_route", "authentication_failed", "output_token_limit"})


def _nonneg_int(value: Any) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate transport field")
        result[key] = value
    return result


def _finite(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("Nonfinite transport field")
    return parsed


def _row_has_http_status(row: dict[str, Any]) -> bool:
    error = _as_dict(row.get("error"))
    data = _as_dict(error.get("data"))
    return any(fields.get(key) is not None for fields in (row, error, data) for key in ("statusCode", "status_code"))


def _row_has_dispatch_evidence(row: dict[str, Any]) -> bool:
    """Strict shared predicate: True whenever a JSON event cannot prove pre-dispatch isolation.

    Any known dispatch/activity event, any unrecognized JSON event type, any session/usage/cost/
    context metadata key, any translator diagnostic beyond bare ``exit_code``, any ``incomplete_turn``,
    or any HTTP response status proves dispatch or leaves dispatch uncertain.
    """
    kind = row.get("type")
    if kind in _DISPATCH_TYPES or kind not in ("error", "turn.failed"):
        return True
    if any(key in row for key in _DISPATCH_KEYS):
        return True
    for key in _TRANSLATOR_KEYS:
        if key in row:
            meta = row[key]
            if not isinstance(meta, dict) or set(meta) - {"exit_code"}:
                return True
    if _row_has_http_status(row):
        return True
    error = row.get("error")
    if isinstance(error, dict):
        if kind == "turn.failed" and error.get("code") == "incomplete_turn":
            return True
        data = _as_dict(error.get("data"))
        if any(
            isinstance(text, str) and _SERVER_RESPONSE.search(text)
            for text in (error.get("message"), data.get("message"))
        ):
            return True
    return isinstance(row.get("message"), str) and bool(_SERVER_RESPONSE.search(row["message"]))


def turn_lifecycle(rows) -> str:
    """Latest turn lifecycle state across ``rows``: ``completed``, ``failed``, ``open``, or ``none``.

    Matches last-turn terminal semantics: a ``turn.failed`` or unclosed ``turn.started`` after an
    earlier ``turn.completed`` never counts as completed.
    """
    state = "none"
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if kind == "turn.started":
            state = "open"
        elif kind == "turn.completed":
            state = "completed"
        elif kind == "turn.failed":
            state = "failed"
    return state


def pre_dispatch_retryable(raw: str) -> str | None:
    """Classify a strictly pre-dispatch Codex/translated transport error safe for one retry.

    Returns a short transport cause (such as ``ECONNREFUSED``) only when every non-blank line
    is a non-OpenCode-APIError error row (passing ``_row_has_dispatch_evidence == False``) or
    plain error line, with no conflicting stop cause or HTTP response status, and an explicit
    pre-dispatch transport connection failure.
    """
    if not isinstance(raw, str):
        return None
    try:
        if len(raw.encode("utf-8")) > MAX_PRE_DISPATCH_BYTES:
            return None
    except UnicodeError:
        return None
    texts: list[str] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                row = json.loads(
                    line,
                    object_pairs_hook=_unique,
                    parse_float=_finite,
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
                )
            except (ValueError, TypeError, RecursionError):
                return None
            if not isinstance(row, dict) or _row_has_dispatch_evidence(row):
                return None
            error = row.get("error")
            if isinstance(error, dict):
                # OpenCode's strict APIError row stays governed solely by autocode_network_retry.retryable_error.
                if row.get("type") == "error" and error.get("name") == "APIError":
                    return None
                if error.get("code") in _NON_RETRYABLE_CODES or error.get("isRetryable") is False:
                    return None
                data = _as_dict(error.get("data"))
                if data.get("isRetryable") is False:
                    return None
                for field in (error.get("message"), data.get("message")):
                    if isinstance(field, str) and field.strip():
                        texts.append(field)
            message = row.get("message")
            if isinstance(message, str) and message.strip():
                texts.append(message)
        elif provider_error_lines.is_error_line(line):
            texts.append(line)
        else:
            return None
    if not texts:
        return None
    combined = "\n".join(texts)
    if _PRE_DISPATCH_CONFLICT.search(combined):
        return None
    for code, pattern in _RETRYABLE_PATTERNS:
        if pattern.search(combined):
            return code
    return None


def _usage_state(record: dict[str, Any], rows: list[dict[str, Any]], unparsed: int) -> str:
    metrics = _as_dict(record.get("metrics"))
    tokens = _as_dict(metrics.get("provider_tokens"))
    has_metric_tokens = any(_nonneg_int(tokens.get(k)) for k in _TOKEN_KEYS)
    reported = metrics.get("provider_cost_usd")
    has_cost = (
        isinstance(reported, (int, float))
        and not isinstance(reported, bool)
        and math.isfinite(reported)
        and reported > 0
    )
    row_usages = [
        r["usage"]
        for r in rows
        if r.get("type") in ("turn.completed", "turn.failed", "usage.partial") and isinstance(r.get("usage"), dict)
    ]
    has_row_tokens = any(_nonneg_int(u.get(k)) for u in row_usages for k in _TOKEN_KEYS)
    has_step_tokens = any(
        r.get("type") == "step_finish"
        and isinstance(r.get("part"), dict)
        and isinstance(r["part"].get("tokens"), dict)
        and any(_nonneg_int(v) for k, v in r["part"]["tokens"].items() if k != "cache")
        for r in rows
    )
    if not (has_metric_tokens or has_cost or has_row_tokens or has_step_tokens):
        return "unknown"
    partial = (
        metrics.get("provider_tokens_partial") is True
        or any(r.get("type") == "usage.partial" for r in rows)
        or unparsed > 0
        or (has_metric_tokens and any(not _nonneg_int(tokens.get(k)) for k in ("input_tokens", "output_tokens")))
    )
    return "partial" if partial else "known"


def observe(
    events_path,
    record=None,
    *,
    output=None,
    signal: str | None = None,
    exit_code: int | None = None,
) -> dict[str, Any]:
    """Observe one stage exit into sanitized closed-vocabulary facts (no raw provider text)."""
    rec = record if isinstance(record, dict) else {}
    path = Path(events_path) if events_path else None
    raw_text = ""
    if path is not None and path.is_file():
        try:
            raw_text = path.read_text(errors="replace")
        except OSError:
            raw_text = ""

    rows: list[dict[str, Any]] = []
    unparsed = 0
    unparsed_non_error = 0
    for raw_line in raw_text.splitlines():
        if not raw_line.strip():
            continue
        try:
            parsed = json.loads(raw_line)
        except ValueError:
            unparsed += 1
            if not provider_error_lines.is_error_line(raw_line):
                unparsed_non_error += 1
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
        else:
            unparsed += 1
            unparsed_non_error += 1

    trailing_errors = provider_error_lines.trailing(path) if path is not None else []
    dispatch_seen = unparsed_non_error > 0 or any(_SERVER_RESPONSE.search(line) for line in trailing_errors)
    tools_completed = 0
    has_partial_text = False
    has_turn_failed = False
    has_error_event = False
    has_start_failed = False
    has_incomplete_turn = False

    for row in rows:
        if _row_has_dispatch_evidence(row):
            dispatch_seen = True
        kind = row.get("type")
        if kind == "turn.failed":
            has_turn_failed = True
            err = _as_dict(row.get("error"))
            if err.get("code") == "provider_start_failed":
                has_start_failed = True
            elif err.get("code") == "incomplete_turn":
                has_incomplete_turn = True
        elif kind == "error":
            has_error_event = True
        elif kind == "item.completed":
            item = _as_dict(row.get("item"))
            if item.get("type") in _TOOL_ITEMS:
                tools_completed += 1
            elif item.get("type") == "agent_message" and item.get("text"):
                has_partial_text = True
        elif kind == "tool_use":
            part = _as_dict(row.get("part"))
            tool_state = part.get("state")
            if isinstance(tool_state, dict) and tool_state.get("status") in ("completed", "error"):
                tools_completed += 1
        elif kind == "text":
            has_partial_text = True

    lifecycle = turn_lifecycle(rows)
    activity = _as_dict(rec.get("activity"))
    recorded_tools = activity.get("completed_tool_count")
    if _nonneg_int(recorded_tools):
        tools_completed = max(tools_completed, recorded_tools)
    active_tools = activity.get("active_tool_count")
    if _nonneg_int(active_tools) and active_tools > 0:
        dispatch_seen = True

    output_path = Path(output) if output else (Path(rec["output"]) if rec.get("output") else None)
    output_exists = bool(
        output_path
        and any(
            candidate.is_file()
            for candidate in (
                output_path,
                output_path.with_suffix(".reported.json"),
                output_path.with_suffix(".response.txt"),
            )
        )
    )
    has_partial_output = has_partial_text or output_exists
    usage_state = _usage_state(rec, rows, unparsed)
    raw_exit_code = rec.get("exit_code") if exit_code is None else exit_code
    resolved_exit_code = raw_exit_code if type(raw_exit_code) is int else None
    timed_out = bool(rec.get("timed_out"))
    duration = rec.get("duration_seconds")
    duration_seconds = (
        int(round(duration))
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration)
        else None
    )

    if signal in ("missing_report_file", "missing_turn_completed", "unexpected_session", "turn_failed_at_clean_exit"):
        phase = "missing_final_output"
        resolved_signal = "turn_failed" if signal == "turn_failed_at_clean_exit" else signal
        dispatch_uncertain = True
        retry_code = None
    elif resolved_exit_code == 0 and lifecycle != "completed":
        phase = "missing_final_output"
        resolved_signal = "turn_failed" if lifecycle == "failed" else "missing_turn_completed"
        dispatch_uncertain = True
        retry_code = None
    elif dispatch_seen or tools_completed > 0 or has_partial_output or usage_state != "unknown":
        phase = "after_dispatch"
        resolved_signal = (
            "incomplete_turn"
            if has_incomplete_turn
            else "turn_failed"
            if has_turn_failed
            else "provider_error"
            if has_error_event
            else "plain_text_error"
            if trailing_errors
            else "silent_exit"
        )
        dispatch_uncertain = True
        retry_code = None
    elif has_start_failed or has_turn_failed or has_error_event or trailing_errors:
        phase = "before_dispatch"
        resolved_signal = (
            "provider_start_failed"
            if has_start_failed
            else "turn_failed"
            if has_turn_failed
            else "provider_error"
            if has_error_event
            else "plain_text_error"
        )
        dispatch_uncertain = False
        retry_code = pre_dispatch_retryable(raw_text) if not timed_out and resolved_exit_code not in (None, 0) else None
    else:
        phase = "no_events"
        resolved_signal = "silent_exit"
        dispatch_uncertain = True
        retry_code = None

    return {
        "version": 1,
        "phase": phase,
        "signal": resolved_signal,
        "exit_code": resolved_exit_code,
        "timed_out": timed_out,
        "dispatch_uncertain": dispatch_uncertain,
        "safe_pre_dispatch_retry": retry_code,
        "tools_completed": tools_completed,
        "has_partial_output": has_partial_output,
        "usage_state": usage_state,
        "unparsed_lines": unparsed,
        "duration_seconds": duration_seconds,
    }


def from_state(state: RunState | None) -> dict[str, Any] | None:
    """Read saved sanitized exit evidence from ``state.active_stage`` without disk I/O."""
    if not isinstance(state, dict):
        return None
    active = state.get("active_stage")
    if not isinstance(active, dict):
        return None
    evidence = active.get("provider_exit")
    if isinstance(evidence, dict) and evidence.get("phase") in PHASES:
        return evidence
    return None


def exit_tag(evidence: dict[str, Any] | None) -> str:
    """Short sanitized tag for the runner's saved exit message."""
    phase = evidence.get("phase") if isinstance(evidence, dict) else None
    return {
        "before_dispatch": "before dispatch",
        "after_dispatch": "after dispatch without a confirmed result",
        "missing_final_output": "without a confirmed final result",
        "no_events": "with no provider events",
    }.get(phase or "", "")


def usage_sentence(state: RunState | None, evidence: dict[str, Any]) -> str:
    """Explicit unknown/partial usage note plus retained earlier-attempt count."""
    stages = state.get("stages") if isinstance(state, dict) else None
    prior = (
        sum(
            1
            for row in stages
            if isinstance(row, dict) and not (row.get("runner_owned") and row.get("engine") == "runner")
        )
        if isinstance(stages, list)
        else 0
    )
    usage_state = evidence.get("usage_state")
    if usage_state == "known":
        if prior:
            return f"Usage from this attempt and {prior} earlier attempt(s) is retained."
        return "Recorded usage for this attempt is retained."
    label = "partial" if usage_state == "partial" else "unknown (not zero)"
    if prior:
        return f"Usage for this stopped attempt is {label}; usage from {prior} earlier attempt(s) is retained."
    return f"Usage for this stopped attempt is {label}."


def _phase_clause(evidence: dict[str, Any], state: RunState | None) -> str:
    """Single shared sanitized explanation clause across operational, recovery and stop views."""
    phase = evidence["phase"]
    code = evidence.get("exit_code")
    code_note = f" (exit code {code})" if type(code) is int else ""
    timeout_note = ", with no recorded timeout" if evidence.get("timed_out") is False else ""
    if phase == "before_dispatch":
        if evidence.get("safe_pre_dispatch_retry"):
            active = state.get("active_stage") if isinstance(state, dict) else None
            chain = active.get("network_retry_chain") if isinstance(active, dict) else None
            spent = isinstance(chain, dict) and chain.get("consumed") is True
            tail = "automatic retry allowance is spent" if spent else "automatic retry did not run"
            return f"its model provider failed to connect before dispatching a request{code_note}; {tail}"
        return f"its model provider exited before dispatching a request{code_note}; no automatic replay ran"
    if phase == "after_dispatch":
        return (
            f"its model provider exited after dispatching the request{code_note} without a confirmed result"
            f"{timeout_note}. Automatic retry is blocked because dispatch or billing remains uncertain"
        )
    if phase == "no_events":
        return (
            f"its model provider exited{code_note} without recording any events or a confirmed result"
            f"{timeout_note}. Automatic retry is blocked because dispatch or billing remains uncertain"
        )
    signal = evidence.get("signal")
    if signal == "missing_report_file":
        return "it exited without producing a final report; partial output is not accepted as approval"
    if signal == "unexpected_session":
        return "its model provider returned a missing or unexpected session; partial output is not accepted as approval"
    return "it ended without a confirmed final result; partial output is not accepted as approval"


def cause_sentence(job: str, status: str, state: RunState | None) -> str | None:
    """One sanitized public explanation for uncertain provider/stage exits, or None when unrecorded."""
    if status not in ("PAUSED_PROVIDER_UNCERTAIN", "PAUSED_UNCERTAIN_STAGE"):
        return None
    evidence = from_state(state)
    if evidence is None:
        return None
    subject = f"The {job} step" if job else "A step"
    return f"{subject} stopped: {_phase_clause(evidence, state)}. {usage_sentence(state, evidence)}"


def explanation_means(evidence: dict[str, Any], *, state: RunState | None = None) -> str:
    """Plain-English meaning for direct (non-blocked) stop explanations."""
    return f"This step stopped: {_phase_clause(evidence, state)}. {usage_sentence(state, evidence)}"


def chat_notice(state: RunState | None, status: str) -> str | None:
    """Short chat notice that distinguishes pre-dispatch, post-dispatch, silent, and missing-output exits."""
    if status not in ("PAUSED_PROVIDER_UNCERTAIN", "PAUSED_UNCERTAIN_STAGE"):
        return None
    evidence = from_state(state)
    if evidence is None:
        return None
    phase = evidence["phase"]
    if phase == "before_dispatch":
        return "The model provider stopped before dispatching the request. Check Connections or provider setup, then try again."
    if phase == "missing_final_output":
        return "This step ended without a confirmed final result; partial output is not accepted as approval. Inspect the saved attempt before continuing."
    if phase == "no_events":
        return (
            "The model provider stopped without recording any events or a confirmed result. "
            "Automatic retry is blocked while dispatch or billing remains uncertain; inspect the saved attempt before continuing."
        )
    return (
        "The model provider stopped after dispatch without a confirmed result. "
        "Automatic retry is blocked while dispatch or billing remains uncertain; inspect the saved attempt before continuing."
    )
