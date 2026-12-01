"""Autopilot: deterministic controller for planning, building, review and repair."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_code_citations as code_citations
    from . import autocode_names as names
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_code_citations as code_citations
    import autocode_names as names
    import autocode_source_scope as source_scope


import copy
from functools import partial
from pathlib import Path

try:
    from . import autocode_acceptance_tests as acceptance_tests
    from . import autocode_acceptance_verification_retry as acceptance_retry
    from . import autocode_assignment as assignment
    from . import autocode_brief_obligations as brief_obligations
    from . import autocode_builder_failure as builder_failure
    from . import autocode_builder_policy as builder_policy
    from . import autocode_builder_writes as builder_writes
    from . import autocode_changed_code_review_application as changed_code_review_application
    from . import autocode_changed_code_rework as changed_code_rework
    from . import autocode_check_refs as check_refs
    from . import autocode_check_replay as check_replay
    from . import autocode_claim_evidence as claim_evidence
    from . import autocode_completion as completion_gate
    from . import autocode_completion_result as completion_result
    from . import autocode_compound_exit as compound_exit
    from . import autocode_criteria_wording as criteria_wording
    from . import autocode_decision_routes as decision_routes
    from . import autocode_design_coverage as design_coverage
    from . import autocode_efficiency as efficiency
    from . import autocode_escalation as escalation
    from . import autocode_failure_classification as failure_classification
    from . import autocode_failures as failures
    from . import autocode_fast_lane as fast_lane
    from . import autocode_findings as findings_ledger
    from . import autocode_goal_lifecycle as lifecycle
    from . import autocode_goals as goals
    from . import autocode_human_review_flow as human_review_flow
    from . import autocode_jobs as jobs
    from . import autocode_launch_inputs as launch_inputs
    from . import autocode_milestones as milestones
    from . import autocode_native_invocation as native_invocation
    from . import autocode_planning_artifacts as planning_artifacts
    from . import autocode_planning_clarification as clarification
    from . import autocode_planning_graph as planning_graph
    from . import autocode_progressive_state as progressive_state
    from . import autocode_recovery_dispatch as recovery_dispatch
    from . import autocode_regression as regression
    from . import autocode_report_revalidation as report_revalidation
    from . import autocode_requirements_handoff as requirements_handoff
    from . import autocode_requirements_observations as requirements_observations
    from . import autocode_requirements_triage as requirements_triage
    from . import autocode_resolver_human as human
    from . import autocode_resolver_recovery as resolver_recovery
    from . import autocode_result_application as result_application
    from . import autocode_retained_candidate_recovery as retained_recovery
    from . import autocode_retained_work as retained_work
    from . import autocode_rework_policy as rework_policy
    from . import autocode_risk_findings as risk_findings
    from . import autocode_risk_obligations as risk_obligations
    from . import autocode_roles as roles
    from . import autocode_route_ladder as route_ladder
    from . import autocode_stuck_job as stuck
    from . import autocode_support as support
    from . import autocode_tester_probes as tester_probes
    from . import autocode_unit_request as unit_request
    from . import autocode_validate_task_steps as validate_task_steps
    from . import autocode_validation_rounds as validation_rounds
    from . import autocode_verification_plan as verification_plan
    from . import autocode_verify as verify
    from . import autocode_visual_runtime as visual_runtime
    from . import autocode_workflow as workflow
    from .units import autoplanner as planning_unit
    from .units import common as units_common
except ImportError:
    import autocode_acceptance_tests as acceptance_tests
    import autocode_acceptance_verification_retry as acceptance_retry
    import autocode_assignment as assignment
    import autocode_brief_obligations as brief_obligations
    import autocode_builder_failure as builder_failure
    import autocode_builder_policy as builder_policy
    import autocode_builder_writes as builder_writes
    import autocode_changed_code_review_application as changed_code_review_application
    import autocode_changed_code_rework as changed_code_rework
    import autocode_check_refs as check_refs
    import autocode_check_replay as check_replay
    import autocode_claim_evidence as claim_evidence
    import autocode_completion as completion_gate
    import autocode_completion_result as completion_result
    import autocode_compound_exit as compound_exit
    import autocode_criteria_wording as criteria_wording
    import autocode_decision_routes as decision_routes
    import autocode_design_coverage as design_coverage
    import autocode_efficiency as efficiency
    import autocode_escalation as escalation
    import autocode_failure_classification as failure_classification
    import autocode_failures as failures
    import autocode_fast_lane as fast_lane
    import autocode_findings as findings_ledger
    import autocode_goal_lifecycle as lifecycle
    import autocode_goals as goals
    import autocode_human_review_flow as human_review_flow
    import autocode_jobs as jobs
    import autocode_launch_inputs as launch_inputs
    import autocode_milestones as milestones
    import autocode_native_invocation as native_invocation
    import autocode_planning_artifacts as planning_artifacts
    import autocode_planning_clarification as clarification
    import autocode_planning_graph as planning_graph
    import autocode_progressive_state as progressive_state
    import autocode_recovery_dispatch as recovery_dispatch
    import autocode_regression as regression
    import autocode_report_revalidation as report_revalidation
    import autocode_requirements_handoff as requirements_handoff
    import autocode_requirements_observations as requirements_observations
    import autocode_requirements_triage as requirements_triage
    import autocode_resolver_human as human
    import autocode_resolver_recovery as resolver_recovery
    import autocode_result_application as result_application
    import autocode_retained_candidate_recovery as retained_recovery
    import autocode_retained_work as retained_work
    import autocode_rework_policy as rework_policy
    import autocode_risk_findings as risk_findings
    import autocode_risk_obligations as risk_obligations
    import autocode_roles as roles
    import autocode_route_ladder as route_ladder
    import autocode_stuck_job as stuck
    import autocode_support as support
    import autocode_tester_probes as tester_probes
    import autocode_unit_request as unit_request
    import autocode_validate_task_steps as validate_task_steps
    import autocode_validation_rounds as validation_rounds
    import autocode_verification_plan as verification_plan
    import autocode_verify as verify
    import autocode_visual_runtime as visual_runtime
    import autocode_workflow as workflow
    from units import autoplanner as planning_unit
    from units import common as units_common

REVIEW = "review_completion"  # the Completion Reviewer's stage
SKIP = object()


class LoopExit(Exception):
    """Stop orchestration at a deliberate CLI boundary."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def drive(
    state: RunState,
    dispatch,
    *,
    apply=None,
    before=None,
    after=None,
    persist=None,
    active=lambda value: value.get("status") == "RUNNING",
    investigate=False,
    queue=True,
):
    """Run the saved state's next stage until its workflow reaches a boundary.

    Units own prompts and schemas; Autopilot owns code-workflow transitions. The loop itself
    (guard -> select saved stage -> dispatch -> apply -> persist) is autocode_stuck_job.drive;
    SKIP from a hook restarts from the newly saved state without pretending a stage completed.
    With ``investigate``, a stage that stops converging goes to the Investigator before a pause,
    unless ``queue`` is False (an authority that cannot launch it; see autocode_stuck_job.drive).
    """
    return stuck.drive(
        state,
        dispatch,
        apply=apply,
        before=before,
        after=after,
        persist=persist,
        active=active,
        skip=SKIP,
        paused=support.Paused,
        investigate=investigate,
        queue=queue,
    )


