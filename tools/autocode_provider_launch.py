"""Construct the provider command and environment used by both admission and launch."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import json
import os
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_access_evidence as access_evidence
    from . import autocode_agent_env as agent_env
    from . import autocode_agent_sandbox as agent_sandbox
    from . import autocode_containment_policy as containment_policy
    from . import autocode_native_locators as native_locators
    from . import autocode_native_role_isolation as native_isolation
    from . import autocode_output_cap as output_cap
    from . import autocode_process as processes
    from . import autocode_prompts as prompts
    from . import autocode_proof_projection as proof_projection
    from . import autocode_route_evidence as route_evidence
    from . import autocode_route_fit as route_fit
    from . import autocode_stage_guard as stage_guard
    from . import autocode_storage_errors as storage_errors
    from . import autocode_tool_admission as tool_admission
    from . import autocode_tool_handoff as tool_handoff
    from . import autocode_util as util
    from . import autocode_verification_copy as verification_copy
    from . import autocode_verification_failure as verification_failure
    from . import autocode_workspace_links as workspace_links
    from .providers import install_scope
except ImportError:
    import autocode_access_evidence as access_evidence
    import autocode_agent_env as agent_env
    import autocode_agent_sandbox as agent_sandbox
    import autocode_containment_policy as containment_policy
    import autocode_native_locators as native_locators
    import autocode_native_role_isolation as native_isolation
    import autocode_output_cap as output_cap
    import autocode_process as processes
    import autocode_prompts as prompts
    import autocode_proof_projection as proof_projection
    import autocode_route_evidence as route_evidence
    import autocode_route_fit as route_fit
    import autocode_stage_guard as stage_guard
    import autocode_storage_errors as storage_errors
    import autocode_tool_admission as tool_admission
    import autocode_tool_handoff as tool_handoff
    import autocode_util as util
    import autocode_verification_copy as verification_copy
    import autocode_verification_failure as verification_failure
    import autocode_workspace_links as workspace_links
    from providers import install_scope


def prepare(
    *,
    engine,
    adapter,
    role,
    route_role,
    workspace,
    run_dir,
    session,
    model,
    effort,
    allow_write,
    planning,
    report,
    schema,
    prompt_file,
    sandbox,
    transport_args,
    chatgpt,
    provider,
    enforce_tool_boundary=True,
    tool_commands=(),
    source_paths=(),
    settings=None,
    native_role_isolation=None,
    native_environment=None,
    native_image_preparation=None,
    replay_context=None,
    planning_report_recovery=False,
    report_only=False,
    readonly_boundary=False,
    source_catalog_receipt=None,
    locked_containment=None,
):
    """Return (command, environment, overrides, worker) for one stage launch.

    ``settings`` are the run's saved settings. Their --allow-uncontained-tools opt-out (#413),
    never an environment variable or model choice, launches without the kernel tool boundary:
    ``tool_commands`` (a list, or a callable returning one) is then not computed, and a
    built-in OpenCode worker, a Planner's included, carries ``uncontained_tools`` for its stage record
    (stage_record). A planning stage gets the same shell as a read-only checker; its report recovery gets no tools.
    Explicit native role isolation always requires its kernel tool boundary; the
    saved uncontained-tools opt-out cannot weaken that owner.
    """
    if readonly_boundary and (not planning or allow_write or route_role != "requirements" or sandbox != "read-only"):
        raise util.Paused(
            "PAUSED_TOOL_CONTAINMENT", "A required read-only boundary belongs only to the Requirements planning route"
        )
    # The incoming flag distinguishes native launch from admission/dry-run.
    # #413's OpenCode kernel opt-out must not disable Codex capture isolation.
    if (settings or {}).get("replay_recording"):
        if readonly_boundary:
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Recorded replay cannot replace the Requirements read-only boundary"
            )
        if any(owner is not None for owner in (native_role_isolation, native_environment, native_image_preparation)):
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Recorded replay cannot replace the original fresh native owner"
            )
        try:
            from . import autocode_replay_transport as replay_transport
        except ImportError:
            import autocode_replay_transport as replay_transport
        return replay_transport.prepare(
            settings=settings,
            engine=engine,
            adapter=adapter,
            role=role,
            route_role=route_role,
            workspace=workspace,
            run_dir=run_dir,
            session=session,
            model=model,
            effort=effort,
            report=report,
            schema=schema,
            prompt_file=prompt_file,
            allow_write=allow_write,
            context=replay_context,
            provider=provider,
        )
    native_launch = enforce_tool_boundary
    try:
        from .providers.kilocode import KiloEffortError, KiloProvider
        from .providers.kilocode_probe import KiloProbeTimeout
    except ImportError:
        from providers.kilocode import KiloEffortError, KiloProvider
        from providers.kilocode_probe import KiloProbeTimeout
    # A planning stage gets the same shell as a read-only checker (owner decision 2026-10-21): Planners compute the
    # exact literals the example rule asks for instead of working them out by hand. Report recovery keeps no tools.
    shell = tool_admission.shell_policy(
        engine=engine,
        adapter=adapter,
        planning=planning,
        allow_write=allow_write,
        settings=settings,
        enforce=enforce_tool_boundary,
        isolation=native_role_isolation,
        recovery=planning_report_recovery,
        readonly_boundary=readonly_boundary,
    )
    planner_shell, kilo_owner = shell.planner_shell, shell.kilo_owner
    kilo_readonly, uncontained = shell.kilo_readonly, shell.uncontained
    if native_image_preparation is not None:
        try:
            from . import autocode_native_calls as calls
            from . import autocode_native_image as images
        except ImportError:
            import autocode_native_calls as calls
            import autocode_native_image as images
        if (
            type(native_image_preparation) is not images.NativeImagePreparation
            or native_image_preparation.isolation is not native_role_isolation
            or engine != "opencode"
            or getattr(adapter, "CONFIGURED", False)
            and not kilo_owner
            or route_role != "tester"
            or planning
            or allow_write
            or session
            or uncontained
        ):
            raise util.Paused(
                "PAUSED_VISUAL_EVIDENCE", "Native image preparation needs the original fresh readonly Sol owner"
            )
        native_image_preparation.require_caller(calls.PlanningCalls)
    if locked_containment is not None and (
        engine != "opencode"
        or not report_only
        or allow_write
        or not session
        or not enforce_tool_boundary
        or readonly_boundary
        or uncontained
        or native_role_isolation is not None
        or native_image_preparation is not None
        or (getattr(adapter, "CONFIGURED", False) and type(adapter) is not KiloProvider)
    ):
        raise util.Paused(
            "PAUSED_TOOL_CONTAINMENT",
            "A locked report correction resumes only a contained read-only OpenCode or Kilo stage",
        )
    if uncontained:
        enforce_tool_boundary, tool_commands = False, ()
    if native_role_isolation is not None and planning and allow_write:
        raise util.Paused("PAUSED_TOOL_CONTAINMENT", "Native isolated planning must remain readonly")
    if native_role_isolation is not None and (
        engine != "opencode"
        or getattr(adapter, "CONFIGURED", False)
        and not kilo_owner
        or type(native_role_isolation) is not native_isolation.NativeRoleIsolation
        and not kilo_owner
        or not enforce_tool_boundary
    ):
        raise util.Paused(
            "PAUSED_TOOL_CONTAINMENT", "Native role isolation requires the exact builtin CODE owner and tool boundary"
        )
    if not uncontained and callable(tool_commands):
        tool_commands = tool_commands()
    if native_environment is not None and native_role_isolation is None:
        raise TypeError("Explicit native environment requires the original isolation owner")
    environment = tool_admission.environment(native_environment)
    containment = None
    copy = None
    overrides = None
    prior_session = session
    fresh_reason = None
    if engine == "opencode":
        if session and not planning and getattr(adapter, "RESUME_ACROSS_STAGES", True) is False:
            # A facade that never resumes across stages (#717); a same-stage correction is planning.
            session = None
            fresh_reason = "This provider starts every stage in a fresh session; only a same-stage correction resumes"
        if shell.kernel_shell and locked_containment is None:
            session = None
            runtime = Path(__file__).resolve().parent
            roots = {runtime, Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()}
            developer_tools = Path("/Library/Developer/CommandLineTools")
            if developer_tools.is_dir():
                roots.add(developer_tools.resolve())
            # What the project's own links lead to outside it, read-only: its code and tests depend on them, and
            # writes there stay refused (owner decision 2026-11-17, autocode_workspace_links).
            roots.update(workspace_links.read_targets(workspace))
            if (
                not allow_write
                and not planning_report_recovery
                and (Path(run_dir) / "planning/source-catalog.json").is_file()
            ):
                try:
                    from . import autocode_catalog_context as source_catalog
                except ImportError:
                    import autocode_catalog_context as source_catalog
                roots.update(
                    Path(path)
                    for path in source_catalog.read_roots(
                        {"run_dir": str(run_dir), "source_catalog_receipt": source_catalog_receipt}
                    )
                )
            containment = {
                "source_paths": list(source_paths),
                "tool_commands": list(tool_commands),
                "read_roots": [str(path) for path in sorted(roots)],
                "protected_paths": [str(Path(run_dir).resolve()), str(runtime)],
            }
            if (planning or route_role == "requirements") and not kilo_owner:
                # A readonly planning shell coordinates through the handoff, not private run
                # state: no run's state, events or receipts are readable, only this run's
                # planning/ artifacts and the context artifacts its handoff names (#1250, #3907).
                # Native Kilo isolation keeps its own profile.
                containment["private_run"] = str(Path(run_dir).resolve())
            if readonly_boundary:
                containment["verification_copy"] = False
                if planning_report_recovery:
                    containment["disable_tools"] = True
        launch_kwargs = {"containment": containment} if containment else {}
        launch_kwargs["env"] = environment
        if planner_shell and uncontained and not getattr(adapter, "CONFIGURED", False):
            # The person accepted uncontained tools (#413): the planner's shell runs under OpenCode's own
            # permissions with edits denied, like every other stage of this run.
            launch_kwargs["planning_shell"] = True
        report_recovery = (
            planning_report_recovery
            if type(adapter) is KiloProvider
            else bool(report_only and native_role_isolation is None)
        )
        if getattr(adapter, "SUPPORTS_REPORT_RECOVERY", False) and not kilo_owner and report_recovery:
            launch_kwargs["report_recovery"] = True
        if native_image_preparation is not None:
            launch_kwargs["image_preparation"] = native_image_preparation
        if locked_containment is not None:
            # The stage's own session, tools and shell path, so the provider's cached conversation is read; its shell
            # is locked and runs nothing (autocode_tool_containment.configure_locked_report_correction).
            launch_kwargs.pop("report_recovery", None)
            launch_kwargs["locked_containment"] = locked_containment
        if type(adapter) is KiloProvider:
            recorded = ((settings or {}).get(route_fit.DECLARED) or {}).get(model)
            declared = list(recorded) if isinstance(recorded, list) else route_fit.declared_for(settings, model)
            if declared is not None:
                launch_kwargs["declared_levels"] = declared
        if engine == "opencode" and not getattr(adapter, "CONFIGURED", False):
            version = getattr(adapter, "transport_version", lambda _settings: None)(settings)
            if version:
                launch_kwargs["opencode_version"] = version
        try:
            if native_role_isolation is not None:
                containment.update(native_role_isolation.containment_request(allow_write=allow_write))
            command, child, overrides = adapter.launch(
                route_role,
                workspace,
                run_dir,
                session,
                model,
                effort,
                allow_write,
                planning=planning,
                report=report,
                schema=schema,
                prompt_file=prompt_file,
                sandbox=sandbox,
                **launch_kwargs,
                **({"isolation": native_role_isolation} if native_role_isolation is not None else {}),
            )
        except KiloEffortError as error:
            raise util.Paused("PAUSED_TRANSPORT_UNVERIFIED", str(error)) from error
        except KiloProbeTimeout as error:
            # A pre-launch check that only ran out of time must reach the caller as a pause it can act on,
            # never as a controller exit (#2959): a contained stage names the boundary it could not read,
            # any other stage names the check and resumes to run it again.
            if not (containment or locked_containment is not None):
                raise util.Paused("PAUSED_TRANSPORT_UNVERIFIED", str(error)) from error
            raise tool_admission.failure(
                error, kilo_readonly=kilo_readonly or shell.kilo_writer, isolation=native_role_isolation
            ) from error
        except processes.ProcessError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if util.source_unavailable(error):
                raise  # A source read belongs to its own domain; it is not broken containment.
            if not (containment or locked_containment is not None):
                if type(adapter) is KiloProvider and (planning or not allow_write):
                    raise util.Paused(
                        "PAUSED_TOOL_CONTAINMENT", "Kilo readonly tool policy was not established: " + str(error)
                    ) from error
                raise
            raise tool_admission.failure(
                error, kilo_readonly=kilo_readonly or shell.kilo_writer, isolation=native_role_isolation
            ) from error
        if child:
            environment = agent_env.scrubbed(child)
            if not containment or allow_write:
                for name in ("AUTOCODE_VERIFICATION_COPY", "AUTOCODE_VERIFICATION_COPY_SHA256"):
                    environment.pop(name, None)
    elif engine == "codex":
        command = ["codex", "exec", "-C", str(workspace), "--sandbox", sandbox, *transport_args]
        if chatgpt:
            command += ["-c", 'forced_login_method="chatgpt"']
        if effort:
            command += ["-c", f'model_reasoning_effort="{effort}"']
        if provider:
            command += ["-c", f'model_provider="{provider}"']
        if report_only:
            command += ["--disable", "shell_tool"]
        if session:
            command += ["resume", session]
        command += ["-", "--json", "--output-schema", str(schema), "-o", str(report)]
        if model:
            command += ["--model", model]
    else:
        raise RuntimeError(
            f"engine {engine!r} is not bundled in this checkout; providers live in "
            "~/.config/autocode/providers/ and run with --provider"
        )
    if native_role_isolation is None:
        environment = stage_guard.mark(environment)
    if (
        not containment
        and locked_containment is None
        and not report_only
        and run_dir is not None
        and workspace is not None
        and Path(run_dir).parent.exists()
    ):
        environment = install_scope.shim_environment(environment, run_dir, workspace, allow_write=bool(allow_write))
    # Judging stages use workspace-write for evidence, but may not change
    # source. Scratch-owning jobs retain their existing capture CWD contract.
    # Built-in contained OpenCode already supplies its own native copy.
    if (
        native_launch
        and not planning
        and not allow_write
        and sandbox == "workspace-write"
        and not kilo_owner
        and not (kilo_readonly and enforce_tool_boundary)
        and (engine == "codex" or getattr(adapter, "CONFIGURED", False))
    ):
        try:
            copy = verification_copy.allocate(workspace, run_dir, source_paths=source_paths)
        except subprocess.TimeoutExpired as error:
            raise util.Paused(
                "PAUSED_VERIFICATION_PREPARATION",
                "Verification copy preparation timed out before provider launch; no model was started. " + str(error),
            ) from error
        except verification_failure.GitPreparationFailed as error:
            raise verification_failure.PrelaunchFailure(
                "Verification copy was not prepared: "
                + storage_errors.describe(
                    error,
                    operation="preparing a verification copy",
                    location=run_dir,
                    include_captured_stderr=True,
                ),
                error,
            ) from error
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            raise util.Paused(
                "PAUSED_STALE_VALIDATION",
                "Verification copy was not prepared: "
                + storage_errors.describe(
                    error,
                    operation="preparing a verification copy",
                    location=run_dir,
                    include_captured_stderr=True,
                ),
            ) from error
        environment.update(
            AUTOCODE_VERIFICATION_COPY=copy["manifest"], AUTOCODE_VERIFICATION_COPY_SHA256=copy["sha256"]
        )
    worker = {
        "engine": engine,
        "provider": getattr(adapter, "NAME", "opencode") if engine == "opencode" else provider or engine,
        "configured": bool(getattr(adapter, "CONFIGURED", False)),
        "role": route_role,
        "sandbox": sandbox,
        "planning": planning,
        "model": model,
        "command": command,
        "environment": environment,
        "provider_session": session,
    }
    if type(adapter) is KiloProvider and (planning or not allow_write) and not kilo_owner:
        if locked_containment is None:
            worker["provider_session"] = None
            session = None
            fresh_reason = "Kilo restricted stages require a fresh session without prior tool grants"
        worker["kilo_readonly_tools"] = True
        worker["planning_report_recovery"] = planning_report_recovery and locked_containment is None
    if prior_session and session is None:
        worker["fresh_session_reason"] = (
            fresh_reason or "Native tool containment requires a newly bound provider session"
        )
    if uncontained and engine == "opencode" and (not planning or planner_shell) and not worker["configured"]:
        worker["uncontained_tools"] = True
    if environment.get("AUTOCODE_TOOL_CONTAINMENT"):
        worker["tool_containment"] = json.loads(environment["AUTOCODE_TOOL_CONTAINMENT"])
    if readonly_boundary:
        problem = containment_policy.requirements_boundary_problem(
            worker.get("tool_containment"), workspace=workspace, run_dir=run_dir
        )
        if problem:
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT",
                "Requirements-only discussion requires its verified read-only boundary and private-run read denial: "
                + problem,
            )
        boundary = worker["tool_containment"]
        if boundary.get("verification_copy"):
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Requirements-only discussion cannot allocate a verification copy"
            )
        if planning_report_recovery and boundary.get("tools") != []:
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Requirements report recovery must keep every provider tool disabled"
            )
    if copy:
        worker["verification_copy"] = copy
    if native_role_isolation is not None:
        descriptor = native_role_isolation.environment_descriptor(environment)
        worker["native_role_isolation"] = descriptor
        worker["tool_containment"] = native_locators.expand_boundary(
            environment["AUTOCODE_TOOL_CONTAINMENT"], descriptor
        )
    if native_image_preparation is not None:
        worker["visual_runtime"] = native_image_preparation.context()
    # A format repair gets a bounded output cap (#2835); the provider's output_cap.apply() reads this.
    if planning_report_recovery:
        environment["AUTOCODE_REPAIR"] = "1"
    if engine == "opencode" and (not worker["configured"] or type(adapter) is KiloProvider):
        # Read from the scrubbed environment: the cap the process will actually get.
        variable = (
            output_cap.KILO_VARIABLE
            if type(adapter) is KiloProvider and native_role_isolation is None
            else output_cap.VARIABLE
        )
        worker["output_token_cap"] = output_cap.recorded(os.environ, environment, variable)
    if engine == "opencode":
        worker["access_preflight_identity"] = access_evidence.launch_binding(
            settings, route_role, adapter, model, effort
        )
    worker["execution_identity"] = route_evidence.launch_identity(
        role=route_role,
        engine=engine,
        provider=worker["provider"],
        model=model,
        effort=effort,
        runtime_commit=util.runner_identity().get("commit"),
        settings=settings,
        endpoint=(overrides or {}).get("endpoint_identity"),
    )
    if native_launch and agent_sandbox.enabled(settings):
        command = _agent_sandbox(command, worker, workspace=workspace, run_dir=run_dir, environment=environment)
    return command, environment, overrides, worker


def _agent_sandbox(command, worker, *, workspace, run_dir, environment):
    """Run the whole provider process inside the --agent-sandbox OS sandbox, or pause having launched nothing.

    A stage whose shell is already inside the kernel tool boundary keeps that boundary alone: it reads
    less than the agent sandbox allows, and a second sandbox around it would replace its owner.
    """
    if worker.get("tool_containment") or worker.get("native_role_isolation"):
        worker["agent_sandbox"] = {"covered_by": "tool_containment"}
        return command
    try:
        command, worker["agent_sandbox"] = agent_sandbox.wrap(
            command,
            workspace=Path(workspace).resolve(),
            run_dir=Path(run_dir).resolve(),
            provider=worker["provider"],
            environment=environment,
        )
    except (agent_sandbox.Unavailable, OSError) as error:
        raise util.Paused(
            "PAUSED_TOOL_CONTAINMENT",
            f"The run asked for {agent_sandbox.FLAG} and this stage cannot be sandboxed; no provider was launched: "
            + str(error),
        ) from error
    worker["command"] = command
    return command


def stage_record(worker):
    """Launch facts, distinguishing capture isolation from a kernel boundary."""
    if worker.get("replay"):
        return {
            "prompts_hash": prompts.HASH,
            "replay": dict(worker["replay"]),
            "output_mode": worker["output_mode"],
            "supports_sessions": worker["supports_sessions"],
            "isolation": "Runner-supervised recorded event emitter; no provider or model call",
        }
    engine = worker.get("engine", "opencode")
    record = {"prompts_hash": prompts.HASH}
    if worker.get("agent_sandbox"):
        record["agent_sandbox"] = dict(worker["agent_sandbox"])
    if route_evidence.valid_execution_identity(worker.get("execution_identity")):
        from copy import deepcopy

        record["execution_identity"] = deepcopy(worker["execution_identity"])
    if worker.get("access_preflight_identity"):
        from copy import deepcopy

        record["access_preflight_identity"] = deepcopy(worker["access_preflight_identity"])
    if engine == "opencode" and worker.get("configured"):
        record["provider"] = worker["provider"]
        if worker.get("fresh_session_reason"):
            record["fresh_session_reason"] = worker["fresh_session_reason"]
    if worker.get("output_token_cap") is not None:
        record["output_token_cap"] = worker["output_token_cap"]
    if worker.get("verification_copy"):
        checks = "Codex sandbox" if engine == "codex" else "Configured-provider permission checks"
        record.update(
            verification_copy=dict(worker["verification_copy"]),
            isolation=checks + " and workspace snapshot checks; captured commands use a source-bound copy",
        )
        return record
    if engine != "opencode":
        return record
    if (worker.get("native_role_isolation") or {}).get("backend") == "kilocode":
        return {
            **record,
            "isolation": "Kernel-constrained Kilo client and shell with original parent inference relay",
            "tool_containment": worker.get("tool_containment"),
            "output_token_cap": worker.get("output_token_cap"),
        }
    locked = (worker.get("tool_containment") or {}).get("report_correction_locked")
    if locked:
        return {
            **record,
            "isolation": "Locked kernel-contained shell; report-only correction in the stage's own session",
            "tool_containment": worker.get("tool_containment"),
            "output_token_cap": worker.get("output_token_cap"),
        }
    if worker.get("configured"):
        if worker.get("kilo_readonly_tools"):
            return {
                **record,
                "isolation": "Kilo report-only recovery; all tools disabled"
                if worker.get("planning_report_recovery")
                else "Kernel-constrained Kilo shell; other tools disabled"
                if worker.get("tool_containment")
                else "Kilo read-tools-only permissions; no shell or OS sandbox",
                "tool_containment": worker.get("tool_containment"),
            }
        if worker.get("tool_containment"):  # a writing Kilo stage's contained shell (#3770)
            return {
                **record,
                "isolation": "Kernel-constrained Kilo shell; other tools disabled",
                "tool_containment": worker.get("tool_containment"),
            }
        return {**record, "isolation": "Config-tool sandbox flag and workspace snapshot checks"}
    record.update(
        {
            "isolation": "Kernel-constrained report-only recovery; all tools disabled"
            if worker.get("tool_containment") and worker["tool_containment"].get("tools") == []
            else "Kernel-constrained native shell; other tools disabled"
            if worker.get("tool_containment")
            else "OpenCode tool permissions and workspace snapshot checks; no OS sandbox",
            "tool_containment": worker.get("tool_containment"),
            "output_token_cap": worker.get("output_token_cap"),
        }
    )
    if worker.get("uncontained_tools"):
        record.update(
            uncontained_tools=True,
            isolation=record["isolation"] + "; kernel containment waived by " + containment_policy.FLAG,
        )
    return record


def render_native_image_prompt(
    prompt,
    *,
    schema,
    events,
    adapter,
    boundary,
    regression_proof_current,
    regression_handoff,
    regression_context_root=None,
):
    prompt = adapter.prompt_for_schema(prompt, schema, events)
    return containment_prompt(
        prompt,
        {"tool_containment": boundary},
        stage="tester",
        regression_proof_current=regression_proof_current,
        regression_handoff=regression_handoff,
        regression_context_root=regression_context_root,
    )


def containment_prompt(
    prompt, worker, *, stage=None, regression_proof_current=False, regression_handoff=None, regression_context_root=None
):
    """Advertise only the current stage's permitted scratch area, not broader write access."""
    if worker.get("kilo_readonly_tools") and worker.get("planning_report_recovery"):
        return tool_handoff.before_handoff(prompt, prompts.get("fragments/provider-launch/tool-free-report-repair.md"))
    policy = worker.get("tool_containment")
    if not policy or policy.get("report_correction_locked"):
        return prompt
    # The kernel boundary lets the stage write only its scratch, so every capture example names it:
    # the provider contract's and COMMON's alike, never a location the stage could not write. The
    # examples name the handoff field as a token (#2113): the exact per-launch path is carried by
    # tool_containment.scratch in the handoff below, so instruction bytes stay stable across attempts.
    for example in (
        "--output .autocode/evidence/<unique-name>.json",
        "--output <run-directory>/evidence/<unique-name>.json",
    ):
        prompt = prompt.replace(example, "--output <tool_containment.scratch>/evidence-<unique-name>.json")
    marker = "\nCURRENT HANDOFF DATA\n"
    before, separator, after = prompt.rpartition(marker)
    if not separator:
        raise ValueError("Contained tool launch requires a structured handoff")
    data = json.loads(after)
    # The model needs the boundary and original manifest locator, not a second
    # copy of thousands of SDK member hashes. Full CODE-owned launch records
    # and verification keep the original inventory; no task input is omitted.
    data["tool_containment"] = native_locators.boundary_value(policy)
    # Planning stays compact (#1635); execution must not inflate a packet
    # that the context and provider serializers already rendered compactly.
    compact = data.get("joint_planning") is True or "\n" not in after.strip()
    instruction = prompts.get("fragments/provider-launch/containment-prompt.md")
    if policy.get("private_reads"):
        instruction += prompts.get("fragments/provider-launch/containment-prompt-run-store.md")
    if stage == "tester":
        # Bind the entire presented projection, including JSON types, not only its source revision.
        regression_proof_current = (
            regression_proof_current
            and regression_handoff is not None
            and proof_projection.matches(data, regression_handoff, regression_context_root)
        )
        data["runner_regression_proof_current"] = regression_proof_current
        instruction += prompts.get("fragments/provider-launch/containment-prompt-04.md")
        instruction += (
            prompts.get("fragments/provider-launch/containment-prompt-06.md")
            if regression_proof_current
            else prompts.get("fragments/provider-launch/containment-prompt-07.md")
        )
    return (
        before
        + instruction
        + marker
        + (json.dumps(data, separators=(",", ":")) if compact else json.dumps(data, indent=2))
    )


