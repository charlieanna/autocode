"""Durable-intervention application policy for feedback, pause and stop.

One purpose: decide how accepted intervention requests apply to saved run state,
and keep an applied stop in force. An applied stop receipt is terminal for the
life of the run: no later feedback, pause, resumed pause, user action, restart
or automatic recovery may supersede it or relaunch a stage, the stopped run is
never marked complete, and a stop receipt never receives a resumed_at stamp.
The saved status stays the existing PAUSED_INTERVENTION boundary status with a
stop-specific reason; no new state.json status is invented.

A pause that lands on a run already held at another pause does not replace it:
pause_intent records the pause it interrupted, and --resume-paused returns the
run there (resume_interrupted), so that pause's own authority still decides
whether anything launches (#486). A later pause keeps the pause the first one
interrupted, and queued feedback keeps an operational pause it does not
acknowledge. An invocation that released the held pause with its own authority
before applying the batch passes released=True: nothing is held then.

This module sits below the controllers: it imports only autocode_util,
autocode_interventions, autocode_goals, autocode_pause_authority, autocode_roles,
autocode_run_messages and autocode_run_status, never the
runner, autopilot, or a module that imports them. The state writer and clock
are passed in.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .autocode_run_state import RunState

from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    from . import autocode_goals as goals
    from . import autocode_interventions as interventions
    from . import autocode_pause_authority as pause_authority
    from . import autocode_roles as roles
    from . import autocode_run_messages as run_messages
    from . import autocode_run_status as run_status
    from . import autocode_util as util
except ImportError:
    import autocode_goals as goals
    import autocode_interventions as interventions
    import autocode_pause_authority as pause_authority
    import autocode_roles as roles
    import autocode_run_messages as run_messages
    import autocode_run_status as run_status
    import autocode_util as util


STOP_KIND = "stop"
STOP_STATUS = "PAUSED_INTERVENTION"
STOP_REASON = "Durable stop applied at a saved boundary; this run launches no further stages."
CONTROLLER_FEATURES = {
    "supports_stop": True,
    "supports_messages": True,
    "supports_message_context": True,
    "supports_stop_now": True,
    "supports_message_now": True,
}
# A pause that ended the running step (#3263): the step's partial work and logs are kept, and resuming runs it again.
STOPPED_NOW_REASON = (
    "Stopped by you. The step that was running was ended; its partial work and logs are kept. Resume runs it again."
)


# The actor of a stop AutoCode records itself when it cannot continue (#2485), never a person's request.
RUNNER_ACTOR = "autocode"


def is_stop_receipt(receipt: Any) -> bool:
    return isinstance(receipt, dict) and receipt.get("kind") == STOP_KIND


def applied_stop(state: RunState) -> dict[str, Any] | None:
    """The applied kind-stop receipt, if one stands. Terminal for the run's life."""
    for receipt in state.get("applied_interventions") or []:
        if is_stop_receipt(receipt):
            return receipt
    return None


def pending_stop(run_dir: Path) -> dict[str, Any] | None:
    """The earliest stop request still waiting in the inbox, if any.

    A stop recorded before a crash stays durable there; the owner applies it at
    the next saved boundary. An unreadable inbox holds no authoritative stop,
    so it reads as none rather than blocking reconciliation of the real error.
    """
    try:
        requests = interventions.pending(run_dir)
    except interventions.InterventionError:
        return None
    return next(
        (
            item
            for item in sorted(requests, key=lambda row: row.get("order", 0))
            if isinstance(item, dict) and item.get("kind") == STOP_KIND
        ),
        None,
    )


def outcome(state: RunState) -> dict[str, Any] | None:
    """The finished, failed outcome AutoCode recorded when it could not continue, if one stands."""
    receipt = applied_stop(state)
    value = receipt.get("outcome") if receipt and receipt.get("actor") == RUNNER_ACTOR else None
    return value if isinstance(value, dict) else None


def stop_reason(state: RunState) -> str:
    ended = outcome(state)
    if ended and isinstance(ended.get("reason"), str) and ended["reason"]:
        return f"{run_status.ENDED_PREFIX}{ended_sentence(ended)} This run launches no further stages."
    return STOP_REASON


