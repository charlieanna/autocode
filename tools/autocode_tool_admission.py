"""Shared shell-boundary selection and model-free selected-tool admission.

Early discovery grants no boundary or reusable readiness. The real provider
launch always rediscovers its tools and performs every native startup check.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_agent_env as agent_env
    from . import autocode_containment_policy as containment_policy
    from . import autocode_native_role_isolation as native_isolation
    from . import autocode_output_policy as output_policy
    from . import autocode_process as processes
    from . import autocode_role_transport as role_transport
    from . import autocode_stage_guard as stage_guard
    from . import autocode_stage_roles as stage_roles
    from . import autocode_tool_containment as containment
    from . import autocode_tool_handoff as tool_handoff
    from . import autocode_toolchain as toolchain
    from . import autocode_util as util
    from .providers.kilocode import KiloProvider
    from .providers.kilocode_probe import KiloProbeTimeout
except ImportError:
    import autocode_agent_env as agent_env
    import autocode_containment_policy as containment_policy
    import autocode_native_role_isolation as native_isolation
    import autocode_output_policy as output_policy
    import autocode_process as processes
    import autocode_role_transport as role_transport
    import autocode_stage_guard as stage_guard
    import autocode_stage_roles as stage_roles
    import autocode_tool_containment as containment
    import autocode_tool_handoff as tool_handoff
    import autocode_toolchain as toolchain
    import autocode_util as util
    from providers.kilocode import KiloProvider
    from providers.kilocode_probe import KiloProbeTimeout


@dataclass(frozen=True)
class ShellPolicy:
    planner_shell: bool
    kilo_owner: bool
    kilo_readonly: bool
    uncontained: bool
    kernel_shell: bool
    # A writing Kilo stage runs in the kernel shell, shell only (#3770), as its checkers do (#1739).
    kilo_writer: bool = False


def shell_policy(
    *,
    engine,
    adapter,
    planning,
    allow_write,
    settings,
    enforce=True,
    isolation=None,
    recovery=False,
    readonly_boundary=False,
):
    """The actual launch's shell selection, shared with early admission."""
    kilo_owner = type(isolation) is native_isolation.KiloRoleIsolation and type(adapter) is KiloProvider
    planner_shell = planning and not recovery and not allow_write
    readonly_boundary = readonly_boundary and planning and not allow_write
    kilo_readonly = (
        type(adapter) is KiloProvider
        and not allow_write
        and (not planning or planner_shell or readonly_boundary)
        and not kilo_owner
    )
    kilo_writer = type(adapter) is KiloProvider and allow_write and not planning and not kilo_owner
    uncontained = containment_policy.accepted(settings)
    kernel_shell = (
        engine == "opencode"
        and enforce
        and not uncontained
        and (not planning or planner_shell or isolation is not None or readonly_boundary)
        and (not getattr(adapter, "CONFIGURED", False) or kilo_owner or kilo_readonly or kilo_writer)
    )
    return ShellPolicy(
        planner_shell, kilo_owner, kilo_readonly, uncontained, kernel_shell, kilo_writer and kernel_shell
    )


def environment(source=None):
    """The ordinary stage mapping, without inherited verification authority."""
    result = agent_env.scrubbed(os.environ if source is None else source)
    for name in ("AUTOCODE_VERIFICATION_COPY", "AUTOCODE_VERIFICATION_COPY_SHA256"):
        result.pop(name, None)
    return stage_guard.mark(result)