UNITS = ("autoplanner", "autocode", "autoreview", "autoresolver")


def unit_for(stage):
    if stage in jobs.UNIT:
        return jobs.UNIT[stage]
    if stage in ("resolve", "diagnose"):
        return "autoresolver"
    if stage in (
        "requirements_gather",
        "draft_plan",
        "review_plan",
        "revise_plan",
        "finalize_plan",
        "requirements",
        "plan",
        "plan_review",
        "plan_revise",
        "plan_finalize",
    ):
        return "autoplanner"
    if stage in ("plan_task", "orchestrator", "builder"):
        return "autocode"
    if stage in ("tester", "review_completion", "review_checkpoint"):
        return "autoreview"
    raise ValueError(f"No unit owns stage {stage!r}")


def unit_module(stage):
    try:
        from .units import autocode, autoplanner, autoresolver, autoreview
    except ImportError:
        from units import autocode, autoplanner, autoresolver, autoreview
    return dict(zip(UNITS, (autoplanner, autocode, autoreview, autoresolver), strict=False))[unit_for(stage)]


prepare_request = partial(unit_request.prepare, select_unit=lambda stage: unit_module(stage))


def pending_unit(state: RunState):
    pending = state.get("pending_report_repair") or {}
    stage = (pending.get("original") or {}).get("stage") or state.get("next_stage")
    return unit_for(stage) if stage else None


def publish_handoffs(state: RunState, run_dir):
    """Export versioned unit outputs; saved state and checked evidence stay authoritative."""
    outputs = {}
    if goals.approved(state):
        contract = cast(dict, state["goal_contract"])
        common = {"version": 1, "contract_hash": contract["hash"], "contract_revision": contract["revision"]}
        outputs["autoplanner"] = {
            **common,
            "kind": "approved-plan",
            "contract": contract,
            "approval_token": goals.token(contract),
        }
        implementation = state.get("implementation") or {}
        if implementation.get("contract_hash") == contract["hash"] and implementation.get("source_revision"):
            outputs["autocode"] = {
                **common,
                "kind": "build-candidate",
                "implementation": implementation,
                "source_revision": implementation["source_revision"],
                "task_id": implementation.get("task_id"),
                "diff_ref": state.get("diff_ref"),
            }
        validation = state.get("validation") or {}
        repair = state.get("repair_plan") or {}
        if repair.get("contract_hash") == contract["hash"]:
            outputs["autoresolver"] = {**repair, "contract_revision": contract["revision"]}
        if validation.get("contract_hash") == contract["hash"] and validation.get("source_revision"):
            outputs["autoreview"] = {
                **common,
                "kind": "review-result",
                "validation": validation,
                "source_revision": validation["source_revision"],
                "task_id": validation.get("task_id"),
            }
    handoffs = {}
    for unit, value in outputs.items():
        digest = support.digest(value)
        path = Path(run_dir) / "handoffs" / unit / (digest + ".json")
        if not path.exists():
            support.atomic_json(path, value)
        elif support.read(path) != value:
            raise ValueError(f"Unit handoff was modified: {path}")
        handoffs[unit] = {
            "path": str(path),
            "hash": digest,
            "kind": value["kind"],
            "contract_hash": value["contract_hash"],
        }
    state["unit_handoffs"] = handoffs
    return handoffs


def admit_validation(runtime, state: RunState, stage, workspace, run_dir):
    """End exhausted validation with its evidence; a person is never asked to manage these rounds."""
    blocking = findings_ledger.blocking_entries(state) if stage == "tester" else []
    stop = blocking and validation_rounds.admit(
        state, blocking, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)["revision"]
    )
    if not stop:
        return
    runtime.stop_policy.end(state, stop["reason"], stop["evidence"], at=support.now())
    runtime.write_json(Path(run_dir) / "state.json", state)
    print(f"{state['status']}: {state['stop_reason']}\n{lifecycle.render(state)}", flush=True)
    raise LoopExit(2)


def revalidate_resolver(runtime, state: RunState, stage, workspace, run_dir):
    """Use the exact saved report before launching an unstarted repair diagnosis."""
    return stage == "resolve_repair" and report_revalidation.revalidate_resolver(runtime, state, run_dir, workspace)


def dispatch_unit(runtime, state: RunState, stage, workspace, run_dir):
    """Call one unit using the runner's durable provider/recovery services."""
    progressive_state.guard_dispatch(state, stage)
    builder_failure.dispatch_guard(state, stage, workspace)
    if stage == "builder":
        builder_policy.guard(state)
    native_invocation.dispatch_guard(runtime, state, stage)
    runtime.workflow.dispatch_guard(state, stage, workspace)
    admit_validation(runtime, state, stage, workspace, run_dir)
    unit = unit_module(stage)
    if completion_result.before_review(state, stage, workspace, run_dir) is True:
        runtime.write_json(Path(run_dir) / "state.json", state)
        return SKIP  # back to plan review with its guards corrected, or first to the wrong-implementations study
    try:
        launch_inputs.guard(state, workspace, run_dir)
    except ValueError as error:
        raise runtime.support.Paused("PAUSED_STALE_VALIDATION", str(error)) from error
    if revalidate_resolver(runtime, state, stage, workspace, run_dir):
        return SKIP
    if stage == "orchestrator":
        return recovery_dispatch.dispatch_orchestrator(runtime, unit, state, workspace, run_dir, SKIP)
    if stage == acceptance_tests.STAGE:
        retained = acceptance_retry.dispatch(runtime, state, stage, workspace, run_dir, apply=unit.apply_job)
        if retained is not None:
            return retained
    state_path = run_dir / "state.json"
    request = prepare_request(state, stage, state_path, runtime.SCHEMA_DIR)
    runtime.rotate_if_needed(state, request.route_role, run_dir)
    state["pending_context_metrics"] = request.metrics
    efficiency.observe_prompt_budget(state, stage=stage, metrics=request.metrics)
    runtime.write_json(state_path, state)
    schema_path = run_dir / "schemas" / f"v3-{stage}.json"
    runtime.write_json(schema_path, runtime.support.model_output_schema(request.schema))
    try:
        value, record = runtime.run_role(
            role=request.role,
            prompt=request.prompt,
            sandbox=units_common.launch_sandbox(stage, request.allow_write),
            workspace=workspace,
            run_dir=run_dir,
            state=state,
            schema=schema_path,
            model=state["settings"]["roles"][request.route_role]["model"],
            allow_write=request.allow_write,
            dry_run=False,
        )
        record["unit"] = unit_for(stage)
        runtime.account_stage(state, record)
        try:
            runtime.commit_stage_result(state, stage, value, record, workspace, run_dir)
        except (ValueError, KeyError, runtime.support.Paused) as error:
            runtime.reject_completed_stage(state, run_dir, record, error)
    except runtime.ReportRepairQueued:
        return SKIP
    except runtime.support.Paused as error:
        fired = recovery_dispatch.recover(runtime, state, run_dir, workspace, error)
        if fired == "capacity":
            recovery = cast(dict, state["recovery_context"])
            inspector = runtime.autocode_status.role_name(recovery["next_stage"], state)
            print(
                f"{stage}: provider capacity recovery {recovery['retry_number']}/"
                f"{runtime.MAX_AUTOMATIC_CAPACITY_RECOVERIES}; partial work archived for {inspector} inspection",
                flush=True,
            )
            return SKIP
        if fired:
            print(f"{stage}: non-terminal attempt archived; continuing from recovery checkpoint", flush=True)
            return SKIP
        raise
    return record