def ended_sentence(ended: dict[str, Any]) -> str:
    """The recorded reason of an ended run as a sentence a person reads, with the checks still failing.

    A recorded reason is a clause ("Implementation remains blocked after ..."): it is ended with a full
    stop, and the checks its evidence records as still failing (autocode_builder_policy's
    ``failing_checks``) are named, so the stop says what failed and not only that retries ran out.
    """
    reason = str(ended.get("reason") or "").rstrip()
    if reason and not reason.endswith((".", "!", "?")):
        reason += "."
    recorded = ended.get("evidence")
    evidence: dict[str, Any] = recorded if isinstance(recorded, dict) else {}
    checks = [
        item[len("check:") :]
        for item in evidence.get("failing_checks") or ()
        if isinstance(item, str) and item.startswith("check:") and len(item) > len("check:")
    ]
    if checks and not any(check in reason for check in checks):
        reason += " Still failing: " + ", ".join(checks) + "."
    return reason


def end(state: RunState, reason: str, evidence: dict[str, Any], *, at: str) -> None:
    """End the run with a finished, failed outcome AutoCode decided itself (#2485).

    For a stop no automatic step can get past, where asking a person would hand them AutoCode's
    machinery (AGENTS.md "What a person is asked"). The outcome is an applied stop receipt, so
    every rule that keeps a person's stop in force keeps this one, and it records ``reason`` and
    ``evidence`` (the incident and its evidence packet) where the view and the report read them.
    It is idempotent for the same outcome.
    """
    if applied_stop(state) is not None:
        return
    ended = {"result": "could_not_finish", "reason": reason, "evidence": evidence}
    receipt = {
        "id": "autocode-outcome-" + util.digest(ended)[:16],
        "kind": STOP_KIND,
        "text": "",
        "actor": RUNNER_ACTOR,
        "outcome": ended,
        "applied_at": at,
    }
    saved = state.get("runner")
    if isinstance(saved, dict) and saved.get("commit"):
        # The AutoCode code that ended the run, as its last save stamped it: a later one may resume it (#4328).
        receipt["runner"] = saved["commit"]
    state.setdefault("applied_interventions", []).append(receipt)
    state["stop_intent"] = {"request_ids": [receipt["id"]], "applied_at": at, "actor": RUNNER_ACTOR}
    assert_stopped(state)


def reopen_cause(state: RunState, *, runner: str | None, source_revision: str | None) -> str | None:
    """Why a person's resume may reopen the run AutoCode ended itself (#4328), or None.

    AutoCode ends a run (``end``) when it cannot get past a stop on its own. When the stop came from
    AutoCode's own gate, or from the project or host, the person fixes that and resumes; before, the run
    stayed ended and the work (3.7 h and $12.76 in #4328) had to start over. A resume reopens the run when
    something it can observe has changed since the end: the AutoCode code (``runner``, its commit), or the
    project's files (``source_revision`` against the source the last stage saw). With neither changed, the
    same stop would only repeat, so the run stays ended. A person's own stop is never reopened.
    """
    receipt = applied_stop(state)
    if not receipt or receipt.get("actor") != RUNNER_ACTOR:
        return None
    saved = state.get("runner")
    ended = receipt.get("runner", saved.get("commit") if isinstance(saved, dict) else None)
    if runner and ended and runner != ended:
        return f"AutoCode changed since it ended this run ({ended[:12]} -> {runner[:12]})"
    seen = next(
        (row.get("source_revision") for row in reversed(state.get("stages") or []) if row.get("source_revision")), None
    )
    if source_revision and seen and source_revision != seen:
        return "The project's files changed since AutoCode ended this run"
    return None


def reopen(state: RunState, cause: str, *, at: str) -> None:
    """Set aside the stop AutoCode recorded, keeping it in the run's events, so the resume continues."""
    receipt = applied_stop(state)
    state["applied_interventions"] = [row for row in state.get("applied_interventions") or [] if row is not receipt]
    if (state.get("stop_intent") or {}).get("request_ids") == [(receipt or {}).get("id")]:
        state.pop("stop_intent", None)
    state.setdefault("user_events", []).append(
        {"kind": "run_reopened", "actor": "user_cli", "at": at, "reason": cause, "ended": receipt}
    )
    # The stage that could not finish runs again from here, with the approved plan and its evidence kept.
    evidence = ((receipt or {}).get("outcome") or {}).get("evidence") or {}
    stage = evidence.get("stage") if isinstance(evidence.get("stage"), str) else state.get("next_stage")
    approved = (state.get("goal_contract") or {}).get("approval_status") == "approved"
    run_status.running(state, "EXECUTING" if approved else "PLANNING", next_stage=stage)


