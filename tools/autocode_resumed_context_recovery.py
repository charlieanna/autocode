"""A resumed session that ran out of context runs again in a fresh session, without asking (#4279).

A stage that resumes its role's saved session carries that whole conversation. When the provider
then refuses the request for its window, or summarizes the conversation (``PAUSED_CONTEXT_WINDOW``,
autocode_context_window), the response is rightly not accepted. But the request that did not fit
was AutoCode's own history, not the person's task: the stage's prompt carries its whole handoff
again, so the same stage in a fresh session sees everything it needs. On a live run Claude Code
compacted a Requirements session at 384,080 tokens in round 13 of a conversation, and the run asked
the person to abandon the stage or to name a model with a larger window, a question about AutoCode's
machinery.

So before that pause stands, ``recover`` sets the stopped attempt aside through the existing
abandonment boundary (which archives it, keeps its partial work and drops the role's saved session)
and runs the stage again on the same model, in a fresh session. The decision is recorded in
``session_rotations`` with the stopped attempt and the limit the provider reported, the way a
rotation before launch is (autocode_session_rotation, which normally starts the fresh session one
round earlier, before any call is spent).

It applies only to an attempt that resumed a saved session, once per session. A fresh session that
still does not fit is the person's question as before: their task or the model's window is too small
(autocode_quota_route). The compacted answer is never accepted, and the model is never changed here.
Imports only lower-level modules; the runtime is passed in, keeping this below the controller.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_context_window as context_window
    from . import autocode_quota_route as quota_route
    from . import autocode_run_status as run_status
    from . import autocode_support as support
except ImportError:
    import autocode_context_window as context_window
    import autocode_quota_route as quota_route
    import autocode_run_status as run_status
    import autocode_support as support

REASON = "A resumed session ran out of context; the stage runs again in a fresh session that carries its whole handoff"


def _window(record) -> dict:
    try:
        metrics = support.event_metrics(record["events"]) if record.get("events") else {}
    except (OSError, ValueError, TypeError):
        metrics = {}
    window = metrics.get("context_window") if isinstance(metrics, dict) else None
    return window if isinstance(window, dict) else {}


def recover(runtime, state: RunState, run_dir, workspace, error) -> bool:
    """One context stop on a resumed session, one fresh-session run of the same stage; False leaves the pause."""
    if getattr(runtime, "native_calls", None) is not None or error.status != context_window.STATUS:
        return False
    stopped = quota_route.stopped_attempt(state, failure_status=support.failure_status)
    if not stopped or not stopped.get("active") or stopped.get("workflow_job") or not stopped.get("attempt_id"):
        return False
    record = state.get("active_stage") or {}
    resumed = record.get("expected_session")
    if not isinstance(resumed, str) or not resumed:
        return False  # a fresh session did not fit: the task or the window is too small
    if any(row.get("old_session") == resumed and row.get("attempt_id") for row in state.get("session_rotations") or []):
        return False  # this session was already set aside once
    if state.get("pause_requested") or (Path(run_dir) / "pause-requested").exists():
        return False
    role = record.get("route_role", record.get("role"))
    stage = stopped.get("stage")
    runtime.timeout_recovery_guard(state)
    candidate = copy.deepcopy(state)
    window = _window(record)
    candidate.setdefault("session_rotations", []).append(
        {
            "role": role,
            "old_session": resumed,
            "at": runtime.now(),
            "reason": REASON,
            "attempt_id": stopped["attempt_id"],
            "stage": stage,
            "model": stopped.get("model"),
            **{key: window[key] for key in ("limit_tokens", "basis", "peak_request_tokens") if key in window},
        }
    )
    runtime.count_automatic_recovery(candidate)
    runtime.abandon_stage(candidate, Path(run_dir), Path(workspace), stopped["attempt_id"], actor="runner")
    phase = state.get("phase") or "PLANNING"
    if phase == "REPORT_REPAIR" and "pending_report_repair" not in candidate:
        phase = "PLANNING" if candidate.get("next_stage") in quota_route.roles.ALL_PLANNING_STAGES else "IMPLEMENTING"
    run_status.running(candidate, phase, next_stage=candidate.get("next_stage") or stage)
    runtime.write_json(Path(run_dir) / "state.json", candidate)
    cast(dict, state).clear()
    state.update(candidate)
    job = quota_route.roles.screen_name(stage or role or "", state)
    print(
        f"{job}: its resumed session ran out of context; running it again in a fresh session without asking",
        flush=True,
    )
    return True
