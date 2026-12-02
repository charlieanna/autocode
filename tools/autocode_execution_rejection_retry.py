"""One fresh full tester retry for execution-required rejections.

A Tester report rejected because a PASS criterion cites no executed probe needs a probe
command run; a tools-off report repair can never run one, so routing such a rejection there
guaranteed repeated rejections until the Investigator intervened. The stage that can settle
the refusal is the Tester itself (``tester``, or ``review_checkpoint``, the Tester job under
reviewer routing): it runs again with the rejection text, produced by
``autocode_tester_probes.message``, as its next action.

The retry is bounded once per stage, source revision and contract: the history entry reuses
the established ``missing_execution`` kind, so ``tester_probes.rerun_used`` refuses a second
routing and ``tester_probes.admit`` downgrades a later identical rejection to a plain
``ValueError``, keeping the previous bounded route (resolver diagnosis, report repair, then
the existing pause).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_goals as goals
    from . import autocode_resolve_repair_job as resolve_repair_job
    from . import autocode_run_status as run_status
    from . import autocode_stop as stop
    from . import autocode_tester_probes as tester_probes
    from . import autocode_util as util
except ImportError:
    import autocode_goals as goals
    import autocode_resolve_repair_job as resolve_repair_job
    import autocode_run_status as run_status
    import autocode_stop as stop
    import autocode_tester_probes as tester_probes
    import autocode_util as util

TESTER_STAGES = ("tester", "review_checkpoint")


def queue_tester_rerun(state: RunState, record: dict[str, Any], error: Exception) -> bool:
    """Start one fresh full tester rerun carrying the rejection text.

    True when it took the refusal: the run continues at the record's stage with the rejection
    text as its next action. False, leaving the state exactly as it was, when a guard refuses
    or the one rerun for this stage, source revision and contract was already spent; the
    caller then keeps the existing route (resolver diagnosis, report repair, then the pause).
    """
    stage = record.get("stage")
    revision = record.get("source_revision")
    contract_hash = (state.get("goal_contract") or {}).get("hash")
    if (
        stop.applied_stop(state)
        or state.get("version", 2) < 3
        or record.get("report_only")
        or record.get("exit_code") != 0
        or record.get("timed_out")
        or record.get("interrupted")
        or not revision
        or not goals.approved(state)
        or not (state.get("current_task") or {}).get("id")
        or stage not in TESTER_STAGES
        or resolve_repair_job.operator_retried(state, stage)
        or tester_probes.rerun_used(state.get("resolve_repair_history"), stage, revision, contract_hash)
    ):
        return False
    state.pop("pending_report_repair", None)
    state.setdefault("resolve_repair_history", []).append(
        {
            "kind": "missing_execution",
            "stage": stage,
            "task_id": (state.get("current_task") or {})["id"],
            "contract_hash": contract_hash,
            "source_revision": revision,
            "error": str(error),
            "requested_at": util.now(),
            "runner_owned": True,
        }
    )
    state["iteration"] = int(state.get("iteration") or 0) + 1
    run_status.running(state, "EXECUTING", next_stage=stage, next_action=str(error))
    return True