def verify_containment(
    worker, *, state: RunState | None = None, native_role_isolation=None, command=None, environment=None
):
    copy = worker.get("verification_copy")
    if copy:
        try:
            copy_environment = worker["environment"]
            if (
                copy_environment.get("AUTOCODE_VERIFICATION_COPY") != copy["manifest"]
                or copy_environment.get("AUTOCODE_VERIFICATION_COPY_SHA256") != copy["sha256"]
            ):
                raise ValueError("Verification copy launch authority changed")
            verification_copy.execution(copy["manifest"], copy["sha256"], copy["workspace"])
        except (OSError, ValueError, RuntimeError) as error:
            raise util.Paused(
                "PAUSED_STALE_VALIDATION", "Verification copy changed before launch: " + str(error)
            ) from error
    policy = worker.get("tool_containment")
    child = worker.get("environment") or {}
    isolated = (
        native_role_isolation is not None
        or worker.get("native_role_isolation") is not None
        or (isinstance(policy, dict) and policy.get("native_role_isolation") is not None)
        or (isinstance(child, dict) and child.get("AUTOCODE_NATIVE_ROLE_ISOLATION") is not None)
    )
    if isolated and not policy:
        raise util.Paused("PAUSED_TOOL_CONTAINMENT", "Native isolated launch is missing its mandatory tool boundary")
    if policy:
        try:
            from . import autocode_tool_containment
        except ImportError:
            import autocode_tool_containment
        try:
            if type(native_role_isolation) is native_isolation.KiloRoleIsolation:
                native_role_isolation.verify_boundary(policy)
            elif policy.get("report_correction_locked"):
                autocode_tool_containment.verify_locked_report_correction(policy)
            else:
                autocode_tool_containment.verify(policy)
            if isolated:
                if (
                    type(native_role_isolation)
                    not in (native_isolation.NativeRoleIsolation, native_isolation.KiloRoleIsolation)
                    or state is None
                ):
                    raise ValueError("Missing exact finalized native role isolation owner")
                actual_command = worker.get("command") if command is None else command
                actual_environment = worker.get("environment") if environment is None else environment
                if (
                    not isinstance(actual_command, list)
                    or not actual_command
                    or any(not isinstance(arg, str) or not arg for arg in actual_command)
                    or not isinstance(actual_environment, dict)
                    or any(
                        not isinstance(key, str) or not isinstance(value, str)
                        for key, value in actual_environment.items()
                    )
                ):
                    raise ValueError("Missing or malformed final native command/environment")
                descriptor = native_role_isolation.verify_launch(
                    state=state, command=actual_command, environment=actual_environment, boundary=policy
                )
                if (
                    descriptor != worker.get("native_role_isolation")
                    or policy.get("native_role_isolation") != descriptor
                ):
                    raise ValueError("Native role isolation locator differs from its CODE owner")
        except (OSError, ValueError, RuntimeError) as error:
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Native tool boundary changed before launch: " + str(error)
            ) from error
