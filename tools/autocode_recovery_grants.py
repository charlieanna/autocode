"""Explicit recovery grants validated across this invocation's settings change.

The old settings are supplied only by locked CLI setup. Rechecking the issued
request with that one prior field preserves all source, contract, permission,
history and worker bindings; an otherwise stale request earns no allowance.

Eligibility is shared with the stop advice (#288): a pause must never advertise
``--grant-recovery`` unless :func:`eligible` would accept it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_recovery_accounting as accounting
    from . import autocode_util as util
except ImportError:
    import autocode_recovery_accounting as accounting
    import autocode_util as util

# The #79 flag name is historical: a grant replenishes the whole automatic-recovery budget
# (autocode_recovery_accounting), not timeouts alone. Capacity retries have their own cap.
GRANTABLE_CAUSES = frozenset({"PAUSED_TIMEOUT_RECOVERY"})


def _cause(issued, escalations):
    if not issued:
        return None
    return (
        (escalations or {})
        .get(issued.get("request_id"), {})
        .get("identity", {})
        .get("proposal", {})
        .get("origin", {})
        .get("pause_status")
    )


def eligible(
    state: RunState,
    *,
    previous_settings=None,
    current_request,
    queued_request=None,
    count,
    maximum,
    issued=None,
    cause=None,
):
    """Whether ``--grant-recovery`` would be accepted at this stop."""
    if state.get("status") == "PAUSED_TIMEOUT_RECOVERY":
        return True
    if state.get("status") == "RESOLVER_PENDING":
        if queued_request is None:
            return False
        proposal = queued_request(state)
        if proposal is None and previous_settings is not None:
            proposal = queued_request({**state, "settings": previous_settings})
        if not (isinstance(proposal, dict) and proposal.get("scope") == "operational_exhaustion"):
            return False
        raw_origin = proposal.get("origin")
        origin = raw_origin if isinstance(raw_origin, dict) else {}
        origin_cause = origin.get("pause_status")
        return (
            origin_cause in GRANTABLE_CAUSES
            or count >= accounting.effective_maximum(state, maximum)
            or _consecutive_exhausted(state)
        )
    if issued is None:
        issued = current_request(state)
        if issued is None and previous_settings is not None:
            issued = current_request({**state, "settings": previous_settings})
    if cause is None:
        cause = _cause(issued, cast(dict, state.get("resolver", {})).get("human_escalations"))
    if not (issued and issued.get("scope") == "operational_exhaustion"):
        return False
    # An audited grant may replenish a spent automatic-recovery budget at the
    # operational-exhaustion stop that names it, whatever the originating pause.
    return (
        cause in GRANTABLE_CAUSES
        or count >= accounting.effective_maximum(state, maximum)
        or _consecutive_exhausted(state)
    )


def _consecutive_exhausted(state: RunState) -> bool:
    """The other counter ``recovery_limits.stop_reason`` publishes its exhaustion stop on.

    A stop reached by consecutive timeouts names ``--grant-recovery`` like any other
    budget exhaustion, so the grant must accept exactly that stop.
    """
    limit = (state.get("settings") or {}).get("limits", {}).get("no_progress_batches", 3)
    effective_limit = (limit + accounting.granted_bonus(state)) if limit else 0
    return bool(effective_limit) and accounting.consecutive_timeouts(state) >= effective_limit


def grant(
    state: RunState,
    run_dir,
    amount,
    *,
    previous_settings,
    current_request,
    queued_request=None,
    count,
    supersede,
    persist,
    maximum,
    pending_limit_events=(),
):
    if type(amount) is not int or amount < 1:
        raise ValueError("recovery allowance must be a positive integer")
    issued = current_request(state)
    if issued is None and previous_settings is not None:
        issued = current_request({**state, "settings": previous_settings})
    if not eligible(
        state,
        previous_settings=previous_settings,
        current_request=current_request,
        queued_request=queued_request,
        count=count,
        maximum=maximum,
        issued=issued,
    ):
        raise ValueError("--grant-recovery requires a run paused for exhausted timeout recovery")
    request_id = issued["request_id"] if issued else None
    if request_id is None and state.get("status") == "RESOLVER_PENDING" and queued_request is not None:
        queued = queued_request(state)
        if queued is None and previous_settings is not None:
            queued = queued_request({**state, "settings": previous_settings})
        evidence = queued.get("evidence") if isinstance(queued, dict) else None
        if isinstance(evidence, dict) and isinstance(evidence.get("resolver_receipt_id"), str):
            request_id = evidence["resolver_receipt_id"]
    reason = f"Operator granted {amount} more automatic recoveries"
    if (
        previous_settings is not None
        and state.get("status") == "RESOLVER_PENDING"
        and queued_request is not None
        and queued_request(state) is None
    ):
        had_settings = "settings" in state
        selected_settings = state.get("settings")
        state["settings"] = previous_settings
        try:
            supersede(state, reason)
        finally:
            if had_settings and isinstance(selected_settings, dict):
                state["settings"] = selected_settings
            else:
                state.pop("settings", None)
    else:
        supersede(state, reason)
    remaining = accounting.record_grant(state, amount, request_id, count, maximum=maximum)
    remaining_allowed = state["recovery_grants"][-1]["remaining_allowed"]
    state.setdefault("user_events", []).append(
        {
            "kind": "recovery_grant",
            "at": util.now(),
            "actor": "user_cli",
            "amount": amount,
            "request_id": request_id,
            "previous_count": count,
        }
    )
    if pending_limit_events:
        # The invocation's limit_change events waited for the validation above (#2479): they join
        # the same single save as the grant and the corrected settings, so no exit can persist the
        # accepted grant without the configuration change that accompanied it (#2412).
        state.setdefault("user_events", []).extend(list(pending_limit_events))
    persist(run_dir / "state.json", state)
    print(
        f"Recovery grant recorded: {amount} more automatic timeout recoveries authorized "
        f"({count} -> {remaining} counted); history retained ({remaining_allowed} allowed remaining).",
        flush=True,
    )
    return remaining


def committed_outcome(state: RunState, remaining):
    """Exact post-commit allowance evidence; eligibility already ran in grant()."""
    grants = state.get("recovery_grants") or []
    grant = grants[-1] if isinstance(grants, list) and grants else None
    if not (
        type(remaining) is int
        and isinstance(grant, dict)
        and grant.get("actor") == "user_cli"
        and type(grant.get("amount")) is int
        and grant["amount"] > 0
        and type(grant.get("previous_count")) is int
        and grant.get("remaining_count") == max(0, grant["previous_count"] - grant["amount"])
        and remaining == grant["remaining_count"] == accounting.spent(state)
        and state.get("consecutive_timeout_recoveries") == 0
    ):
        raise ValueError("The recovery grant no longer matches its actual commit")
    event = next(
        (
            event
            for event in reversed(state.get("user_events") or [])
            if isinstance(event, dict)
            and event.get("kind") == "recovery_grant"
            and all(event.get(key) == grant.get(key) for key in ("actor", "amount", "request_id", "previous_count"))
        ),
        None,
    )
    if event is None:
        raise ValueError("The recovery grant has no matching committed event")
    return {"grant": dict(grant), "event": dict(event)}
