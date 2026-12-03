"""Record a finished attempt that left artifacts but no state record, so the next launch can go on (#4442).

A live run (2026-12-02) cut a Tester report repair at the output cap. Its provider stopped and its
artifacts stayed under ``iterations/005/validator-report-repair-03``, but no stage record was saved and
nothing archived them. The next launch of that stage counted the saved records, took the same attempt
number, and ``autocode_artifacts.reserve`` paused PAUSED_UNCERTAIN_STAGE ("Existing stage artifacts require
reconciliation"). No path settled it: ``--abandon-stage`` needs an active attempt, and there was none.
That is a pause about AutoCode's own machinery (AGENTS.md, "What a person is asked").

Whatever dropped the record, the collision is settled from what can be observed, before the launch
reserves its stem. ``settle`` records the attempt as an interrupted, abandoned one and archives its files
through the same boundary a rejected attempt uses (``autocode_run_records.archive_rejected_stage``), with
its usage read from its own event log, only when all of these hold:

- the run has no active attempt (one that is active is reconciled by its own recovery, never here);
- no saved record names these files (a record that does is a different inconsistency: the pause stands);
- every process its supervision receipt names has exited, or it has no receipt, so no provider ever ran
  (the keeper writes the receipt before the provider can exec).

The decision is a ``reconciliation_notes`` row and an ``orphaned_attempt`` field on the archived record,
so the report shows it. Otherwise ``settle`` changes nothing and the reservation's pause stands.

Layer: runtime helper over the run records; imports no controller module.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_artifacts as artifacts
    from . import autocode_process as processes
    from . import autocode_run_records as records
    from . import autocode_support as support
except ImportError:
    import autocode_artifacts as artifacts
    import autocode_process as processes
    import autocode_run_records as records
    import autocode_support as support

REASON = "Finished attempt left artifacts without a stage record; recorded as interrupted and archived (#4442)"
_PATH_KEYS = ("output", "events", "prompt", "reported_output", "response_text")


def _referenced(state: RunState) -> set[str]:
    """Every artifact path a saved record of this run names, before or after it was archived."""
    named: set[str] = set()
    for key in ("stages", "history"):
        for row in state.get(key) or []:
            if not isinstance(row, dict):
                continue
            named.update(str(row[name]) for name in _PATH_KEYS if row.get(name))
            named.update(str(path) for path in (row.get("archived_paths") or {}))
    return named


def _identities(receipt: dict) -> list[dict]:
    rows = [receipt.get(key) for key in ("owner", "keeper", "provider")]
    rows.extend(receipt.get("processes") or [])
    return [
        row
        for row in rows
        if isinstance(row, dict) and type(row.get("pid")) is int and row["pid"] > 0 and "birth_identity" in row
    ]


def _stopped(receipt_path: Path) -> bool | None:
    """True when every process the receipt names has exited, or there is no receipt; None when unknown."""
    if not receipt_path.exists():
        return True
    try:
        receipt = json.loads(receipt_path.read_text())
        if not isinstance(receipt, dict):
            return None
        return not processes.live_processes(_identities(receipt))
    except (OSError, ValueError, KeyError, TypeError, processes.ProcessError):
        return None


def _moment(path: Path) -> str | None:
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC).isoformat()
    except OSError:
        return None


def settle(state: RunState, run_dir, iteration: int, stage: str, attempt: int, *, role: str, route_role: str):
    """Record and archive an orphaned finished attempt at this stem; the files to remove once state is saved.

    Returns None, changing nothing, when there is no such attempt or it cannot be settled safely.
    """
    base = artifacts.stage_base(run_dir, iteration, stage, attempt)
    files = {suffix: base.with_name(base.name + suffix) for suffix in artifacts.RESERVED_SUFFIXES}
    if not any(path.exists() for path in files.values()) or state.get("active_stage"):
        return None
    legacy = base.parent / f"{artifacts.names.old_stage(stage)}-{attempt:02d}"
    if legacy.name != base.name and any(
        (base.parent / (legacy.name + suffix)).exists() for suffix in artifacts.RESERVED_SUFFIXES
    ):
        return None
    if _referenced(state) & {str(path) for path in files.values()}:
        return None
    receipt = base.with_name(base.name + ".supervision.json")
    if _stopped(receipt) is not True:
        return None
    events, prompt, output = files[".jsonl"], files[".prompt.md"], files[".json"]
    started = _moment(prompt) or _moment(events) or records.now()
    finished = _moment(events) or started
    report_only = stage.endswith(artifacts.REPAIR_SUFFIX)
    record = {
        "stage": stage,
        "original_stage": stage.removesuffix(artifacts.REPAIR_SUFFIX),
        "report_only": report_only,
        "role": role,
        "route_role": route_role,
        "iteration": iteration,
        "output": str(output),
        "events": str(events),
        "prompt": str(prompt),
        "started_at": started,
        "finished_at": finished,
        "exit_code": None,
        "interrupted": True,
        "abandoned": True,
        "metrics": support.event_metrics(str(events)) if events.is_file() else {},
        "orphaned_attempt": {
            "reason": REASON,
            "times": "prompt and event log modification times",
            "receipt": str(receipt) if receipt.exists() else None,
        },
    }
    if isinstance(state.get("current_task"), dict) and state["current_task"].get("id") is not None:
        record["task_id"] = state["current_task"]["id"]
    records.account_stage(state, record)
    originals = records.archive_rejected_stage(state, run_dir, record, REASON)
    if receipt.exists() and record.get("archived_paths"):
        archived = Path(next(iter(record["archived_paths"].values()))).parent
        shutil.copy2(receipt, archived / receipt.name)
        record["archived_paths"][str(receipt)] = str(archived / receipt.name)
        originals.append(receipt)
    return originals


def number(state: RunState, run_dir, iteration: int, stage: str, attempt: int, roles, save, dry_run=False) -> int:
    """The attempt number a launch reserves: one past an orphan ``settle`` recorded, saved before its files go."""
    if dry_run:
        return attempt
    role, route_role = roles
    orphaned = settle(state, run_dir, iteration, stage, attempt, role=role, route_role=route_role)
    if orphaned is None:
        return attempt
    save(Path(run_dir) / "state.json", state)
    for artifact in orphaned:
        artifact.unlink(missing_ok=True)
    return attempt + 1
