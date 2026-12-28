"""Reconcile receipt-bound planning reviews after inheritance or controller loss.

The saved attempts and historical counters are evidence, never rewritten. The current allowance
counts each returned review once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState


REVIEW_STAGES = ("review_plan", "finalize_plan", "plan_review", "plan_finalize")


def _charges(record):
    count, charges = record.get("plan_review_calls"), record.get("review_charges", [])
    if (
        type(count) is not int
        or count < 0
        or not isinstance(charges, list)
        or any(not isinstance(charge, str) or not charge for charge in charges)
        or len(set(charges)) != len(charges)
    ):
        return None
    return set(charges)


def _evidence(state: RunState):
    planning, history, stages = state.get("planning"), state.get("planning_history"), state.get("stages")
    if not isinstance(planning, dict) or not isinstance(history, list) or not isinstance(stages, list):
        return None
    inherited = planning.get("inherited_review")
    turn = planning.get("turn_event_id")
    if not isinstance(inherited, dict) or not isinstance(turn, str) or not turn:
        return None
    index = inherited.get("cycle")
    if type(index) is not int or not 0 <= index < len(history) or any(not isinstance(row, dict) for row in history):
        return None
    parent = history[index]
    current = _charges(planning)
    parent_charges = _charges(parent)
    if (
        current is None
        or not parent_charges
        or parent["plan_review_calls"] != len(parent_charges)
        or parent.get("turn_event_id") != turn
        or type(inherited.get("plan_review_calls")) is not int
        or inherited["plan_review_calls"] != parent["plan_review_calls"]
        or not parent_charges <= current
    ):
        return None
    prior, raw = set(), 0
    for row in history:
        if row.get("turn_event_id") != turn:
            continue
        charges = _charges(row)
        if charges is None or row["plan_review_calls"] != len(charges):
            return None  # Unreceipted/recovery/legacy usage cannot be inferred away.
        prior.update(charges)
        raw += row["plan_review_calls"]
    # Charge IDs must name actual, completed, ordinarily charged review attempts.
    for charge in prior | current:
        attempts = [row for row in stages if isinstance(row, dict) and row.get("planning_review_charge") == charge]
        if len(attempts) != 1:
            return None
        attempt = attempts[0]
        if (
            attempt.get("stage") not in REVIEW_STAGES
            or type(attempt.get("exit_code")) is not int
            or attempt["exit_code"] != 0
            or any(
                attempt.get(flag) for flag in ("timed_out", "report_only", "runner_owned", "planning_review_refunded")
            )
        ):
            return None
    before = planning.get("review_calls_before_policy", 0) if planning.get("review_depth_reduced") else 0
    if type(before) is not int or before < 0 or planning["plan_review_calls"] != before + len(current):
        return None
    return {"raw_archived": raw, "archived": len(prior - current), "charges": sorted(prior & current)}


def correction(state: RunState):
    """Project ordinary charges that do not represent another returned review."""
    planning = state.get("planning") or {}
    if isinstance(planning, dict) and (charges := _charges(planning)) and planning["plan_review_calls"] >= len(charges):
        # Reconciliation archives the attempt without an exit code. The provider usage and
        # overall planning-call charge still stand, just as they do after a timeout.
        interrupted = []
        for charge in charges:
            rows = [
                row
                for row in state.get("stages", [])
                if isinstance(row, dict) and row.get("planning_review_charge") == charge
            ]
            if len(rows) != 1:
                continue
            row = rows[0]
            if (
                row.get("stage") in REVIEW_STAGES
                and row.get("exit_code") is None
                and all(row.get(key) is True for key in ("interrupted", "abandoned", "automatic_recovery", "rejected"))
                and isinstance(row.get("cleanup_evidence"), dict)
                and row["cleanup_evidence"].get("kind")
                and not row.get("planning_review_refunded")
                and not row.get("planning_recovery_grant")
                and not row.get("report_only")
            ):
                interrupted.append(charge)
        if interrupted:
            used = planning["plan_review_calls"]
            return {"previous": used, "used": used - len(interrupted), "interrupted": sorted(interrupted)}
    if not isinstance(planning, dict) or planning.get("review_depth_reduced") is not True:
        return None
    evidence = _evidence(state)
    if not evidence or planning.get("review_calls_before_policy") != evidence["raw_archived"]:
        return None
    duplicate = evidence["raw_archived"] - evidence["archived"]
    if duplicate <= 0:
        return None
    return {**evidence, "previous": planning["plan_review_calls"], "used": planning["plan_review_calls"] - duplicate}


def effective_calls(state: RunState):
    adjusted = correction(state)
    planning = state.get("planning") or {}
    return adjusted["used"] if adjusted else planning.get("plan_review_calls") if isinstance(planning, dict) else None


def can_resume(state: RunState):
    """A false budget pause has room under its unchanged, independently checked limit."""
    adjusted = correction(state)
    planning = state.get("planning") or {}
    if not isinstance(planning, dict):
        return False
    limit = planning.get("review_call_limit", (state.get("settings") or {}).get("planning_review_call_limit", 2))
    return bool(
        adjusted
        and state.get("status") == "PAUSED_PLANNING_BUDGET"
        and state.get("next_stage") in REVIEW_STAGES
        and type(limit) is int
        and (limit == 0 or limit >= 2 and adjusted["used"] < limit)
        and not any(
            state.get(key)
            for key in ("active_stage", "active_runner_check", "pending_report_repair", "uncertain_artifacts")
        )
    )


def reconcile(state: RunState, *, at):
    """Apply a proven correction once; preserve limits, receipts, history and reported usage."""
    adjusted = correction(state)
    if not adjusted:
        return False
    planning = state["planning"]
    planning["plan_review_calls"] = adjusted["used"]
    if interrupted := adjusted.get("interrupted"):
        for row in state["stages"]:
            if isinstance(row, dict) and row.get("planning_review_charge") in interrupted:
                planning["review_charges"].remove(row["planning_review_charge"])
                row["planning_review_refunded"] = True
        reason = "Reconciled interrupted Plan Reviewer attempts without reports. Usage and spending limits retained."
    else:
        planning["review_calls_before_policy"] = adjusted["archived"]
        reason = "Counted inherited Plan Reviewer charge receipts once; saved attempts, history and limits retained"
    state.setdefault("reconciliation_notes", []).append(
        {
            "at": at,
            "stage": state.get("next_stage"),
            "previous_review_calls": adjusted["previous"],
            "review_calls": adjusted["used"],
            **({"interrupted_charges": interrupted} if interrupted else {"inherited_charges": adjusted["charges"]}),
            "reason": reason,
        }
    )
    return True
