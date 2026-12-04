"""The first owner of run-status transitions.

Imports nothing from AutoCode, so any layer can transition a run without joining an import cycle.
``tests/test_run_status.py`` fails when another module writes the paused phase itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

PAUSE_PHASE = "PAUSED_OR_BLOCKED"
# The pauses that take brief feedback as plan feedback: the Tester's names --feedback as its way to revise the plan (#1869).
# A design check's conflict stop names --feedback as how the person records their decision.
DESIGN_CONFLICT = "PAUSED_DESIGN_CONFLICT"
PLAN_FEEDBACK_PAUSES = (
    "PAUSED_PLANNING_BUDGET",
    "PAUSED_PLANNING_STALLED",
    "PAUSED_COMPONENT_PLAN",
    "PAUSED_ACCEPTANCE_TESTS",
    DESIGN_CONFLICT,
)
_RESERVED = frozenset({"status", "phase", "stop_reason"})


def _check_fields(fields: dict) -> None:
    # Transition kwargs remain dynamic boundary inputs; this guard prevents reserved-key overrides.
    duplicate = _RESERVED.intersection(fields)
    if duplicate:
        raise TypeError("status transition fields are reserved: " + ", ".join(sorted(duplicate)))


def pause(state: RunState, status: str, reason: str | None = None, **fields) -> RunState:
    """Pause ``state`` with ``status``; returns it.

    ``reason`` replaces the stop reason; None keeps the one the run already has. ``fields`` are
    the other keys this pause sets with it, such as ``next_stage`` or ``paused_at``.
    """
    _check_fields(fields)
    if status != "PAUSED_SOURCE_UNAVAILABLE" or state.get("status") != status:
        state.pop("source_link_recovery", None)
    state.update({"status": status, "phase": PAUSE_PHASE, **cast("RunState", fields)})
    if reason is not None:
        state["stop_reason"] = reason
    return state


def running(state: RunState, phase: str, **fields) -> RunState:
    """Continue ``state`` in ``phase`` and retire its previous stop reason; returns it."""
    _check_fields(fields)
    state.update({"status": "RUNNING", "phase": phase, **cast("RunState", fields)})
    state.pop("stop_reason", None)
    state.pop("source_link_recovery", None)
    return state


def awaiting_approval(state: RunState, **fields) -> RunState:
    """Return to human plan approval without granting approval or execution."""
    _check_fields(fields)
    state.update({"status": "AWAITING_GOAL_APPROVAL", "phase": "AWAITING_GOAL_APPROVAL", **cast("RunState", fields)})
    state.pop("source_link_recovery", None)
    state.pop("stop_reason", None)
    return state


def waiting_for_user(state: RunState, phase: str, **fields) -> RunState:
    """Return a conversation to its current question without answering it."""
    _check_fields(fields)
    state.update({"status": "WAITING_FOR_USER", "phase": phase, **cast("RunState", fields)})
    state.pop("stop_reason", None)
    return state


def complete(state: RunState, **fields) -> RunState:
    """Finish ``state``'s turn: nothing waits and no stage runs next; returns it. Retires a stale stop reason."""
    _check_fields(fields)
    state.update({"status": "TASK_COMPLETE", "phase": "COMPLETE", "next_stage": None, **cast("RunState", fields)})
    state.pop("source_link_recovery", None)
    state.pop("stop_reason", None)
    state.pop("missing_prerequisites", None)
    return state


def record_missing_prerequisites(state: RunState, entries: list[dict]) -> None:
    """Record unrunnable check prerequisites on ``state`` for the status view and evidence (#4377)."""
    if not isinstance(state, dict):
        return
    cleaned = [
        {
            "prerequisite": row.get("prerequisite"),
            "kind": row.get("kind"),
            "evidence": str(row.get("evidence") or ""),
            "command": str(row.get("command") or ""),
            "criteria": [str(cid) for cid in (row.get("criteria") or []) if str(cid).strip()],
        }
        for row in entries
        if isinstance(row, dict)
    ]
    if cleaned:
        state["missing_prerequisites"] = cleaned
    else:
        state.pop("missing_prerequisites", None)


def clear_missing_prerequisites(state: RunState) -> None:
    """Clear recorded ``missing_prerequisites`` once a paused check re-runs and starts."""
    if isinstance(state, dict):
        state.pop("missing_prerequisites", None)


# How the stop reason of a run AutoCode ended itself begins (autocode_stop.end, #2485). Named here, the
# leaf module, so the stop policy, the explanation and the pause category read one value.
ENDED_PREFIX = "AutoCode could not finish this task: "
# Existing saved feedback checkpoints use this prefix; it describes AutoCode's pause, not a pause request.
APPLIED_FEEDBACK_PREFIX = "Queued feedback was applied;"
# A failed original-test gate (autocode_protected_commands.ORIGINAL_GATE_FAILED): the change conflicts with an
# AutoCode gate, so its pause is AutoCode's even when the stage's rejected reports set a provider status (#2748).
ORIGINAL_GATE_FAILED = "Protected tests changed and the original gate did not pass"
