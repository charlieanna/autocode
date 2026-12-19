"""Opt-in reviewer routing for the existing runner; no provider or state store."""

from __future__ import annotations

try:
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts


try:
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_source_scope as source_scope


import copy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_test_repair as acceptance_test_repair
    from . import autocode_acceptance_tests as acceptance_tests
    from . import autocode_changed_code_rework as changed_code_rework
    from . import autocode_checkpoint_shape as checkpoint_shape
    from . import autocode_completion as completion_gate
    from . import autocode_design_coverage as design_coverage
    from . import autocode_findings as findings_ledger
    from . import autocode_goal_lifecycle as lifecycle
    from . import autocode_goals as goals
    from . import autocode_review_routing as review_routing
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_stage_gate as stage_gate
    from . import autocode_support as support
except ImportError:
    import autocode_acceptance_test_repair as acceptance_test_repair
    import autocode_acceptance_tests as acceptance_tests
    import autocode_changed_code_rework as changed_code_rework
    import autocode_checkpoint_shape as checkpoint_shape
    import autocode_completion as completion_gate
    import autocode_design_coverage as design_coverage
    import autocode_findings as findings_ledger
    import autocode_goal_lifecycle as lifecycle
    import autocode_goals as goals
    import autocode_review_routing as review_routing
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_stage_gate as stage_gate
    import autocode_support as support

MODE = "glm_first_v1"
FINAL_MODE = "glm_final_audit_v2"
FINAL_APPROVAL = (
    "The Builder owns technical planning, implementation, tests, routine fixes and continuation "
    "across approved milestones. The Validator runs only for a concrete Builder debugging escalation. "
    "The Plan Reviewer runs only for the final full-task independent audit and any necessary final "
    "audit recheck. Preserve the approved goal, criteria, evidence checks, human approvals, "
    "permissions, models, sessions and limits; no automatic milestone GPT review."
)
APPROVAL_TEXT = (
    "The Builder owns substantial implementation, tests and routine fixes. The Plan Reviewer performs "
    "independent milestone validation and completion judgment in one read-only call. "
    "The Validator is a targeted escalation only. Existing Validator reviewer references mean the "
    "independent reviewer responsibility, now assigned to the Plan Reviewer; evidence requirements, "
    "scope, permissions, human reviews and execution limits are unchanged."
)


def enabled(state: RunState):
    return state.get("settings", {}).get("workflow", {}).get("mode") in (MODE, FINAL_MODE)


def final_only(state: RunState):
    return state.get("settings", {}).get("workflow", {}).get("mode") == FINAL_MODE


PRE_APPROVAL_STAGES = (*roles.ALL_PLANNING_STAGES, "collect_design", "check_design")


def requires_approved_plan(state: RunState, stage: str | None) -> bool:
    """Whether ``stage`` executes an approved plan and therefore requires active workflow approval (#4460).

    After an initial plan approval binds ``settings['workflow']``, a replan or reopened draft puts
    ``goal_contract`` back in ``draft`` so planning stages can draft and review the replacement plan
    for fresh exact-token approval before any execution or verification stage runs.
    """
    base = roles.base_stage(stage or "")
    if base in PRE_APPROVAL_STAGES:
        return False
    if base in ("investigate_stuck", "resolve_repair"):
        record = (
            state.get("stuck_investigation") if base == "investigate_stuck" else state.get("resolve_repair_request")
        )
        target = roles.base_stage(str((record or {}).get("stage") or ""))
        if target in PRE_APPROVAL_STAGES:
            return False
        return not (not goals.approved(state) and state.get("phase") in ("DISCOVERING", "PLANNING"))
    return True


def _guard_milestone_conflict(state: RunState) -> None:
    if state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled") and enabled(state):
        raise support.Paused(
            "PAUSED_WORKFLOW_CONFLICT", "Milestone checkpoints require Builder → Validator → Plan Reviewer routing"
        )


