"""The build loop of one autocode invocation: the checks before each stage, launching the stage,
and what happens after it, driven by the orchestrator. The checkout lock is taken before the first
stage that needs the checkout to itself (every stage but Requirements, autocode_checkout_lock.needed_by).

run() returns the exit code when the loop stops, or None when it runs to the end. Like
autocode_run_actions, it is given the runner module and calls the runner's own functions as runner.X
(run_role, write_json, consume_interventions, ...), so tests that patch the runner still reach it and
runner.opencode is the provider selected for this invocation. It never imports autocode.
"""

from __future__ import annotations

import sys
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_tests as acceptance_tests
    from . import autocode_acceptance_verification_retry as acceptance_retry
    from . import autocode_agent_context as agent_context
    from . import autocode_approval_provenance as approval_provenance
    from . import autocode_budget_state as budget_state
    from . import autocode_build_worktree as build_worktree
    from . import autocode_checkout_lock as checkout_lock
    from . import autocode_classification_recovery as classification_recovery
    from . import autocode_climb_cap as climb_cap
    from . import autocode_completion_result as completion_result
    from . import autocode_contract_identity as contract
    from . import autocode_controller_isolation as controller_isolation
    from . import autocode_cost as cost
    from . import autocode_dispatch as dispatch
    from . import autocode_early_baseline as early_baseline
    from . import autocode_efficiency as efficiency
    from . import autocode_goal_lifecycle as lifecycle
    from . import autocode_interventions as interventions
    from . import autocode_launch_inputs as launch_inputs
    from . import autocode_milestones as milestones
    from . import autocode_model_preflight as model_preflight
    from . import autocode_no_progress_recovery as no_progress_recovery
    from . import autocode_planning as planning
    from . import autocode_planning_calls as planning_calls
    from . import autocode_progressive_state as progressive
    from . import autocode_recovery_dispatch as recovery_dispatch
    from . import autocode_regression as regression
    from . import autocode_resolve_repair_job as resolve_repair_job
    from . import autocode_resolver_runtime as resolver_runtime
    from . import autocode_route_recovery as route_recovery
    from . import autocode_run_spend as run_spend
    from . import autocode_runner_readiness as runner_readiness
    from . import autocode_setup_check_retry as setup_check_retry
    from . import autocode_skip_requirements as skip_requirements
    from . import autocode_stage_gate as stage_gate
    from . import autocode_storage_budget as storage_budget
    from . import autocode_support as support
    from . import autocode_tool_admission as tool_admission
    from . import autocode_tool_update as tool_update
    from . import autocode_transport_difference as transport_difference
    from . import autocode_transport_relocation as transport_relocation
    from . import autocode_workflow as workflow
    from . import autopilot
    from .units import common
except ImportError:
    import autocode_acceptance_tests as acceptance_tests
    import autocode_acceptance_verification_retry as acceptance_retry
    import autocode_agent_context as agent_context
    import autocode_approval_provenance as approval_provenance
    import autocode_budget_state as budget_state
    import autocode_build_worktree as build_worktree
    import autocode_checkout_lock as checkout_lock
    import autocode_classification_recovery as classification_recovery
    import autocode_climb_cap as climb_cap
    import autocode_completion_result as completion_result
    import autocode_contract_identity as contract
    import autocode_controller_isolation as controller_isolation
    import autocode_cost as cost
    import autocode_dispatch as dispatch
    import autocode_early_baseline as early_baseline
    import autocode_efficiency as efficiency
    import autocode_goal_lifecycle as lifecycle
    import autocode_interventions as interventions
    import autocode_launch_inputs as launch_inputs
    import autocode_milestones as milestones
    import autocode_model_preflight as model_preflight
    import autocode_no_progress_recovery as no_progress_recovery
    import autocode_planning as planning
    import autocode_planning_calls as planning_calls
    import autocode_progressive_state as progressive
    import autocode_recovery_dispatch as recovery_dispatch
    import autocode_regression as regression
    import autocode_resolve_repair_job as resolve_repair_job
    import autocode_resolver_runtime as resolver_runtime
    import autocode_route_recovery as route_recovery
    import autocode_run_spend as run_spend
    import autocode_runner_readiness as runner_readiness
    import autocode_setup_check_retry as setup_check_retry
    import autocode_skip_requirements as skip_requirements
    import autocode_stage_gate as stage_gate
    import autocode_storage_budget as storage_budget
    import autocode_support as support
    import autocode_tool_admission as tool_admission
    import autocode_tool_update as tool_update
    import autocode_transport_difference as transport_difference
    import autocode_transport_relocation as transport_relocation
    import autocode_workflow as workflow
    import autopilot
    from units import common


