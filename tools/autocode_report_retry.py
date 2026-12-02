"""Recognize the retained bound that stopped report repair; never grant an attempt.

A serialization correction counts toward the failure streak but not toward the
full repair limit. A repeated failure can therefore stop repair before that
limit. Callers still authenticate the selected attempt, source and evidence,
and require an explicit retry before starting fresh validation.

A retried attempt that fails the same way extends the same streak, so the bound
stops it before any correction or repair runs. That fresh attempt is then the
rejected attempt a further explicit retry names, never an earlier repair.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_failures as failures
    from . import autocode_format_rejection as format_rejection_mod
except ImportError:
    import autocode_failures as failures
    import autocode_format_rejection as format_rejection_mod


RETRYABLE_ERRORS = (
    "OpenCode final message is not a JSON report; inspect the saved raw events",
    "Check is not supported by an exact executed Validator event",
)


def retryable(error) -> bool:
    """Whether a rejection is a provider format rejection or one of RETRYABLE_ERRORS (with optional ': ' detail)."""
    return isinstance(error, str) and (
        format_rejection_mod.is_format_rejection(error, with_detail=True)
        or any(error == known or error.startswith(known + ": ") for known in RETRYABLE_ERRORS)
    )


def rejected_attempt(state: RunState, *, pending=None):
    """The latest rejected attempt of the pending repair, or None: its latest report-only repair,
    or the original itself when no correction or repair followed it and it is still the last
    attempt of its failure ledger entry (bounded_failure decides whether the bound stopped it)."""
    pending = state.get("pending_report_repair") or {} if pending is None else pending
    if pending.get("latest_rejected"):
        return pending["latest_rejected"]
    original = pending.get("original") or {}
    entry = (state.get("failure_history") or {}).get(original.get("failure_key")) or {}
    if (
        pending.get("attempts") == 0
        and not pending.get("correction_attempted")
        and original.get("rejected")
        and original.get("failure_attempt")
        and (entry.get("attempts") or [None])[-1] == original["failure_attempt"]
    ):
        return original
    return None


def bounded_failure(state: RunState, limit):
    """Whether this pending repair reached its full-repair or exact failure bound."""
    pending = state.get("pending_report_repair") or {}
    return bounded_failure_evidence(state, pending, limit) and (
        pending.get("attempts") == limit or state.get("status") == "PAUSED_REPEATED_FAILURE"
    )


def bounded_failure_evidence(state: RunState, pending, limit):
    """The retained input's bound; its caller separately owns command admission."""
    used = pending.get("attempts")
    if type(limit) is not int or not 1 <= limit <= 2 or type(used) is not int or not 0 <= used <= limit:
        return False
    if used == limit:
        return True
    original = pending.get("original") or {}
    rejected = rejected_attempt(state, pending=pending) or {}
    key = original.get("failure_key")
    entry = (state.get("failure_history") or {}).get(key) or {}
    identity = entry.get("identity") or {}
    return bool(
        key
        and rejected.get("failure_key") == key
        and failures.key(identity) == key
        and identity.get("stage") == original.get("stage")
        and identity.get("artifact_hash") == original.get("source_revision")
        and failures.stalled(entry)
    )