def _check_code_refs(state: RunState, refs, field="code_refs", *, stage=None):
    code_citations.require(state, refs, field, planning_unit=planning_unit, stage=stage)


def _bind_plan(state: RunState, value, origin, record):
    if "contract" not in value:
        return
    if (
        origin == "planner_draft"
        and value["contract"].get("open_blocking_questions")
        and (
            value["contract"].get("milestones")
            or value["contract"].get("technical_approach")
            or value["contract"].get("initial_task", {}).get("kind") in ("implement", "validate")
        )
    ):
        raise ValueError(
            "Unresolved blocking questions require a clarification-only draft: "
            "technical_approach=[] and milestones=[]; no executable initial_task"
        )
    goals.check_requirement_trace(
        state, value, value["contract"], coverage=planning_unit.traces_coverage(value["contract"])
    )
    if origin in ("planner_draft", "revise_plan"):
        _check_code_refs(state, value.get("code_refs") or [])
    progressive_state.accept_proposal(state, value, origin=origin)
    body = value["contract"]
    if origin == "finalize_plan":
        sealed = {**record, "stage": record.get("stage") or origin}
        body = brief_obligations.reviewed_body(
            state,
            body,
            value.get("brief_observations") or [],
            sealed,
            changes=value.get("brief_observation_changes") or [],
            trace=value.get("source_trace"),
        )
        body = risk_obligations.reviewed_body(
            state,
            body,
            value.get("risk_observations") or [],
            sealed,
            changes=value.get("risk_observation_changes") or [],
        )
    lifecycle.install_draft(state, body, origin=origin, changes=value.get("contract_changes") or [], record=record)


def apply_planning(state: RunState, stage, value, record, *, run_dir=None):
    if requirements_handoff.accept_chat(state, value, record, queue=human.queue):
        return
    if progressive_state.revision_pending(state):
        result = progressive_state.apply_revision(
            state, stage, value, record, product_findings=findings_ledger.blocking_entries(state)
        )
        if isinstance(result, dict) and "material_request" in result:
            request = result["material_request"]
            human.queue(
                state,
                request["kind"],
                {"stage": stage},
                request=request,
                evidence=result["evidence"],
                next_stage=result["next_stage"],
            )
        elif isinstance(result, dict):
            first = result["initial_task"]
            decision = {
                "status": "CONTINUE",
                "next_task": {key: entry for key, entry in first.items() if key not in ("objective", "affected_paths")},
                "next_objective": first["objective"],
                "affected_paths": first["affected_paths"],
                "evidence": [],
            }
            kind = lifecycle.assign_task(
                state, decision, source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=support.snapshot)
            )
            state.update({"next_stage": "tester" if kind == "validate" else "builder", "phase": "EXECUTING"})
        return
    value = planning_unit.metadata.expand_report(state, stage, value)
    planning_unit.resolve_sentence_citations(state, value.get("contract"))
    # Older saved reports predate explicit, user-backed conflict resolutions; an absent list resolves none.
    if "conflict_resolutions" in planning_unit.SCHEMAS[stage]["properties"]:
        value = {"conflict_resolutions": [], **value}
    if stage in planning_unit.V2_STAGES:
        # This run's schema, the one advertised to the model: a version-2 design
        # manifest extends the contract with design_coverage (#1231). Validating
        # against the static table rejects a field the run itself required.
        support.validate_schema(value, planning_unit.schema_for(state, stage))
        answers = {"plan_revise": "responses", "plan_finalize": "decisions"}.get(stage)
        if answers:  # the report and its handoff keep only the rows that answer a review concern
            concerns = state["planning"]["reports"]["plan_review"]["report"]["concerns"]
            value = {**value, answers: planning_unit._coverage(value[answers], concerns)}
        progressive_state.accept_proposal(state, value, origin=stage)
        prepared = planning_artifacts.prepare(state, stage, value, origin=stage, run_dir=run_dir, record=False)
        if stage == "requirements":
            previous_token = state.get("requirements_artifact_token")
            lifecycle.apply_requirements_report(
                state, value, artifact_sha256=prepared["artifact"]["sha256"], record=record
            )
            planning = planning_unit.admit_requirements(state, previous_token)
        else:
            # A job that hands over straight to the Planner (a bug fix, a checked design) begins the first cycle
            # here; it records its inputs, so later feedback is not mistaken for a record saved before #1252.
            planning = state.get("planning") or planning_unit.new_cycle(state)
            reports = planning["reports"]
            if stage == "plan":
                derived = planning_graph.validate(value["contract"])
                lifecycle.install_draft(state, value["contract"], origin="plan", record=record)
                planning["derived_graph"] = derived
            elif stage == "plan_review":
                concerns = value["concerns"]
                ids = [concern["id"] for concern in concerns]
                if len(ids) != len(set(ids)) or any(not item.strip() for item in ids):
                    raise ValueError("Concern IDs must be nonempty and unique")
                if any(
                    not concern[key].strip()
                    for concern in concerns
                    for key in ("concern", "requested_change", "acceptance_test")
                ):
                    raise ValueError("Each concern needs a concrete change and acceptance test")
                state["next_stage"] = "plan_revise"
            elif stage == "plan_revise":
                if any(not response["evidence_refs"] for response in value["responses"]):
                    raise ValueError("Planner responses must cite investigated evidence")
                derived = planning_graph.validate(value["contract"])
                lifecycle.install_draft(state, value["contract"], origin="plan_revise", record=record)
                planning["derived_graph"] = derived
            elif stage == "plan_finalize":
                unresolved = {row["concern_id"] for row in value["decisions"] if not row["resolved"]}
                if unresolved and not value["contract"]["open_blocking_questions"]:
                    raise ValueError("Unresolved planning decisions must return as blocking questions")
                if not value["contract"]["open_blocking_questions"] and "initial_task" not in value["contract"]:
                    raise ValueError("Final plan needs an initial_task before approval")
                derived = planning_graph.validate(value["contract"])
                sealed = {**record, "stage": record.get("stage") or stage}
                body = brief_obligations.reviewed_body(
                    state,
                    value["contract"],
                    value.get("brief_observations") or [],
                    sealed,
                    changes=value.get("brief_observation_changes") or [],
                    trace=value.get("source_trace"),
                )
                body = risk_obligations.reviewed_body(
                    state,
                    body,
                    value.get("risk_observations") or [],
                    sealed,
                    changes=value.get("risk_observation_changes") or [],
                )
                lifecycle.install_draft(state, body, origin="plan_finalize", record=sealed)
                planning["derived_graph"] = derived
                planning["final_token"] = goals.token(state["goal_contract"])
                planning_artifacts.prepare_final_outputs(state, prepared)
        planning["reports"][stage] = {
            "report": copy.deepcopy(value),
            "output": record["output"],
            "artifact": {"artifact": copy.deepcopy(prepared["artifact"]), "delta": copy.deepcopy(prepared["delta"])},
        }
        state["discovery_summary"] = value["summary"]
        planning_artifacts.record_prepared(state, prepared)
        return
    checked = value
    if stage == "requirements_gather" and isinstance(value.get("proposed_assumptions"), list):
        # A pre-structured report's plain-string assumptions stay readable as legacy.
        checked = {
            **value,
            "proposed_assumptions": [row for row in value["proposed_assumptions"] if not isinstance(row, str)],
        }
    requirements_triage.validate_application(
        state, stage, value, checked, schema_for=planning_unit.schema_for, validate=support.validate_schema
    )
    if stage == "draft_plan" and planning_unit.rerun_requirements(state, value):
        return  # the draft is discarded before any of its checks: Requirements runs next
    value, done = planning_unit.accept_handoff(
        state, stage, value, record, _check_code_refs, requirements_handoff.accept, human.queue
    )
    if done:
        return
    # New joint plans must state every dependency; older saved contracts remain readable.
    if (
        "plan_reviewer" in state.get("settings", {}).get("roles", {})
        and "contract" in value
        and any("depends_on" not in row for row in value["contract"].get("milestones", []))
    ):
        raise ValueError("Every planned milestone must declare depends_on (use [] for independent work)")
    if stage == "draft_plan":
        clarification.check_handoff_questions(state, value)
        _bind_plan(state, value, "planner_draft", record)
        planning_unit.record_uncited_sentences(state, value["contract"])
        if planning_unit.draft_waits(state, value["contract"]):
            state["discovery_summary"] = value["summary"]
            return
        # install_draft starts the bounded cycle once clarification is complete.
    planning = state["planning"]
    reports = planning["reports"]
    if stage == "review_plan":
        planning_unit.proxy_concerns(state, value)
        concerns = value["concerns"]
        ids = [c["id"] for c in concerns]
        if len(ids) != len(set(ids)) or any(not x.strip() for x in ids):
            raise ValueError("Concern IDs must be nonempty and unique")
        if any(not c[k].strip() for c in concerns for k in ("concern", "requested_change", "acceptance_test")):
            raise ValueError("Each concern needs a concrete change and acceptance test")
        planning_unit.after_challenge(state, value, record)
    elif stage == "revise_plan":
        concerns = reports["review_plan"]["report"]["concerns"]
        value = {**value, "responses": planning_unit._coverage(value["responses"], concerns)}
        if any(not r["evidence_refs"] for r in value["responses"]):
            raise ValueError("Planner responses must cite investigated evidence")
        planning_unit.check_revision_coverage(state, value["contract"])
        _bind_plan(state, value, stage, record)
        planning_unit.record_uncited_sentences(state, value["contract"])
        if human.internal_questions(state) or value["contract"]["open_blocking_questions"]:
            reports[stage] = {"report": copy.deepcopy(value), "output": record["output"]}
            state["discovery_summary"] = value["summary"]
            return
        state.update(
            {
                "status": "RUNNING",
                "phase": "PLANNING",
                "next_stage": planning_unit.after_revise(state),
                "pending_questions": [],
            }
        )
    elif stage == "finalize_plan":
        concerns = reports["review_plan"]["report"]["concerns"]
        value = {**value, "decisions": planning_unit._coverage(value["decisions"], concerns)}
        unresolved = {d["concern_id"] for d in value["decisions"] if not d["resolved"]}
        if unresolved and not value["contract"]["open_blocking_questions"]:
            raise ValueError("Unresolved planning decisions must return to the user as blocking questions")
        if not value["contract"]["open_blocking_questions"] and "initial_task" not in value["contract"]:
            raise ValueError("Final plan needs an initial_task so approval does not spend another Plan Reviewer call")
        _bind_plan(state, value, stage, record)
        planning["final_token"] = goals.token(state["goal_contract"])
    # Adaptive approval can replace the planning record with its validated candidate.
    state["planning"]["reports"][stage] = {"report": copy.deepcopy(value), "output": record["output"]}
    state["discovery_summary"] = value["summary"]


