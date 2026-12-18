"""Apply one prepared result while retaining ownership of its local checks.

The caller supplies result interpretation and holds the run lock. Activity is
persisted from the original state; speculative candidate changes are committed
only after the application and independent command cleanup both succeed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

from contextlib import nullcontext
from copy import deepcopy

try:
    from . import autocode_check_outcome as check_outcome
    from . import autocode_command_receipt as receipts
    from . import autocode_command_supervision as commands
    from . import autocode_operational_block as operational_block
    from . import autocode_run_status as run_status
    from . import autocode_runner_check as runner_check
    from .autocode_util import boundary_pause, source_unavailable
except ImportError:
    import autocode_check_outcome as check_outcome
    import autocode_command_receipt as receipts
    import autocode_command_supervision as commands
    import autocode_operational_block as operational_block
    import autocode_run_status as run_status
    import autocode_runner_check as runner_check
    from autocode_util import boundary_pause, source_unavailable


def raise_if_not_rejected(error):
    """Keep an ownership hold or a completion boundary outside ordinary rejection and archival.

    The runner sets a boundary pause's attempt aside first (autocode_run_records.set_aside_at_completion_gate:
    the completion gate, #1851, or a check that could not establish a result, #3874); a worker that already
    reconciled through the runner only re-raises.
    """
    operational_block.raise_if_blocked(error)
    if isinstance(error, receipts.OwnershipUncertain) or boundary_pause(error) or source_unavailable(error):
        raise error


def prepare(state: RunState, run_dir, stage, apply_candidate, *, persist):
    """Prepare a candidate under the outermost caller's ownership checkpoint."""
    tracking = run_dir is not None and commands.CHECKPOINT.get() is None
    if tracking:
        runner_check.clear(state, run_dir, persist)
    candidate = deepcopy(state)
    try:
        with (
            runner_check.track(state, run_dir, stage, "Checking the completed report", persist, deferred=True)
            if tracking
            else nullcontext()
        ):
            apply_candidate(candidate)
    except check_outcome.CheckUndetermined:
        # The runner's diagnosis belongs to the pause, even though the report cannot be accepted.
        run_status.record_missing_prerequisites(state, candidate.get("missing_prerequisites") or [])
        raise
    return candidate


def commit(state: RunState, run_dir, stage, apply_candidate, commit_candidate, *, persist):
    """Keep the caller's existing commit boundary after verified application."""
    candidate = prepare(state, run_dir, stage, apply_candidate, persist=persist)
    return commit_candidate(candidate)
