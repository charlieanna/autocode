"""A parallel Builder member that stopped on AutoCode's own machinery is built serially, never handed to the person.

A member of a parallel batch (autocode_dispatch) that did not report BUILT used to stop the whole run at
PAUSED_ORCHESTRATOR_WORKER, whose only way on was a person typing ``--resume-paused --retry-builder M``. A
member's stop is usually AutoCode's own business: a Builder that exited without a report, one that asked for
a decision after it had changed its checkout, a scope its isolated run rejected. In a saved
run of 14 November, a Claude Code member asked for "file edit permissions" in its worktree while its sibling
built, and the run waited for the person.

So the member's stop is read against the one table of whose call each pause is (autocode_pause_codes). A
``machinery`` stop is AutoCode's to settle, and so, for a member, is an ``environment`` one (its provider exited
without a report, hit its capacity, lost its sign-in): the member worked in its own checkout, which is never
integrated, so the parent can set the attempt aside without inspecting it, and the serial Builder meets the same
environment with its own recovery and, where it is the person's, its own action. The batch integrates the
members that built, and this milestone is
built next by the parent run itself, serially, as a milestone a Builder already failed always is
(autocode_builder_policy.failed_before): there the whole serial recovery applies, the retry ladder, the
Investigator and the Resolver, and only a question that is genuinely the person's reaches them. The member's
partial work is saved with its records as a patch before its checkout is retired, and its stop is recorded on
its batch row, which the status view and the run's history keep.

A stop that is the person's (their own pause or interruption, a spending cap) keeps its own route, as before, and
so do the member stops the batch already routes: a quota or a refused prompt (the model-route question,
autocode_worker_quota) and an operational block. A member whose process cleanup is not verified keeps its pause
too (``KEPT``, and the caller's lifeline check): its checkout may still be owned. So does a member whose own
Investigator classified its failure and sent it to a step other than another Builder (``PAUSED_BUILDER_CLASSIFICATION``):
building it serially would replay the writer that classification ruled out.

State: the batch row's ``status`` (``STATUS``), ``stopped`` (the member's status and reason) and
``failed_attempt`` (the saved patch, or why it could not be saved). Reads the batch rows only.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_pause_codes as pause_codes
except ImportError:
    import autocode_pause_codes as pause_codes

STATUS = "SERIAL_AFTER_FAILURE"
SETTLED: frozenset[str | None] = frozenset({"machinery", "environment"})
# Stops that keep their pause: the person's own interruption, a checkout whose owner is not confirmed gone, and a
# failure the member's own Investigator already classified as needing a step other than another Builder (a changed
# plan, the Resolver): a fresh serial Builder would replay the writer that classification ruled out.
KEPT = frozenset(
    {
        "PAUSED_INTERRUPTED",
        "PAUSED_BUILDER_CLASSIFICATION",
        # The checkout's owner is not confirmed gone, or it changed outside the member's own attempt, so its
        # contents may not be the member's alone.
        "PAUSED_ORCHESTRATOR_DRIFT",
        "PAUSED_PROCESS_CLEANUP",
        "PAUSED_PROCESS_CHECK",
        "PAUSED_OWNERSHIP",
        "PAUSED_ORCHESTRATOR_OWNERSHIP",
        "PAUSED_WORKSPACE_BUSY",
        "PAUSED_RUN_BUSY",
    }
)
PATCH = "failed-attempt.patch"


def applies(result, child=None) -> bool:
    """Whether a member's saved ``result`` is a stop AutoCode settles by building its milestone serially.

    ``child`` is the member's own saved state: a member whose run queued a step other than another Builder (its
    Investigator sent the failure to the Resolver or to a changed plan) keeps its pause, whatever status its
    worker reported for it, since a serial Builder would replay the writer that step stands in for.
    """
    if not isinstance(result, dict) or result.get("operational_block") or result.get("quota_worker"):
        return False
    if isinstance(child, dict) and (
        child.get("next_stage") not in (None, "builder") or child.get("builder_failure_hold")
    ):
        return False
    status = result.get("status")
    if not isinstance(status, str) or status in KEPT:
        return False
    return pause_codes.CODES.get(status) in SETTLED


def defer(row, result, capture) -> None:
    """Record ``row``'s stop and save its partial work; ``capture()`` returns the attempt's patch bytes."""
    row["stopped"] = {"status": result.get("status"), "reason": str(result.get("reason") or "")[:2000]}
    directory = Path(row["run_dir"])
    try:
        patch = capture()
    except Exception as error:  # noqa: BLE001 - the attempt's patch is evidence only; its loss never stops the run
        row["failed_attempt"] = {"error": f"{type(error).__name__}: {error}"[:500]}
        return
    path = directory / PATCH
    path.write_bytes(patch)
    row["failed_attempt"] = {"patch": str(path), "bytes": len(patch)}


def deferred(state: RunState, milestone_id) -> bool:
    """Whether a parallel member of this contract stopped on ``milestone_id`` and left it to a serial Builder."""
    contract = (state.get("goal_contract") or {}).get("hash")
    batches = [*(state.get("orchestration_history") or []), state.get("orchestration_batch") or {}]
    return any(
        batch.get("contract_hash") == contract
        and row.get("milestone_id") == milestone_id
        and row.get("status") == STATUS
        for batch in batches
        if isinstance(batch, dict)
        for row in batch.get("workers") or []
        if isinstance(row, dict)
    )


def summary(batch) -> str:
    """The Orchestrator's line for the members it left to a serial Builder, or ''."""
    stopped = [row for row in batch.get("workers") or [] if row.get("status") == STATUS]
    return "; ".join(
        f"Builder {row['milestone_id']} stopped ({(row.get('stopped') or {}).get('status')}) and is built next on its own"
        for row in stopped
    )