def apply_planning_result(state: RunState, stage, value, record, *, run_dir=None):
    if planning_unit.is_planning(state, stage):
        apply_planning(state, stage, value, record, run_dir=run_dir)
        requirements_observations.seal_plan(state, record)
        # A small, clear first draft on the fast lane goes to the person without a Plan Reviewer call.
        fast_lane.after_draft(state, stage, record, queue=human.queue)
        return
    schema = support.read(Path(record["schema"])) if record.get("schema") else goals.DISCOVERY_SCHEMA
    support.validate_schema(value, schema)
    legacy = not any(key in schema["properties"]["contract"]["properties"] for key in goals.BRIEF_FIELDS)
    lifecycle.install_draft(state, value["contract"], origin="draft_plan", allow_legacy=legacy, record=record)
    state["discovery_summary"] = value["summary"]


def assert_within_assignment(state: RunState, record):
    """A serial Builder gets the same ownership gate as a parallel worktree."""
    reason = assignment.check_scope(
        (state.get("current_task") or {}).get("affected_paths") or [],
        bool(state.get("goal_contract")),
        state.get("stages", []),
        record,
        state.get("workspace"),
        checkpoints=state.get("code_checkpoints") or (),
        archived=acceptance_tests.protected(state),
        repaired=acceptance_tests.repaired_protected(state),
    )
    if reason is not None:
        raise support.Paused("PAUSED_ASSIGNMENT_SCOPE", reason)


def retained_validated_candidate(state: RunState, value, record, workspace):
    """Compatibility entry point for previously validated retained work."""
    return retained_work.validated_candidate(
        state,
        value,
        record,
        workspace,
        source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)["revision"],
    )


def recover_retained_candidate(state: RunState, workspace, *, bound_only=False):
    """Compatibility entry point for saved candidate recovery."""
    return retained_recovery.recover(
        state, workspace, bound_only=bound_only, snapshot=support.snapshot, review_stage=workflow.review_stage
    )


route_builder_failure = partial(
    builder_failure.route_in_context,
    milestones=milestones,
    snapshot=lambda workspace: support.snapshot(workspace),
    enabled=lambda state: stuck.enabled(state),
)