def iteration_limit_reached(iteration, ceiling):
    """None is explicitly unlimited; zero retains the existing zero-budget meaning."""
    if ceiling is None:
        return False
    if type(ceiling) is not int or ceiling < 0:
        raise ValueError("iteration_ceiling must be a nonnegative integer or null (unlimited)")
    return iteration > ceiling


def record_resume(runner, args, state: RunState, state_path) -> None:
    """Save who resumed the run out of the pause it was found in (run_setup.resumed_pause) (#722).

    The loop calls it just before it launches work (a stage, a parallel batch, a report repair),
    once every check that could hold the run at its pause has passed. A pause the loop re-raises
    before that, such as a kept ``pause-requested`` file, changed transport settings, a held
    Builder failure or a climb projected past a budget (climb_cap.guard, #611), kept the run where
    it was and records nothing. Once per invocation.
    """
    pause = getattr(args, "_resumed_pause", None)
    if not pause:
        return
    args._resumed_pause = None
    called = approval_provenance.invocation(
        sys.argv[1:],
        claimed_as=getattr(args, "claimed_as", None),
        word="resume" if getattr(args, "_resume_command", False) else None,
    )
    if approval_provenance.acknowledge(state, pause, called, at=runner.now()):
        runner.write_json(state_path, state)


def run(runner, args, state: RunState, state_path, run_dir, workspace, *, checkout_owned=False):
    """Drive the run's stages until it stops; return the exit code, or None if the loop ends normally."""
    storage_checked = False
    tools_checked = False
    args._ready_message_boundary = False
    local_requirements = getattr(args, "_local_requirements_only", False)

    def guard_local(current, stage=None):
        if not local_requirements:
            return
        try:
            controller_isolation.require_local_requirements(Path(workspace), current, stage=stage)
        except ValueError as error:
            raise support.Paused("PAUSED_LOCAL_REQUIREMENTS_BUILD", str(error)) from error

    def check_tools(current):
        nonlocal tools_checked
        # Native ownership constructs and checks its agent in its own isolated
        # configuration. Ordinary metadata cannot certify or replace that owner.
        # A saved report repair has no tools; admit ordinary stages after it clears.
        if (
            local_requirements
            or tools_checked
            or current.get("pending_report_repair")
            or getattr(runner, "native_calls", None) is not None
        ):
            return
        setup_check_retry.patiently(
            lambda: tool_admission.selected_tools(getattr(runner, "opencode", None), current, workspace, run_dir),
            current,
            run_dir,
            persist=lambda: runner.write_json(state_path, current),
            where="tool_admission",
        )
        tools_checked = True

    def check_storage(current):
        nonlocal storage_checked
        if local_requirements or storage_checked or storage_budget.conversation_only(current):
            return True
        budget = storage_budget.projection(workspace)
        reason = storage_budget.refusal(budget)
        if reason:
            print(f"Cannot start: {reason}", file=sys.stderr)
            return False
        note = storage_budget.warning(budget)
        if note:
            print(f"warning: {note}", file=sys.stderr)
        storage_checked = True
        return True

    def consume_boundary(current):
        try:
            if runner.consume_interventions(current, run_dir, workspace):
                print(f"{current['status']}: {current['stop_reason']}")
                args._ready_message_boundary = current.get("status") == "RUNNING" and not any(
                    current.get(key) for key in ("active_stage", "active_runner_check")
                )
                raise runner.orchestrator.LoopExit(2)
        except interventions.InterventionError as error:
            raise support.Paused("PAUSED_INTERVENTION_ACK", str(error)) from error

    def check_limits(current):
        limits = current["settings"]["limits"]
        runner.timeout_recovery_guard(current)
        if runner.iteration_limit_reached(
            current["iteration"], limits["iteration_ceiling"]
        ) and not runner.recover_default_budget(current, run_dir, workspace, "iteration_ceiling"):
            raise support.Paused("PAUSED_ITERATION_LIMIT", "Saved iteration ceiling reached")
        if (
            limits["max_seconds"]
            and budget_state.active_seconds(current) >= limits["max_seconds"]
            and not runner.recover_default_budget(current, run_dir, workspace, "max_seconds")
        ):
            raise support.Paused("PAUSED_TIME_LIMIT", "Saved active-time limit reached at stage boundary")
        # The money cap (#721) is the person's: never extended automatically, checked before any launch.
        if reached := run_spend.exceeded(current):
            raise support.Paused(
                "PAUSED_COST_LIMIT",
                f"Spend so far {cost.usd(reached[0])} reached the {cost.usd(reached[1])} cost cap at stage boundary",
            )
        # So is the cap on planning's model calls (owner decision 2026-11-12), checked before a planning call.
        if calls := planning_calls.reached(current):
            raise support.Paused(planning_calls.STATUS, planning_calls.stop_reason(*calls))

    def check_models(current):
        """The model access check; a quota stop moves its roles to another signed-in tool and checks again."""
        while True:
            try:
                return model_preflight.check(
                    runner,
                    current,
                    run_dir,
                    workspace,
                    checkpoint=lambda: runner.write_json(state_path, current),
                    before_probe=before_probe,
                    selection=(current.get("settings") or {}).get("route_selection"),
                )
            except support.Paused as error:
                if not route_recovery.recover(runner, current, run_dir, workspace, error):
                    raise

    def before_probe():
        consume_boundary(state)
        if (run_dir / "pause-requested").exists():
            raise support.Paused("PAUSED_REQUESTED", "Pause requested; previous model access probe saved")
        if reason := storage_budget.dispatch_refusal(workspace, run_dir):
            raise support.Paused("PAUSED_TASK_PREFLIGHT", reason)

    def after_code_stage(current, stage, _record):
        if current.get("status") in ("PAUSED_MILESTONE_BUDGET", "PAUSED_MILESTONE_TIME_LIMIT"):
            autopilot.decision_routes.resume_extended_continue(runner, current, run_dir, workspace)
        print(
            f"{stage}: saved; next={current['next_stage']}; status={current['status']}",
            flush=True,
        )
        autopilot.publish_handoffs(current, run_dir)
        if milestones.enabled(current):
            print(milestones.status_line(current), flush=True)
        consume_boundary(current)
        resolver_runtime.boundary(runner, current, run_dir, workspace)
        if skip_requirements.settle(runner, current, run_dir, native=getattr(runner, "native_calls", None)):
            runner.write_json(state_path, current)  # an unattended worker's defaults or approval (#1731)
        if args.chat and current["status"] in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL"):
            if not runner.chat_checkpoint(current, run_dir):
                runner.write_json(state_path, current)
                raise runner.orchestrator.LoopExit(2)
            runner.write_json(state_path, current)
        if args.pause_after_stage and current["status"] == "RUNNING":
            raise support.Paused("PAUSED_REQUESTED", "--pause-after-stage checkpoint reached")

    def drain_spine(current) -> bool:
        previous_stage = current.get("next_stage")
        last_record = next(
            (
                row
                for row in reversed(current.get("stages") or [])
                if isinstance(row, dict) and not row.get("runner_owned") and not row.get("rejected")
            ),
            None,
        )
        origin = str((last_record or {}).get("stage") or previous_stage or "")
        if not stage_gate.drain(
            current,
            record=last_record,
            queue_approval=lambda s, rec: lifecycle.queue_goal_approval(s, rec, origin=origin),
            review_stage=workflow.review_stage,
        ):
            return False
        autopilot.publish_handoffs(current, run_dir)
        runner.write_json(state_path, current)
        if current.get("status") != "RUNNING":
            after_code_stage(current, str(previous_stage or "stage_gate"), None)
        return True

    guard_local(state)
    try:
        drained = drain_spine(state)
    except runner.orchestrator.LoopExit as stopped:
        return stopped.code
    if drained and state.get("status") != "RUNNING":
        return None
    if local_requirements:
        consume_boundary(state)
        if (run_dir / "pause-requested").exists():
            raise support.Paused("PAUSED_REQUESTED", "Pause requested; previous stage saved")
        check_limits(state)
    else:
        try:
            check_tools(state)
            check_models(state)
        except runner.orchestrator.LoopExit as stopped:
            return stopped.code

    def before_code_stage(current):
        guard_local(current)
        if local_requirements:
            consume_boundary(current)
            if (run_dir / "pause-requested").exists():
                raise support.Paused("PAUSED_REQUESTED", "Pause requested; previous stage saved")
            check_limits(current)
            if current.get("pending_report_repair"):
                record_resume(runner, args, current, state_path)
                try:
                    runner.execute_report_repair(current, run_dir, workspace)
                except runner.ReportRepairQueued:
                    return runner.orchestrator.SKIP
                after_code_stage(current, current.get("next_stage", "report_repair"), None)
                return runner.orchestrator.SKIP
            return
        check_tools(current)
        if not check_storage(current):
            raise runner.orchestrator.LoopExit(2)
        if current.get("next_stage") in model_preflight.DEFERRED_STAGES:  # a deferred role's access, first (#1744)
            check_models(current)
        native = getattr(runner, "native_calls", None)
        if native is not None:
            native.guard(current)
        consume_boundary(current)
        regression.before_review(current, None, workspace, run_dir)
        try:
            launch_inputs.guard(current, workspace, run_dir)
        except ValueError as error:
            raise support.Paused("PAUSED_STALE_VALIDATION", str(error)) from error
        if args.unit and autopilot.pending_unit(current) != args.unit:
            autopilot.publish_handoffs(current, run_dir)
            runner.write_json(state_path, current)
            print(f"{args.unit}: handoff ready; next unit={autopilot.pending_unit(current)}", flush=True)
            raise runner.orchestrator.LoopExit(0)
        if milestones.apply_queued_activation(current, run_dir):
            print(
                "Milestone checkpoints enabled at a safe boundary; continuing with independent validation.", flush=True
            )
        original = (current.get("pending_report_repair") or {}).get("original") or {}
        workflow.stage_guard(current, original.get("stage") or current.get("next_stage"))
        # spec-first: the Tester writes the tests before the Builder, for a parallel batch's whole wave (#1200)
        acceptance_tests.route(current, wave=lambda: dispatch.select(current))
        if current.get("next_stage") in ("builder", "tester", "orchestrator", "completion"):
            dispatch.enforce_cross_model_verification(current)
        repairing_before_upgrade = (
            args.resume_paused and current.get("pending_report_repair") and milestones.owns_pause(run_dir)
        )
        if (run_dir / "pause-requested").exists() and not repairing_before_upgrade:
            raise support.Paused("PAUSED_REQUESTED", "Pause requested; previous stage saved")
        check_limits(current)
        classifying = (
            current.get("next_stage") == "investigate_stuck"
            and (current.get("stuck_investigation") or {}).get("mode") == "builder_failure"
        )
        if (
            not repairing_before_upgrade
            and not classifying
            and (not milestones.enabled(current) or current.get("next_stage") in ("builder", "orchestrator"))
            and current["settings"]["limits"]["no_progress_batches"]
            and current.get("no_progress_batches", 0) >= current["settings"]["limits"]["no_progress_batches"]
        ):
            wave = dispatch.select(current) if current.get("next_stage") == "orchestrator" else None
            if not (
                getattr(runner, "native_calls", None) is None
                and no_progress_recovery.recover(runner, current, run_dir, workspace, wave=wave)
            ):
                raise support.Paused("PAUSED_NO_PROGRESS", "Repeated unchanged implementation batches require review")
        # Do not silently change auth/provider when local config changes.
        engine = current["settings"].get("engine")
        using_opencode = engine == "opencode"
        if engine not in (None, "codex", "opencode"):
            raise support.Paused(
                "PAUSED_TRANSPORT_CHANGED",
                f"Saved engine {engine!r} is not bundled in "
                "this checkout; resume it from a checkout that has it, or start a new run "
                "with --provider and a user-level provider config",
            )
        if current["settings"].get("replay_recording"):
            try:
                from . import autocode_replay_transport as replay_transport
            except ImportError:
                import autocode_replay_transport as replay_transport
            replay_transport.selected(current["settings"])
        else:
            if planning.enabled(current):
                runner.check_joint_transports(current, workspace)
            if using_opencode:
                current_settings = runner.opencode.local_settings(workspace)
                drifted = runner.opencode.transport_drift(
                    current_settings, current["settings"]["transport_identity"]
                ) and not tool_update.adopt(
                    current["settings"], current["settings"]["transport_identity"], current_settings, binding="opencode"
                )
            else:
                current_settings = support.local_settings()
                drifted = support.transport_drift(
                    current_settings, current["settings"]["transport_identity"], current["settings"]["roles"]
                )
            if drifted:
                raise support.Paused(
                    "PAUSED_TRANSPORT_CHANGED",
                    transport_difference.reason(
                        "Local model/auth/provider settings differ from checkpoint",
                        current_settings,
                        current["settings"]["transport_identity"],
                    ),
                )
            if using_opencode:
                transport_relocation.follow(current, workspace, current_settings, at=runner.now())
            if using_opencode and transport_relocation.expands(
                current_settings, current["settings"]["transport_identity"]
            ):
                current.setdefault("configuration_changes", []).append(
                    {
                        "at": runner.now(),
                        "reason": "Expanded OpenCode configuration identity; all previously recorded inputs match",
                    }
                )
                current["settings"]["transport_identity"] = current_settings
        if current.get("pending_report_repair"):
            # The bounded same-model repairs run first; the Resolver takes a report only once they are
            # spent (PAUSED_REPORT_REPAIR_LIMIT below), in place of that pause.
            record_resume(runner, args, current, state_path)
            try:
                runner.execute_report_repair(current, run_dir, workspace)
            except runner.ReportRepairQueued:
                return runner.orchestrator.SKIP
            except support.Paused as error:
                if (
                    getattr(runner, "native_calls", None) is None
                    and error.status == "PAUSED_REPORT_REPAIR_LIMIT"
                    and resolve_repair_job.queue_from_pending(current, run_dir, force=True)
                ):
                    runner.write_json(state_path, current)
                    return runner.orchestrator.SKIP
                if getattr(runner, "native_calls", None) is None and recovery_dispatch.recover(
                    runner, current, run_dir, workspace, error
                ):
                    return runner.orchestrator.SKIP
                raise
            # Repair completed and applied the result. Run the after
            # callback so chat_checkpoint and pipeline advancement fire.
            after_code_stage(current, current.get("next_stage", "report_repair"), None)
            return runner.orchestrator.SKIP

    def dispatch_code_stage(current, stage):
        guard_local(current, stage)
        native = getattr(runner, "native_calls", None)
        if native is not None:
            native.guard(current, stage)
        progressive.guard_dispatch(current, stage)
        autopilot.builder_failure.dispatch_guard(current, stage, workspace)
        # Admission parity with autopilot.dispatch_unit: a paused Builder
        # retry lane blocks the serial writer launch here as well.
        if native is None and not current.get("pending_report_repair"):
            # The isolated runner the proof uses, once per run before the first Builder (#4238).
            runner_readiness.check(current, workspace, run_dir, stage, runner.write_json)
        if stage in ("plan_task", "builder"):
            if stage == "builder":
                autopilot.builder_policy.guard(current)
            early_baseline.maybe_start(
                current, workspace, run_dir, persist=lambda: runner.write_json(state_path, current)
            )
        try:
            if native is not None:
                native.dispatch_guard(current, stage, milestones.dispatch_guard)
            else:
                milestones.dispatch_guard(current, stage)
        except support.Paused as error:
            if getattr(runner, "native_calls", None) is not None:
                raise  # No automatic authority, allowance or report repair in Scope 3.
            if error.status not in ("PAUSED_MILESTONE_BUDGET", "PAUSED_MILESTONE_TIME_LIMIT") or not (
                runner.recover_default_budget(current, run_dir, workspace, "milestone_max_seconds")
            ):
                raise
            milestones.dispatch_guard(current, stage)
        workflow.dispatch_guard(current, stage, workspace)
        autopilot.admit_validation(runner, current, stage, workspace, run_dir)
        if planning.is_planning(current, stage) and not runner.recover_default_budget(
            current, run_dir, workspace, "planning_review_call_limit"
        ):
            resolver_runtime.operational_boundary(runner, current, run_dir, workspace)
        try:
            replanned = completion_result.before_review(current, stage, workspace, run_dir)
        except support.Paused as error:
            if interventions.pending_admission_pause(error.status, str(error)) and not current.get("active_stage"):
                consume_boundary(current)
            raise
        if replanned is True:  # back to plan review, or first to the study: launch nothing, restart from saved state
            runner.write_json(state_path, current)
            return runner.orchestrator.SKIP
        try:
            launch_inputs.guard(current, workspace, run_dir)
        except ValueError as error:
            raise support.Paused("PAUSED_STALE_VALIDATION", str(error)) from error
        if autopilot.revalidate_resolver(runner, current, stage, workspace, run_dir):
            return runner.orchestrator.SKIP
        if stage == "orchestrator":
            record_resume(runner, args, current, state_path)  # every check that could hold the pause passed
            return recovery_dispatch.dispatch_orchestrator(
                runner, autopilot.unit_module(stage), current, workspace, run_dir, runner.orchestrator.SKIP
            )
        if (
            stage == acceptance_tests.STAGE
            and (current.get(acceptance_tests.KEY) or {}).get(acceptance_retry.KEY) is not None
        ):
            record_resume(runner, args, current, state_path)
            result = acceptance_retry.dispatch(
                runner, current, stage, workspace, run_dir, apply=autopilot.unit_module(stage).apply_job
            )
            # Superseding an old report changes no completed stage. Restart at
            # the saved state so the replacement writer runs before boundary
            # callbacks or a pause-after-stage can claim work was completed.
            return runner.orchestrator.SKIP if result is None else result
        if stage in agent_context.ASSISTED_STAGES and agent_context.offer_assistance(
            current, autopilot.builder_policy.key(current), workspace
        ):
            runner.write_json(state_path, current)
            raise runner.orchestrator.LoopExit(2)
        request = autopilot.prepare_request(
            current,
            stage,
            state_path,
            runner.SCHEMA_DIR,
            retry_authorization=getattr(args, "_failure_retry_authorization", None),
        )
        role, route_role = request.role, request.route_role
        route_recovery.sync_before_launch(runner, current, run_dir, workspace, route_role, stage=stage)
        runner.rotate_if_needed(current, route_role, run_dir)
        prompt, metrics = request.prompt, request.metrics
        current["pending_context_metrics"] = metrics
        efficiency.observe_prompt_budget(current, stage=stage, metrics=metrics)
        runner.write_json(state_path, current)
        if current.get("status") != "RUNNING":
            # Saving adjudicated a queued resolver request (published or deferred it): launch nothing.
            return runner.orchestrator.SKIP
        # A role's climb on its effort ladder is checked before it launches (#611): priced against the money cap
        # (PAUSED_COST_LIMIT), then timed against an active-time budget you set (PAUSED_TIME_LIMIT) and, for the
        # Builder, against the milestone budget you set (PAUSED_MILESTONE_BUDGET).
        climb_cap.guard(current, stage, route_role)
        # Only now has every check that could hold the pause passed, the climb's included, as for the Builder's
        # stronger attempt (builder_policy.guard above): a resume the projection keeps paused records nothing.
        record_resume(runner, args, current, state_path)
        schema_value = request.schema
        schema_path = run_dir / "schemas" / f"v3-{stage}.json"
        runner.write_json(schema_path, support.model_output_schema(schema_value))
        try:
            value, record = runner.run_role(
                role=role,
                prompt=prompt,
                sandbox=common.launch_sandbox(stage, request.allow_write),
                workspace=workspace,
                run_dir=run_dir,
                state=current,
                schema=schema_path,
                model=current["settings"]["roles"][route_role]["model"],
                allow_write=request.allow_write,
                dry_run=False,
                retry_authorization=getattr(args, "_failure_retry_authorization", None),
            )
            record["unit"] = autopilot.unit_for(stage)
            runner.account_stage(current, record)
            try:
                runner.commit_stage_result(current, stage, value, record, workspace, run_dir)
            except (ValueError, KeyError, support.Paused) as error:
                runner.reject_completed_stage(current, run_dir, record, error)
        except runner.ReportRepairQueued:
            return runner.orchestrator.SKIP
        except support.Paused as error:
            if interventions.pending_admission_pause(error.status, str(error)) and not current.get("active_stage"):
                # A message or pause accepted after this command's boundary check and before the launch's
                # admission (#3259): nothing launched, so this is still a boundary. Take it here, as the
                # boundary check would have, rather than stopping to ask the person to continue.
                consume_boundary(current)
            if getattr(runner, "native_calls", None) is not None:
                # A collected pre-provider preparation failure grants no retry.
                # Record its failed/blocked outcome before retaining the native hold.
                recovery_dispatch.settle_prelaunch(runner, current, run_dir, workspace, error)
                raise  # Retained native attempts grant no automatic recovery.
            fired = recovery_dispatch.recover(runner, current, run_dir, workspace, error)
            if fired == "capacity":
                recovery = current["recovery_context"]
                inspector = runner.autocode_status.role_name(recovery["next_stage"], current)
                print(
                    f"{stage}: provider capacity recovery {recovery['retry_number']}/"
                    f"{runner.MAX_AUTOMATIC_CAPACITY_RECOVERIES}; partial work archived for {inspector} inspection",
                    flush=True,
                )
                return runner.orchestrator.SKIP
            if fired in ("timeout", "external_directory_denial"):
                if (current.get("recovery_context") or {}).get("timeout_kind") == "stage":
                    runner.recover_default_budget(current, run_dir, workspace, "stage_timeout_seconds")
                print(f"{stage}: non-terminal attempt archived; continuing from recovery checkpoint", flush=True)
                return runner.orchestrator.SKIP
            if fired:
                return runner.orchestrator.SKIP
            raise
        return record

    # A conversation creates no workspace copies. Defer their storage estimate
    # until planning starts, including a transition within this same invocation.
    if not check_storage(state):
        return 2

    checkout = ExitStack()
    holding = [checkout_owned]

    def hold_checkout(current):
        """Take the checkout before the first stage that needs it: one run's agents at a time
        (autocode_checkout_lock). Requirements only reads it, so while another run holds it Requirements
        still runs (checkout_lock.needed_by), and the run waits only when a stage that needs it is next.
        Nor does Requirements take a free checkout: holding it while it talks with the person kept another
        chat in the same folder from planning for minutes (2026-11-11)."""
        if holding[0] or not checkout_lock.needed_by(current):
            return
        checkout.enter_context(checkout_lock.exclusive(workspace, run_dir))
        holding[0] = True
        if (
            "base_commit" in current
            and not current["base_commit"]
            and not any(
                not row.get("runner_owned") and row.get("stage") not in checkout_lock.READS_ONLY
                for row in current.get("stages") or []
            )
        ):
            # Found the checkout busy at launch (autocode_run_setup.launch_base): it starts from here. A
            # Requirements attempt made meanwhile read the checkout and changed nothing in it.
            regression.start(current, workspace, run_dir)
            if "launch_sources" in current and current["launch_sources"].get("base_commit") is None:
                # The launch record vouched for no base. Retake it for this base, under the same lock and
                # before any provider, as an idle launch takes both together; otherwise supply() distrusts
                # it and the proof cannot tell an inert base from behavior to preserve.
                launch_inputs.record(current, workspace, run_dir)
            runner.write_json(state_path, current)

    def before_stage(current):
        guard_local(current)
        if drain_spine(current) and current.get("status") != "RUNNING":
            return runner.orchestrator.SKIP
        if build_worktree.due(current):
            # Requirements talked with the person in their checkout; the plan is made, reviewed and built in
            # a worktree of its own, so this folder is never written to. The run continues there on its next command.
            approved = contract.approved(current)
            target = build_worktree.move(current, workspace, run_dir, runner.write_json)
            done = "Plan approved; building" if approved else "Planning and building"
            print(f"{done} on branch {target['branch']} in {target['workspace']}.", flush=True)
            raise runner.orchestrator.LoopExit(2)
        hold_checkout(current)
        return before_code_stage(current)

    try:
        with checkout:
            runner.orchestrator.drive(
                state,
                dispatch_code_stage,
                before=before_stage,
                persist=lambda current: (
                    autopilot.publish_handoffs(current, run_dir),
                    runner.write_json(state_path, current),
                ),
                after=after_code_stage,
                investigate=not args.unit,
                # Native authority never admits the Investigator: sending a stage pause to it would
                # only spend its identity and bury the original reason under a refusal. A Builder
                # failure request it refuses is still restored to its own pause.
                queue=getattr(runner, "native_calls", None) is None,
            )
    except runner.orchestrator.LoopExit as stopped:
        # The early baseline lives only in this process: stop it at every exit from the loop (#3859).
        early_baseline.reconcile_at_boundary(state, run_dir, persist=lambda *saved: runner.write_json(*saved))
        return stopped.code
    except support.Paused as error:
        early_baseline.reconcile_at_boundary(state, run_dir, persist=runner.write_json)
        wave = dispatch.select(state) if state.get("next_stage") == "orchestrator" else None
        if (
            getattr(runner, "native_calls", None) is None
            and no_progress_recovery.conclude_exhausted(runner, state, run_dir, workspace, error, wave=wave)
        ) or classification_recovery.conclude(state, workspace, at=runner.now()):
            raise support.Paused(state["status"], state["stop_reason"]) from error
        raise
    # A Builder failure held because nothing can classify it any more ends the run here, not on
    # every later resume (autocode_builder_failure.queue holds it without raising). Recording the
    # outcome launches nothing, so it holds under native authority too.
    if classification_recovery.conclude(state, workspace, at=runner.now()):
        runner.write_json(state_path, state)
    return None