def stage_guard(state: RunState, stage: str | None) -> None:
    _guard_milestone_conflict(state)
    if requires_approved_plan(state, stage):
        guard(state)


def guard(state: RunState):
    _guard_milestone_conflict(state)
    if not enabled(state):
        return
    policy = state["settings"]["workflow"]
    event = policy.get("approval_event", {})
    if policy.get("approval_basis") == "goal":
        contract = state.get("goal_contract") or {}
        if (
            policy.get("mode") != review_routing.MODE
            or state["settings"].get(review_routing.SETTING) != "combined"
            or not goals.approved(state)
            or event != contract.get("approval_event")
            or event not in state.get("user_events", [])
            or review_routing.POLICY not in (contract.get("body") or {}).get("constraints", [])
        ):
            raise support.Paused("PAUSED_WORKFLOW_APPROVAL", "Combined review needs the exact approved plan")
        return
    if (
        event.get("kind") != "workflow_approval"
        or event.get("actor") != "user"
        or event.get("policy") != (FINAL_APPROVAL if final_only(state) else APPROVAL_TEXT)
        or event not in state.get("user_events", [])
        or event.get("contract_hash") != cast(dict, state.get("goal_contract", {})).get("hash")
    ):
        raise support.Paused("PAUSED_WORKFLOW_APPROVAL", "Reviewer routing needs approval for this goal revision")


def review_stage(state: RunState):
    guard(state)
    if final_only(state):
        return "builder"
    return "review_checkpoint" if enabled(state) else "tester"


def builder_review_stage(state: RunState):
    """The stage the Builder's exit hands its work to: ``tester`` drained through ``stage_gate`` (#4552)."""
    stage = review_stage(state)
    if stage == "builder":
        return stage
    prev_status = state.get("status")
    state["next_stage"] = "tester"
    if prev_status == "RUNNING":
        stage_gate.drain(state, after="builder", review_stage=lambda _: stage, from_builder=True)
    elif stage == "review_checkpoint":
        stage_gate.record_skip(
            state,
            stage="tester",
            after="builder",
            reason=stage_gate.COMBINED_TESTER_REASON,
            covered_by=("review_checkpoint", "runner:regression_proof"),
        )
        state["next_stage"] = "review_checkpoint"
    return state["next_stage"]


def activate_final(state: RunState, *, approval_source):
    if state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled"):
        raise ValueError("Enforced milestone checkpoints cannot use final-only review routing")
    if (
        state.get("active_stage")
        or state.get("pending_report_repair")
        or state.get("uncertain_artifacts")
        or state["status"] == "RUNNING"
    ):
        raise ValueError("Activate final-only routing only at a reconciled idle checkpoint")
    if not goals.approved(state):
        raise ValueError("An approved goal is required")
    if final_only(state):
        guard(state)
        return
    old = copy.deepcopy(state["settings"].get("workflow"))
    event = {
        "kind": "workflow_approval",
        "actor": "user",
        "at": support.now(),
        "policy": FINAL_APPROVAL,
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "source": approval_source,
    }
    state.setdefault("user_events", []).append(event)
    state["settings"]["workflow"] = {"mode": FINAL_MODE, "approval_event": event}
    state.setdefault("configuration_changes", []).append(
        {
            "at": support.now(),
            "reason": FINAL_APPROVAL,
            "previous_workflow": old,
            "previous_next_stage": state.get("next_stage"),
        }
    )
    if state["status"] not in ("TASK_COMPLETE", "WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL"):
        state["next_stage"] = "builder"
    # Preserve the approved current task and all already completed reports. The Builder
    # consumes the saved review and owns subsequent in-scope technical planning.


