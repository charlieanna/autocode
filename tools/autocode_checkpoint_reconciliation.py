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
    from . import autocode_operational_block_view as block_view
    from . import autocode_util as util
    from . import autocode_visual_profile as visual_profile
except ImportError:
    import autocode_interrupted_review_proof as interrupted_review
    import autocode_liveness as liveness
    import autocode_operational_block_view as block_view
    import autocode_util as util
    import autocode_visual_profile as visual_profile

BOUND = (
    "execution",
    "task",
    "ui_run",
    "workspace",
    "run_dir",
    "status",
    "stop_reason",
    "active_stage",
    "active_runner_check",
    "orchestration_batch",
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


def durable_service_gone(execution_inspection) -> bool:
    return (
        isinstance(execution_inspection, dict)
        and execution_inspection.get("checked") is True
        and execution_inspection.get("present") is False
    )


def _supervision_dead(metadata, inspection) -> bool:
    fresh = liveness.classify(metadata, inspection)
    if not all(fresh[role]["checked"] and fresh[role]["alive"] is False for role in liveness.ROLES):
        return False
    if isinstance(inspection, dict) and "processes" in inspection:
        proc = inspection["processes"]
        if not isinstance(proc, dict) or proc.get("checked") is not True or proc.get("alive") is not False:
            return False
    return True


def _attempt_label(active: dict) -> str | None:
    if type(active.get("iteration")) is int and isinstance(active.get("output"), str) and active["output"]:
        return f"{active['iteration']:03d}/{Path(active['output']).stem}"
    return None


def offer(
    state: RunState,
    inspection,
    *,
    runner_check_inspection=None,
    workers_observation=None,
    controller=None,
    stop_pending=False,
    workspace=None,
    execution_inspection=None,
    host_causes=(),
):
    status = state.get("status")
    active = state.get("active_stage")
    check = state.get("active_runner_check")
    retained = status == "PAUSED_UNCERTAIN_STAGE" and interrupted_review.proof(
        state, workspace or state.get("workspace"), inspection
    )
    cleanup_pause = status == "PAUSED_PROCESS_CLEANUP"
    durable = (state.get("execution") or {}).get("mode") == "durable_local"
    allowed_controllers = ("ended", "boundary") if (retained or cleanup_pause) else ("ended",)
    if (
        (durable and (not durable_service_gone(execution_inspection) or controller is None))
        # A stop already applied or still in the inbox comes first: the CLI refuses to reconcile under it.
        or stop_pending
        or any(row.get("kind") == "stop" for row in state.get("applied_interventions") or [])
        or state.get("ui_run")
        or (controller is not None and controller.get("kind") not in allowed_controllers)
        or (workers_observation is not None and workers_observation.get("kind") != "absent")
    ):
        return None
    try:
        if visual_profile.initial_intent(state.get("task") or "") is not None:
            return None
    except ValueError:
        return None  # Malformed native intent stays held; never offer ordinary recovery.
    if cleanup_pause:
        if workers_observation is None or block_view.receipt(state) is not None:
            return None
        reason = str(state.get("stop_reason") or "")
        if any(phrase in reason for phrase in host_causes):
            return None
        confirmed = False
        if isinstance(active, dict) and active.get("supervision") is not None:
            if not _supervision_dead(active.get("supervision"), inspection):
                return None
            confirmed = True
        if isinstance(check, dict) and check.get("supervision") is not None:
            if not _supervision_dead(check.get("supervision"), runner_check_inspection):
                return None
            confirmed = True
        if workers_observation.get("checked_workers") is True:
            confirmed = True
        if not confirmed:
            return None
        return {
            "kind": "continue",
            "action": "--reconcile-only " + token(state),
            "reason": "Reconcile process-cleanup pause after confirming matching workers have stopped, "
            "without starting a provider. Saved work, logs, usage and cleanup reason stay retained.",
        }
    if status == "RUNNING" and isinstance(check, dict):
        if (
            controller is None
            or not isinstance(check.get("supervision"), dict)
            or not _supervision_dead(check.get("supervision"), runner_check_inspection)
        ):
            return None
        if active is not None:
            if not isinstance(active, dict):
                return None
            if active.get("supervision") is not None:
                if not _supervision_dead(active.get("supervision"), inspection):
                    return None
            elif workers_observation is None:
                return None
        stage = str(check.get("stage") or "verification").replace("_", " ")
        return {
            "kind": "continue",
            "action": "--reconcile-only " + token(state),
            "reason": f"Reconcile stopped verification check ({stage}) without starting a provider or "
            "verification command. Saved work and evidence stay retained; fresh verification is still required.",
        }
    if (
        (status != "RUNNING" and not retained)
        or not isinstance(active, dict)
        or active.get("finished_at")
        or check
        or (attempt := _attempt_label(active)) is None
        or not _supervision_dead(active.get("supervision"), inspection)
    ):
        return None
    return {
        "kind": "continue",
        "action": "--reconcile-only " + token(state),
        "reason": f"Reconcile stopped supervision for {attempt} without starting a provider. "
        "The retained attempt and uncertain usage stay recorded; any retry remains a separate decision.",
    }


def decision(
    state: RunState,
    expected,
    inspection,
    *,
    runner_check_inspection=None,
    workers_observation=None,
    prior_execution=None,
    execution_inspection=None,
    host_causes=(),
):
    token_state = {**state, "execution": prior_execution} if prior_execution is not None else state
    require_binding(token_state, expected)
    durable = (token_state.get("execution") or {}).get("mode") == "durable_local"
    locked_controller = (
        {"kind": "ended"} if (durable or isinstance(token_state.get("active_runner_check"), dict)) else None
    )
    if (
        offer(
            token_state,
            inspection,
            runner_check_inspection=runner_check_inspection,
            workers_observation=workers_observation,
            controller=locked_controller,
            execution_inspection=execution_inspection,
            host_causes=host_causes,
        )
        is None
    ):
        raise ValueError("Reconciliation requires an unfinished checkpoint with freshly confirmed dead supervision")
    status = state.get("status")
    active = state.get("active_stage")
    check = state.get("active_runner_check")
    if status == "PAUSED_PROCESS_CLEANUP":
        original = str(state.get("stop_reason") or "").strip()
        detail = f" (original cleanup pause: {original})" if original else ""
        if isinstance(check, dict):
            stage = str(check.get("stage") or "verification").replace("_", " ")
            return {
                "status": "PAUSED_VERIFICATION_UNCERTAIN",
                "stop_reason": f"Process cleanup pause reconciled after confirming matching workers stopped for "
                f"verification check ({stage}){detail}. Saved work, logs and usage are retained; "
                "fresh verification is required before delivery. No provider launched or retry authorized.",
            }
        if isinstance(active, dict):
            attempt = _attempt_label(active) or str(active.get("stage") or "active stage")
            return {
                "status": "PAUSED_UNCERTAIN_STAGE",
                "stop_reason": f"Process cleanup pause reconciled after confirming matching workers stopped for "
                f"attempt {attempt}{detail}. Its work, logs and usage uncertainty are retained. "
                "No provider launched or retry authorized.",
            }
        return {
            "status": "PAUSED_INTERRUPTED",
            "stop_reason": f"Process cleanup pause reconciled after confirming matching workers stopped{detail}. "
            "Saved work, logs and usage are retained. No provider launched or retry authorized.",
        }
    if isinstance(check, dict):
        stage = str(check.get("stage") or "verification").replace("_", " ")
        return {
            "status": "PAUSED_VERIFICATION_UNCERTAIN",
            "stop_reason": f"Interrupted verification check ({stage}) ended without a confirmed result; "
            "matching workers are confirmed stopped. Saved work, logs and usage are retained; "
            "fresh verification is required before delivery. No provider launched or retry authorized.",
        }
    assert isinstance(active, dict)  # offer() established the retained attempt shape above.
    attempt_label = _attempt_label(active)
    assert attempt_label is not None
    return {
        "status": "PAUSED_UNCERTAIN_STAGE",
        "stop_reason": f"Supervised attempt {attempt_label} ended without a confirmed result. "
        "Its work, logs and usage uncertainty are retained. Inspect the artifacts and cleanup receipt "
        "before deciding whether to set this attempt aside. No provider launched or retry authorized.",
    }
