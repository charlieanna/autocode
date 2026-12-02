"""Bound metadata-only reconciliation of an unfinished, positively stopped supervisor.

The source-read-only recovery owner may archive a cleanly stopped attempt under
its existing allowance. No result adoption or provider dispatch happens here.
Fresh process inspection is supplied by the interface/action under its run lock.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_interrupted_review_proof as interrupted_review
    from . import autocode_liveness as liveness
    from . import autocode_util as util
    from . import autocode_visual_profile as visual_profile
except ImportError:
    import autocode_interrupted_review_proof as interrupted_review
    import autocode_liveness as liveness
    import autocode_util as util
    import autocode_visual_profile as visual_profile

BOUND = (
    "execution",
    "task",
    "ui_run",
    "workspace",
    "run_dir",
    "status",
    "active_stage",
    "active_runner_check",
    "settings",
    "goal_contract",
    "current_task",
    "source_revision",
    "stages",
    "active_seconds",
    "automatic_recoveries_since_resume",
    "automatic_timeout_recoveries",
    "recovery_grants",
    "pending_report_repair",
    "job_failure",
    "recovery_context",
    "pause_intent",
)


def token(state: RunState):
    return "checkpoint-v1:" + util.digest({key: state.get(key) for key in BOUND})


def require_binding(state: RunState, expected):
    if not isinstance(expected, str) or expected != token(state):
        raise ValueError("The retained checkpoint changed; refresh its status before reconciling supervision")


def _durable_service_gone(execution_inspection) -> bool:
    return (
        isinstance(execution_inspection, dict)
        and execution_inspection.get("checked") is True
        and execution_inspection.get("present") is False
    )


def offer(
    state: RunState,
    inspection,
    *,
    controller=None,
    stop_pending=False,
    workspace=None,
    execution_inspection=None,
):
    active = state.get("active_stage")
    retained = state.get("status") == "PAUSED_UNCERTAIN_STAGE" and interrupted_review.proof(
        state, workspace or state.get("workspace"), inspection
    )
    durable = (state.get("execution") or {}).get("mode") == "durable_local"
    allowed_controllers = ("ended", "boundary") if retained else ("ended",)
    if (
        (durable and (not _durable_service_gone(execution_inspection) or controller is None))
        # A stop already applied or still in the inbox comes first: the CLI refuses to reconcile under it.
        or stop_pending
        or any(row.get("kind") == "stop" for row in state.get("applied_interventions") or [])
        or state.get("ui_run")
        or (state.get("status") != "RUNNING" and not retained)
        or not isinstance(active, dict)
        or active.get("finished_at")
        or state.get("active_runner_check")
        or type(active.get("iteration")) is not int
        or not isinstance(active.get("output"), str)
        or not active["output"]
        or (controller is not None and controller.get("kind") not in allowed_controllers)
    ):
        return None
    try:
        if visual_profile.initial_intent(state.get("task") or "") is not None:
            return None
    except ValueError:
        return None  # Malformed native intent stays held; never offer ordinary recovery.
    fresh = liveness.classify(active.get("supervision"), inspection)
    if not all(fresh[role]["checked"] and fresh[role]["alive"] is False for role in liveness.ROLES):
        return None
    attempt = f"{active['iteration']:03d}/{Path(active['output']).stem}"
    return {
        "kind": "continue",
        "action": "--reconcile-only " + token(state),
        "reason": f"Reconcile stopped supervision for {attempt} without starting a provider. "
        "The retained attempt and uncertain usage stay recorded; any retry remains a separate decision.",
    }


def decision(state: RunState, expected, inspection, *, prior_execution=None, execution_inspection=None):
    token_state = {**state, "execution": prior_execution} if prior_execution is not None else state
    require_binding(token_state, expected)
    durable = (token_state.get("execution") or {}).get("mode") == "durable_local"
    if (
        offer(
            token_state,
            inspection,
            controller={"kind": "ended"} if durable else None,
            execution_inspection=execution_inspection,
        )
        is None
    ):
        raise ValueError("Reconciliation requires an unfinished checkpoint with freshly confirmed dead supervision")
    active = state["active_stage"]
    assert isinstance(active, dict)  # offer() established the retained attempt shape above.
    attempt = f"{active['iteration']:03d}/{Path(active['output']).stem}"
    return {
        "status": "PAUSED_UNCERTAIN_STAGE",
        "stop_reason": f"Supervised attempt {attempt} ended without a confirmed result. "
        "Its work, logs and usage uncertainty are retained. Inspect the artifacts and cleanup receipt "
        "before deciding whether to set this attempt aside. No provider launched or retry authorized.",
    }