def implementation_schema(schema_dir):
    schema = goals.role_schema(support.read(schema_dir / "v2/terra-report.schema.json"), "builder")
    review = goals.role_schema(support.read(schema_dir / "v2/sol-report.schema.json"), "tester")
    # A Builder self-assessment cannot issue independent changed-line reasons.
    # Remove the field before the strict provider schema is made, not only in
    # the prompt projection: final-only Builders use this canonical schema.
    review["properties"].pop("changed_code_exceptions", None)
    schema["properties"]["continuation"] = goals.obj(
        {
            "action": {
                "type": "string",
                "enum": ["CONTINUE", "REQUEST_FINAL_AUDIT", "ESCALATE_SOL", "WAITING_FOR_USER"],
            },
            "plan": goals.STRINGS,
            "next_task": goals.INITIAL_TASK,
            "reason": goals.STRING,
            "question": goals.STRING,
            "self_assessment": review,
        }
    )
    schema["required"].append("continuation")
    return schema


def dispatch_guard(state: RunState, stage, workspace):
    stage_guard(state, stage)
    if not final_only(state):
        return
    if stage not in ("tester", "review_checkpoint"):
        return
    saved = (
        cast(dict, state).get("final_audit_request" if stage == "review_checkpoint" else "targeted_consultation") or {}
    )
    if (
        saved.get("contract_hash") != cast(dict, state["goal_contract"])["hash"]
        or saved.get("task_id") != cast(dict, state.get("current_task", {})).get("id", "")
        or saved.get("source_revision")
        != source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)["revision"]
    ):
        raise support.Paused(
            "PAUSED_STALE_HANDOFF", "GPT dispatch lacks a current explicit escalation/final-audit request"
        )
    if stage == "review_checkpoint" and (
        not saved.get("evidence_hashes")
        or any(not Path(p).is_file() or support.file_hash(p) != h for p, h in saved["evidence_hashes"].items())
    ):
        raise support.Paused("PAUSED_STALE_HANDOFF", "Final-audit self-check evidence is missing or changed")


def apply_implementation(runner, state: RunState, value, record, workspace, run_dir):
    support.validate_schema(value, implementation_schema(runner.SCHEMA_DIR))
    goals.execution_guard(state, value)
    c = value["continuation"]
    action = c["action"]
    if record["source_revision"] != source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)["revision"]:
        raise support.Paused("PAUSED_STALE_HANDOFF", "Implementation handoff is stale")
    if action == "WAITING_FOR_USER":
        raise ValueError("WAITING_FOR_USER needs a material structured user_request")
    state["plan"] = c["plan"]
    state.setdefault("implementation_handoffs", []).append(
        {
            "at": support.now(),
            "output": record["output"],
            "action": action,
            "reason": c["reason"],
            "source_revision": record["source_revision"],
        }
    )
    state.pop("final_audit_request", None)
    if action == "CONTINUE":
        spec = c["next_task"]
        decision = {
            "status": "CONTINUE",
            "next_objective": spec["objective"],
            "affected_paths": spec["affected_paths"],
            "next_task": {k: v for k, v in spec.items() if k not in ("objective", "affected_paths")},
        }
        lifecycle.assign_task(state, decision, {"revision": record["source_revision"]})
        state.update(
            {"next_stage": "builder", "next_action": spec["objective"], "affected_paths": spec["affected_paths"]}
        )
        state["iteration"] += 1
        goals.record_decision(state, decision)
    elif action == "ESCALATE_SOL":
        if not c["question"].strip() or not c["reason"].strip():
            raise ValueError("A Validator escalation needs a specific question and evidence of the blocker")
        state["targeted_consultation"] = {
            "question": c["question"],
            "reason": c["reason"],
            "task_id": value["task_id"],
            "contract_hash": value["contract_hash"],
            "source_revision": record["source_revision"],
        }
        state["next_stage"] = "tester"
        state["iteration"] += 1
    elif action == "REQUEST_FINAL_AUDIT":
        if value["untested_behavior"]:
            raise ValueError("Untested behavior must be addressed or remain explicitly blocked, not final-audit ready")
        # Verify the self-check through the SAME evidence validator, but only on a
        # disposable state. It never becomes independent validation in live state.
        probe = copy.deepcopy(state)
        runner._apply_result(probe, "self_check", c["self_assessment"], record, workspace, run_dir)
        decision = {
            "status": "COMPLETE",
            "contract_hash": value["contract_hash"],
            "contract_revision": value["contract_revision"],
            "task_id": value["task_id"],
            "user_request": value["user_request"],
            "acceptance_criteria": [
                {**a, "status": "verified", "evidence": "Builder self-check; not independent"}
                for a in state["acceptance_criteria"]
            ],
        }
        if not completion_gate.completion_ready(
            probe,
            decision,
            source_scope.snapshot(workspace, state, base_snapshot=support.snapshot),
            require_human_reviews=False,
            require_independent=False,
        ):
            raise ValueError("Final audit requires current executed self-check evidence for every approved criterion")
        state["final_audit_request"] = {
            **cast(dict, probe["validation"]),
            "requested_at": support.now(),
            "independent": False,
        }
        state["next_stage"] = "review_checkpoint"


