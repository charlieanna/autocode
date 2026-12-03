"""A planning stage whose folder changed while it read it runs again on the current source (#4300).

A read-only stage compares the source before and after it ran; when they differ its result is set aside
(``autocode.read_only_drift``) and the run paused ``PAUSED_STALE_VALIDATION``, telling the person to type
``--abandon-stage`` and then ``--resume-paused``. A coding agent working beside AutoCode edits that folder
all the time, so this asked a person about AutoCode's own machinery on ordinary use.

For the stages that plan (Requirements, the Planner and the Plan Reviewer), before a plan is approved, the
runner now does those two steps itself: the attempt is archived with its reason, and the same stage runs
again on the folder as it is now, at most ``MAX_RERUNS`` times per stage in a run. Each rerun is a ``read_only_drift_rerun`` user event,
so the run's evidence shows what changed and why the stage ran again. A planning stage writes no code and
its report is only read against the source it saw, so reading again is the whole recovery. Builder-side
stages, workflow jobs (whose recovery restores an admitted capture) and report repairs keep the pause.

A row of the shared recovery chain (autocode_recovery_dispatch); imports only lower-level modules, and
reaches the run's records through the runner it is given, which keeps it out of the import cycles.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_attempt_ledger as attempt_ledger
    from . import autocode_job_failure as job_failure
    from . import autocode_run_status as run_status
    from . import autocode_source_scope as source_scope
    from . import autocode_support as support
except ImportError:
    import autocode_attempt_ledger as attempt_ledger
    import autocode_job_failure as job_failure
    import autocode_run_status as run_status
    import autocode_source_scope as source_scope
    import autocode_support as support

STAGES = frozenset({"requirements_gather", "draft_plan", "revise_plan", "review_plan", "finalize_plan"})
MAX_RERUNS = 3
EVENT = "read_only_drift_rerun"


def recover(runtime, state: RunState, run_dir, workspace, error) -> bool:
    """Archive a planning attempt set aside for source drift and run its stage again, within the bound."""
    record = state.get("active_stage")
    if (
        getattr(error, "status", None) != "PAUSED_STALE_VALIDATION"
        or not record
        or not record.get(attempt_ledger.UNUSABLE)
        or record.get("report_only")
        or record["stage"] not in STAGES
        # Once a plan is approved, work was built on this source: an edit there may be the stage's own, and the
        # pause keeps it from being built on (the progressive review in progressive-learning-journey).
        or (state.get("goal_contract") or {}).get("approval_status") == "approved"
        or job_failure.owner(record)
        or not Path(record.get("before_ref") or "").is_file()
        or (run_dir / "pause-requested").exists()
    ):
        return False
    stage = record["stage"]
    events = state.setdefault("user_events", [])
    if sum(1 for row in events if row.get("kind") == EVENT and row.get("stage") == stage) >= MAX_RERUNS:
        return False
    before = runtime.read_json(Path(record["before_ref"]))
    after = source_scope.snapshot(workspace, state, base_snapshot=support.snapshot)
    after_path = Path(record["output"]).with_suffix(".after.json")
    runtime.write_json(after_path, after)
    changed = support.changed_paths(before, after)
    record["metrics"] = support.event_metrics(record["events"])
    runtime.account_stage(state, record)
    record.update(after_ref=str(after_path), source_revision=after["revision"], changed_files=changed)
    reason = "The folder changed while this stage read it; it runs again on the current source"
    attempt = runtime.attempt_id(record)
    originals = runtime.archive_rejected_stage(state, run_dir, record, reason)
    state.get("sessions", {}).pop(record.get("route_role", record["role"]), None)
    events.append(
        {"kind": EVENT, "actor": "runner", "at": runtime.now(), "stage": stage, "attempt_id": attempt}
        | {"changed_files": changed, "decision": reason}
    )
    phase = state.get("phase")
    run_status.running(state, "PLANNING" if phase in (None, run_status.PAUSE_PHASE) else phase, next_stage=stage)
    runtime.write_json(run_dir / "state.json", state)
    for artifact in originals:
        artifact.unlink(missing_ok=True)
    print(f"{stage}: the folder changed while it ran ({', '.join(changed[:3]) or 'source'}); running it again")
    return True
