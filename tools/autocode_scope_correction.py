"""Send a refused out-of-scope Builder edit back to plan review with the paths it needs (#4377).

When an approved plan's milestone ``affected_paths`` omit a file the approved criteria genuinely require
(for example, an existing test whose expectation the required fix alters, as in go-http2-hung-reset-health
on 2026-12-01, or a shared helper or created file), ``autocode_assignment.check_scope`` restores or removes
the out-of-scope files and raises ``PAUSED_ASSIGNMENT_SCOPE``. Asking the person "Can the scope be widened?"
is a machinery question about AutoCode's own plan boundary (AGENTS.md).

Following ``autocode_superseded_correction.send_back``, the runner builds the revised plan itself, with no
model call, when the refusal is provably this conflict:

- a serial Builder stage completed (never inside a parallel worker child run, which defers to its parent)
  under an approved contract with an assigned milestone;
- ``autocode_assignment.outside`` proves a non-empty out-of-scope set and ``check_scope`` left no dirty
  pre-existing edits retained for inspection;
- every out-of-scope path is claimed in the Builder's own report ``changed_files``, is owned by no
  milestone of the approved contract (another milestone's file is an ordering conflict and keeps today's
  restore-and-retry), and has not been sent back before in this run.

The draft widens the current milestone's ``affected_paths`` (and ``initial_task.affected_paths`` when for
the same milestone), records why in ``technical_approach`` and ``changes``, installs as
``ORIGIN = "assignment_scope_correction"``, and starts the planning cycle so the Plan Reviewer checks it and
only the person's exact-token approval authorizes the edit.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_tests as acceptance_tests
    from . import autocode_assignment as assignment
    from . import autocode_contract_identity as contracts
    from . import autocode_util as util
except ImportError:
    import autocode_acceptance_tests as acceptance_tests
    import autocode_assignment as assignment
    import autocode_contract_identity as contracts
    import autocode_util as util

ORIGIN = "assignment_scope_correction"
KEY = "assignment_scope_corrections"
STATUS = "PAUSED_ASSIGNMENT_SCOPE"


def _sent(state: RunState) -> set[str]:
    return {
        str(path)
        for row in state.get("assignment_scope_corrections") or []
        if isinstance(row, dict)
        for path in row.get("paths") or []
        if isinstance(path, str) and path
    }


def _report(record: dict) -> dict | None:
    output = record.get("output")
    if not isinstance(output, str) or not output:
        return None
    try:
        data = util.read_object(Path(output))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _clean_path(raw: object) -> str:
    text = str(raw or "").strip()
    return text[2:] if text.startswith("./") else text


def proposal(state: RunState, record: dict, error: Exception) -> dict | None:
    """Return ``{body, changes, entry}`` for a qualifying ``PAUSED_ASSIGNMENT_SCOPE`` refusal, else None."""
    if (
        getattr(error, "status", None) != STATUS
        or record.get("stage") != "builder"
        or state.get("parent_run")
        or "; edits retained for inspection:" in str(error)
    ):
        return None
    try:
        if not contracts.approved(state):
            return None
    except (KeyError, TypeError):
        return None
    contract = state.get("goal_contract") or {}
    body = contract.get("body")
    task = state.get("current_task")
    if not isinstance(body, dict) or not isinstance(task, dict):
        return None
    milestone_id = task.get("milestone_id")
    milestones = [row for row in body.get("milestones") or [] if isinstance(row, dict)]
    current = next((row for row in milestones if row.get("id") == milestone_id), None)
    if not isinstance(milestone_id, str) or not milestone_id or current is None:
        return None
    owned = task.get("affected_paths") or []
    out = assignment.outside(
        owned,
        state.get("stages") or [],
        record,
        workspace=state.get("workspace"),
        archived=acceptance_tests.repaired_protected(state),
    )
    if not out:
        return None
    report_data = _report(record)
    if report_data is None or not isinstance(report_data.get("changed_files"), list):
        return None
    claimed = {_clean_path(item) for item in report_data["changed_files"] if isinstance(item, str)}
    all_owned = [root for row in milestones for root in (row.get("affected_paths") or []) if isinstance(root, str)]
    sent = _sent(state)
    for path in out:
        if path not in claimed:
            return None
        if any(assignment.contains(root, path) for root in all_owned):
            return None
        if path in sent:
            return None
    summary = str(report_data.get("summary") or "").strip() or "Builder reported out-of-scope edit required by task"
    refusal = str(error)
    revised = copy.deepcopy(body)
    for row in revised.get("milestones") or []:
        if isinstance(row, dict) and row.get("id") == milestone_id:
            existing = list(row.get("affected_paths") or [])
            row["affected_paths"] = list(dict.fromkeys([*existing, *out]))
    initial = revised.get("initial_task")
    if isinstance(initial, dict) and initial.get("milestone_id") == milestone_id:
        existing_init = list(initial.get("affected_paths") or [])
        initial["affected_paths"] = list(dict.fromkeys([*existing_init, *out]))
    approach = list(revised.get("technical_approach") or [])
    added_list = ", ".join(out)
    approach.append(
        f"Scope revision ({milestone_id}): add {added_list} to affected_paths after {STATUS} ({refusal}); "
        f"Builder reason: {summary}."
    )
    revised["technical_approach"] = approach
    changes = [
        {
            "item": milestone_id,
            "change": "reworded",
            "basis": "runner_proof",
            "answer_id": "",
            "replacement": (
                f"affected_paths adds {path} ({refusal}; Builder reason: {summary}; review whether the approved "
                "criteria genuinely require editing this path)"
            ),
        }
        for path in out
    ]
    entry = {
        "contract_revision": contract.get("revision"),
        "milestone_id": milestone_id,
        "paths": list(out),
        "refusal": refusal,
        "reason": summary,
        "output": record.get("output"),
    }
    return {"body": revised, "changes": changes, "entry": entry}


def send_back(state: RunState, record: dict, error: Exception) -> bool:
    """Install the runner-built revised plan for a qualifying ``PAUSED_ASSIGNMENT_SCOPE`` refusal."""
    found = proposal(state, record, error)
    if found is None:
        return False
    try:
        from . import autocode_goal_lifecycle as lifecycle
        from . import autocode_planning_cycle as planning_cycle
    except ImportError:
        import autocode_goal_lifecycle as lifecycle
        import autocode_planning_cycle as planning_cycle
    candidate = copy.deepcopy(state)
    candidate.pop("pending_report_repair", None)
    candidate.setdefault("assignment_scope_corrections", []).append(found["entry"])
    try:
        lifecycle.install_draft(
            candidate, found["body"], origin=ORIGIN, changes=found["changes"], record=record, queue_human=False
        )
    except ValueError:
        return False
    planning_cycle.start(candidate)
    cast(dict, state).clear()
    state.update(candidate)
    return True