def assert_stopped(state: RunState) -> bool:
    """Re-assert the stop boundary in saved state; return whether anything changed.

    A stop must never be reported complete, and a drift introduced by an older
    writer is corrected here rather than trusted.
    """
    fields = ("status", "phase", "stop_reason")
    before = [state.get(field) for field in fields]
    run_status.pause(state, STOP_STATUS, stop_reason(state))
    changed = before != [state.get(field) for field in fields]
    if state.get("status") != "TASK_COMPLETE":
        completion_fields: tuple[Literal["completed_at", "completion_actor", "final_decision"], ...] = (
            "completed_at",
            "completion_actor",
            "final_decision",
        )
        for field in completion_fields:
            if state.pop(field, None) is not None:
                changed = True
    return changed


def state_writer(ordinary_write: Callable, persist_stopped: Callable) -> Callable:
    """Preserve a terminal Stop while retaining the normal checkpoint journal.

    Ordinary writes keep their existing normalization. A retained human proposal
    cannot normalize an applied Stop into a resumable resolver state. Persistence
    is injected so this policy module does not import the shared state writer.
    """

    def write(path, value, *, before_commit=None, after_commit=None):
        if Path(path).name == "state.json" and isinstance(value, dict):
            value.setdefault("intervention_capability", {}).update(CONTROLLER_FEATURES)
            if applied_stop(value):
                assert_stopped(value)
                return (
                    persist_stopped(path, value, before_commit=before_commit, after_commit=after_commit)
                    if after_commit is not None or before_commit is not None
                    else persist_stopped(path, value)
                )
        return (
            ordinary_write(path, value, before_commit=before_commit, after_commit=after_commit)
            if after_commit is not None or before_commit is not None
            else ordinary_write(path, value)
        )

    return write


def refuse_admission(state: RunState) -> None:
    """Refuse one stage admission while an applied stop stands."""
    if applied_stop(state) is not None:
        assert_stopped(state)
        raise util.Paused(STOP_STATUS, stop_reason(state))


def refuse_before_configure(write_json: Callable, state: RunState, state_path: Path) -> int | None:
    """The CLI's terminal-stop refusal before run setup configures the invocation.

    Some resume flags (the --resume-paused gated family, for example
    --accept-transport-change) are refused by their own earlier configuration
    validation, which would hide the saved stop reason. The CLI applies this
    refusal first, so the whole gated family reports the saved reason with the
    stopped boundary intact. Returns the exit code, or None to continue.
    """
    if applied_stop(state) is None:
        return None
    if assert_stopped(state):
        write_json(state_path, state)
    print(f"{state['status']}: {state['stop_reason']}")
    return 2


def interrupted_pause(state: RunState) -> dict[str, Any] | None:
    """The pause an intervention applied now would interrupt; None when the run is not held.

    An earlier pause intervention not yet resumed already names the pause it interrupted: a
    second one keeps that pause, never its own (#486 review).
    """
    if interventions.pending_admission_pause(state.get("status"), state.get("stop_reason")):
        # The accepted inbox is what stopped admission. Its successful consumption
        # resolves that boundary; retain an older independent hold, if one exists.
        intent = state.get("pause_intent") or {}
        held = intent.get("held_pause")
        return dict(held) if held and not intent.get("acknowledged_at") else None
    return pause_authority.interrupted(state) or pause_authority.held_pause(state, own_status=STOP_STATUS)


