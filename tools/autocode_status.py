"""Durable, bounded task updates for the terminal conversation."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import datetime as dt
import hashlib
import json

try:
    from . import autocode_internal_failure_view as operational_hold_view
    from . import autocode_resolver_human as human
    from . import autocode_roles as roles
except ImportError:
    import autocode_internal_failure_view as operational_hold_view
    import autocode_resolver_human as human
    import autocode_roles as roles

# Re-exported for callers that still ask for the table; names live in autocode_roles.
ROLES = {stage: roles.screen_name(stage) for stage in roles.STAGE_JOB}


def role_name(stage, state: RunState | None = None):
    """Screen name for a stage code name: 'builder' -> 'Builder'.

    Report repair stays the same job. Pass ``state`` so a stage that does more than
    one job can name the job being done (reviewer routing's review_checkpoint is
    Tester, not the Plan Reviewer's plan job).
    """
    return roles.screen_name(stage, state)


def _model(active):
    route = active.get("launch_route") or {}
    if route.get("model"):
        return str(route["model"])
    command = active.get("command")
    if not isinstance(command, list):
        return None
    for flag in ("--model", "-m"):
        if flag in command and command.index(flag) + 1 < len(command):
            return str(command[command.index(flag) + 1])
    return None


def _automatic_abandonment(state: RunState):
    """Whether the latest abandonment event belongs to this recovery checkpoint."""
    selected = (state.get("recovery_context") or {}).get("attempt_id")
    if not selected:
        return False
    for event in reversed(state.get("user_events") or []):
        if event.get("kind") == "stage_abandoned":
            return event.get("attempt_id") == selected and event.get("actor") == "runner"
    return False


def record(state: RunState, *, timestamp=None):
    if not all(key in state for key in ("task", "workspace", "status")):
        return None
    timestamp = timestamp if timestamp is not None else dt.datetime.now(dt.UTC).timestamp()
    check = state.get("active_runner_check") or {}
    active = state.get("active_stage") or check
    stage = active.get("stage") or state.get("next_stage") or ""
    role = role_name(stage, state) or "Runner"
    task = state.get("current_task") or {}
    turn = (state.get("turns") or [{}])[-1]
    task_label = task.get("objective") or turn.get("say") or "Working on the task."
    activity = active.get("activity") or {}
    batch = state.get("orchestration_batch") or {}
    workers = [(w.get("milestone_id"), w.get("status")) for w in batch.get("workers", [])]
    public = human.current(state)
    request = public["request"] if public else {}
    questions = public["questions"] if public else []
    status = state["status"]
    signature = hashlib.sha256(
        json.dumps(
            [
                status,
                stage,
                state.get("iteration"),
                task.get("id"),
                task_label,
                bool(active),
                active.get("started_at"),
                active.get("name"),
                workers,
                state.get("stop_reason"),
                request,
                questions,
                public.get("request_id") if public else None,
                check.get("phase") or check.get("summary"),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    previous = state.get("progress_checkpoint") or {}
    changed = previous.get("signature") != signature
    heartbeat = (
        status == "RUNNING"
        and (bool(active) or batch.get("status") == "BUILDING")
        and timestamp - previous.get("at", 0) >= 60
    )
    if not changed and not heartbeat:
        if (
            status == "RUNNING"
            and check
            and not state.get("active_stage")
            and check.get("summary")
            and (messages := state.get("progress_messages"))
            and isinstance(messages[-1], dict)
            and messages[-1].get("speaker") == "Runner"
        ):
            messages[-1]["text"] = (
                f"{check['summary']}. This check runs locally before the Validator; no model is active."
            )
            messages[-1]["created_at"] = dt.datetime.fromtimestamp(timestamp, dt.UTC).isoformat()
        return None
    if status in ("TASK_COMPLETE", "COMPLETE"):
        text = "Task complete. Acceptance checks and required reviews are recorded."
    elif status == "WAITING_FOR_DEPENDENCY":
        text = state.get("stop_reason") or "Waiting for prerequisite delivery. No user action needed."
    elif status == "DRY_RUN":
        text = "Dry run complete. No providers were launched."
    elif failure := operational_hold_view.presentation(state, include_hold=True):
        text = failure["what_happened"]
    elif status.endswith("REWORK_REQUIRED"):
        text = "Design rework limit reached. Inspect the saved review before continuing."
    elif status == "RESOLVER_PENDING" or (status in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL") and not public):
        role = roles.SCREEN["resolver"]
        text = "The Resolver is deciding the next step. Nothing is needed from you yet."
    elif status == "PAUSED_STAGE_ABANDONED" and not public and _automatic_abandonment(state):
        # Recovery saves the archive before continuing, so a crash leaves a safe pause.
        # Announce the completed archival action, not a manual resume that is not needed.
        text = "Attempt set aside for automatic recovery; partial work retained."
    elif status.startswith("PAUSED") or status in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL", "BLOCKED"):
        detail = (
            request.get("question")
            or request.get("decision_needed")
            or state.get("error")
            or state.get("stop_reason")
            or "; ".join(q.get("question", "") for q in questions)
            or ("Review the proposed brief." if status == "AWAITING_GOAL_APPROVAL" else "Inspect the saved checkpoint.")
        )
        text = f"{status.replace('_', ' ').title()}: {detail}"
        last = (state.get("stages") or [{}])[-1]
        operational_hold = (
            last.get("runner_owned")
            and last.get("decision", {}).get("action") == "hold"
            and last.get("receipt", {}).get("scope") == "operational_diagnostic"
            and not state.get("pending_questions")
            and request.get("kind", "none") == "none"
        )
        if public:
            # The job's screen name (autocode_roles), never the unit, and no token: a client shows the
            # plan or the question with its own named action.
            role = roles.SCREEN["resolver"]
            text = "Resolver: " + detail
            text += " Review the proposed plan." if public["scope"] == "goal_approval" else " Answer its question."
        elif operational_hold:
            text += " The Resolver is deciding whether this needs you."
    elif check:
        role = "Runner"
        text = check["summary"] + ". This check runs locally before the Validator; no model is active."
    else:
        shown = _model(active) if active else None
        text = f"{role}{' started' if active else ' queued'}: " + task_label
        if shown:
            text += f" [{shown}]"
        if activity:
            text += f" Activity: {activity.get('activity', 'waiting for provider').replace('_', ' ')}."
            if activity.get("elapsed_seconds") is not None:
                text += f" Stage elapsed: {activity['elapsed_seconds']:g}s."
        if workers:
            text += " Builders: " + "; ".join(f"{mid}: {saved}" for mid, saved in workers) + "."
        if stage.endswith("_report_repair"):
            text += " Repairing the saved report format."
    messages = state.setdefault("progress_messages", [])
    # Heartbeats replace the current heartbeat, avoiding a message every minute in history.
    if not changed and messages and messages[-1].get("kind") == "heartbeat":
        messages.pop()
    sequence = state.get("progress_sequence", 0) + 1
    entry = {
        "id": f"progress-{sequence}",
        "role": "assistant",
        "speaker": role,
        "created_at": dt.datetime.fromtimestamp(timestamp, dt.UTC).isoformat(),
        "text": text,
        "kind": "transition" if changed else "heartbeat",
    }
    messages.append(entry)
    state["progress_messages"] = messages[-100:]
    state["progress_sequence"] = sequence
    state["progress_checkpoint"] = {"signature": signature, "at": timestamp}
    return entry


def _ledger_delivery_timing(state: RunState, delivery_timing, now):
    """The run's delivery timing for its usage.jsonl row (#4381), once the run has stopped moving.

    A running run's elapsed time changes at every checkpoint, which would rewrite its ledger row each
    time; its row takes the timing when it completes, pauses or waits for the person. Best effort: a
    failure leaves the row without it, never fails the checkpoint."""
    if state.get("status") == "RUNNING":
        return None
    try:
        return delivery_timing.project(state, now, state.get("status") in ("TASK_COMPLETE", "COMPLETE"))
    except Exception:  # noqa: BLE001 - measurement only; the ledger reports it as not recorded
        return None


def persist(path, state: RunState, *, before_commit=None, after_commit=None):
    """Publish an update only after its checkpoint is durably saved."""
    import sys

    try:
        from . import autocode_activity_log as activity_log
        from . import autocode_checkpoints as checkpoints
        from . import autocode_delivery_timing as delivery_timing
        from . import autocode_usage as token_usage
        from . import autocode_util as util
    except ImportError:
        import autocode_activity_log as activity_log
        import autocode_checkpoints as checkpoints
        import autocode_delivery_timing as delivery_timing
        import autocode_usage as token_usage
        import autocode_util as util
    try:
        from . import autocode_changeset_barrier as changeset_barrier
        from . import autocode_code_checkpoints as code_checkpoints
    except ImportError:
        import autocode_changeset_barrier as changeset_barrier
        import autocode_code_checkpoints as code_checkpoints
    code_checkpoints.update(state, util.Path(path).parent)
    checkpoints.update(state)
    entry = record(state)
    with changeset_barrier.checkpoint(path, state):
        if after_commit is None and before_commit is None:
            util.atomic_json(path, state)
        else:
            util.atomic_json(path, state, before_commit=before_commit, after_commit=after_commit)
    activity_log.record(path, state)
    token_usage.record(path, state, delivery_timing=_ledger_delivery_timing(state, delivery_timing, util.now()))
    # Publication uses the durable owned checkpoint, not a model's prose. Its
    # adapter imports only domain helpers and never the completion/controller.
    try:
        from . import autocode_evidence_export as evidence_export
        from . import autocode_evidence_provenance as evidence_provenance
        from . import autocode_run_view as run_view
    except ImportError:
        import autocode_evidence_export as evidence_export
        import autocode_evidence_provenance as evidence_provenance
        import autocode_run_view as run_view
    if state.get("status") in evidence_export.COMPLETE and evidence_export.publish(
        util.Path(path).parent, state, run_view.view(state), evidence_provenance.projection(state.get("settings") or {})
    ):
        util.atomic_json(path, state)
    try:
        from . import autocode_project_memory_lifecycle as project_memory_lifecycle
    except ImportError:
        import autocode_project_memory_lifecycle as project_memory_lifecycle
    if project_memory_lifecycle.publish(path, state):
        util.atomic_json(path, state)
    try:
        from . import autocode_project_notes_lifecycle as project_notes_lifecycle
    except ImportError:
        import autocode_project_notes_lifecycle as project_notes_lifecycle
    # An Investigator's receipted notes reach the project only after its investigation is saved (#2943).
    if project_notes_lifecycle.publish(path, state):
        util.atomic_json(path, state)
    try:
        from . import autocode_controller_owner as controller_owner
    except ImportError:
        import autocode_controller_owner as controller_owner
    controller_owner.checkpoint(path, state)
    if entry:
        print(entry["text"], file=sys.stderr, flush=True)