FINAL_POLICY = prompts.get("fragments/workflow/final-policy.md")

FINAL_CHECKPOINT = prompts.get("fragments/workflow/final-checkpoint.md")


def activate(state: RunState, *, approval_source):
    """Called only by an explicit operator action at an idle, reconciled boundary."""
    if state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled"):
        raise ValueError("Enforced milestone checkpoints require the separate Validator review")
    if state.get("active_stage") or state.get("pending_report_repair") or state.get("uncertain_artifacts"):
        raise ValueError("Finish/reconcile the in-flight stage before changing workflow")
    if state.get("status") == "RUNNING" or not goals.approved(state):
        raise ValueError("Workflow activation requires an idle approved goal")
    if enabled(state):
        guard(state)
        return
    event = {
        "kind": "workflow_approval",
        "actor": "user",
        "at": support.now(),
        "policy": APPROVAL_TEXT,
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "source": approval_source,
    }
    state.setdefault("user_events", []).append(event)
    state["settings"]["workflow"] = {"mode": MODE, "approval_event": event}
    state.setdefault("configuration_changes", []).append(
        {
            "at": support.now(),
            "reason": APPROVAL_TEXT,
            "previous_next_stage": state.get("next_stage"),
            "previous_workflow": "astra_terra_sol_astra",
        }
    )
    if state.get("next_stage") == "tester":
        state["next_stage"] = "review_checkpoint"


def checkpoint_schema(schema_dir):
    validation = goals.role_schema(support.read(schema_dir / "v2/sol-report.schema.json"), "tester")
    # The validation half is the Tester's report on the Plan Reviewer, under the same probe gate (#3979).
    row = ((validation.get("properties") or {}).get("criterion_results") or {}).get("items", {}).get("properties")
    if isinstance(row, dict):
        row["probe_reason"] = {"type": ["string", "null"]}
    decision = goals.role_schema(support.read(schema_dir / "v2/astra-decision.schema.json"), "task_planner")
    return goals.obj(
        {
            "validation": validation,
            "decision": decision,
            "consult_sol": goals.obj(
                {"requested": {"type": "boolean"}, "question": goals.STRING, "reason": goals.STRING}
            ),
        }
    )


def rollback(state: RunState):
    """Restore legacy routing at a safe checkpoint without restoring old task state."""
    if (
        state.get("active_stage")
        or state.get("pending_report_repair")
        or state.get("uncertain_artifacts")
        or state.get("status") == "RUNNING"
    ):
        raise ValueError("Pause and reconcile active work before rolling back routing")
    if not enabled(state):
        return
    old = state["settings"].pop("workflow")
    stage_gate.drop_skips(state, ("tester",))
    state.setdefault("configuration_changes", []).append(
        {"at": support.now(), "reason": "Explicit rollback to legacy Validator routing", "previous_workflow": old}
    )
    if cast(dict, state.get("validation", {})).get("reviewer_role") == "task_planner":
        state.setdefault("validation_archive", []).append(
            {"reason": "Routing rollback requires Validator revalidation", "validation": state.pop("validation")}
        )
        state["human_reviews"] = {}
        state.pop("displayed_review", None)
    if state.get("next_stage") == "review_checkpoint" or state.get("status") == "TASK_COMPLETE":
        if state.get("status") == "TASK_COMPLETE":
            state.setdefault("completion_archive", []).append(
                {"completed_at": state.pop("completed_at", None), "decision": state.pop("final_decision", None)}
            )
        run_status.pause(
            state,
            "PAUSED_WORKFLOW_ROLLBACK",
            "Legacy routing restored; resume the same run for Validator validation",
            next_stage="tester",
        )