def apply_build_result(runtime, state: RunState, value, record, workspace, run_dir):
    if builder_writes.sent_back(state, record, workspace):  # spec-first's fixed tests; Review only's one file
        return  # restored; the Builder goes again with its other work kept
    assert_within_assignment(state, record)
    support.evidence_hashes(
        support.implementation_evidence_paths(value["evidence_refs"], record["events"]), workspace, run_dir
    )
    state.update(
        {
            "implementation": {**value, "source_revision": record.get("source_revision"), "workspace": str(workspace)},
            "changed_files": record["changed_files"],
            "source_snapshot": record["after_ref"],
            "next_stage": workflow.review_stage(state),
            "diff_ref": record.get("diff_ref"),
        }
    )
    if not record["changed_files"]:
        retained = retained_validated_candidate(state, value, record, workspace)
        if retained:
            state["no_progress_batches"] = 0
            state.setdefault("retained_candidate_handoffs", []).append(
                {
                    "at": support.now(),
                    "task_id": (state.get("current_task") or {}).get("id"),
                    "builder_output": record["output"],
                    **retained,
                }
            )
            state["next_stage"] = workflow.review_stage(state)
            return
        fresh = retained_work.fresh_candidate(
            state, record, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)["revision"]
        )
        if fresh:
            # The runner's snapshots, rather than this attempt's empty report,
            # identify the files left by an earlier Builder. They are a candidate
            # for independent review, never proof that the work passes.
            state["changed_files"] = fresh["retained_paths"]
            cast(dict, state["implementation"])["changed_files"] = fresh["retained_paths"]
            state["no_progress_batches"] = 0
            state.setdefault("retained_candidate_handoffs", []).append(
                {
                    "at": support.now(),
                    "task_id": (state.get("current_task") or {}).get("id"),
                    "builder_output": record["output"],
                    "previously_validated": False,
                    "reported_changed_files": value.get("changed_files"),
                    **fresh,
                }
            )
            state["next_stage"] = workflow.review_stage(state)
            return
        state["no_progress_batches"] = state.get("no_progress_batches", 0) + 1
        if cast(dict, state.get("current_task", {})).get("kind") == "implement":
            state.setdefault("no_progress_reports", []).append(state.pop("implementation"))
            state.setdefault("unit_handoffs", {}).pop("autocode", None)
            state["next_stage"] = "builder"
            route_builder_failure(
                state,
                builder_failure.evidence(state, record),
                "Builder completed an implementation attempt without source changes",
            )
            return
        escalation.advance(
            state,
            "builder",
            trigger="no_progress",
            detail="Builder completed a batch without source changes",
            struggle_id=f"iteration:{record.get('iteration', state.get('iteration', 0))}",
        )
    else:
        state["no_progress_batches"] = 0
    if workflow.final_only(state):
        workflow.apply_implementation(runtime, state, value, record, workspace, run_dir)


def apply_review_result(runtime, state: RunState, stage, value, record, workspace, run_dir):
    modern = state.get("version", 2) >= 3
    progressive_state.require_reported_checks(state, value["checks"])
    evidence_options = {**runtime.check_evidence_options(record), "hidden_exit": []}  # replay must see these (#4165)
    support.verify_checks(value["checks"], workspace, record["events"], **evidence_options)
    check_refs.resolve(value)  # check:<n> evidence names a check whose event the runner just attached
    design_refs = design_coverage.report_refs(state, value, stage=stage)
    cited = [ref for row in value["criterion_results"] for ref in row.get("evidence_refs") or []]
    unbound = check_refs.unbound_refs(
        value,
        {c["evidence_ref"] for c in value["checks"]}
        | set(design_refs)
        | {r for r in cited if check_refs.runner_receipt(workspace, r)},
    )
    if unbound:
        # Every citation at once: one per repair spent a GLM-5.3 combined review's repairs (2026-12-01).
        raise ValueError("; ".join(check_refs.unbound_message(*row) for row in unbound))
    refs = [c["evidence_ref"] for c in value["checks"]]
    for check in value["checks"]:
        if not check["evidence_ref"].startswith("event:"):
            receipt_path = Path(check["evidence_ref"])
            receipt_path = receipt_path if receipt_path.is_absolute() else workspace / receipt_path
            refs.append(support.read(receipt_path)["full_output"])
    refs += [p for row in value["criterion_results"] for p in row["evidence_refs"]] + design_refs
    flow = value.get("end_to_end_result", {})
    refs += flow.get("evidence_refs", [])
    technical = flow.get("technical_result") or {}
    refs += technical.get("evidence_refs", [])
    members = cast(dict, state.get("current_task", {})).get("milestone_ids", [])
    if members:
        results = value.get("milestone_results", [])
        ids = [r["milestone_id"] for r in results]
        if len(ids) != len(set(ids)) or set(ids) != set(members):
            raise ValueError("Combined validation must report every batch milestone exactly once")
        for result in results:
            if (
                value["verdict"] == "PASS"
                and result["status"] != "PASS"
                or result["status"] == "PASS"
                and (not result["summary"].strip() or not result["evidence_refs"])
            ):
                raise ValueError("Combined PASS needs passing evidence for every milestone outcome")
            refs += result["evidence_refs"]
    if flow.get("status") == "PASS" and (not flow.get("summary", "").strip() or not flow.get("evidence_refs")):
        raise ValueError("End-to-end PASS requires a check description and evidence")
    if (flow.get("status") == "PASS" and not goals.flow_awaits_only(flow, set())) or (
        technical.get("status") == "FAIL" and flow.get("status") != "FAIL"
    ):
        raise ValueError("End-to-end result conflicts with technical proof or pending human criteria")
    ids = [row["id"] for row in value["criterion_results"]]
    known = {c["id"] for c in state["acceptance_criteria"]}
    if len(ids) != len(set(ids)) or not set(ids) <= known:
        raise ValueError("Validator criterion results must use unique approved IDs")
    for ref in refs:
        if ref.startswith("event:"):
            event_id = ref.split(":", 1)[1]
            matches = [
                e
                for e in support.events(record["events"])
                if e.get("type") == "item.completed"
                and e.get("item", {}).get("id") == event_id
                and e["item"].get("type") == "command_execution"
            ]
            if len(matches) != 1:
                raise ValueError(f"Criterion evidence references a missing executed event: {event_id}")
    refs = [record["events"] if p.startswith("event:") else p for p in refs]
    pins = support.evidence_hashes(refs, workspace, run_dir) if refs else {}
    if stage == "tester":
        rework_policy.require_owned(pins, state, record, workspace, run_dir)
    validation = {
        **value,
        "evidence_hashes": pins,
        "criteria_revision": state["criteria_revision"],
        "source_revision": record["source_revision"],
        "output": record["output"],
        "reviewer_role": record.get("role", stage),
    }
    # A Builder self-check, or a saved run from before goal contracts, reviews without one.
    criteria = ((state.get("goal_contract") or {}).get("body") or {}).get("acceptance_criteria") or []
    human_pending = modern and any(
        goals.human_only_pending_validation(state, value, c["id"]) for c in criteria if c["human_review"]
    )
    progressive_pass = progressive_state.enabled(state) and any(
        row["status"] == "PASS" for row in value.get("criterion_results", [])
    )
    changed_code_review_application.preflight(
        state, validation, record, passing_claim=value["verdict"] == "PASS" or human_pending or progressive_pass
    )
    if modern and stage == "tester" and any(c["human_review"] for c in criteria):
        # Only a contract with human criteria has a review receipt to look up; the gate itself returns
        # when there are none, and missing_human_reviews reads a sealed contract.
        human_review_flow.require_human_pending_proof(
            criteria, value, human_pending, bool(goals.missing_human_reviews(state))
        )
    native = getattr(runtime, "native_calls", None)
    native_execution = native.verification_execution(state, record) if native is not None else None
    replay_context = progressive_state.context(state)
    route = record.get("original_stage") or record.get("stage") or stage
    if stage == "tester" and route in ("tester", "review_checkpoint"):  # both Tester routes (#3979)
        rerun = tester_probes.rerun_used(
            state.get("resolve_repair_history"),
            route,
            record.get("source_revision"),
            (state.get("goal_contract") or {}).get("hash"),
        )
        approved = verification_plan.approved_commands(state, progressive_context=replay_context)
        validation["tester_probes"] = tester_probes.admit(
            value, approved, rerun_used=rerun or not modern, workspace=workspace
        )
    whole = human_pending or brief_obligations.whole_product_claim(state, value, progressive_context=replay_context)
    clean_run, clean_identity = launch_inputs.runners(
        state, workspace, run_dir, verify.scratch_run, verify.execution_identity if native is None else None
    )
    validation["check_replay"] = (
        check_replay.replay(
            value["checks"],
            workspace,
            run_dir,
            record,
            clean_run,
            approved_state=state,
            progressive_context=replay_context,
            execution_identity=clean_identity,
            native_execution=native_execution,
            all_brief_observations=whole,
            all_risk_observations=whole,
            keep_lifecycle_failure=stage == "tester",
            base_run=regression.clean_base_run(state, workspace, run_dir, native, replay_context),
        )
        if value["verdict"] == "PASS" or human_pending or progressive_pass
        else None
    )
    compound_exit.require_replayed(evidence_options["hidden_exit"], validation["check_replay"])
    efficiency.observe_replay(state, validation["check_replay"], attempt_id=record.get("events") or record["output"])
    validation["evidence_hashes"].update(check_replay.evidence_pins(validation["check_replay"]))
    changed_code_review_application.accept(
        state, validation, record, workspace, pin=lambda refs: support.evidence_hashes(refs, workspace, run_dir)
    )
    if stage == "tester" and (record.get("visual_runtime") or visual_runtime.requested(state)):
        visual_receipt = visual_runtime.accept_review(
            record.get("visual_runtime"),
            state,
            record,
            run_dir=run_dir,
            current_snapshot=source_scope.snapshot(workspace, state, base_snapshot=support.snapshot),
            accepted_validation=validation,
            **(
                {
                    "scope_authority": native.context.factory.scope_authority,
                    "native_history": native.context.factory.history,
                }
                if native is not None
                else {}
            ),
        )
        if visual_receipt:
            validation["evidence_hashes"].update(visual_receipt["evidence_hashes"])
    if progressive_state.enabled(state):
        progressive_state.check_result_binding(
            state, record, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
        )
        progressive_state.assert_product_claims(
            state, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot), validation
        )
    if state.get("validation"):
        state.setdefault("validation_archive", []).append(
            {"reason": "Superseded by another independent validation", "validation": state["validation"]}
        )
    # A PASS or FAIL from the Validator is evidence. It cannot withdraw an open Plan Reviewer
    # correction or retarget the workflow at a new review of the old candidate.
    correction_open = bool(state.get("resolution_request")) and state.get("next_stage") == "resolve"
    if correction_open:
        state.setdefault("validation_archive", []).append(
            {
                "reason": "Stored during an open correction; not applied to the current candidate",
                "validation": validation,
            }
        )
    else:
        state.update({"validation": validation, "unresolved_findings": value["findings"], "next_stage": REVIEW})
    findings_ledger.record_validation(state, value, record)
    if stage == "tester":
        risk_findings.reconcile(state, validation["check_replay"], record, saved=not correction_open)
    if native is None:
        milestones.observe_validation(state, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot))
    if modern:
        state["human_reviews"] = {}
        state.pop("displayed_review", None)
    if stage == "tester" and workflow.final_only(state) and record.get("role") == "tester":
        workflow.dispatch_guard(state, "tester", workspace)
        state.setdefault("consultation_reports", []).append(
            {"question": state.pop("targeted_consultation"), "report": state.pop("validation")}
        )
        state["next_stage"] = "builder"
    elif not correction_open:
        changed_code_review_application.route(state, validation, record, investigation_enabled=stuck.enabled(state))


