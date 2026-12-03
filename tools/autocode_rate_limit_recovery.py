"""Bounded automatic backoff recovery for transient provider HTTP 429 rate limits (#4391).

Retries a stopped rate-limited stage on the same route when workspace source is unchanged
and no completed turn exists. Respects Retry-After hints when present, otherwise applies
bounded backoff. Once automatic retries are exhausted, archives the final rate-limited
attempt cleanly so the run pauses resumably in PAUSED_RATE_LIMIT instead of a terminal
machinery block.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_interventions as interventions
    from . import autocode_job_failure as job_failure
    from . import autocode_run_status as run_status
    from . import autocode_source_scope as source_scope
    from . import autocode_util as util
except ImportError:
    import autocode_interventions as interventions
    import autocode_job_failure as job_failure
    import autocode_run_status as run_status
    import autocode_source_scope as source_scope
    import autocode_util as util

MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES = 3
BACKOFF_SECONDS = (15, 30, 60)
MAX_RETRY_AFTER_SECONDS = 300
MIN_RETRY_AFTER_SECONDS = 1

_RETRY_AFTER_PATTERNS = (
    re.compile(
        r"retry[-_\s]?after\s*[:=]\s*(\d+(?:\.\d+)?)\s*(ms|s|sec|secs|second|seconds|m|min|mins|minute|minutes)?\b",
        re.I,
    ),
    re.compile(
        r"(?:retry|try)\s+(?:again\s+)?(?:in|after)\s+(\d+(?:\.\d+)?)\s*(ms|s|sec|secs|second|seconds|m|min|mins|minute|minutes)\b",
        re.I,
    ),
)


def extract_retry_after(*texts: str) -> int | None:
    """Parse a bounded Retry-After wait (in whole seconds) from provider error text or events."""
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        for pattern in _RETRY_AFTER_PATTERNS:
            match = pattern.search(text)
            if not match:
                continue
            raw = float(match.group(1))
            unit = (match.group(2) or "s").lower()
            if unit == "ms":
                seconds = raw / 1000.0
            elif unit.startswith("m"):
                seconds = raw * 60.0
            else:
                seconds = raw
            clamped = max(MIN_RETRY_AFTER_SECONDS, min(MAX_RETRY_AFTER_SECONDS, int(round(seconds))))
            return clamped
    return None


def _last_clean_stage_index(state: RunState) -> int:
    stages = state.get("stages")
    if not isinstance(stages, list):
        return -1
    latest = -1
    for index, row in enumerate(stages):
        if (
            isinstance(row, dict)
            and type(row.get("exit_code")) is int
            and row["exit_code"] == 0
            and not any(row.get(flag) for flag in ("abandoned", "rejected", "timed_out", "interrupted", "runner_owned"))
        ):
            latest = index
    return latest


def _episode_marker(state: RunState, stage: str, source_revision: str) -> dict[str, Any]:
    acks = state.get("pause_acknowledgements")
    return {
        "stage": stage,
        "source_revision": source_revision,
        "after_stage_index": _last_clean_stage_index(state),
        "pause_ack_count": len(acks) if isinstance(acks, list) else 0,
    }


def _episode_retries(state: RunState, marker: dict[str, Any]) -> int:
    history = state.get("automatic_rate_limit_recoveries")
    if not isinstance(history, list):
        return 0
    return sum(
        1
        for row in history
        if isinstance(row, dict)
        and row.get("stage") == marker["stage"]
        and row.get("source_revision") == marker["source_revision"]
        and row.get("after_stage_index", -1) == marker["after_stage_index"]
        and row.get("pause_ack_count", 0) == marker["pause_ack_count"]
    )


def _archive_attempt(
    runtime, state: RunState, run_dir: Path, record: dict[str, Any], after: dict[str, Any], reason: str
):
    event_path = Path(record.get("events", ""))
    if event_path.is_file():
        record["metrics"] = runtime.support.event_metrics(event_path)
    runtime.account_stage(state, record)
    after_path = Path(record["output"]).with_suffix(".after.json")
    runtime.write_json(after_path, after)
    record.update(after_ref=str(after_path), source_revision=after["revision"], changed_files=[], abandoned=True)
    originals = runtime.archive_rejected_stage(state, run_dir, record, reason)
    route = record.get("route_role") or record.get("role")
    if route:
        state.setdefault("sessions", {}).pop(route, None)
    return originals


def recover(runtime, state: RunState, run_dir, workspace, error, *, sleep=None) -> bool:
    """Retry a stopped, non-mutating HTTP 429 stage with bounded backoff on the same route."""
    if getattr(error, "status", None) != "PAUSED_RATE_LIMIT":
        return False
    record = state.get("active_stage") or {}
    if job_failure.owner(record):
        return job_failure.recover(runtime, state, run_dir, workspace, error)
    run_dir = Path(run_dir)
    stage = record.get("original_stage") or record.get("stage")
    if (
        not isinstance(record, dict)
        or not isinstance(stage, str)
        or not stage
        or not record.get("finished_at")
        or not record.get("output")
        or not record.get("before_ref")
        or record.get("timed_out")
        or record.get("interrupted")
        or record.get("cleanup_error")
        or state.get("uncertain_artifacts")
        or state.get("pending_questions")
        or state.get("pause_requested")
        or (run_dir / "pause-requested").exists()
        or interventions.pending(run_dir)
    ):
        return False
    before_path = Path(record["before_ref"])
    event_path = Path(record.get("events", ""))
    if not before_path.is_file():
        return False
    try:
        event_text = ""
        if event_path.is_file():
            if any(event.get("type") == "turn.completed" for event in runtime.support.events(event_path)):
                return False
            event_text = event_path.read_text(errors="replace")[-16384:]
        runtime.assert_stage_stopped(record)
        before = runtime.read_json(before_path)
        after = source_scope.snapshot(workspace, state, base_snapshot=runtime.support.snapshot)
        if not before.get("revision") or runtime.support.changed_paths(before, after):
            return False
    except (OSError, ValueError, KeyError, runtime.support.Paused):
        return False

    marker = _episode_marker(state, stage, after["revision"])
    retries = _episode_retries(state, marker)
    if retries >= MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES:
        reason = (
            f"Provider rate limit (HTTP 429) persisted after {MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES} "
            "automatic retries; wait for the limit window to clear, then resume with --resume-paused."
        )
        originals = _archive_attempt(runtime, state, run_dir, record, after, reason)
        state["recovery_context"] = {
            "kind": "provider_rate_limit",
            "stage": stage,
            "events": record.get("events"),
            "source_revision": after["revision"],
            "retries_exhausted": retries,
            "instruction": "Provider rate limit persisted across automatic retries; resume once the rate limit window clears.",
        }
        run_status.pause(state, "PAUSED_RATE_LIMIT", reason, next_stage=stage, paused_at=runtime.now())
        runtime.write_json(run_dir / "state.json", state)
        for artifact in originals:
            artifact.unlink(missing_ok=True)
        raise runtime.support.Paused("PAUSED_RATE_LIMIT", reason)

    retry_after = extract_retry_after(str(error), event_text)
    delay = retry_after if retry_after is not None else BACKOFF_SECONDS[min(retries, len(BACKOFF_SECONDS) - 1)]
    retry_number = retries + 1
    reason = (
        f"Provider rate limit (HTTP 429) with unchanged workspace; automatic retry "
        f"{retry_number}/{MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES} after {delay}s on the same route"
    )
    record.update(
        automatic_recovery=True,
        rate_limit_recovery={"retry_number": retry_number, "delay_seconds": delay, "retry_after": retry_after},
    )
    originals = _archive_attempt(runtime, state, run_dir, record, after, reason)
    at = runtime.now()
    entry = {
        "at": at,
        **marker,
        "role": record.get("role"),
        "route_role": record.get("route_role") or record.get("role"),
        "events": record.get("events"),
        "retry_number": retry_number,
        "max_retries": MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES,
        "delay_seconds": delay,
        "retry_after": retry_after,
        "reason": reason,
    }
    state.setdefault("automatic_rate_limit_recoveries", []).append(entry)
    state.setdefault("user_events", []).append(
        {
            "kind": "automatic_rate_limit_recovery",
            "actor": "runner",
            "at": at,
            "stage": stage,
            "events": record.get("events"),
            "retry_number": retry_number,
            "delay_seconds": delay,
            "retry_after": retry_after,
            "reason": reason,
        }
    )
    run_status.running(state, "PLANNING" if record.get("planning") else "EXECUTING", next_stage=stage)
    runtime.write_json(run_dir / "state.json", state)
    for artifact in originals:
        artifact.unlink(missing_ok=True)
    print(
        f"{stage}: provider rate limit (HTTP 429); retry {retry_number}/{MAX_AUTOMATIC_RATE_LIMIT_RECOVERIES} "
        f"after {delay}s on the same route; failed attempt retained",
        flush=True,
    )
    (sleep or util.sleep)(delay)
    return True