def failure(error, *, kilo_readonly=False, isolation=None):
    if util.source_unavailable(error):
        return error  # A source read has its own owning domain; it is not broken containment.
    recovery = (
        ""
        if isinstance(error, (*containment.STORE_ERRORS, containment.NativePermissionDenied))
        # A check that ran out of time on a loaded host asks for another attempt, not a reinstalled Kilo (#2959).
        else ". Bounded setup retries were exhausted; the timeout does not establish a broken Kilo installation"
        if isinstance(error, KiloProbeTimeout)
        # The sandbox's own checks follow the same rule (containment.setup_check): the host was slow, twice.
        else ". Running out of time does not establish a broken sandbox or tool; resume to run the check again"
        if isinstance(error, containment.SetupCheckTimeout)
        # The plan's command, not the tool: a plan is checked for this before approval (#4015), and resuming
        # this plan pauses here again, since the approved commands do not change.
        # A relative program (``.venv/bin/python``) is missing from the run's own workspace, not from the host:
        # a task worktree has no ignored environment (#4424). The plan check sends it to the Planner.
        else f". The approved plan runs `{error.program}`, which is not in this run's workspace (a task worktree "
        "has no ignored environment such as .venv); the plan's commands go back to the Planner to name a program "
        "that exists there"
        if isinstance(error, toolchain.Unadmitted)
        and error.missing
        and "/" in str(error.program)
        and not str(error.program).startswith("/")
        else f". The approved plan runs `{error.program}`, which is not installed on this host; install it and "
        "resume, or revise the plan's commands with plan feedback"
        if isinstance(error, toolchain.Unadmitted) and error.missing
        else f". The approved plan runs `{error.program}`, which the tool boundary does not admit; resuming this "
        "plan pauses here again, so revise the plan's commands with plan feedback"
        if isinstance(error, toolchain.Unadmitted)
        else ". Restore the qualified native setup; native role isolation requires its kernel tool boundary"
        if isolation is not None
        else ". Restore a qualified Kilo and its kernel shell setup; a Kilo stage cannot waive this boundary"
        if kilo_readonly
        else ". Restore the qualified setup, or resume with --allow-uncontained-tools to run "
        "this run's stages with OpenCode's own permission checks only"
    )
    return util.Paused("PAUSED_TOOL_CONTAINMENT", "Native tool boundary was not established: " + str(error) + recovery)


def selected_tools(fallback, state: RunState, workspace, run_dir):
    """Refuse a known unusable Kilo capture policy before any task-stage dispatch.

    All actual transports are inspected, including a Kilo Tester behind another
    tool's Requirements stage. This grants no capability or reusable readiness;
    ordinary launches still resolve and enforce their current native policy.
    """
    settings = state.get("settings") or {}
    if settings.get("replay_recording"):
        return
    groups: list[tuple] = []
    try:
        resolved = list(role_transport.groups(settings, fallback, workspace))
    except (util.Paused, processes.ProcessError):
        raise
    except RuntimeError as error:
        raise util.Paused("PAUSED_TRANSPORT_UNVERIFIED", str(error)) from error
    for facade, routes, identity in resolved:
        if type(facade) is not KiloProvider:
            continue
        same = next(
            (
                group
                for group in groups
                if identity is not None and group[0].NAME == facade.NAME and group[2] == identity
            ),
            None,
        )
        if same is None:
            groups.append((facade, dict(routes), identity))
        else:
            same[1].update(routes)
    for facade, routes, _identity in groups:
        try:
            facade.check_tools(
                routes,
                workspace,
                run_dir,
                env=environment(),
                capture_command=tool_handoff.capture_command(output_policy.mode(settings)),
            )
        except processes.ProcessError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if util.source_unavailable(error):
                raise  # A source read is not a Kilo readiness failure.
            # Missing configured permissions cannot be fixed by waiving the
            # kernel boundary, choosing another route, or asking a model.
            raise util.Paused(
                "PAUSED_TOOL_CONTAINMENT", "Kilo tool readiness failed before stage dispatch: " + str(error)
            ) from error


def requirements(adapter, state: RunState, workspace):
    """Discover only an imminent ordinary Linux Requirements kernel-shell launch.

    The caller proves freshness using the exact Requirements access binding.
    Native ownership is excluded by model preflight's existing admission.
    """
    settings = state.get("settings") or {}
    if sys.platform != "linux" or settings.get("replay_recording"):
        return
    policy = shell_policy(
        engine=stage_roles.engine_for(settings, "requirements"),
        adapter=adapter,
        planning=stage_roles.is_planning(state, "requirements_gather"),
        allow_write=False,
        settings=settings,
    )
    if not policy.kernel_shell or not policy.planner_shell:
        return
    try:
        toolchain.discover(workspace, (), environment())
    except processes.ProcessError:
        raise
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise failure(error, kilo_readonly=policy.kilo_readonly) from error