def queue_resolution(state: RunState, decision, record, *, source_stage="review_completion", source_report=False):
    goals.execution_guard(state, decision)
    task = state.get("current_task") or {}
    revision = record.get("source_revision")
    if (
        not task.get("id")
        or task.get("contract_hash") != cast(dict, state["goal_contract"])["hash"]
        or task.get("contract_revision") != cast(dict, state["goal_contract"])["revision"]
        or not revision
        or revision
        != source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=support.snapshot)["revision"]
        or not record.get("output")
        or not Path(record["output"]).is_file()
        or record.get("rejected")
        or record.get("exit_code", 0) != 0
        or (source_stage != "builder" and record.get("changed_files"))
        or record.get("task_id", task["id"]) != task["id"]
    ):
        raise support.Paused(
            "PAUSED_STALE_HANDOFF",
            "AutoResolver diagnosis requires a current approved task, source and saved source report",
        )
    if not source_report and support.criteria_definition(
        decision["acceptance_criteria"]
    ) != support.criteria_definition(state["acceptance_criteria"]):
        raise support.Paused("PAUSED_CRITERIA_CHANGE", "Repair cannot change approved acceptance criteria")
    previous = state.get("resolution_request") or {}
    if resolver_recovery.diagnosis_current(state, previous, revision):
        return unit_module("resolve").wait_on_existing_diagnosis(
            state, decision, record, previous, source_stage=source_stage
        )
    resolved = [
        row
        for row in state.get("stages", [])
        if row.get("stage") == "resolve" and row.get("source_revision") == revision and not row.get("rejected")
    ]
    if (
        len(resolved) >= failures.REPEAT_THRESHOLD
        or failures.repeated(state, {"stage": "resolve", "source_revision": revision})
        or failures.repeated(state, {**record, "stage": source_stage})
    ):
        raise support.Paused(
            "PAUSED_REPEATED_FAILURE",
            "Read-only diagnosis exhausted the existing repeated-failure limit for this source",
        )
    if not source_report:
        # Retain the reviewer's unverified statuses even while diagnosis is pending.
        state["acceptance_criteria"] = copy.deepcopy(decision["acceptance_criteria"])
    validation = state.get("validation") or {}
    pins = (
        dict(validation.get("evidence_hashes", {}))
        if (
            validation.get("source_revision") == revision
            and validation.get("task_id") == task["id"]
            and validation.get("contract_hash") == cast(dict, state["goal_contract"])["hash"]
        )
        else {}
    )
    pins[record["output"]] = support.file_hash(Path(record["output"]))
    if record.get("events") and Path(record["events"]).is_file():
        pins[record["events"]] = support.file_hash(Path(record["events"]))
    if any(not Path(path).is_file() or support.file_hash(Path(path)) != digest for path, digest in pins.items()):
        raise support.Paused("PAUSED_STALE_HANDOFF", "Diagnosis evidence changed before the resolver handoff")
    state["resolution_request"] = {
        "contract_hash": cast(dict, state["goal_contract"])["hash"],
        "task_id": task["id"],
        "source_revision": revision,
        "source_stage": source_stage,
        "source_output": record["output"],
        "provenance": "source_report_not_accepted_review" if source_report else "completion_review_decision",
        **(
            {"source_report": copy.deepcopy(decision)}
            if source_report
            else {"review": copy.deepcopy(decision), "review_output": record["output"]}
        ),
        "evidence_hashes": pins,
    }
    state.pop(human.PRIVATE, None)
    state.pop(human.PUBLIC, None)
    state.pop("user_request", None)
    state.update({"status": "RUNNING", "phase": "RESOLVING", "next_stage": "resolve", "pending_questions": []})
    resolver_recovery.prepare_resolution(state, decision, record)


