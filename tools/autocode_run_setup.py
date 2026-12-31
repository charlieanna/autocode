"""Setting up the run one autocode invocation acts on.

resolve() turns the command line into a workspace, a run directory and its state: it resumes a saved
run or creates a new one (in its own worktree unless --in-place), and handles the invocations that
end before any lock (--request-milestone-checkpoints, --status, --explain, --dry-run). load_locked() runs under
the run lock: it rereads the saved state, applies this invocation's settings, registers the run,
and migrates older state.

Like autocode_run_actions and autocode_build_loop, both are given the runner module and call the
runner's own functions as runner.X, so tests that patch the runner still reach them, and
runner.opencode is the provider _main_body selected between the two. Neither imports autocode.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import copy
import datetime as dt
import json
import os
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path

try:
    from . import autocode_budget_state as budget_state
    from . import autocode_interaction_timing as interaction_timing
    from . import autocode_operational_block as operational_block
    from . import autocode_planning_calls as planning_calls
    from . import autocode_roles as roles
    from . import autocode_run_spend as run_spend
except ImportError:
    import autocode_budget_state as budget_state
    import autocode_interaction_timing as interaction_timing
    import autocode_operational_block as operational_block
    import autocode_planning_calls as planning_calls
    import autocode_roles as roles
    import autocode_run_spend as run_spend

try:
    from . import autocode_acceptance_retry_exhaustion as acceptance_exhaustion
    from . import autocode_agent_sandbox as agent_sandbox
    from . import autocode_build_worktree as build_worktree
    from . import autocode_checkout_lock as checkout_lock
    from . import autocode_containment_policy as containment_policy
    from . import autocode_controller_isolation as controller_isolation
    from . import autocode_controller_owner as controller_owner
    from . import autocode_design_manifest as design_manifest
    from . import autocode_figma as figma
    from . import autocode_goal_lifecycle as lifecycle
    from . import autocode_goals as goals
    from . import autocode_interventions as interventions
    from . import autocode_job_route as job_route
    from . import autocode_keep_awake as keep_awake
    from . import autocode_launch_inputs as launch_inputs
    from . import autocode_launch_record as launch_record
    from . import autocode_limit_events as limit_events
    from . import autocode_milestones as milestones
    from . import autocode_package_scope as package_scope
    from . import autocode_package_writes as package_writes
    from . import autocode_pause_authority as pause_authority
    from . import autocode_planning as planning
    from . import autocode_planning_artifacts as planning_artifacts
    from . import autocode_process as processes
    from . import autocode_project_memory_lifecycle as project_memory_lifecycle
    from . import autocode_project_notes_lifecycle as project_notes_lifecycle
    from . import autocode_prompts as prompts
    from . import autocode_protected_oracles as protected_oracles
    from . import autocode_pull_request as pull_request
    from . import autocode_quota_route as quota_route
    from . import autocode_recovery_exhaustion as recovery_exhaustion
    from . import autocode_recovery_view as recovery_view
    from . import autocode_registry as registry
    from . import autocode_regression as regression
    from . import autocode_requirements_file as requirements_file
    from . import autocode_requirements_overlap_input as overlap_input
    from . import autocode_resolver_human as resolver_human
    from . import autocode_resolver_recovery as resolver_recovery
    from . import autocode_retired_token_budget as retired_token_budget
    from . import autocode_role_transport as role_transport
    from . import autocode_route_advisory as route_advisory
    from . import autocode_run_destination as run_destination
    from . import autocode_run_finder as run_finder
    from . import autocode_run_status as run_status
    from . import autocode_source_log as source_log
    from . import autocode_status_command as status_command
    from . import autocode_stop as stop
    from . import autocode_support as support
    from . import autocode_task_input as task_input
    from . import autocode_task_preflight as task_preflight
    from . import autocode_test_root as test_roots
    from . import autocode_util as util
    from . import autocode_verification_repair as verification_repair
    from . import autocode_verify as verify
    from . import autocode_worker_binding as worker_binding
    from . import autocode_worker_quota as worker_quota
    from . import autocode_workspaces as task_workspaces
    from . import model_catalogue
except ImportError:
    import autocode_acceptance_retry_exhaustion as acceptance_exhaustion
    import autocode_agent_sandbox as agent_sandbox
    import autocode_build_worktree as build_worktree
    import autocode_checkout_lock as checkout_lock
    import autocode_containment_policy as containment_policy
    import autocode_controller_isolation as controller_isolation
    import autocode_controller_owner as controller_owner
    import autocode_design_manifest as design_manifest
    import autocode_figma as figma
    import autocode_goal_lifecycle as lifecycle
    import autocode_goals as goals
    import autocode_interventions as interventions
    import autocode_job_route as job_route
    import autocode_keep_awake as keep_awake
    import autocode_launch_inputs as launch_inputs
    import autocode_launch_record as launch_record
    import autocode_limit_events as limit_events
    import autocode_milestones as milestones
    import autocode_package_scope as package_scope
    import autocode_package_writes as package_writes
    import autocode_pause_authority as pause_authority
    import autocode_planning as planning
    import autocode_planning_artifacts as planning_artifacts
    import autocode_process as processes
    import autocode_project_memory_lifecycle as project_memory_lifecycle
    import autocode_project_notes_lifecycle as project_notes_lifecycle
    import autocode_prompts as prompts
    import autocode_protected_oracles as protected_oracles
    import autocode_pull_request as pull_request
    import autocode_quota_route as quota_route
    import autocode_recovery_exhaustion as recovery_exhaustion
    import autocode_recovery_view as recovery_view
    import autocode_registry as registry
    import autocode_regression as regression
    import autocode_requirements_file as requirements_file
    import autocode_requirements_overlap_input as overlap_input
    import autocode_resolver_human as resolver_human
    import autocode_resolver_recovery as resolver_recovery
    import autocode_retired_token_budget as retired_token_budget
    import autocode_role_transport as role_transport
    import autocode_route_advisory as route_advisory
    import autocode_run_destination as run_destination
    import autocode_run_finder as run_finder
    import autocode_run_status as run_status
    import autocode_source_log as source_log
    import autocode_status_command as status_command
    import autocode_stop as stop
    import autocode_support as support
    import autocode_task_input as task_input
    import autocode_task_preflight as task_preflight
    import autocode_test_root as test_roots
    import autocode_util as util
    import autocode_verification_repair as verification_repair
    import autocode_verify as verify
    import autocode_worker_binding as worker_binding
    import autocode_worker_quota as worker_quota
    import autocode_workspaces as task_workspaces
    import model_catalogue

try:
    from providers import env_prep
except ImportError:
    from .providers import env_prep

# What this controller consumes from the intervention inbox, recorded at setup. It equals what the
# controller's state writer (autocode_stop.state_writer) stamps on every write, so the view reads the same
# capability from the first saved state of a resumed run as after its first ordinary write (#3869).
CONTROLLER_CAPABILITY = {
    "supported": True,
    "version": interventions.INBOX_VERSION,
    **stop.CONTROLLER_FEATURES,
}

# Recovery actions that answer or act on the published operational request themselves; a settings change
# that comes with one leaves that request for the action to check.
OTHER_RECOVERY = (
    "retry_failed_stage",
    "retry_report",
    "retry_builder",
    "abandon_stage",
    "diagnose_failed_stage",
    "resolver_response",
)  # and --grant-recovery
# Pauses a resume acknowledges when it reasserts a bound that admits the used amount, even one
# already saved: (pause status, settings limit, explicit flag, used counter or a function of state
# giving it, superseded reason).
REASSERTABLE_BOUNDS = (
    (
        "PAUSED_TIME_LIMIT",
        "max_seconds",
        "max_seconds",
        budget_state.active_seconds,
        "Operator explicitly resumed with an available active-time limit",
    ),
    (
        "PAUSED_COST_LIMIT",
        "max_cost_usd",
        "max_cost_usd",
        lambda state: run_spend.known(state)["spent"],
        "Operator explicitly resumed with a cost cap above the spend so far",
    ),
    (
        "PAUSED_NO_PROGRESS",
        "no_progress_batches",
        "no_progress_limit",
        "no_progress_batches",
        "Operator explicitly resumed with a no-progress limit above the retained count",
    ),
    (
        planning_calls.STATUS,
        planning_calls.KEY,
        planning_calls.DEST,
        planning_calls.used,
        "Operator explicitly resumed with a planning-call cap above the calls so far",
    ),
)


def _protected_test_settings(state: RunState, settings, args, workspace, run_dir):
    discovered = None

    def discover_command():
        nonlocal discovered
        framework = verify.detect_framework(
            workspace,
            python=verify.python_for(state.get("project_workspace") or workspace),
            **package_scope.detection(settings),
        )
        discovered = framework.to_dict() if framework else None
        return framework.suite if framework else None

    settings = protected_oracles.reconcile(
        state,
        settings,
        args,
        workspace,
        run_dir,
        is_test_path=verify.is_test_path,
        discover_command=discover_command,
        original_inputs=lambda: launch_inputs.guard(state, workspace, run_dir),
    )
    if not args.run_dir:
        project_memory_lifecycle.capture_suite(state, discovered, settings.get("protected_tests"))
    return settings


def resolve(runner, args, parser):
    """Return (workspace, run_dir, state_path, state), or an exit code when the invocation ends here."""
    if getattr(args, "task_preflight", None):
        try:
            args._task_preflight_input = task_preflight.load(args.task_preflight)
        except (OSError, ValueError) as error:
            parser.error(f"Invalid task preflight: {error}")
    if args.revise_figma_manifest and (
        not args.run_dir
        or not args.expected_design_hash
        or not args.design_change_reason
        or args.status
        or args.explain
        or args.dry_run
    ):
        parser.error(
            "--revise-figma-manifest requires a stopped --run-dir, --expected-design-hash and --design-change-reason"
        )
    scope_path, scope_pin = (
        getattr(args, "figma_approved_scope", None),
        getattr(args, "figma_approved_scope_sha256", None),
    )
    if args.revise_figma_manifest and getattr(args, "figma_manifest", None):
        parser.error("Choose a new-run --figma-manifest or stopped --revise-figma-manifest")
    if bool(scope_path) != bool(scope_pin) or (
        scope_path and not (getattr(args, "figma_manifest", None) or args.revise_figma_manifest)
    ):
        parser.error(
            "--figma-approved-scope and --figma-approved-scope-sha256 require each other and --figma-manifest or stopped --revise-figma-manifest"
        )
    if getattr(args, "figma_manifest", None):
        if args.run_dir:
            parser.error("--figma-manifest is a new-run input; saved references are immutable")
        args._design_manifest_input = design_manifest.load(
            args.figma_manifest, approved_scope=scope_path, approved_scope_sha256=scope_pin
        )
    if args.figma_additional_file and not args.figma_file:
        parser.error("--figma-additional-file requires --figma-file")
    if args.run_dir and args.figma_additional_file:
        parser.error("Native references are fixed for a saved run")
    for reference in args.figma_additional_file:
        figma.design_url(reference)
    if getattr(args, "test_root", None) is not None:
        if args.run_dir:
            parser.error("--test-root is fixed when a run starts")
        try:
            args.test_root = test_roots.normalize(args.test_root)
        except ValueError as error:
            parser.error(str(error))
    if getattr(args, "package", None) is not None:
        if args.run_dir:
            parser.error("--package is fixed when a run starts")
        if getattr(args, "test_root", None) is not None:
            parser.error("--package already selects the suite inside the package; do not add --test-root")
        try:
            args.package = package_scope.normalize(args.package)
        except ValueError as error:
            parser.error(str(error))
    if args.ui_run and args.figma_file:
        parser.error("Choose --ui-run or --figma-file")
    if args.run_dir and (args.ui_run or args.figma_review):
        parser.error("Figma inputs and review policy are fixed for a saved run")
    if args.ui_run:
        handoff = figma.load_handoff(args.ui_run)
        args.figma_file = handoff["figma_file"]
        args.task = (args.task or handoff["task"]) + "\n\nAccepted UI brief:\n" + handoff["brief"]
    if args.figma_file:
        args.figma_file = figma.design_url(args.figma_file)
        if args.engine not in (None, "codex"):
            parser.error("Figma implementation uses --engine codex")
        args.engine = "codex"
    elif args.figma_review and not getattr(args, "figma_manifest", None):
        parser.error("--figma-review requires --figma-file, --figma-manifest or --ui-run")
    workspace = args.workspace.resolve()
    read_only = args.status or args.explain or args.dry_run
    local_requirements = False
    controller_setup = controller_isolation.setup_view(workspace, Path(__file__))
    if (
        not read_only
        and not controller_setup["ready"]
        and args.in_place
        and args.workflow == "discuss"
        and not args.run_dir
    ):
        if not controller_setup["requirements_ready"]:
            parser.error(controller_setup["requirements_detail"])
        if getattr(args, "_native_intent", None) is not None:
            parser.error("Requirements-only discussion cannot acquire native build authority")
        if getattr(args, "package", None) or getattr(args, "worktree_branch", None):
            parser.error("Requirements-only discussion cannot use build packaging or a task worktree")
        if getattr(args, "task_preflight", None):
            parser.error("Requirements-only discussion cannot use task preflight")
        if getattr(args, "allow_uncontained_tools", False):
            parser.error("Requirements-only discussion cannot use uncontained tools")
        local_requirements = True
    args._local_requirements_only = local_requirements
    if local_requirements:
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

    def require_isolated(selected):
        if not read_only:
            try:
                controller_isolation.require_isolated(selected, Path(__file__))
            except ValueError as error:
                parser.error(str(error))

    if args.run_dir:
        run_dir = args.run_dir.resolve()
        if not (run_dir / "state.json").is_file():
            relocated = run_destination.resolve_relocated(workspace, run_dir)
            if relocated is not None:
                workspace, run_dir = relocated
        if not (workspace / ".git").exists():
            parser.error(f"workspace is not a Git repository: {workspace}")
        state_path = run_dir / "state.json"
        if not state_path.is_file() and args.status and (starting := launch_record.read(run_dir)):
            # The person's first message has a client polling this path. Answer it with what the
            # launch is doing instead of a refusal; the answer names no action, so no client can
            # take a second launch of a run that is already launching.
            runner.json_output.launch(workspace, run_dir, starting)
            return 0
        if not state_path.is_file():
            # Not ``[Errno 2] No such file or directory: '.../state.json'``: say what a run directory is.
            what = "is not a directory" if not run_dir.is_dir() else "has no state.json"
            parser.error(
                f"--run-dir {run_dir} {what}. A saved run is PROJECT/.autocode/runs/RUN; "
                "`autocode runs` lists this project's runs with their directories"
            )
        state = runner.read_json(state_path)
        if not local_requirements and controller_isolation.saved_requirements_only(state, allow_task_preflight=True):
            if (
                getattr(args, "task_preflight", None)
                or (state.get("settings") or {}).get("task_preflight")
                or state.get("task_preflight")
            ):
                parser.error("Requirements-only discussion cannot use task preflight")
            if controller_isolation.local_requirements(workspace, state):
                local_requirements = args._local_requirements_only = True
                os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        if (carried := build_worktree.resolve(workspace, run_dir, state)) is not None:
            # Planned here and moved to its own worktree to build: the name a client holds stays its handle.
            workspace, run_dir, state = carried
            state_path = run_dir / "state.json"
        elif build_worktree.moved(state):
            parser.error(build_worktree.gone(workspace, state))  # never build again in the person's checkout
        try:
            lifecycle.require_supported_checkpoint(state)
        except support.Paused as error:
            parser.error(error.args[1] if len(error.args) > 1 else str(error))
        task = state["task"]
        workspace = task_workspaces.resume_workspace(workspace, state)
        if not local_requirements:
            require_isolated(workspace)
    else:
        if not args.task:
            # Reached only when a new-run input (--in-place, --figma-file, ...) turned off finding a saved run.
            parser.error(
                'a task is needed to start a run, for example: autocode "Build a greeting CLI". '
                "To continue a saved run, run autocode without new-run options from its project "
                "or task worktree, or name it with --run-dir"
            )
        task = args.task
        if args.in_place and not local_requirements:
            require_isolated(workspace)
        if getattr(args, "_native_intent", None) is not None and (
            not args.in_place or not (workspace / ".git").exists()
        ):
            parser.error(
                "Native planning requires an existing owned Git checkout with --in-place; automatic provisioning is not qualified"
            )
        if getattr(args, "package", None):
            try:  # a new task worktree starts from HEAD; an in-place run uses the checkout as it is
                package_scope.require(workspace, args.package, committed=not (args.in_place or read_only))
            except ValueError as error:
                parser.error(str(error))
        created = fresh = first = kept = False
        selected = workspace
        if not (workspace / ".git").exists():
            if args.dry_run or args.status or args.explain:
                parser.error(f"workspace is not a Git repository: {workspace}")
            try:
                workspace = task_workspaces.bootstrap(workspace, in_place=True)
            except ValueError as error:
                parser.error(str(error))
            # A folder of the person's code is worked on where it is, starting from the files there
            # (autocode_folder_adoption); any other is a new task project, already private to this
            # task. Neither gets a second hidden worktree, so users can find the generated files.
            kept = workspace == selected and bool(task_workspaces.own_files(workspace))
            args.in_place, args.build_in_worktree, created = True, args.build_in_worktree and not kept, not kept
            print(
                f"{workspace} was not a Git repository, so AutoCode made it one; your files were not added to "
                "it. The task works on the files there."
                if kept
                else f"Created task project: {workspace}",
                flush=True,
            )
        elif not read_only and not local_requirements:
            try:
                first = task_workspaces.first_commit(workspace)
            except ValueError as error:
                parser.error(f"cannot make the first commit in {workspace}: {error}")
            if first:
                # A repository with no commit works where it is, as an empty folder does and as a chat is
                # told before it starts (autocode_worktree_choice.options): a worktree of the empty first
                # commit would hide whatever the person has there.
                held = task_workspaces.own_files(workspace)
                args.in_place, args.build_in_worktree, created = True, False, not held
                print(
                    "This repository had no commit, so AutoCode made an empty first one"
                    + (
                        f"; your files were not added to it. The task works in {workspace} itself, starting from "
                        f"what is there ({len(held)} {'entry' if len(held) == 1 else 'entries'})."
                        if held
                        else f". The task works in {workspace}."
                    ),
                    flush=True,
                )
            elif not getattr(args, "worktree_branch", None) and task_workspaces.only_first_commit(workspace):
                # Nothing is committed here yet: a worktree would start from the empty first commit,
                # without what an earlier task built in the folder or the person keeps there.
                if not args.in_place:
                    print(
                        f"Nothing in {workspace} is committed yet, so the task works in the folder itself.",
                        flush=True,
                    )
                args.in_place, args.build_in_worktree = True, False
        if not args.in_place and not args.dry_run and not args.status and not args.explain:
            repeated = run_finder.same_task(workspace, task)
            if repeated:  # a recalled start command most often means "continue", not "start another" (#2340)
                print(run_finder.repeated_task_note(repeated), file=sys.stderr, flush=True)
            isolated = task_workspaces.create(workspace, task)
            workspace, fresh = Path(isolated["workspace"]), True
            args._fresh_task_worktree = isolated  # removed again if the launch stops before its first save
            print(
                f"Task worktree: {workspace}\nBranch: {isolated['branch']}\nStarting from committed HEAD; the original checkout is unchanged.",
                flush=True,
            )
        if not local_requirements:
            require_isolated(workspace)
        run_dir = (
            workspace
            / ".autocode"
            / "runs"
            / f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{runner.slug(task)}-{uuid.uuid4().hex[:8]}"
        )
        if getattr(args, "new_run_dir", None) is not None:
            try:
                run_dir = run_destination.reserve(
                    workspace,
                    args.new_run_dir,
                    named_from=selected if selected != workspace else None,
                )
            except (OSError, ValueError) as error:
                parser.error(f"Invalid fresh run destination: {error}")
        args._fresh_run_dir = run_dir  # removed again, if still unsaved, when the launch stops before its first save
        # Nothing before the first checkpoint gives a client's --status an answer, which is the silent
        # stretch after a person's first message. A note says what the launch is doing without saving a
        # partial checkpoint, which would pin the worktree discard_unused exists to remove.
        if not read_only:  # --explain, --status and --dry-run answer from the request and touch nothing
            launch_record.write(run_dir, "preparing_run", workspace=workspace)
        state_path = run_dir / "state.json"
        state = {
            "version": 2,
            "target": "code",
            "workspace": str(workspace),
            "created_at": runner.now(),
            # Launch-fixed identity; older runs keep an unknown launch prompt set.
            "prompts_hash": prompts.HASH,
            "iteration": 1,
            "status": "RUNNING",
            "sessions": {},
            "history": [],
            "stages": [],
            "no_progress_batches": 0,
            "next_stage": "plan_task",
            "acceptance_criteria": [],
        }
        try:
            from . import autocode_related_profile as related_profile
        except ImportError:
            import autocode_related_profile as related_profile
        related_profile.install(state, args)
        if created or kept:
            # The selected folder held no repository, so the work happens in a project AutoCode
            # created, or in the folder itself, made a repository. A launch line on stdout never
            # reaches a chat client (#1908).
            state["workspace_bootstrap"] = {
                "selected": str(selected),
                "project": str(workspace),
                **({"first_commit": True} if first else {}),
                **({"kept_files": True} if kept else {}),
            }
        elif (
            not local_requirements
            and getattr(args, "build_in_worktree", False)
            and not (args.dry_run or args.status or args.explain)
        ):
            try:  # Requirements here; planned and built in its own worktree, on --worktree-branch when named
                build_worktree.request(
                    state,
                    workspace,
                    getattr(args, "worktree_branch", None),
                    review_only=bool(getattr(args, "review_only", None)),
                )
            except ValueError as error:
                parser.error(str(error))
        if getattr(args, "review_only", None) and isinstance(task, str):
            task = source_log.linked_issues.resolve_review_refs(workspace, task)
        task_input.assign(state, task)
        source_log.seed(state)
        if getattr(args, "review_only", None) and not args.dry_run:
            source_log.prepare_review_revisions(state)
        project_memory_lifecycle.install(state, getattr(args, "_project_memory_input", None))
        # What earlier runs learned about the repository, frozen for this run (#2943).
        project_notes_lifecycle.install(state, project_notes_lifecycle.load(workspace))
        try:
            from . import autocode_living_context as living_context
        except ImportError:
            import autocode_living_context as living_context
        living_context.install(state, workspace, getattr(args, "system_context", None))
        interaction_timing.begin(state, getattr(args, "_interaction_launched_at", None) or state["created_at"])
        isolated = {} if local_requirements else task_workspaces.metadata(workspace)
        if isolated:
            state.update(project_workspace=isolated["project_workspace"], task_branch=isolated["branch"])
        # The revision a bug fix is proven against (autocode_regression). A project or task worktree
        # created just now is its HEAD; in any other checkout, including an earlier task's worktree,
        # the files it holds uncommitted or untracked at launch are part of it.
        if local_requirements:
            pass
        elif getattr(args, "_native_intent", None) is not None:
            # Its original run and checkout ownership bind the native origin
            # before source-capable baseline preparation in the existing loop.
            state["base_commit"] = None
        elif created or fresh or args.dry_run or args.status or args.explain:
            state["base_commit"] = (isolated or {}).get("base_commit") or regression.head(workspace)
            if created or fresh:  # a package run's launch record: {} in a new project or task worktree
                package_writes.at_launch(state, workspace, getattr(args, "package", None))
        else:
            state["base_commit"] = None  # until launch_base saves it
            launch_base(state, workspace, run_dir, parser, getattr(args, "package", None))
        if args.ui_run:
            state["ui_run"] = str(args.ui_run.resolve())
        if args.legacy_iteration_ceiling is None and args.max_iterations is not None:
            args.legacy_iteration_ceiling = args.max_iterations

    if state["workspace"] != str(workspace):
        parser.error("workspace differs from checkpoint; use the original --workspace")
    if not run_dir.is_relative_to(workspace / ".autocode" / "runs"):
        parser.error("run-dir must belong to this project's .autocode/runs")
    registry.configure_workspace_storage(workspace)
    if args.request_milestone_checkpoints:
        request = milestones.queue_activation(run_dir, args.max_milestone_seconds)
        print(
            json.dumps(
                {
                    "queued": True,
                    "run_dir": str(run_dir),
                    "request": request,
                    "effect": "Pause at the next boundary; next launch applies checkpoints without starting a provider",
                },
                indent=2,
            )
        )
        return 0
    if args.status or args.explain or args.dry_run:
        if getattr(args, "_design_manifest_input", None) and scope_path:
            preview = design_manifest.preview(
                args._design_manifest_input, approved_scope=scope_path, approved_scope_sha256=scope_pin
            )
            status_command.render(runner, state, args, workspace, run_dir, design_input_preview=preview)
        else:
            status_command.render(runner, state, args, workspace, run_dir)
        return 0
    return workspace, run_dir, state_path, state


def launch_base(state: RunState, workspace, run_dir, parser, package=None):
    """Save a new in-place run's base_commit (regression.start), taken while this run holds the
    checkout, with what a package run's checkout holds outside the package that the base cannot.
    Left unset while another run's agents hold it: its unfinished edits are not this run's start,
    so the build loop records the base once this run holds the checkout."""
    task_workspaces.keep_out_of_git(workspace)
    try:
        with checkout_lock.exclusive(workspace, run_dir):
            regression.start(state, workspace, run_dir, package)
    except checkout_lock.CheckoutBusy:
        return
    except RuntimeError as error:
        parser.error(f"cannot record the checkout's uncommitted and untracked files as the run's start: {error}")


def resumed_pause(state: RunState) -> str | None:
    """The stop an explicit resume finds holding ``state``, or None when it holds none (#722).

    A pause or block --resume-paused acknowledges, one that waits for an edit included, or the pause
    behind the AutoResolver operational request a waiting run shows (pause_authority.held_origin). A
    pause intervention that interrupted another pause names that one (pause_authority.interrupted): the
    resume acknowledges the intervention, then the interrupted pause is what it must release before any
    stage launches. A run waiting on a person's answer or approval, or one that is running, is held by no pause.
    """
    status = str(state.get("status") or "")
    interrupted = pause_authority.interrupted(state)
    if interrupted:
        return str(interrupted["status"])
    if status in ("WAITING_FOR_USER", "RESOLVER_PENDING"):
        status = str(pause_authority.held_origin(state).get("pause_status") or status)
    return status if run_finder.resume_acknowledges(status) or status in run_finder.WAITS_FOR_AN_EDIT else None


class SettingRefused(ValueError):
    """configure refused a setting this invocation gave, or containment_policy refused the run's tool
    containment (``--allow-uncontained-tools``, given or missing); cli() prints it as ``autocode: ...`` (#714)."""


def requirements_adapter(settings, fallback, workspace):
    """The exact Requirements facade, or None when its route is not on the containment engine."""
    if quota_route.engine(settings, "requirements") != "opencode":
        return None
    return role_transport.adapter(settings, "requirements", fallback, workspace)


def load_locked(runner, args, parser, state: RunState, state_path, run_dir, workspace):
    """Under the run lock: reread, configure, register and migrate the run; return its state."""
    support.assert_no_legacy_process(run_dir, workspace)
    if args.run_dir:
        # A competing user command may have finished between the first read
        # and lock acquisition. Never overwrite its event with stale state.
        state = runner.read_json(state_path)
        if state["workspace"] != str(workspace):
            parser.error("workspace differs from the locked checkpoint")
        if getattr(args, "_local_requirements_only", False):
            controller_isolation.require_local_requirements(workspace, state)
        try:
            recovery_view.require_token(state, getattr(args, "expected_recovery_token", None))
        except ValueError as error:
            parser.error(str(error))
        if getattr(args, "reconcile_only", None) is not None:
            try:
                from . import autocode_catalog_reconciliation as catalog_reconciliation
                from . import autocode_checkpoint_reconciliation as reconciliation
            except ImportError:
                import autocode_catalog_reconciliation as catalog_reconciliation
                import autocode_checkpoint_reconciliation as reconciliation
            if args.reconcile_only.startswith(catalog_reconciliation.PREFIX):
                catalog_reconciliation.require_binding(state, args.reconcile_only)
            else:
                reconciliation.require_binding(state, args.reconcile_only)
            return state  # Metadata-only control keeps configuration, migrations and allowances untouched.
        recovery = state.get("recovery_context") or {}
        archived = (state.get("stages") or [{}])[-1]
        if (
            args.resume_paused
            and not state.get("active_stage")
            and state.get("pending_report_repair")
            and archived.get("abandoned")
            and archived.get("report_only")
            and recovery.get("attempt_id") == runner.attempt_id(archived)
        ):
            state.setdefault("report_repair_archive", []).append(
                {
                    "reason": "Reconciled previously abandoned report repair",
                    "repair": state.pop("pending_report_repair"),
                }
            )
            runner.write_json(state_path, state)
    # Preserve only this locked invocation's pre-change settings for grant validation.
    args._recovery_grant_settings = copy.deepcopy(state.get("settings"))
    # The stop an explicit resume finds holding the run, for the build loop to record who resumed it (#722).
    args._resumed_pause = resumed_pause(state) if args.resume_paused else None
    args._resume_pause_frontier = stop.pause_frontier(state)
    changing_plan_time = getattr(args, "_approval_time_change", False)
    changing_job_caps = getattr(args, "_job_cap_change", False)
    if not args.run_dir:
        # configure() and the model catalogue ask the connected tools what they serve, which is the
        # slowest part of a start and the last thing a client can see before the first checkpoint.
        launch_record.write(run_dir, "resolving_models", workspace=workspace)
    try:
        settings = runner.configure(args, copy.deepcopy(state) if changing_job_caps or changing_plan_time else state)
    except ValueError as error:
        raise SettingRefused(
            runner.status_command.rejection_message(runner, state, workspace, run_dir, error)
        ) from None
    if changing_plan_time:
        args._approval_time_settings = settings
        return state
    if changing_job_caps:
        # The recovery action validates the exact stop before committing these settings.
        args._job_cap_settings = settings
        return state
    # Before any stage: refuse a run whose built-in OpenCode stages cannot be kernel-contained, or save
    # the explicit --allow-uncontained-tools opt-out (#413). That refusal is a refused setting too, with
    # its own text (#714).
    try:
        if getattr(args, "_local_requirements_only", False):
            containment_policy.configure_requirements(
                state,
                settings,
                allow=bool(getattr(args, "allow_uncontained_tools", False)),
                adapter=requirements_adapter(settings, runner.opencode, workspace),
                workspace=workspace,
            )
        else:
            containment_policy.configure(
                state,
                settings,
                allow=bool(getattr(args, "allow_uncontained_tools", False)),
                configured_tool=getattr(runner.opencode, "CONFIGURED", False),
                workspace=workspace,
                now=runner.now,
            )
            # --agent-sandbox: saved once asked for, and refused here, before any stage, where it cannot exist.
            agent_sandbox.configure(state, settings, enable=bool(getattr(args, "agent_sandbox", False)), now=runner.now)
    except ValueError as error:
        raise SettingRefused(str(error)) from None
    if not getattr(args, "_local_requirements_only", False):
        if not args.run_dir and not state.get("project_workspace"):
            launch_inputs.record(state, workspace, run_dir)
        settings = _protected_test_settings(state, settings, args, workspace, run_dir)
    if args.run_dir and args.autoresolver_managed_limits:
        origins = settings.setdefault("budget_origins", {})
        for kind in runner.BUDGET_ARGUMENTS:
            # A spending cap is the person's alone: AutoResolver never manages or raises it (#721).
            if origins.get(kind) == "user_explicit" and kind not in runner.PERSON_CAPS:
                origins[kind] = "resolver_delegated"
    # A new checkpoint must exist before it is registered, so a failed registry
    # update leaves the same run directory available for an explicit retry.
    if not args.run_dir:
        state["settings"] = settings = model_catalogue.choose(
            settings,
            runner.opencode,
            workspace,
            interactive=args.chat,
            # Every prompt of a run reads through the one reader its questions use: a bare input() beside
            # it reads ahead on a pipe and takes the lines the next question is waiting for.
            ask=overlap_input.read,
            inventory=getattr(args, "_model_inventory", None),
            named_strong=getattr(args, "builder_strong_model", None),
        )
        if requirements_file.install_new_run(state, run_dir):
            pass
        elif roles.planning_flow(settings) == "v2":
            # v2 moves where the build pipeline starts.
            state["next_stage"] = planning.entry_stage(state)
            if isinstance(state.get("workflow"), dict) and "then" in state["workflow"]:
                state["workflow"]["then"] = state["next_stage"]
        runner.write_json(state_path, state)
        launch_record.clear(run_dir)  # from here the checkpoint is the only thing a status read answers with
    try:
        registry.register_run(workspace, run_dir, state)
    except registry.RegistryError as error:
        message = f"Registry registration failed for {run_dir}: {error}"
        run_status.pause(state, "PAUSED_REGISTRY", message, paused_at=runner.now())
        runner.write_json(state_path, state)
        raise support.Paused("PAUSED_REGISTRY", message) from error
    if args.run_dir and args.autoresolver_managed_limits:
        published = resolver_human.current(state)
        if published and published["scope"] == "operational_exhaustion":
            proposal = state["resolver"]["human_escalations"][published["request_id"]]["identity"]["proposal"]
            kind = proposal["origin"].get("budget", {}).get("kind")
            pause_status = proposal["origin"].get("pause_status")
            if (
                kind
                and settings.get("budget_origins", {}).get(kind) == "resolver_delegated"
                and resolver_human.supersede_operational(
                    state, "User delegated this finite harness limit to bounded AutoResolver recovery"
                )
            ):
                state["_authorized_bound_change"] = {"pause_status": pause_status, "at": runner.now()}
    # A response can consume the request before a bound change is applied, and a plain resume
    # after saving the change asks again under the unchanged settings. Reasserting that saved
    # bound is also explicit authority, but only with headroom (0 removes the bound).
    for pause, limit_key, flag, used_key, reason in REASSERTABLE_BOUNDS:
        limit = settings.get("limits", {}).get(limit_key)
        if not (
            args.resume_paused
            and flag in args._explicit_budget_flags
            and limit is not None
            and (limit == 0 or (used_key(state) if callable(used_key) else state.get(used_key, 0)) < limit)
        ):
            continue
        published = resolver_human.current(state)
        entry = (
            cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(published["request_id"], {})
            if published
            else {}
        )
        origin = entry.get("identity", {}).get("proposal", {}).get("origin", {})
        live_pause = (
            published and published["scope"] == "operational_exhaustion" and origin.get("pause_status") == pause
        )
        consumed_pause = (
            not state.get(resolver_human.PUBLIC)
            and not state.get(resolver_human.PRIVATE)
            and state.get("status") == pause
        )
        if (live_pause and resolver_human.supersede_operational(state, reason)) or consumed_pause:
            state["_authorized_bound_change"] = {"pause_status": pause, "at": runner.now()}
    if state.get("settings") and settings != state["settings"]:
        published = state.get(resolver_human.PUBLIC) or {}
        entry = cast(dict, state.get("resolver", {})).get("human_escalations", {}).get(published.get("request_id"), {})
        origin = entry.get("identity", {}).get("proposal", {}).get("origin", {})
        # A --<role>-model change under a quota-stopped, still uncertain attempt is refused (#184),
        # naming --answer only when the pending request asks that model question.
        refusal = quota_route.resume_refusal(
            state,
            state["settings"],
            settings,
            failure_status=support.failure_status,
            abandoning=args.abandon_stage,
            origin=origin,
            questions=published.get("questions") if entry.get("status") == "pending" else None,
        )
        # A stopped job's model answer changes only that model; nothing else is saved with it (#463).
        refusal = refusal or job_route.settings_refusal(args, state, settings)
        # A held Resolver route changes only beside an explicitly scoped retry.
        # Validate against this locked invocation's old settings before saving
        # any selected settings, so a rejected retry cannot strand the packet.
        # A model named for a Resolver attempt its provider stopped on quota or a
        # content filter is not that: it is the route assignment the stop asks for,
        # recorded below, and the packet's binding undoes it (#3159).
        if (
            not refusal
            and state.get("next_stage") == "resolve"
            and resolver_recovery.recovery_limits.held_request(state, "resolve").get("novelty_hold")
            and (args.resolver_model or args.resolver_reasoning_effort)
            and quota_route.changed_role(state, state["settings"], settings, failure_status=support.failure_status)
            != "resolver"
        ):
            unavailable = resolver_recovery.recovery_limits.scoped_retry_refusal(state, resolver_human.current(state))
            if unavailable:
                # Never name a retry this state refuses (#3159): the two refusals would each require the other.
                refusal = (
                    "A held Resolver's model changes only with its scoped retry, which cannot be given now ("
                    + unavailable
                    + "); nothing was saved"
                )
            elif not (args.resume_paused and args.retry_failed_stage):
                refusal = (
                    "A held Resolver model change requires --resume-paused --retry-failed-stage; nothing was saved"
                )
            else:
                try:
                    resolver_recovery.authorize_retry(
                        runner,
                        {**state, "settings": settings},
                        run_dir,
                        workspace,
                        previous_settings=state["settings"],
                        preview=True,
                    )
                except ValueError as error:
                    refusal = str(error) + "; nothing was saved"
        # Check a parallel retry before saving the settings beside it. The actual retry repeats
        # these checks. A collected refusal (Paused, #541) still asks its question there; only a
        # stop carrying its member payload proceeds there. Other stops reject before settings
        # are saved. A parent-only Builder route change cannot reach its child.
        if not refusal and args.retry_builder and state.get("next_stage") != "builder":
            try:
                member = runner.dispatch.member_retry_refusal(state, args.retry_builder)
            except support.Paused as error:
                member = error
            rejected = isinstance(member, ValueError) or (
                isinstance(member, support.Paused) and not getattr(member, "quota_worker", None)
            )
            reason = (
                str(member)
                if rejected
                else worker_quota.retry_route_refusal(
                    state,
                    args.retry_builder,
                    state["settings"],
                    settings,
                    asked=worker_quota.asked_member(state, resolver_human.current(state)),
                )
            )
            if reason:
                refusal = (
                    reason.rstrip(".") + ". Nothing was saved, including this invocation's "
                    "settings; they are saved by the same command without --retry-builder."
                )
        if refusal:
            parser.error(refusal)
        paused_for = origin.get("pause_status")
        retiring_token_pause = retired_token_budget.retired_pause(origin)
        if retiring_token_pause and resolver_human.supersede_operational(
            state, "Cumulative token budgets were removed"
        ):
            state["_authorized_bound_change"] = {"pause_status": paused_for, "at": runner.now()}
        # Match the paused budget by kind as well as status: an operational-exhaustion
        # request after recovery burn-out may name a different origin.pause_status than
        # the bound the operator is raising (#301). The same table decides whether the
        # flag acknowledges the pause (autocode_action_authority.explicit_recovery_requested).
        if pause_authority.changes_held_bound(
            args._explicit_budget_flags, origin
        ) and resolver_human.supersede_operational(state, "Operator explicitly changed the exhausted bound"):
            state["_authorized_bound_change"] = {"pause_status": paused_for, "at": runner.now()}
        if args.autoresolver_managed_limits and entry.get("identity", {}).get("proposal", {}).get("origin", {}).get(
            "budget", {}
        ).get("kind"):
            kind = entry["identity"]["proposal"]["origin"]["budget"]["kind"]
            if settings.get("budget_origins", {}).get(
                kind
            ) == "resolver_delegated" and resolver_human.supersede_operational(
                state, "User delegated this finite harness limit to bounded AutoResolver recovery"
            ):
                state["_authorized_bound_change"] = {"pause_status": paused_for, "at": runner.now()}
        retained = None
        # Preserve actions that validate the operational request themselves. Other
        # settings writes retire its stale binding without authorizing continuation.
        if (
            published.get("scope") == "operational_exhaustion"
            and paused_for
            and args.grant_recovery is None
            and not any(getattr(args, name, None) for name in OTHER_RECOVERY)
        ):
            withdrawn = resolver_human.supersede_operational(
                state, "Settings changed without changing the exhausted bound"
            )
            # Every pause, not only the active-time limit (#394): the request is asked again under
            # the new settings, never left for the writer boundary to rebuild as a legacy blocker.
            if (
                withdrawn
                and not state.get("_authorized_bound_change")
                and not pause_authority.changes_held_bound(args._explicit_budget_flags, origin)
            ):
                cause = (entry.get("identity", {}).get("proposal", {}).get("request") or {}).get("discovered")
                retained = support.Paused(paused_for, cause or "Pause retained; other settings do not acknowledge it")
        previous_settings = state["settings"]
        enabling_joint = settings.get("joint_planning") and not previous_settings.get("joint_planning")
        if enabling_joint:
            contract = state.get("goal_contract")  # Recognition can pause before the first draft.
            backup = run_dir / f"state.pre-joint-planning-{uuid.uuid4().hex[:8]}.json"
            runner.write_json(backup, state)
            state.setdefault("planning_migrations", []).append(
                {
                    "at": runner.now(),
                    "backup": str(backup),
                    "goal_token": goals.token(contract) if contract else None,
                    "next_stage": state.get("next_stage"),
                    "reason": "Explicitly enabled independent planning; existing work and sessions retained",
                }
            )
        state.setdefault("configuration_changes", []).append(
            {
                "at": runner.now(),
                "previous": state["settings"],
                "selected": settings,
                "reason": (
                    "Cumulative token budgets were removed"
                    if retiring_token_pause
                    else "Run settings updated at a saved stage boundary"
                ),
            }
        )
        # A --<role>-model change while that role is stopped on quota is a recorded route assignment (#184).
        quota_route.record_resume_change(
            state,
            previous_settings,
            settings,
            failure_status=support.failure_status,
            at=runner.now(),
            cross_check=runner.dispatch.enforce_cross_model_verification,
            configured_tool=getattr(runner.opencode, "CONFIGURED", False),
        )
        # A limit a person's flag changed is a recorded configuration change, as `autocode events` says (#2412).
        # A grant re-validates the published request against the frontier as it was issued, and that
        # request's binding digests user_events (#2479): with --grant-recovery the events this change
        # appends are held back and travel with the grant's own single save once it is accepted; a
        # refused grant persists neither the corrected limits nor their events.
        if args.grant_recovery is None:
            limit_events.record(state, previous_settings, settings, at=runner.now())
        else:
            args._grant_limit_events = limit_events.planned(state, previous_settings, settings, at=runner.now())
        try:
            verification_repair.commit(state, settings, getattr(args, "_verification_repair_retirement", None))
        except ValueError as error:
            raise SettingRefused(str(error)) from None
        state["settings"] = settings
        # A recovery novelty hold's stop states the cost cap; the settings saved here may change it (#611).
        resolver_recovery.restate_hold(state)
        if enabling_joint and settings.get("engine") == "codex":
            if contract:
                contract.update(approval_status="draft", approval_event=None)
            goals.invalidate(state, "Independent requirements and plan review requested before further execution")
            state.update({"next_stage": "requirements_gather", "pending_questions": []})
            # Enabling it is a settings write: planning restarts once an operational pause holding the
            # run is released by its own authority, never past it (#486 review).
            held = stop.interrupted_pause(state)
            if not (held and pause_authority.operational(held["status"])):
                state.update({"status": "RUNNING", "phase": "DISCOVERING"})
                state.pop("stop_reason", None)
                state.pop("paused_at", None)
        # A grant validates the original request before its writer publishes
        # the corrected settings. Normalizing here would replace that request
        # with a different resolver decision before the grant can be checked.
        if retained:
            runner.resolver_runtime.record_operational_exhaustion(runner, state, run_dir, retained)
        if args.grant_recovery is None:
            runner.write_json(state_path, state)
            route_advisory.report_changes(previous_settings, settings)
    state["settings"] = settings
    if args.run_dir and roles.planning_flow(settings) == "v2" and planning_artifacts.reconcile_orphans(state, run_dir):
        runner.write_json(state_path, state)
    # The whole capability this controller consumes, so a resumed run's view offers Stop now before the
    # controller's first state write through its own writer (#3869).
    state["intervention_capability"] = dict(CONTROLLER_CAPABILITY)
    if state.get("version", 1) == 1:
        backup = run_dir / "state.pre-v2.json"
        if not backup.exists():
            runner.write_json(backup, state)
        state = support.migrate_v1(state, run_dir, workspace, settings, runner.SCHEMA_DIR)
        if not state["stages"] and state["iteration"] == 0:
            state["iteration"] = 1
        runner.write_json(state_path, state)
    return state


def run_locked(
    runner,
    args,
    parser,
    state: RunState,
    state_path,
    run_dir,
    workspace,
    *,
    native=None,
    checkout_owned=False,
    failure_routing=True,
):
    """Run under existing ownership; failure_routing is a legacy caller argument, never a guard bypass."""
    owner = None

    def guard_local_requirements(*, fresh=False):
        if not getattr(args, "_local_requirements_only", False):
            return
        try:
            controller_isolation.require_local_requirements(workspace, state, allow_fresh_start=fresh)
        except ValueError as error:
            raise runner.support.Paused("PAUSED_LOCAL_REQUIREMENTS_BUILD", str(error)) from error

    def owned_result(code, *, ready=False, reason=None):
        # ``reason`` is only for an exit whose message is not already its saved stop_reason (#3883);
        # the Owner applies one rule to every exit's receipt and controller_exit reason.
        return owner.result(code, ready=ready, reason=reason) if owner is not None else code

    def load():
        nonlocal state
        state = load_locked(runner, args, parser, state, state_path, run_dir, workspace)
        warning = runner.util.runner_changed(state.get("runner"), runner.util.runner_identity())
        if warning:
            print(f"warning: {warning}", file=sys.stderr)

    with ExitStack() as ownership:
        ownership.enter_context(env_prep.reuse_checks(run_dir))  # chats in this project reuse its tool checks
        keep_awake.hold()  # a sleeping Mac cannot supervise a stage (#1717)
        if (
            getattr(args, "resume_paused", False)
            and isinstance(receipt := runner.stop_policy.applied_stop(state), dict)
            and receipt.get("actor") == "autocode"
            and hasattr(runner, "autopilot")
            and hasattr(runner.autopilot.changed_code_rework, "reconcile_false_changed_code_stop")
            and runner.autopilot.changed_code_rework.reconcile_false_changed_code_stop(state, workspace)
        ):
            runner.write_json(state_path, state)
        if (
            getattr(args, "resume_paused", False)
            and runner.stop_policy.applied_stop(state)
            and (
                cause := runner.stop_policy.reopen_cause(
                    state,
                    runner=runner.util.runner_identity().get("commit"),
                    source_revision=runner.source_scope.snapshot(workspace, state)["revision"],
                )
            )
        ):
            runner.stop_policy.reopen(state, cause, at=runner.util.now())
            runner.write_json(state_path, state)
            print(f"Resuming the run AutoCode ended: {cause}")
        if runner.stop_policy.applied_stop(state):
            return runner.stop_policy.refuse_before_configure(runner.write_json, state, state_path) or 0
        preload_denial = None
        if native is None:
            try:
                load()
            except runner.util.JSONCommitUncertain:
                raise
            except Exception as error:
                # Ordinary setup refusals retain their original CLI/cleanup
                # boundary. Only typed operational evidence enters the run's
                # persisted denial path; prose never changes that authority.
                preload_denial = operational_block.error(error, preload=True)
                if preload_denial is None:
                    raise
        try:
            if preload_denial is not None:
                raise preload_denial
            if native is not None:
                load()
            if native is not None:
                native.require_supported_action(args, state)
            owner = ownership.enter_context(
                controller_owner.Owner(state, run_dir, runner.write_json, can_interrupt=True)
            )
            args._reconcile_prior_execution = copy.deepcopy(state.get("execution"))
            worker_binding.bind(args, state, run_dir, workspace, owner, runner.write_json)
            guard_local_requirements(fresh=not getattr(args, "run_dir", None))
            code = runner.run_actions.handle(runner, args, parser, state, state_path, run_dir, workspace)
            guard_local_requirements()
            if code is not None:
                runner.json_output.action(runner, args, state, workspace, run_dir, code)
                if not worker_binding.continue_after_action(args, state, code):
                    return owned_result(code, ready=code in (0, 2) and state.get("status") == "RUNNING")
            code = runner.build_loop.run(
                runner,
                args,
                state,
                state_path,
                run_dir,
                workspace,
                **({"checkout_owned": True} if checkout_owned else {}),
            )
            if code is not None:
                return owned_result(
                    code,
                    ready=(code == 0 and bool(getattr(args, "unit", None)))
                    or (code == 2 and bool(getattr(args, "_ready_message_boundary", False))),
                )
        except runner.util.JSONCommitUncertain as error:
            if owner is not None:
                owner.hold_persistence()
            # Preserve the actual replaced candidate and artifacts; never overwrite
            # them with a fabricated rollback/pause state after uncertain commit.
            if error.replaced:
                cast(dict, state).clear()
                state.update(error.candidate)
            print(f"PAUSED_VISUAL_EVIDENCE: Parent replacement outcome held: {error}", file=sys.stderr)
            return owned_result(2)
        except checkout_lock.CheckoutBusy as error:
            print(str(error), file=sys.stderr)
            return owned_result(2, ready=state.get("status") == "RUNNING", reason=str(error))
        except (runner.support.Paused, ValueError, RuntimeError, OSError) as error:
            # The Investigator has already taken or declined a spent recovery allowance (autocode_stuck_job):
            # nothing automatic remains, so the run ends with that as its recorded outcome, not a grant.
            if recovery_exhaustion.conclude_pause(
                state, error, at=runner.now()
            ) or acceptance_exhaustion.conclude_pause(state, error, workspace, at=runner.now()):
                runner.write_json(state_path, state)
                print(f"{state['status']}: {state.get('stop_reason')}", file=sys.stderr)
                return owned_result(2)
            blocked = operational_block.record(state, error, run_dir=run_dir, workspace=workspace)
            if not blocked:
                link_policy = error.policy if isinstance(error, util.PinnedSourceLinkRefusal) else None
                external_sig = (
                    processes.external_interrupt()
                    if not isinstance(error, (runner.support.Paused, processes.ProcessError))
                    else None
                )
                default_status = (
                    "PAUSED_PROCESS_CLEANUP"
                    if isinstance(error, processes.ProcessError)
                    else "PAUSED_INTERRUPTED"
                    if external_sig
                    else "PAUSED_INVALID_OUTPUT"
                )
                reason = f"{error} ({external_sig})" if external_sig and external_sig not in str(error) else str(error)
                run_status.pause(
                    state,
                    getattr(error, "status", default_status),
                    reason,
                    paused_at=runner.now(),
                    **({"source_link_recovery": link_policy} if link_policy else {}),
                )
                if native is None and isinstance(error, runner.support.Paused) and error.status != "PAUSED_JOB_FAILURE":
                    runner.resolver_runtime.record_operational_exhaustion(runner, state, run_dir, error)
            runner.write_json(state_path, state)
            print(
                f"{state['status']}: {error}"
                f"{'' if blocked else runner.pause_command.recovery(state.get('needs'), run_dir=run_dir, workspace=workspace)}",
                file=sys.stderr,
            )
            return owned_result(2)
        if state["status"] == "TASK_COMPLETE":
            complete(runner, state, args, workspace, run_dir, state_path)
        else:
            if args.chat and state["status"] in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL"):
                if not runner.chat_checkpoint(state, run_dir):
                    runner.write_json(state_path, state)
                    return owned_result(2)
                runner.write_json(state_path, state)
                if state["status"] == "TASK_COMPLETE":
                    complete(runner, state, args, workspace, run_dir, state_path)
                    return owned_result(0)
            rendered = runner.lifecycle.present(state, run_dir)
            runner.write_json(state_path, state)
            runner.print_pause(state, args, workspace, run_dir, rendered)
        return owned_result(0 if state["status"] == "TASK_COMPLETE" else 2)


def complete(runner, state: RunState, args, workspace, run_dir, state_path) -> None:
    """Print a completed run's outcome, first opening the pull request a publish turn asked for
    (autocode_publish_turn), so the outcome and the status view already show it."""
    line = pull_request.deliver_requested(state, workspace, run_dir, lambda value: runner.write_json(state_path, value))
    runner.print_completion(state, args, workspace, run_dir)
    if line and not getattr(args, "json", False):
        print(line.lstrip("\n"))
