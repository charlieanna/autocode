"""The context packet each model stage is given: its instruction, the policies, and the current
handoff data from the contract, milestones, findings, workflow and regression proof.

It sits above those modules, so autocode_support, which they use, no longer imports them for it. The
prompt text (STABLE, COMMON, ...) stays in autocode_support, where the planning unit reads it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_agent_context as agent_context
    from . import autocode_changed_code_review as changed_code_review
    from . import autocode_completion_continuity as completion_continuity
    from . import autocode_execution_prompt as execution_prompt
    from . import autocode_prompt_layout as prompt_layout
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_agent_context as agent_context
    import autocode_changed_code_review as changed_code_review
    import autocode_completion_continuity as completion_continuity
    import autocode_execution_prompt as execution_prompt
    import autocode_prompt_layout as prompt_layout
    import autocode_prompts as prompts


try:
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_source_scope as source_scope


import json
import shlex
from pathlib import Path

try:
    from . import autocode_changeset_context as changeset_context
    from . import autocode_coordination_context as coordination_context
    from . import autocode_design_manifest as design_manifest
    from . import autocode_implementation_discrepancy as implementation_discrepancy
    from . import autocode_milestone_replan as replan
    from . import autocode_package_writes as package_writes
    from . import autocode_protected_oracles as protected_oracles
    from . import autocode_ready_capture_batch as ready_capture_batch
    from . import autocode_regression_state as regression_state
    from . import autocode_review_source as review_source
    from . import autocode_roles as roles
    from . import autocode_stage_roles as stage_roles
    from . import autocode_support as support
    from . import autocode_tool_handoff as tool_handoff
    from . import autocode_visual_evidence as visual
    from .autocode_util import criteria_definition
except ImportError:
    import autocode_changeset_context as changeset_context
    import autocode_coordination_context as coordination_context
    import autocode_design_manifest as design_manifest
    import autocode_implementation_discrepancy as implementation_discrepancy
    import autocode_milestone_replan as replan
    import autocode_package_writes as package_writes
    import autocode_protected_oracles as protected_oracles
    import autocode_ready_capture_batch as ready_capture_batch
    import autocode_regression_state as regression_state
    import autocode_review_source as review_source
    import autocode_roles as roles
    import autocode_stage_roles as stage_roles
    import autocode_support as support
    import autocode_tool_handoff as tool_handoff
    import autocode_visual_evidence as visual
    from autocode_util import criteria_definition


def _uses_baseline_comparator(state: RunState, *, legacy: bool) -> bool:
    if legacy or regression_state.has_value(state):
        return True
    for value in (
        state.get("task"),
        state.get("acceptance_criteria"),
        state.get("goal_contract"),
        state.get("current_task"),
    ):
        if value is None:
            continue
        blob = value if isinstance(value, str) else json.dumps(value, default=str)
        lowered = blob.lower()
        if "vitest" in lowered or "baseline_exception" in lowered or "baseline_compare" in lowered:
            return True
    workspace = state.get("workspace")
    if isinstance(workspace, str) and workspace:
        pkg = Path(workspace) / "package.json"
        try:
            if pkg.is_file() and "vitest" in pkg.read_text(encoding="utf-8", errors="ignore").lower():
                return True
        except OSError:
            pass
    return False


def context_packet(state: RunState, stage, state_path, *, response_schema=None):
    try:
        from . import autocode_milestones as checkpoints
    except ImportError:
        import autocode_milestones as checkpoints
    try:
        from . import autocode_workflow as workflow
    except ImportError:
        import autocode_workflow as workflow
    criteria = state.get("acceptance_criteria", [])
    base = {
        "task": state["task"],
        "state_file": str(state_path),
        "stage": stage,
        "criteria_revision": state.get("criteria_revision"),
        "acceptance_criteria": criteria_definition(criteria),
        "next_action": state.get("next_action"),
        "plan": state.get("plan", []),
        "checkpoint_reason": state.get("stop_reason"),
        "recovery_context": state.get("recovery_context"),
        "evidence_locations": state.get("evidence_locations", []),
        "private_source_exceptions": state.get("private_source_exceptions", []),
        "context_policy": prompts.get("fragments/stage-context/context-packet.md"),
    }
    coordinated = coordination_context.context(state)
    if coordinated:
        base["coordinated_member"] = coordinated
    elif peers := changeset_context.context(state):
        base["changeset_member"] = peers
    if not coordinated and stage in ("requirements_gather", "requirements"):
        try:
            from . import autocode_catalog_context as source_catalog
        except ImportError:
            import autocode_catalog_context as source_catalog
        if catalog := source_catalog.context(state):
            base["source_catalog"] = catalog
    if stage in ("requirements_gather", "requirements"):
        try:
            from . import autocode_project_memory_lifecycle as project_memory
        except ImportError:
            import autocode_project_memory_lifecycle as project_memory
        base["project_memory"] = project_memory.context(state)
    if stage == "requirements_gather":
        try:
            from . import autocode_first_reply_budget as first_reply_budget
        except ImportError:
            import autocode_first_reply_budget as first_reply_budget
        base["reply_budget"] = first_reply_budget.handoff_spec(state)
    if stage == "draft_plan" and (budget_meta := (state.get("requirements_handoff") or {}).get("first_reply_budget")):
        base["requirements_reply_budget"] = {
            **budget_meta,
            "note": (
                "Requirements finished under its first-reply budget after bounded exploration; "
                "inspect any remaining repository files needed to complete the implementation plan."
            ),
        }
    if stage != "requirements_gather" and (handoff := (state.get("requirements_handoff") or {}).get("report")):
        base["requirements_context"] = {
            key: handoff[key]
            for key in (
                "summary",
                "intended_outcome",
                "required_behaviors",
                "constraints",
                "acceptance_tests",
                "source_refs",
                "requirements",
            )
            if key in handoff
        }
    try:
        from . import autocode_catalog_context as source_catalog
        from . import autocode_living_context as living_context
        from . import autocode_project_notes_lifecycle as project_notes
        from . import autocode_source_log as source_log
    except ImportError:
        import autocode_catalog_context as source_catalog
        import autocode_living_context as living_context
        import autocode_project_notes_lifecycle as project_notes
        import autocode_source_log as source_log
    if notes := project_notes.for_stage(state, stage):
        base["project_notes"] = notes  # what earlier runs learned about the repository (#2943)
    source_log.add_linked_context(state, base, stage)
    if stage != "requirements_gather" and (catalog_evidence := source_catalog.review_evidence(state)):
        base["catalog_evidence"] = catalog_evidence
    if living := living_context.for_stage(state, base.get("linked_issues", ())):
        base["living_context"] = living
    if outer_context := agent_context.for_stage(state, stage):
        base["outer_agent_context"] = outer_context
    current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=support.snapshot)
    base.update(
        workspace=state["workspace"],
        source_revision=current["revision"],
        git_head=current["head"],
        current_task=state.get("current_task"),
        execution_limits=state["settings"].get("limits", {}),
        execution_engine=stage_roles.engine_for(state["settings"], stage_roles.role_for(state, stage)),
    )
    if not (base.get("recovery_context") or {}).get("report_only"):
        try:
            from . import autocode_stall_recovery as stall_recovery
        except ImportError:
            import autocode_stall_recovery as stall_recovery
        if retained_work := stall_recovery.pending(state, stage, current["revision"]):
            base["retained_executed_work"] = retained_work
    if stage == "builder":
        try:
            from . import autocode_partial_work as partial_work
        except ImportError:
            import autocode_partial_work as partial_work
        if not (base["recovery_context"] or {}).get("partial_work") and (
            retained := partial_work.pending(state, current["revision"])
        ):
            base["retained_partial_work"] = retained
        base["builder_artifact_policy"] = {
            "evidence_directory": (state.get("recovery_context") or {}).get("diagnostic_directory")
            or str(Path(state_path).parent / "evidence"),
            "instruction": prompts.get("fragments/stage-context/context-packet-04.md"),
        }
        attached_source = review_source.builder_context(state, current)
        if attached_source:
            base["review_source"] = attached_source
            base["builder_artifact_policy"]["source_inspection"] = prompts.get(
                "fragments/stage-context/builder-source.md"
            )
        # A package run's Builder may change only files inside the package (#711).
        write_scope = package_writes.context(state["settings"])
        if write_scope:
            base["write_scope"] = write_scope
    protected = protected_oracles.context(
        state["settings"],
        (state.get("current_task") or {}).get("affected_paths", []),
        state,
        current=current if stage in ("tester", "review_completion", "review_checkpoint") else None,
    )
    if protected:
        base["protected_tests"] = protected
    try:
        from . import autocode_test_environment as test_environment
    except ImportError:
        import autocode_test_environment as test_environment
    if project_python := test_environment.resolved_project_python(state, state.get("workspace")):
        base["project_test_interpreter"] = project_python
    manifest_context = design_manifest.context(state["settings"], stage=stage, current_task=state.get("current_task"))
    if manifest_context:
        base["design_manifest"] = manifest_context
    capture_context = visual.context(state, current)
    if capture_context:
        base["implementation_captures"] = capture_context
    prerequisites = state["settings"].get("task_preflight", {}).get("body", {})
    if prerequisites.get("design"):
        base["design_readiness"] = prerequisites["design"]
        base["design_readiness_instruction"] = prompts.get("fragments/stage-context/context-packet-02.md")
    figma_file = state["settings"].get("figma_file")
    if figma_file:
        base["figma_file"] = figma_file
    try:
        from . import autocode_findings as findings_ledger
    except ImportError:
        import autocode_findings as findings_ledger
    if state.get("findings_ledger"):
        # Both reviewers' open findings, each with its identity and assigned fix task.
        base["open_findings"] = findings_ledger.handoff(state)
    if stage in ("tester", "review_completion", "review_checkpoint"):
        # The combined review writes both the Tester's and the Completion Reviewer's report, so it owns both
        # ledgers' findings (findings_ledger.route_checkpoint_dispositions).
        sources = {"tester": ("tester",), "review_checkpoint": ("tester", "task_planner")}.get(stage, ("task_planner",))
        base["review_identity_policy"] = {
            "own_open_finding_ids": [
                r["id"] for r in findings_ledger.open_entries(state) if r.get("source") in sources
            ],
            "instruction": prompts.get("fragments/stage-context/context-packet-05.md"),
        }
        if stage == "review_checkpoint":
            # Which report re-reports each id: a finding cited in the other report is refused (_record).
            base["review_identity_policy"]["open_finding_ids_by_report"] = {
                half: [r["id"] for r in findings_ledger.open_entries(state, source)]
                for source, half in findings_ledger.CHECKPOINT_HALVES.items()
            }
    if stage == "builder":
        base.update(
            affected_paths=state.get("affected_paths", []), actionable_findings=state.get("unresolved_findings", [])
        )
        changed_code = (state.get("regression_proof") or {}).get("changed_code_evidence")
        if changed_code and changed_code.get("status") != "PASS":
            try:
                from . import autocode_changed_code_rework as changed_code_rework
            except ImportError:
                import autocode_changed_code_rework as changed_code_rework
            base["changed_code_evidence"] = changed_code_rework.builder_evidence(changed_code)
            guidance = changed_code_rework.guidance(state, current["revision"])
            if guidance:
                base["changed_code_investigation"] = guidance
        try:
            from . import autocode_proof_investigation as proof_investigation
        except ImportError:
            import autocode_proof_investigation as proof_investigation
        if proof_guidance := proof_investigation.guidance(state, current["revision"]):
            base["proof_investigation"] = proof_guidance
        repair = state.get("repair_plan") or {}
        if any(
            task.get("id") == cast(dict, state.get("current_task", {})).get("id") for task in repair.get("tasks", [])
        ):
            base["repair_plan"] = repair
    elif stage in ("tester", "review_checkpoint"):
        impl = state.get("implementation", {})
        base.update(
            implementation=impl,
            actual_changes=state.get("changed_files", []),
            source_snapshot=state.get("source_snapshot"),
            diff_ref=state.get("diff_ref"),
        )
        if stage == "review_checkpoint":
            base.update(validation=state.get("validation"), unresolved_findings=state.get("unresolved_findings", []))
    else:
        impl = state.get("implementation", {})
        validation = state.get("validation", {})
        base.update(
            implementation=impl, validation=validation, unresolved_findings=state.get("unresolved_findings", [])
        )
    if stage in ("tester", "review_checkpoint", "review_completion"):
        if stage in ("review_checkpoint", "review_completion"):
            prior_review = completion_continuity.prior_review_context(state)
            if prior_review:
                base["prior_completion_review"] = prior_review
        # A person's report that the code departs from the approved plan: an allegation to check (#3045).
        reported = implementation_discrepancy.context(state, stage)
        if reported:
            base["implementation_discrepancies"] = reported
        attached_source = review_source.context(state, current)
        if attached_source:
            base["review_source"] = attached_source
        try:
            from . import autocode_regression as regression
        except ImportError:
            import autocode_regression as regression
        proof = regression.handoff(state)
        if proof:
            base["regression_proof"] = proof
            if stage in ("tester", "review_checkpoint"):
                citation = changed_code_review.proof_reference(
                    state.get("regression_proof") or {}, (state.get("regression_proof") or {}).get("source_revision")
                )
                if citation:
                    base["changed_code_citation_context"] = citation
            proof_note = regression.PROMPT_NOTES["passed" if proof["verdict"] == "PASS" else "open"][
                "validator" if stage == "tester" else "owner"
            ] + regression.mutation_note(proof)
        else:
            proof_note = ""
    else:
        proof_note = ""
    import sys

    try:
        from . import autocode_output_policy as output_policy
    except ImportError:
        import autocode_output_policy as output_policy
    legacy = prompt_layout.is_legacy_layout(state)
    use_baseline = _uses_baseline_comparator(state, legacy=legacy)
    base["output_transport"] = output_policy.context(state.get("settings") or {})
    base["capture_command"] = tool_handoff.capture_command(output_policy.mode(state.get("settings") or {}))
    if use_baseline:
        base["baseline_compare_command"] = shlex.join(
            [sys.executable, str(Path(__file__).with_name("autocode.py")), "compare-baseline"]
        )
    if legacy:
        instruction = support.STABLE.get(stage, "") + proof_note
    else:
        instruction = support.STABLE.get(stage, "")
        if proof_note:
            base["regression_proof_note"] = proof_note
    if stage in ("requirements_gather", "requirements"):
        instruction += prompts.get("fragments/autoplanner/project-memory.md")
    if manifest_context:
        instruction += (
            design_manifest.INSTRUCTION_SCOPED_BASE
            if state["settings"].get("design_manifest", {}).get("scope_admission")
            else design_manifest.INSTRUCTION
        )
    if capture_context:
        instruction += visual.INSTRUCTION
        base["visual_capture_command"] = shlex.join(
            [sys.executable, str(Path(__file__).with_name("autocode.py")), "visual-capture"]
        )
    if stage in ("builder", "tester", "review_completion", "review_checkpoint"):
        try:
            from . import autocode_progressive_state as progressive_state
            from . import autocode_verification_plan as verification_plan
        except ImportError:
            import autocode_progressive_state as progressive_state
            import autocode_verification_plan as verification_plan
        progressive = progressive_state.context(state)
        base["verification_obligations"] = verification_plan.obligations(state, progressive_context=progressive)
        run_root = Path(state_path).parent
        if roles.job_for_stage(stage, state) == "tester":
            batch = ready_capture_batch.context(
                base["capture_command"],
                base["verification_obligations"]["required_commands"],
                run_root / "evidence",
            )
            if batch:
                withheld = ready_capture_batch.withheld_context(
                    base["capture_command"],
                    base["verification_obligations"]["required_commands"],
                    run_root / "evidence",
                    state=state,
                    run_dir=run_root,
                    stage=stage,
                    source_revision=current["revision"],
                )
                if withheld:
                    base["ready_capture_batch_withheld"] = withheld
                else:
                    base["ready_capture_batch"] = batch
        elif stage == "builder":
            batch = ready_capture_batch.builder_context(
                state, base["capture_command"], base["builder_artifact_policy"]["evidence_directory"]
            )
            if batch:
                withheld = ready_capture_batch.withheld_context(
                    base["capture_command"],
                    (state.get("current_task") or {}).get("validation_plan"),
                    base["builder_artifact_policy"]["evidence_directory"],
                    state=state,
                    run_dir=run_root,
                    stage=stage,
                    source_revision=current["revision"],
                )
                if withheld:
                    base["ready_capture_batch_withheld"] = withheld
                else:
                    base["ready_capture_batch"] = batch
        instruction += prompts.get("fragments/stage-context/context-packet-03.md")
        if progressive:
            base["progressive_verification"] = {
                **progressive,
                "required_commands": verification_plan.approved_commands(state, progressive_context=progressive),
            }
            instruction += prompts.get("fragments/stage-context/context-packet-06.md")
    if figma_file:
        try:
            from . import autocode_figma as figma
        except ImportError:
            import autocode_figma as figma
        instruction += figma.instructions(state["settings"], stage=stage, current_task=state.get("current_task"))
    # Per-run citation material rides after the static policy, not inside the
    # instruction, so discovery prompts share the longest static prefix (#2136).
    citation_rule = ""
    if state.get("version", 2) >= 3:
        try:
            from . import autocode_goals as goals
        except ImportError:
            import autocode_goals as goals
        base.update(
            goal_contract=state.get("goal_contract"),
            saved_answers=state.get("answers", {}),
            brief_feedback=state.get("brief_feedback", []),
            pending_questions=state.get("pending_questions", []),
            user_request=state.get("user_request"),
            agent_request=state.get("agent_request"),
            permission_reuse_context=state.get("permission_reuse_context"),
            human_reviews=state.get("human_reviews", {}),
            deferred_backlog=state.get("deferred_backlog", []),
            preserved_checkpoint=state.get("pre_goal_checkpoint"),
        )
        if stage not in ("requirements_gather", "requirements", "draft_plan") and (
            requirements := ((state.get("requirements_handoff") or {}).get("report") or {}).get("requirements")
        ):
            base["requirements"] = [{"id": row["id"], "text": row["text"]} for row in requirements]
        base["milestone_status"] = goals.milestone_status(state, current)
        base["prior_validation_reports"] = [
            {k: entry["validation"].get(k) for k in ("output", "source_revision", "contract_revision", "verdict")}
            for entry in state.get("validation_archive", [])
        ]
        execution_instruction = goals.EXECUTION_PROMPT + execution_prompt.criteria_instruction(response_schema)
        instruction = (
            goals.DISCOVERY_PROMPT + goals.JOB_TYPE_POLICY + goals.DECISION_PROVENANCE
            if stage == "draft_plan"
            else instruction + execution_instruction
        )
        if stage == "draft_plan":
            # A non-joint run has no Plan Reviewer; the discovery draft's criteria
            # still cite the run's human sources verbatim (#595).
            try:
                from . import autocode_brief_obligations as brief_obligations
                from . import autocode_source_trace as source_trace
            except ImportError:
                import autocode_brief_obligations as brief_obligations
                import autocode_source_trace as source_trace
            records = brief_obligations.sources(state)
            if records:
                base["source_inventory"] = [
                    {"id": row["id"], "kind": row["kind"], "text": row["text"]}
                    for row in source_trace.quotable(records)
                ]
                # Full brief once in source_inventory; do not also paste it under task (#1337).
                base["task"] = brief_obligations.handoff_task(base["task"], base["source_inventory"])
                citation_rule = source_trace.rule(records)
        if stage in ("plan_task", "review_completion"):
            instruction += support.REVIEW_DECISIONS
    if base.get("project_notes"):
        instruction += project_notes.RULE
    if base.get("living_context"):
        instruction += living_context.STAGE_RULE
    # No previous transcripts or history array is forwarded; exact goals are never truncated.
    contract_milestones = ((state.get("goal_contract") or {}).get("body") or {}).get("milestones")
    single_trivial_milestone = (
        not legacy
        and not checkpoints.enabled(state)
        and not workflow.enabled(state)
        and isinstance(contract_milestones, list)
        and len(contract_milestones) == 1
    )
    milestone_policy = "" if single_trivial_milestone else support.MILESTONE_POLICY
    if checkpoints.enabled(state):
        base["milestone_checkpoint"] = checkpoints.summary(state)
        base["milestone_checkpoint"]["current_evidence_ready"] = checkpoints.evidence_ready(state, current)
        base["current_milestone"] = checkpoints.scope(state)
        milestone_policy += checkpoints.POLICY
        if stage != "builder":
            milestone_policy += checkpoints.ADVANCEMENT_POLICY
        if cast(dict, state.get("current_task", {})).get("milestone_ids"):
            milestone_policy += prompts.get("fragments/stage-context/context-packet-07.md")
        elif stage == "tester":
            milestone_policy += prompts.get("fragments/stage-context/context-packet-10.md")
        checkpoint = base["milestone_checkpoint"]
        pending_replan = replan.constraint(checkpoint["current"], checkpoint["limits"])
        if pending_replan and stage in ("plan_task", "review_completion"):
            # State the gate the decision must pass, and drop the general rule it refuses (#459).
            instruction = instruction.replace(
                replan.GENERAL_VALIDATE_RULE, replan.validate_rule(checkpoint["current"], checkpoint["limits"])
            )
            milestone_policy += pending_replan
    workflow.stage_guard(state, stage)
    if workflow.enabled(state) and workflow.requires_approved_plan(state, stage):
        base["workflow"] = state["settings"]["workflow"]
        base["targeted_consultation"] = state.get("targeted_consultation")
        milestone_policy = workflow.POLICY
        if stage == "review_checkpoint":
            instruction = workflow.CHECKPOINT + execution_instruction
        elif stage == "tester":
            instruction += prompts.get("fragments/stage-context/context-packet-11.md")
        if workflow.final_only(state):
            milestone_policy = workflow.FINAL_POLICY
            base["final_audit_request"] = state.get("final_audit_request")
            base["consultation_reports"] = state.get("consultation_reports", [])[-1:]
            if stage == "review_checkpoint":
                instruction += workflow.FINAL_CHECKPOINT
    if base.get("outer_agent_context"):
        instruction += agent_context.RULE if stage in agent_context.PLANNING_STAGES else agent_context.EXECUTION_RULE
    if stage == "builder":
        instruction += support.SIMPLICITY
    elif stage in ("review_completion", "review_checkpoint"):
        instruction += support.BLOAT_CHECKS
    try:
        from . import autocode_context
    except ImportError:
        import autocode_context
    full_data_bytes = len(json.dumps(base, indent=2).encode())
    base, externalized, budgeted_fields = autocode_context.compact_with_metrics(base, state_path, stage=stage)
    baseline_rule = support.BASELINE_POLICY if use_baseline else ""
    if legacy:
        prompt = (
            instruction
            + milestone_policy
            + citation_rule
            + support.COMMON
            + baseline_rule
            + "\nCURRENT HANDOFF DATA\n"
            + json.dumps(base)
        )
    else:
        static_prefix = instruction + milestone_policy + citation_rule + support.COMMON + baseline_rule
        prompt = prompt_layout.build_stage_prompt(static_prefix, base, legacy=False)
    return prompt, {
        **prompt_layout.refresh_metrics(prompt),
        "estimate_method": prompts.get("fragments/stage-context/context-packet-09.md"),
        "soft_budget_tokens": state["settings"].get("context_soft_tokens", 10000),
        "externalized_fields": externalized,
        "budgeted_fields": budgeted_fields,
        "handoff_bytes_saved": full_data_bytes - len(json.dumps(base).encode()),
    }
