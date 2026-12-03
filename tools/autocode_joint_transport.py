"""Check saved joint-planning transports without importing the controller."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_role_transport as role_transport
    from . import autocode_tool_update as tool_update
    from . import autocode_transport_difference as difference
except ImportError:
    import autocode_role_transport as role_transport
    import autocode_tool_update as tool_update
    import autocode_transport_difference as difference


def check(state: RunState, workspace, *, engine_for, support, opencode, check_subscription):
    identities = state["settings"]["transport_identities"]
    retired = next((name for name in ("gocode", "qwen") if name in identities), None)
    if retired:
        raise support.Paused(
            "PAUSED_TRANSPORT_CHANGED",
            f"This saved run used the {retired} engine, which this "
            "checkout no longer bundles; resume it from a checkout that has it, or start a "
            f"new run with --provider {retired} and a user-level provider config",
        )
    roles = {
        role: config
        for role, config in state["settings"]["roles"].items()
        if engine_for(state["settings"], role) == "codex"
    }
    changes = []
    if roles:
        codex = support.local_settings()
        check_subscription(codex)
        if support.transport_drift(codex, identities["codex"], roles):
            changes.append(difference.describe(codex, identities["codex"]))
    opencode_roles = {
        role: config
        for role, config in state["settings"]["roles"].items()
        if engine_for(state["settings"], role) == "opencode"
    }
    if opencode_roles:
        for facade, routed, saved in role_transport.groups(state["settings"], opencode, workspace):
            try:
                facade.check_subscription_routes(routed, workspace)
            except RuntimeError as error:
                raise support.Paused("PAUSED_BILLING_ROUTE", str(error)) from error
            current = facade.local_settings(workspace)
            if facade.transport_drift(current, saved) and not tool_update.adopt(
                state["settings"], saved, current, binding=getattr(facade, "NAME", None) or "opencode"
            ):
                changes.append(difference.describe(current, saved))
    if changes:
        base = "A joint-planning CLI/auth/provider configuration changed"
        detail = "; ".join(change for change in changes if change)
        raise support.Paused("PAUSED_TRANSPORT_CHANGED", f"{base}: {detail}" if detail else base)
