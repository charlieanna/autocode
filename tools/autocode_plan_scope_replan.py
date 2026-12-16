"""Return an approved plan whose own edit boundary blocks execution back to the Planner.

When an execution stage fails or stalls because the approved plan's ``affected_paths``, milestone
split, ``supersedes`` list, or Planner-invented file constraints omit a repository path the
criteria genuinely require (for example, an existing test whose expectation the required fix
alters, as in go-http2-hung-reset-health on 2026-12-01), asking the person "Can the scope be
widened?" is a machinery question about AutoCode's own plan boundary (AGENTS.md).

The Investigator may instead recommend ``replan``: the approved contract is archived, invalidated,
and returned to the Planner with the Investigator's diagnosis and guidance, keeping every outcome
and constraint the person asked for. Plan review and fresh exact-token approval follow. Bounded to
at most one automatic replan per contract revision and ``MAX_REPLANS_PER_RUN`` per run so even
automated benchmark plan approvals never loop.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_goals as goals
    from . import autocode_plan_defects as plan_defects
    from . import autocode_planning_advice as recovery_binding
    from . import autocode_planning_calls as planning_calls
    from . import autocode_planning_cycle as planning_cycle
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_task_archive as task_archive
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_goals as goals
    import autocode_plan_defects as plan_defects
    import autocode_planning_advice as recovery_binding
    import autocode_planning_calls as planning_calls
    import autocode_planning_cycle as planning_cycle
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_task_archive as task_archive

SETTLED_AS = plan_defects.SCOPE_REPLAN_KIND
MAX_REPLANS_PER_RUN = 2

REPLAN_PROMPT_RULE = (
    "\nWhen the stuck stage is an execution stage under an approved plan and the evidence shows the stage cannot "
    "satisfy the approved acceptance criteria because AutoCode's own plan boundary is too narrow — for example, "
    "`affected_paths` omits an existing test or repository file that the required change must update, `supersedes` "
    "omits an existing test whose expectation the required behavior alters, or a Planner-invented constraint or "
    'milestone split conflicts with the criteria — choose `recommendation: "replan"` (never `pause` with '
    "`needs_user` asking whether the plan's file scope may be widened). Put concrete instructions for the Planner "
    "in `guidance` naming the exact repository paths, tests or milestones to revise while keeping every outcome "
    "and constraint the person asked for, and supply `example`, `evidence_refs`, and `probe` (with "
    "`counterexample`) or `untestable`, just as for `retry`. Never propose `replan`, `needs_user`, or silent suite "
    "edits to modify or relax an unrelated pre-existing flaky test (such as replacing a short timing wait) that "
    "fails intermittently on both base and candidate; retain the baseline flake evidence instead. Reserve "
    "`needs_user` + `pause` for decisions that change what the person asked for, cross into another repository, or "
    "grant external permissions/budgets.\n"
)


def exhausted(state: RunState) -> bool:
    """Whether this contract revision or run has already spent its automatic Investigator replan."""
    contract = state.get("goal_contract") or {}
    revision = contract.get("revision")
    history = [row for row in (state.get("stuck_investigations") or ()) if isinstance(row, dict)]
    used = [row for row in history if row.get("outcome") == "replanned"]
    if len(used) >= MAX_REPLANS_PER_RUN:
        return True
    if revision is not None and any(row.get("contract_revision") == revision for row in used):
        return True
    return plan_defects.active_scope_replan(state, contract)


def eligible(state: RunState, request: dict | None, retryable_statuses: Collection[str]) -> bool:
    """Whether ``request`` may offer and apply ``recommendation == 'replan'``."""
    if not isinstance(request, dict) or request.get("mode") == "builder_failure":
        return False
    stage = request.get("stage")
    if not isinstance(stage, str) or not stage or stage in roles.ALL_PLANNING_STAGES:
        return False
    if request.get("status") not in retryable_statuses or not contracts.approved(state):
        return False
    cap = planning_calls.cap(state)
    if cap is not None and planning_calls.used(state) >= cap:
        return False
    return not exhausted(state)


def apply(state: RunState, request: dict, value: dict, entry: dict, *, now: str) -> None:
    """Archive and invalidate the approved contract, record the replan decision, and schedule the Planner."""
    contract = state.get("goal_contract")
    if not isinstance(contract, dict):
        raise ValueError("Investigator replan requires an approved goal_contract")
    token = contracts.token(contract)
    guidance_text = str(value.get("guidance") or "").strip()
    pending = request.get("pending_report_repair")
    if pending:
        state.setdefault("report_repair_archive", []).append(
            {
                "at": now,
                "reason": "Superseded by a stuck-stage investigation's replan",
                "repair": pending,
            }
        )
    state.pop("pending_report_repair", None)
    entry.update(outcome="replanned", contract_revision=contract.get("revision"))
    state.setdefault("contract_history", []).append(copy.deepcopy(contract))
    contract["approval_status"] = "draft"
    contract["approval_event"] = None
    state.setdefault("user_events", []).append(
        {
            "kind": "technical_decision",
            "actor": "autocode",
            "settled_as": SETTLED_AS,
            "at": now,
            "stage": request["stage"],
            "pause_status": request["status"],
            "diagnosis": value["diagnosis"],
            "text": (
                "Correct the plan's own scope, affected_paths, supersedes or milestone structure to resolve this "
                "execution conflict while keeping every outcome and constraint the person asked for: " + guidance_text
            ),
            "reason": (
                "An execution stage could not carry out the approved plan within the plan's own edit boundary, "
                "so the Planner revises the plan and the person approves the revised plan."
            ),
            "contract_token": token,
        }
    )
    goals.invalidate(state, f"Investigator replan required: {guidance_text}")
    task_archive.archive_current(state)
    state.pop("next_action", None)
    state.pop("user_request", None)
    planning_cycle.internal_answer_restart(state)
    next_stage = "plan" if roles.planning_flow(state) == "v2" else "draft_plan"
    state["stuck_investigation"] = {
        "identity": request["identity"],
        "stage": next_stage,
        "status": request["status"],
        **recovery_binding.binding(state, next_stage),
        "guidance": guidance_text,
        "diagnosis": value["diagnosis"],
        "example": value.get("example", ""),
        "in_force": True,
    }
    run_status.running(state, "PLANNING", next_stage=next_stage, pending_questions=[])
