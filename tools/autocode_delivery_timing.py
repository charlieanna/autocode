"""The delivery timing record: one run's human waits and execution reconciled.

Derived, never accumulated: the display maps ``autocode_interaction_timing``
latches at the presented boundary, the person's saved matching events, the
AutoResolver escalation receipts the efficiency measurement already times and
the stage wall union ``autocode_efficiency`` already computes are read as
saved facts. The wait intervals are unioned with overlaps counted once, never
summed, and the parts reconcile with the elapsed total exactly:
stage_wall_union_seconds + human_wait_seconds - stage_wait_overlap_seconds +
other_runner_seconds = elapsed_seconds. A legacy run without display records,
or a partially recorded one holding only one of the two maps, reports the wait
as unknown, never zero; a request still waiting is an open
wait up to the record's reference time; an ending event before its display is
unknown, never a negative duration. Computing this projection writes nothing.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_efficiency as efficiency
    from . import autocode_interaction_timing as interaction_timing
except ImportError:
    import autocode_efficiency as efficiency
    import autocode_interaction_timing as interaction_timing


def _moment(value: Any) -> float | None:
    """A timezone-aware ISO timestamp as epoch seconds; anything else is unknown."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    return parsed.timestamp() if parsed.tzinfo is not None else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and value == value else None


def _merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Disjoint sorted spans; touching spans join so overlaps count once."""
    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if end < start:
            start, end = end, start
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _total(spans: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in spans)


def _overlap(left: list[tuple[float, float]], right: list[tuple[float, float]]) -> float:
    """Seconds covered by both disjoint span lists at once."""
    total, i, j = 0.0, 0, 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if end > start:
            total += end - start
        if left[i][1] < right[j][1]:
            i += 1
        else:
            j += 1
    return total


def _ending_events(state: RunState) -> tuple[dict[str, list[dict]], dict[str, list[dict]], list[dict]]:
    """The person's saved events a wait can end at, keyed by what they match.

    The goal lifecycle already saves these: the goal_approval event for a plan
    token, the answer and delegated events for a question id, and brief
    feedback. No wait ends at a request display; only the person's own
    response ends it.
    """
    approvals: dict[str, list[dict]] = {}
    answers: dict[str, list[dict]] = {}
    feedback: list[dict] = []
    for row in state.get("user_events") or []:
        if not isinstance(row, dict):
            continue
        kind = row.get("kind")
        if kind == "goal_approval" and isinstance(row.get("token"), str):
            approvals.setdefault(row["token"], []).append(row)
        elif kind in ("answer", "delegated") and isinstance(row.get("question_id"), str):
            answers.setdefault(row["question_id"], []).append(row)
        elif kind == "brief_feedback":
            feedback.append(row)
    for row in state.get("brief_feedback") or []:
        if isinstance(row, dict):
            feedback.append(row)
    saved = state.get("answers")
    if isinstance(saved, dict):
        for question_id, row in saved.items():
            if isinstance(question_id, str) and isinstance(row, dict):
                answers.setdefault(question_id, []).append(row)
    return approvals, answers, feedback


def _resolve_wait(
    kind: str,
    request_id: str,
    shown: Any,
    direct: list[dict],
    feedback: list[dict],
    reference: float | None,
) -> tuple[tuple[float, float] | None, dict | None, str | None]:
    """(interval, open_wait_entry, unknown_reason) for one displayed request.

    A wait ends only at the person's matching event: the request's own events
    whatever their time, or brief feedback sent after it was shown. A later
    request display ends nothing. With no matching event the wait stays open
    up to the record's reference time; an ending event before the display is
    malformed, so it is unknown, never a negative duration and never open.
    """
    display = _moment(shown)
    if display is None:
        return None, None, f"{kind} {request_id} was shown at an unreadable time"
    candidates = list(direct)
    for row in feedback:
        at = _moment(row.get("at"))
        if at is not None and at >= display:
            candidates.append(row)
    if not candidates:
        entry = {"kind": kind, "id": request_id, "shown_at": shown}
        if reference is None:
            return None, entry, "the record's reference time is unreadable, so an open wait cannot be measured"
        return (display, reference), entry, None
    readable: list[tuple[float, dict]] = []
    for row in candidates:
        moment = _moment(row.get("at"))
        if moment is not None:
            readable.append((moment, row))
    if not readable:
        return None, None, f"{kind} {request_id} has a matching event without a readable time"
    end, row = min(readable, key=lambda pair: pair[0])
    if end < display:
        return None, None, f"{kind} {request_id} ended at {row.get('at')} before its display at {shown}"
    return (display, end), None, None


def _escalation_waits(state: RunState, unknown: list[str]) -> list[tuple[float, float]]:
    """The AutoResolver escalation waits a person already answered, as saved.

    The same receipts the efficiency measurement's waiting category counts;
    a request without a person's response adds nothing, and one whose saved
    interval is unreadable or backwards makes the wait unknown, never negative.
    """
    waits = []
    resolver = state.get("resolver")
    escalations = resolver.get("human_escalations") if isinstance(resolver, dict) else None
    for request_id, entry in sorted((escalations or {}).items()):
        if not isinstance(entry, dict):
            continue
        response = entry.get("response")
        response = response if isinstance(response, dict) else {}
        if entry.get("status") != "consumed" or response.get("actor") != "user_cli":
            continue
        start, end = _moment(entry.get("issued_at")), _moment(response.get("at"))
        if start is None or end is None:
            unknown.append(f"AutoResolver request {request_id} has an unreadable wait interval")
        elif end < start:
            unknown.append(f"AutoResolver request {request_id} was answered before it was issued")
        else:
            waits.append((start, end))
    return waits


def _display_items(mapping: dict, kind: str, unknown: list[str]) -> list[tuple[str, Any]]:
    """Sorted (request id, shown at) rows; a malformed id is unknown, not silent."""
    rows, malformed = [], False
    for key, value in mapping.items():
        if isinstance(key, str) and key:
            rows.append((key, value))
        else:
            malformed = True
    if malformed:
        unknown.append(f"the {kind} display record has a malformed request id")
    rows.sort()
    return rows


def _stage_timing(state: RunState, now: str, supplied: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The one stage wall union, from the efficiency computation that owns it."""
    if supplied is not None:
        return supplied
    return efficiency.summary(state, now=now).get("time") or {}