def finish_resolution(state: RunState, value, record):
    request = cast(dict, state.pop("resolution_request"))
    plan = {
        "kind": "repair-plan",
        "version": 1,
        "contract_hash": request["contract_hash"],
        "source_revision": request["source_revision"],
        "diagnosis": value["diagnosis"],
        "evidence": value["evidence"],
        "source_output": request.get("source_output", request.get("review_output")),
        "source_stage": request.get("source_stage", "review_completion"),
        "provenance": request.get("provenance", "completion_review_decision"),
        **({"review_output": request["review_output"]} if "review_output" in request else {}),
        "evidence_hashes": request["evidence_hashes"],
        "output": record["output"],
        "tasks": [{**copy.deepcopy(cast(dict, state["current_task"])), "depends_on": []}],
    }
    state["repair_plan"] = plan
    resolver_recovery.finish_resolution_packet(state, request, plan)
    state.setdefault("resolution_history", []).append(copy.deepcopy(plan))


def apply_diagnosis_result(runtime, state: RunState, value, record, workspace, run_dir):
    """Validate a model's bounded diagnosis and, only if accepted, retry its
    original failed stage. A rejected or escalated diagnosis pauses; it never
    grants a second chance beyond the two-evaluation budget already spent
    across admission and this completion.
    """
    unit_module("diagnose").validate_diagnosis(state, value, record, workspace)
    runtime.resolver_runtime.finish_operational_diagnosis(
        state,
        run_dir,
        value["recommendation"],
        recovery_change=value.get("recovery_change"),
        diagnosis=value["diagnosis"],
    )


def apply_saved_resolver_continuation(
    runtime, state: RunState, diag_payload: dict, source_revision, workspace, run_dir
) -> bool:
    saved = builder_failure.saved_resolver_continuation(state, source_revision)
    if saved is None or not isinstance(state.get("resolution_request"), dict):
        return False
    candidate = copy.deepcopy(state)
    cast(dict, candidate["resolution_request"])["failure_diagnosis"] = copy.deepcopy(diag_payload)
    try:
        _apply_result(
            runtime,
            candidate,
            "resolve",
            saved["value"],
            saved["record"],
            workspace,
            run_dir,
            continuation=True,
        )
    except (runtime.support.Paused, ValueError, KeyError, TypeError):
        return False
    cast(dict, state).clear()
    state.update(candidate)
    return True


def apply_result(runtime, state: RunState, stage, value, record, workspace, run_dir):
    """Commit a unit result only after every transition and evidence gate succeeds."""
    candidate = result_application.prepare(
        state,
        run_dir,
        stage,
        lambda current: _apply_result(runtime, current, stage, value, record, workspace, run_dir),
        persist=runtime.write_json,
    )
    cast(dict, state).clear()
    state.update(candidate)