def boundary_effects(
    state: RunState,
    consumed: list[dict[str, Any]],
    now: Callable[[], str],
    interrupted: dict[str, Any] | None = None,
) -> None:
    """Apply pause and stop effects at the saved step boundary.

    Pause keeps its resumable semantics (pause_intent, acknowledged on resume).
    Stop records its terminal marker and keeps the existing PAUSED_INTERVENTION
    boundary status with a stop-specific reason; it wins over any pause in the
    same batch and applies even alongside feedback. ``interrupted`` is the pause
    holding the run before the batch (interrupted_pause, read before feedback
    replaced the status): a pause keeps it, and so does feedback when that pause
    is an operational one feedback does not acknowledge.
    """
    pauses = [item for item in consumed if item["kind"] == "pause"]
    stops = [item for item in consumed if is_stop_receipt(item)]
    feedback = [item for item in consumed if item["kind"] == "feedback"]
    messages = [item for item in consumed if item["kind"] == "message"]
    held = None
    if (
        interrupted
        and not stops
        and (
            pauses
            or (
                feedback
                and pause_authority.operational(interrupted["status"])
                and not (interrupted.get("feedback") or interrupted["status"] in pause_authority.FEEDBACK_ACKNOWLEDGES)
            )
        )
    ):
        held = interrupted
    if pauses or held:
        state["pause_intent"] = {
            "request_ids": [item["id"] for item in pauses or feedback],
            "applied_at": now(),
            "acknowledged_at": None,
            "next_stage": state.get("next_stage"),
        }
        if held:  # Read by resume_interrupted: resuming returns to the pause this batch interrupted.
            state["pause_intent"]["held_pause"] = held
    if stops:
        state["stop_intent"] = {"request_ids": [item["id"] for item in stops], "applied_at": now()}
    if stops:
        run_status.pause(state, STOP_STATUS, STOP_REASON)
    elif not feedback and any(item.get("now") is True for item in pauses):
        run_status.pause(state, STOP_STATUS, STOPPED_NOW_REASON)
    elif not feedback and (pauses or not messages):
        run_status.pause(state, STOP_STATUS, "Queued pause was applied; explicitly resume when ready.")
    if held:
        # Any pause is returned to; only an operational one then waits for its own authority.
        returned = (
            f"{held['status']} still holds the run: --resume-paused returns to it, and only its own "
            "authority releases it."
            if pause_authority.operational(held["status"])
            else f"--resume-paused returns to {held['status']} first, and its own resume rules apply."
        )
        state["stop_reason"] = f"{state.get('stop_reason', '')} {returned}".strip()
    # A completion proposal is retained in its report, but cannot commit while
    # an earlier accepted pause is still awaiting explicit continuation.
    if state.get("next_stage") is None and (pauses or stops or feedback):
        state["next_stage"] = "review_completion"
    if state.get("status") != "TASK_COMPLETE":
        state.pop("completed_at", None)
        state.pop("completion_actor", None)
        state.pop("final_decision", None)
    if messages and not pauses and not stops:
        if (
            not feedback
            and not held
            and (
                interventions.pending_admission_pause(state.get("status"), state.get("stop_reason"))
                # A message sent now ended the running step (#3259): the person asked for their message, not a
                # pause, so the run goes straight to it. The ended step stays next, with its partial work.
                or (
                    any(item.get("now") is True for item in messages)
                    and state.get("status") == STOP_STATUS
                    and state.get("stop_reason") == STOPPED_NOW_REASON
                )
            )
        ):
            # Only this queued message held the launch, and taking it resolves that boundary (#3259): the run
            # was running, so it continues, and a question returns to a running run, not to this pause.
            stage = state.get("next_stage")
            run_status.running(state, "PLANNING" if stage in roles.ALL_PLANNING_STAGES else "EXECUTING")
        run_messages.activate(state)
        if state.get("status") == "RUNNING":
            state["stop_reason"] = "Message saved; continuing with its conversation at the next safe boundary."


def acknowledge_pause(state: RunState, at: str) -> None:
    """Record an explicit resume on the pause intent and its pause receipts; never on a stop receipt."""
    if state.get("pause_intent") and not state["pause_intent"].get("acknowledged_at"):
        state["pause_intent"]["acknowledged_at"] = at
    for receipt in state.get("applied_interventions", []):
        if isinstance(receipt, dict) and not receipt.get("resumed_at") and not is_stop_receipt(receipt):
            receipt["resumed_at"] = at


def pause_frontier(state: RunState):
    """The applied pause an invocation may explicitly resume, not later input."""
    intent = state.get("pause_intent") or {}
    return (tuple(intent.get("request_ids") or ()), intent.get("applied_at")) if intent else None


def hold_newer_pause(state: RunState, frontier) -> bool:
    """A pause accepted during reconciliation supersedes the earlier resume."""
    intent = state.get("pause_intent") or {}
    if not intent or intent.get("acknowledged_at") or pause_frontier(state) == frontier or applied_stop(state):
        return False
    run_status.pause(state, STOP_STATUS, "Queued pause was applied; explicitly resume when ready.")
    if state.get("next_stage") is None:
        state["next_stage"] = "review_completion"
    state.pop("completed_at", None)
    state.pop("completion_actor", None)
    state.pop("final_decision", None)
    return True