def project(
    state: RunState,
    now: str,
    done: bool,
    *,
    efficiency_timing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The delivery timing record for one run, computed from saved facts only.

    ``now`` is the reference time for a run whose status view does not say done;
    a done run measures to its saved completed_at. ``done`` is that status-view
    verdict, the only authority for verified_result_seconds. The stage wall
    union is the efficiency computation's number; pass its ``time`` mapping as
    ``efficiency_timing`` to reuse one the caller already computed.
    """
    unknown: list[str] = []
    timing = interaction_timing.TimingSlice.from_state(state)
    raw = timing.to_state_value() if timing.is_dict else None
    record = raw if isinstance(raw, dict) else {}
    launched_at = record.get("launched_at")
    launch = _moment(launched_at)
    completed_at = state.get("completed_at")
    completion = _moment(completed_at)
    if launch is None:
        unknown.append("launched_at is missing or unreadable")
    reference_at = completed_at if done else now
    reference = completion if done else _moment(now)
    if done and completion is None:
        unknown.append("completed_at is missing or unreadable")
        reference_at, reference = now, _moment(now)
    elapsed_seconds = interaction_timing.elapsed(launched_at, reference_at)
    if launch is not None and elapsed_seconds is None:
        unknown.append(
            "the reference time is unreadable" if reference is None else "the reference time precedes launched_at"
        )
    firsts = {
        f"first_{event}_seconds": interaction_timing.elapsed(launched_at, record.get(f"first_{event}_at"))
        for event in interaction_timing.EVENTS
    }
    verified_result_seconds = interaction_timing.elapsed(launched_at, completed_at) if done else None

    plans_raw = record.get("plan_displays")
    questions_raw = record.get("question_displays")
    plans = plans_raw if isinstance(plans_raw, dict) else None
    questions = questions_raw if isinstance(questions_raw, dict) else None
    wait_unknown: list[str] = []
    if plans_raw is not None and plans is None:
        wait_unknown.append("the plan display record is malformed")
    if questions_raw is not None and questions is None:
        wait_unknown.append("the question display record is malformed")
    if plans_raw is None and questions is not None:
        wait_unknown.append("the plan display record is missing, so the human wait is unknown")
    if questions_raw is None and plans is not None:
        wait_unknown.append("the question display record is missing, so the human wait is unknown")
    wait_intervals: list[tuple[float, float]] = []
    open_waits: list[dict] = []
    if plans is None and questions is None:
        unknown.append("no per-request display records are saved, so the human wait is unknown")
        human_wait_seconds = None
        wait_spans: list[tuple[float, float]] = []
    else:
        approvals, answers, feedback = _ending_events(state)
        for token, shown in _display_items(plans or {}, "plan", wait_unknown):
            interval, entry, reason = _resolve_wait("plan", token, shown, approvals.get(token, []), feedback, reference)
            if reason is not None:
                wait_unknown.append(reason)
            if interval is not None:
                wait_intervals.append(interval)
            if entry is not None:
                open_waits.append(entry)
        for question_id, shown in _display_items(questions or {}, "question", wait_unknown):
            interval, entry, reason = _resolve_wait(
                "question", question_id, shown, answers.get(question_id, []), feedback, reference
            )
            if reason is not None:
                wait_unknown.append(reason)
            if interval is not None:
                wait_intervals.append(interval)
            if entry is not None:
                open_waits.append(entry)
        wait_intervals.extend(_escalation_waits(state, wait_unknown))
        wait_spans = _merge(wait_intervals)
        human_wait_seconds = None if wait_unknown else _total(wait_spans)
    unknown.extend(wait_unknown)
    open_waits.sort(key=lambda entry: (str(entry.get("shown_at")), str(entry.get("kind")), str(entry.get("id"))))

    timing_view = _stage_timing(state, now, efficiency_timing)
    stage_wall_union_seconds = timing_view.get("wall_union_seconds")
    stage_wall_union_seconds = (
        stage_wall_union_seconds
        if isinstance(stage_wall_union_seconds, (int, float)) and stage_wall_union_seconds == stage_wall_union_seconds
        else None
    )
    stage_spans = []
    for row in timing_view.get("intervals") or []:
        if not isinstance(row, dict):
            continue
        start, end = _number(row.get("started_at")), _number(row.get("finished_at"))
        if start is not None and end is not None and end >= start:
            stage_spans.append((start, end))
    stage_spans = _merge(stage_spans)
    if stage_wall_union_seconds is None:
        unknown.append("the stage wall union is incomplete, so the runner residual is unknown")

    active_seconds = (
        elapsed_seconds - human_wait_seconds if elapsed_seconds is not None and human_wait_seconds is not None else None
    )
    if human_wait_seconds is None or stage_wall_union_seconds is None:
        stage_wait_overlap_seconds = None
        other_runner_seconds = None
    else:
        stage_wait_overlap_seconds = _overlap(stage_spans, wait_spans)
        other_runner_seconds = (
            elapsed_seconds - _total(_merge(stage_spans + wait_spans)) if elapsed_seconds is not None else None
        )
    return {
        "launched_at": launched_at,
        **firsts,
        "verified_result_seconds": verified_result_seconds,
        "elapsed_seconds": elapsed_seconds,
        "human_wait_seconds": human_wait_seconds,
        "active_seconds": active_seconds,
        "stage_wall_union_seconds": stage_wall_union_seconds,
        "other_runner_seconds": other_runner_seconds,
        "stage_wait_overlap_seconds": stage_wait_overlap_seconds,
        "complete": bool(done and not unknown and not open_waits),
        "unknown_reasons": unknown,
        "open_waits": open_waits,
    }