POLICY = prompts.get("fragments/workflow/policy.md")

CHECKPOINT = prompts.get("completion-checkpoint.md") + support.TESTER_PROBES


def apply_checkpoint(runner, state: RunState, value, record, workspace, run_dir):
    guard(state)
    if not enabled(state) or record.get("role") != "task_planner":
        raise ValueError("Independent checkpoint must run under the approved Plan Reviewer role")
    # Text left in an unrequested escalation is dropped, not refused (autocode_checkpoint_shape).
    value = checkpoint_shape.normalize(value)
    support.validate_schema(
        value,
        acceptance_test_repair.extend_schema(
            design_coverage.extend_schema(checkpoint_schema(runner.SCHEMA_DIR), state, "review_checkpoint"),
            acceptance_tests.covered(state),
            "review_checkpoint",
        ),
    )
    current = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
    if record.get("source_revision") != current["revision"] or record.get("changed_files"):
        raise support.Paused("PAUSED_STALE_VALIDATION", "Checkpoint does not match a read-only current artifact")
    # One reviewer owns findings in both ledgers; each disposition goes to the half that can close it.
    value, record = findings_ledger.route_checkpoint_dispositions(state, value, record)
    value, record = findings_ledger.correct_checkpoint_task_findings(state, value, record)
    validation, decision, consult = value["validation"], value["decision"], value["consult_sol"]
    if final_only(state):
        dispatch_guard(state, "review_checkpoint", workspace)
        if consult["requested"]:
            raise ValueError(
                "Final audit returns findings to the Builder; a Validator escalation is only Builder-requested"
            )
    if found := checkpoint_shape.problems(value):
        raise ValueError("; ".join(found))
    stages, history = len(state.get("stages", [])), len(state.get("history", []))
    # Reuse existing validators and goal transitions transactionally. These are two
    # logical results from ONE provider call, so persist only its single receipt.
    runner._apply_result(state, "tester", validation, record, workspace, run_dir)
    cast(dict, state["validation"])["reviewer_role"] = "task_planner"
    cast(dict, state["validation"])["final_audit"] = final_only(state)
    if changed_code_rework.queued(state, record) or acceptance_test_repair.queued(state, record):
        state.pop("agent_request", None)
        state["stages"] = state.get("stages", [])[:stages]
        state["history"] = state.get("history", [])[:history]
        runner.save_record(state, record)
        return
    if consult["requested"]:
        goals.execution_guard(state, decision)
        if support.criteria_definition(decision["acceptance_criteria"]) != support.criteria_definition(
            state["acceptance_criteria"]
        ):
            raise ValueError("Consultation cannot change acceptance criteria")
        state["targeted_consultation"] = {
            **copy.deepcopy(consult),
            "task_id": validation["task_id"],
            "source_revision": current["revision"],
            "contract_hash": validation["contract_hash"],
        }
        state["next_stage"] = "tester"
        state["iteration"] += 1
        state.pop("agent_request", None)
        goals.record_decision(state, decision)
    else:
        runner._apply_result(state, "review_completion", decision, record, workspace, run_dir)
        state.pop("targeted_consultation", None)
    state["stages"] = state.get("stages", [])[:stages]
    state["history"] = state.get("history", [])[:history]
    runner.save_record(state, record)
