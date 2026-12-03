"""A run whose own process was stopped from outside is AutoCode's to continue, not a person's (#4358).

When the process that runs a task ends without settling its stop (an agent ended the call that started it,
a terminal closed, the host killed it), the run saves one of three pauses: the controller ended
(``PAUSED_CONTROLLER_EXIT``), its stage keeper stopped without verified cleanup (``PAUSED_PROCESS_CLEANUP``),
or the interrupted attempt was set aside (``PAUSED_STAGE_ABANDONED``). Each says its saved work is retained
and that ``--resume-paused`` continues, and the resume itself re-checks the source, the stopped processes and
the attempt it takes up. Nothing about them is a person's decision, yet the status view asked one: an agent's
``resume`` was refused with "This pause needs the person to settle its cause" and the person was shown
internal flags to type.

``settle`` turns such a need into ``continue`` with that same ``--resume-paused``, so every client takes it
the way it takes any other step AutoCode settles itself. It changes nothing else: a need that names more
than a plain resume (an attempt to set aside first, a refusal, a new run, an edit, a retry gate) keeps its
kind, and so does a cleanup stop caused by the host's own refusal to start a provider, which no resume fixes.
Pure: the state and the need in, a need out.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

# The pauses a stopped run process leaves (autocode_stop_explanations has each one's text).
INTERRUPTED = frozenset({"PAUSED_CONTROLLER_EXIT", "PAUSED_PROCESS_CLEANUP", "PAUSED_STAGE_ABANDONED"})
PERSON_PAUSES = frozenset({"PAUSED_REQUESTED", "PAUSED_INTERVENTION"})
EXTERNAL_SIGNALS = ("SIGTERM", "SIGHUP")
RESUME = "--resume-paused"
# Need fields that say only what happened; any other field qualifies the resume and keeps it the person's.
PLAIN_FIELDS = frozenset({"kind", "reason", "action"})


def _externally_stopped(state: RunState, *, background_lost: bool) -> bool:
    status = str(state.get("status") or "")
    if status in INTERRUPTED:
        return True
    reason = str(state.get("stop_reason") or "")
    if status == "PAUSED_INTERRUPTED" and any(sig in reason for sig in EXTERNAL_SIGNALS):
        return True
    return bool(background_lost and status.startswith("PAUSED_") and status not in PERSON_PAUSES)


def settle(state: RunState, need: dict, host_causes, *, background_lost: bool = False) -> dict:
    """``need``, or ``continue`` with ``--resume-paused`` when it is a plain resume of an interrupted run.

    ``host_causes`` are the stop-reason phrases of a host that refuses to start a provider at all
    (``autocode_stop_explanations.HOST_CAUSES``): resuming repeats that refusal, so it stays as it is.
    """
    if not _externally_stopped(state, background_lost=background_lost) or need.get("kind") != "resume":
        return need
    if not set(need) <= PLAIN_FIELDS or need.get("action") not in (None, RESUME):
        return need
    reason = str(state.get("stop_reason") or "")
    if any(phrase in reason for phrase in host_causes):
        return need
    return {**need, "kind": "continue", "action": RESUME}
