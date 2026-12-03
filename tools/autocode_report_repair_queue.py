"""Queue the bounded report-only repair of a rejected completed report.

A provider attempt that finished but whose report was rejected is not run again. The run
queues one report-only repair of the same stage on the same route (``pending_report_repair``),
at most ``report_repair.max_attempts`` times; autocode.execute_report_repair launches it.
This module decides whether a rejected attempt may be repaired and records the pending
repair with its pinned evidence. The ordinary rejection (autocode.reject_completed_stage)
and native planning ownership (autocode_native_calls.PlanningCalls.reject) share it. It
launches nothing, writes no file and imports nothing from the runner or an import cycle.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from .autocode_run_state import RunState

try:
    from . import autocode_check_refs as check_refs
    from . import autocode_receipt_repair_context as receipt_repair_context
    from . import autocode_report_revalidation_binding as revalidation_binding
    from . import autocode_stage_stalls as stage_stalls
    from . import autocode_stray_writes as stray_writes
    from . import autocode_util as util
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_check_refs as check_refs
    import autocode_receipt_repair_context as receipt_repair_context
    import autocode_report_revalidation_binding as revalidation_binding
    import autocode_stage_stalls as stage_stalls
    import autocode_stray_writes as stray_writes
    import autocode_util as util
    import autocode_verification_plan as verification_plan


class ReportRepairQueued(Exception):
    """A finished request needs report-only repair, never implementation replay."""


ExecutionEvidenceRequired = util.ExecutionEvidenceRequired


def require_executed_passes(value, *, passing_claim: bool):
    """Reject a claimed passing report that lists a nonzero check.

    ``check_refs.resolve`` has already replaced each ``check:<n>`` with that check's evidence
    reference. A failed check nothing cites may be omitted by report repair; a cited one needs
    the execution the repair cannot perform, so the caller's stage must run again (#1852).
    """
    if not passing_claim:
        check_refs.require_passing_evidence(value)
        return
    if not value["checks"]:
        raise ValueError(
            "Technically passing validation lacks successful executed checks: list each check you ran, with its exit code"
        )
    failed = [(position, check) for position, check in enumerate(value["checks"], 1) if check["exit_code"]]
    if not failed:
        check_refs.require_passing_evidence(value)
        return
    passing_refs = {
        check["evidence_ref"]
        for check in value["checks"]
        if check["exit_code"] == 0 and isinstance(check.get("evidence_ref"), str)
    }
    failed_refs = {check["evidence_ref"] for _, check in failed if isinstance(check.get("evidence_ref"), str)}
    rows = [*value.get("criterion_results", []), *value.get("milestone_results", [])]
    flow = value.get("end_to_end_result") or {}
    rows += [flow, flow.get("technical_result") or {}]
    affected = [
        row
        for row in rows
        if isinstance(row, dict)
        and row.get("status") != "FAIL"
        and failed_refs.intersection(row.get("evidence_refs") or [])
    ]
    named = ", ".join(f"check {position} (exit {check['exit_code']})" for position, check in failed)
    if affected and (
        not passing_refs or any(not passing_refs.intersection(row.get("evidence_refs") or []) for row in affected)
    ):
        raise ExecutionEvidenceRequired(
            f"Technically passing validation cites failed {named}: a PASS report requires every listed check to "
            "exit 0, and a report-only repair cannot rerun a command or change its exit code. Re-run the stage "
            "so the command succeeds (a negative assertion must exit 0 when the condition holds) and cite that "
            "execution."
        )
    if affected:
        raise ValueError(
            f"Technically passing validation cites redundant failed {named} alongside passing check evidence: "
            "every listed check must exit 0 for PASS. Omit the redundant failed check from checks and drop its "
            "extra citation while keeping the passing check references; never change a recorded exit code."
        )
    raise ValueError(
        f"Technically passing validation lists failed {named}: every listed check must exit 0 for PASS. "
        "If nothing cites an exploratory failure, omit it from checks; otherwise rerun the stage so it "
        "succeeds. Never change a recorded exit code."
    )


def repair_limit(state: RunState) -> int:
    limit = state.get("settings", {}).get("report_repair", {}).get("max_attempts", 0)
    if type(limit) is not int or not 0 <= limit <= 2:
        raise ValueError("report_repair.max_attempts must be an integer from 0 to 2")
    return limit


def effective_repair_limit(state: RunState, pending: dict | None = None) -> int:
    """Repair attempt ceiling honoring any tighter per-repair ``max_attempts`` cap."""
    limit = repair_limit(state)
    cap = (pending or {}).get("max_attempts")
    return min(limit, max(0, cap)) if isinstance(cap, int) else limit


def pending_repair_dispatchable(state: RunState) -> bool:
    """True when this resume still has a bounded report-only repair to dispatch on the owning stage.

    The two conditions it reads are the ones ``execute_report_repair`` refuses: a repair belongs to the
    stage it reports on, and only ``max_attempts`` of them exist. A resume that still holds such a repair
    dispatches a new report of the saved attempt, not another attempt at the failed work, so an
    unchanged-failure hold must not pre-empt it (#1899).
    """
    pending = state.get("pending_report_repair") or {}
    original = pending.get("original")
    return bool(
        isinstance(original, dict)
        and state.get("next_stage") == original.get("stage")
        and pending.get("attempts", 0) < effective_repair_limit(state, pending)
        and not stage_stalls.exhausted_unlaunchable_pending(state)
    )


def queue(state: RunState, record, error, *, completed: Callable[[], bool]) -> bool:
    """Record the repair of a rejected attempt; True while a repair attempt remains.

    Only a terminal, source-pinned report error of a completed attempt qualifies, not a
    transport, stale, permission, guard or stray-write one. The first rejection pins the
    original attempt; a rejected repair is kept as the latest one. Returns False, leaving
    any pending repair untouched, when the attempt does not qualify.
    """
    eligible = (
        isinstance(error, (ValueError, KeyError, RuntimeError))
        and not isinstance(
            error,
            (util.Paused, stray_writes.StrayWrites, verification_plan.PlannedCheckFailure, ExecutionEvidenceRequired),
        )
        and record.get("exit_code") == 0
        and record.get("source_revision")
        and not record.get("timed_out")
        and not record.get("interrupted")
        and completed()
    )
    pending = state.get("pending_report_repair")
    if not (eligible and repair_limit(state) and (not pending or record.get("report_only"))):
        return False
    if not pending:
        pending = {
            "original": copy.deepcopy(record),
            "original_error": str(error),
            "attempts": 0,
            "contract_hash": (state.get("goal_contract") or {}).get("hash"),
            # The original report is bound once, when it is first rejected.
            # A later repair must not silently bind it to changed user input.
            "revalidation_context": (
                revalidation_binding.context(state, record["stage"]) if record.get("stage") else None
            ),
            "pins": {
                record[key]: util.file_hash(record[key])
                for key in ("events", "before_ref", "after_ref", "schema")
                if record.get(key)
            },
        }
        state["pending_report_repair"] = pending
    else:
        pending["latest_rejected"] = copy.deepcopy(record)
    for key in ("output", "response_text", "events", "schema"):
        if record.get(key) and Path(record[key]).is_file():
            pending["pins"].setdefault(record[key], util.file_hash(record[key]))
    pending["error"] = str(error)
    # Each rejection in this repair, oldest first: the original report's, then each rejected repair's.
    # The accepted repair keeps them in report_repair_history, and the status view's recoveries show
    # why each report was rewritten (#3831); failure_history keeps only the latest reason per stage.
    pending.setdefault("rejections", []).append(str(error))
    # A later runtime may validate the exact saved report differently. Bind this
    # rejection to the implementation that actually rejected it, not model text.
    pending["validation_runtime"] = util.runtime_source_digest()
    receipt_repair_context.retain(pending, error)
    return pending["attempts"] < effective_repair_limit(state, pending)


def reset_for_resume(state: RunState, *, now, actor="user_cli"):
    """Clear the bounded report-repair attempt count for an explicit resume.

    Mirrors resolver_runtime.reset_for_resume: the count is a current-cycle
    allowance an operator can renew after fixing the underlying cause, not a
    lifetime cap, but clearing it is recorded rather than silent, and the
    erased attempts fold into a lifetime total this function never resets.
    ``actor`` records who renewed it: the person's resume, or the runner's own
    report correction after a validator update (autocode_report_correction).
    """
    pending = state.get("pending_report_repair")
    if not isinstance(pending, dict):
        return
    prior = pending.get("attempts", 0)
    pending["attempts"] = 0
    if not prior:
        return
    state["report_repair_lifetime_attempts"] = state.get("report_repair_lifetime_attempts", 0) + prior
    state.setdefault("user_events", []).append(
        {
            "kind": "report_repair_resume_epoch",
            "actor": actor,
            "at": now(),
            "cleared_attempts": prior,
            "lifetime_attempts": state["report_repair_lifetime_attempts"],
        }
    )