def _apply_result(runtime, state: RunState, stage, value, record, workspace, run_dir, *, continuation=False):
    """Autopilot alone interprets unit results and advances the workflow."""
    try:
        launch_inputs.guard(state, workspace, run_dir)
    except ValueError as error:
        raise runtime.support.Paused("PAUSED_STALE_VALIDATION", str(error)) from error
    support, goals, planning = runtime.support, runtime.goals, runtime.planning
    # A criterion copied one string-escaping level apart is the approved one, not a change of criteria.
    value, reworded = criteria_wording.admit(stage, value, state.get("acceptance_criteria"))
    if reworded:
        record["approved_wording_kept"] = sorted(set(record.get("approved_wording_kept", [])) | set(reworded))
    # A next task listing a criterion by its approved wording lists it by its id.
    value, named = criteria_wording.name_tasks(stage, value, state.get("acceptance_criteria"))
    if named:
        record["task_criteria_named"] = sorted(set(record.get("task_criteria_named", [])) | set(named))
    workflow, milestones, escalation = runtime.workflow, runtime.milestones, runtime.escalation
    dispatch, save_record, now = runtime.dispatch, runtime.save_record, runtime.now
    if continuation:
        save_record = lambda _state, _record: None  # The accepted Resolver output is already saved.
    else:

        def save_record(current, completed):
            runtime.save_record(current, completed)
            builder_failure.finalize(current, completed, enabled=stuck.enabled(current))

    if stage in jobs.UNIT:
        continuation = unit_module(stage).apply_job(stage, state, value, record, workspace, run_dir, runtime)
        if stage == stuck.STAGE and isinstance(continuation, dict) and continuation.get("mode") == "builder_failure":
            evidence = continuation["failure_evidence"]
            evidence["diagnosis"] = continuation["diagnosis"]
            saved = continuation.get("resolver_continuation")
            if saved and failure_classification.classify(evidence) == "execution":
                cast(dict, state["resolution_request"])["failure_diagnosis"] = continuation["diagnosis"]
                _apply_result(
                    runtime,
                    state,
                    "resolve",
                    saved["value"],
                    saved["record"],
                    workspace,
                    run_dir,
                    continuation=True,
                )
            else:
                action = route_builder_failure(state, evidence, continuation["reason"])
                changed_code_rework.diagnosed(state, evidence, continuation["diagnosis"], record, action)
        return save_record(state, record)
    if stage == "resolve":
        unit_module(stage).validate(state, value, record, workspace)
        value = unit_module(stage).preserve_review_criteria(state, value)
    if stage in ("review_completion", "resolve") and value.get("status") in ("CONTINUE", "REWORK"):
        # The task its author writes now, before a REWORK is routed on (#185); an assigned task is not checked again.
        # A report for another contract or task pauses first, as it does below, instead of going back for repair.
        if state.get("version", 2) >= 3:
            goals.execution_guard(state, value)
        validate_task_steps.refuse(state, value.get("next_task"), record, workspace, run_dir, runtime, continuation)
    if stage == "diagnose":
        # A bounded diagnosis+recommendation object, not a reviewer decision:
        # it carries no acceptance_criteria/status and must never reach the
        # shared astra*-report handling below.
        apply_diagnosis_result(runtime, state, value, record, workspace, run_dir)
        save_record(state, record)
        return
    if stage == "review_checkpoint":
        workflow.apply_checkpoint(runtime, state, value, record, workspace, run_dir)
        return
    modern = state.get("version", 2) >= 3
    if planning.is_planning(state, stage) or (modern and stage == "draft_plan"):
        apply_planning_result(state, stage, value, record, run_dir=run_dir)
        save_record(state, record)
        return
    if modern:
        if progressive_state.enabled(state):
            progressive_state.check_result_binding(
                state, record, source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
            )
        goals.execution_guard(state, value)
        claim_evidence.admit(state, stage, value, record, workspace, run_dir)  # refuses a contradicted claim
        decision_routes.validate_decision(state, stage, value)
        if value["user_request"]["kind"] != "none" and decision_routes.user_request(
            runtime,
            state,
            stage,
            value,
            record,
            workspace,
            queue_resolution=queue_resolution,
            assert_within_assignment=assert_within_assignment,
        ):
            save_record(state, record)
            return
    if modern and stage == "review_completion" and value.get("status") == "REWORK" and not workflow.enabled(state):
        decision_routes.review_rework(runtime, state, value, record, run_dir, queue_resolution=queue_resolution)
        save_record(state, record)
        return
    if names.task_planner_stage(stage):
        definitions = support.criteria_definition(value["acceptance_criteria"])
        if len({c["id"] for c in definitions}) != len(definitions):
            raise support.Paused("PAUSED_INVALID_OUTPUT", "Duplicate acceptance IDs")
        old = state.get("acceptance_criteria", [])
        if old and definitions != support.criteria_definition(old):
            raise support.Paused(
                "PAUSED_CRITERIA_CHANGE",
                f"The {roles.screen_name(stage, state)} changed the approved acceptance criteria; "
                "the approved revision remains authoritative",
            )
        state["acceptance_criteria"] = value["acceptance_criteria"]
        state["criteria_revision"] = support.digest(definitions)
        state["plan"] = value.get("plan", [value["next_objective"]])
        state["affected_paths"] = value.get("affected_paths", [])
        if modern and stage != "resolve":
            # Only the reviewers reconcile findings. The resolver diagnoses them.
            findings_ledger.record_decision(state, value, record)
        if modern and stage == "review_completion":  # only the Validator can close its own open blockers
            value = findings_ledger.recheck_by_validator(state, value, record.get("source_revision"))
        if stage == "review_completion" and value.get("progressive_checkpoint") is True:
            decision_routes.progressive_checkpoint(runtime, state, value, record, workspace)
            goals.record_decision(state, value)
            save_record(state, record)
            return
        current = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
        request = (
            completion_gate.artifact_review_request(state, value, current)
            if modern and stage in ("review_completion", "review_checkpoint")
            else None
        )
        if request:
            lifecycle.wait_for_user(
                state,
                request,
                origin={"stage": stage, "output": record["output"], "source_revision": current["revision"]},
                next_stage="review_completion",
            )
            goals.record_decision(state, value)
            save_record(state, record)
            return
        if value["status"] in ("COMPLETE", "TASK_COMPLETE"):
            if completion_result.apply(
                state,
                current,
                record,
                value,
                workspace,
                modern=modern,
                native_calls=lambda: getattr(runtime, "native_calls", None),
                logical_completion_ready=completion_gate.logical_completion_ready,
                regression_required=regression.required,
                require_visual_completion=visual_runtime.require_completion,
                prepare_progressive_completion=progressive_state.prepare_completion,
                blocking_entries=findings_ledger.blocking_entries,
                ledger_rejection=completion_gate.ledger_rejection,
                missing_human_reviews=goals.missing_human_reviews,
                completion_ready=lambda s, d, c: completion_gate.completion_ready(s, d, c, require_delivery=False),
                regression_complete=regression.complete,
                regression_rejection=regression.rejection,
                completion_rejection=completion_gate.rejection,
                milestones_enabled=milestones.enabled,
                accept_milestone=milestones.accept,
                commit_fields=lambda fields: state.update(fields),
                now=now,
                record_decision=goals.record_decision,
                save_record=save_record,
                paused=support.Paused,
            ):
                return
            route_ladder.record_outcome(state, "passed")  # the run completed on work a validation passed
        elif value["status"] == "BLOCKED":
            if modern:
                raise support.Paused("PAUSED_INVALID_OUTPUT", "BLOCKED requires a structured user_request")
            state.update({"status": "BLOCKED_HUMAN", "stop_reason": value["blocker"], "next_stage": REVIEW})
        elif value["status"] == "VALIDATE":
            if stage == "review_completion":
                state["iteration"] += 1
            state.update({"next_stage": workflow.review_stage(state)})
        else:
            if not value["next_objective"].strip():
                raise support.Paused("PAUSED_INVALID_OUTPUT", "CONTINUE requires an action")
            # Passing Validator evidence cannot override the Plan Reviewer's rework or unverified criteria.
            if modern and value["status"] == "CONTINUE":
                completion_probe = {**value, "status": "TASK_COMPLETE"}
                probe_snapshot = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
                native = getattr(runtime, "native_calls", None)
                # A scoped native run is judged with the runner CODE authority its terminal completion uses.
                if visual_runtime.completion_allowed(
                    state,
                    current_snapshot=probe_snapshot,
                    **({"scope_authority": native.context.factory.scope_authority} if native is not None else {}),
                ) and completion_gate.completion_ready(state, completion_probe, probe_snapshot):
                    cast(dict, state).update(
                        next_stage="review_completion",
                        **unit_module("review_completion").completion_review(state, probe_snapshot),
                    )
                    state["iteration"] += 1
                    goals.record_decision(state, value)
                    save_record(state, record)
                    return
            if modern:
                decision_routes.prepare_continuation(runtime, state, stage, value, record, workspace)
            if stage in ("review_completion", "resolve") and not continuation:
                state["iteration"] += 1
            if (
                stage == "resolve"
                and builder_policy.enabled(state)
                and value.get("next_task", {}).get("kind") == "implement"
                and not (milestones.progress(state) or {}).get("builder_reassessment")
            ):
                action = decision_routes.resolver_builder_failure(
                    runtime, state, value, record, workspace, route=route_builder_failure
                )
                if action in ("pause", "defer", "investigate", "replan", "recover"):
                    # Exhaustion precedes assignment/replan gates and cannot be
                    # converted into another completion-owner/model round trip.
                    if action in ("pause", "defer"):
                        state["next_stage"] = "builder"
                    goals.record_decision(state, value)
                    save_record(state, record)
                    return
            current = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
            try:
                native = getattr(runtime, "native_calls", None)
                kind = (
                    native.assign_task(lifecycle.assign_task, state, value, current, record)
                    if modern and native is not None
                    else lifecycle.assign_task(state, value, current)
                    if modern
                    else "implement"
                )
            except support.Paused as error:
                if not error.status.startswith("PAUSED_MILESTONE_"):
                    raise
                milestones.handle_gate(
                    state,
                    error,
                    current,
                    origin={"stage": stage, "output": record["output"]},
                    ask_user=lifecycle.wait_for_user,
                )
                goals.record_decision(state, value)
                save_record(state, record)
                return
            validation_verdict = cast(dict, state.get("validation", {})).get("verdict")
            if validation_verdict in ("FAIL", "BLOCKED") and not (
                kind == "implement" and builder_policy.enabled(state)
            ):
                escalation.advance(
                    state,
                    "tester" if kind == "validate" else "builder",
                    trigger="validation_rework",
                    detail=f"{validation_verdict}: {value['next_objective']}",
                    struggle_id=f"iteration:{record.get('iteration', state.get('iteration', 0))}",
                )
            elif validation_verdict == "PASS":
                route_ladder.record_pass(state)
            state.update(
                {
                    "next_action": value["next_objective"],
                    "next_stage": workflow.review_stage(state)
                    if kind == "validate"
                    else "builder"
                    if progressive_state.enabled(state)
                    else dispatch.build_stage(state),
                }
            )
            if stage == "resolve":
                finish_resolution(state, value, record)
        if modern:
            goals.record_decision(state, value)
            state.pop("agent_request", None)
    elif stage == "builder":
        apply_build_result(runtime, state, value, record, workspace, run_dir)
    else:
        # Builder self-checks share evidence validation, but are not independently
        # dispatchable review stages (the final-audit workflow uses a copy).
        if stage != "self_check":
            unit_for(stage)
        apply_review_result(runtime, state, stage, value, record, workspace, run_dir)
    save_record(state, record)
    state.pop("stop_reason", None) if state["status"] in ("RUNNING", "TASK_COMPLETE") else None