def resume_interrupted(state: RunState, at: str) -> bool:
    """--resume-paused on a pause that interrupted another: acknowledge it and return to that pause.

    The interrupted pause keeps its own resume rules (an operational request, a bound to change);
    the caller applies them next, in the same invocation. Returns whether the run went back.
    """
    intent = state.get("pause_intent") or {}
    held = intent.get("held_pause") or {}
    if (
        applied_stop(state) is not None
        or state.get("status") != STOP_STATUS
        or intent.get("acknowledged_at")
        or not str(held.get("status", "")).startswith("PAUSED_")
    ):
        return False
    acknowledge_pause(state, at)
    run_status.pause(
        state,
        held["status"],
        held.get("stop_reason") or "The pause this intervention interrupted is still in force.",
    )
    return True


def metadata(workspace: Path, run_dir: Path, state: RunState) -> dict[str, Any]:
    """Return read-only inbox state without creating its inbox or lock file."""
    runner_capability = state.get(
        "intervention_capability",
        {"supported": False, "reason": "The recorded runner predates intervention consumption"},
    )
    try:
        inspection = interventions.inspect(workspace, run_dir)
        pending = inspection["requests"]
        error = None
    except interventions.InterventionError as exc:
        pending = []
        error = {"code": exc.code, "message": str(exc)}
    blocked = []
    if state.get("active_stage"):
        blocked.append("active_stage_requires_reconciliation")
    if state.get("intervention_ack_pending"):
        blocked.append("acknowledgement_pending")
    return {
        "inspector_capability": {"supported": True, "version": interventions.INBOX_VERSION},
        "runner_capability": runner_capability,
        "pending_count": len(pending),
        "pending_ids": [item["id"] for item in pending],
        "pause_intent": state.get("pause_intent"),
        "stop_intent": state.get("stop_intent"),
        "applied_receipts": state.get("applied_interventions", []),
        "blocked_conditions": blocked,
        "inbox_error": error,
    }


def consume(
    state: RunState,
    run_dir: Path,
    workspace: Path,
    *,
    write_json: Callable[[Path, Any], None],
    now: Callable[[], str],
    lock_held: bool = False,
    released: bool = False,
) -> bool:
    """Commit receipt effects and identity together before clearing the inbox.

    Every stage admission funnel passes through here, so an applied stop refuses
    admission before any provider is launched. The initial application of a
    pending stop happens at the saved step boundary exactly like a pause: the
    in-flight step's result is already committed with the same state write.
    ``released``: this invocation already released the held pause with that
    pause's own authority, so the batch interrupts nothing (#486 review).
    """
    applied = applied_stop(state)
    if applied is not None:
        assert_stopped(state)
        if applied.get("actor") != RUNNER_ACTOR:
            # A person's stop keeps every later boundary refused (ac26). The runner's own
            # outcome (#2485, #2597) rides its deciding boundary commit: the classification
            # apply that ends the run is the step whose save makes the outcome durable, and
            # every admission gate (refuse_admission, the status checks) still refuses after.
            raise util.Paused(STOP_STATUS, stop_reason(state))
    interrupted = None if released else interrupted_pause(state)  # before feedback replaces the status

    def write_state():
        write_json(run_dir / "state.json", state)

    def apply_feedback(receipt, applied_receipt):
        pending = state.pop("pending_report_repair", None)
        if pending:
            state.setdefault("report_repair_archive", []).append(
                {"reason": "Superseded by applied user feedback", "receipt_id": receipt["id"], "repair": pending}
            )
        goals.apply_intervention_feedback(state, receipt, applied_receipt)

    def apply_boundary_effects(consumed_now):
        boundary_effects(state, consumed_now, now, interrupted)

    consumed = bool(
        interventions.consume(
            run_dir,
            state,
            write_state=write_state,
            apply_feedback=apply_feedback,
            apply_message=lambda receipt, applied: run_messages.receive(state, receipt),
            before_commit=apply_boundary_effects,
            lock_held=lock_held,
        )
    )
    if not consumed and run_messages.activate(state):
        state["stop_reason"] = "Message saved; continuing with its conversation at the next safe boundary."
        write_state()
        return True
    return consumed
