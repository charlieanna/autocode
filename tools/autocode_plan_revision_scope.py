"""Classify a post-feedback plan draft as a targeted revision or a full redraft (#4451).

When the person sends feedback on a shown plan, the Planner revises that plan on ``draft_plan``.
Comparing the newly installed draft against the prior cycle's reviewed base contract (identified
by ``final_token`` in ``planning_history``) records ``planning["revision_scope"]``:

- ``{"mode": "targeted", ...}`` when at least one prior criterion is preserved unchanged and
  ``intended_outcome`` is unchanged: records ``base_revision``, ``changed_criteria``,
  ``added_criteria``, ``removed_criteria``, ``unchanged_criteria``, and ``changed_fields`` so
  the Plan Reviewer sees the exact revision delta and the review budget stays capped at 2 rounds.
- ``{"mode": "full_redraft", "reason": ...}`` when no prior reviewed plan exists,
  ``intended_outcome`` changed, every prior criterion was replaced, or the Planner sent the
  feedback back to ``requirements_gather`` (``"requirements_rerun"``).

Lower-level domain module: imports stdlib and lower-layer helpers only; never imports
``autocode``, ``autopilot``, ``autocode_goal_lifecycle``, or ``units``.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_contract_identity as contract_identity
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_contract_identity as contract_identity

_SEALED_KEYS = frozenset({"brief_acceptance", "risk_acceptance", "source_trace"})


def _unsealed_body(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in _SEALED_KEYS}


def _has_turn_revises_plan_feedback(state: RunState) -> tuple[bool, bool]:
    """Return ``(active_feedback, consumed_by_requirements_rerun)`` for the current turn."""
    if adaptive.feedback_requirements(state):
        return True, False
    turns = [turn for turn in state.get("turns") or [] if isinstance(turn, dict)]
    since = str(turns[-1].get("at") or "") if turns else ""
    current_handoff = str((state.get("requirements_handoff") or {}).get("output") or "")
    for event in reversed(state.get("brief_feedback") or []):
        if not isinstance(event, dict) or not isinstance(event.get(adaptive.FEEDBACK), dict):
            continue
        if str(event.get("at") or "") < since:
            continue
        marker_handoff = str(event[adaptive.FEEDBACK].get("requirements_handoff") or "")
        if current_handoff and current_handoff != marker_handoff:
            return False, True
    return False, False


def _prior_reviewed_contract(state: RunState) -> tuple[dict[str, Any] | None, str | None]:
    turns = [turn for turn in state.get("turns") or [] if isinstance(turn, dict)]
    turn_event_id = turns[-1].get("event_id") if turns else None
    final_token: str | None = None
    for archived in reversed(state.get("planning_history") or []):
        if not isinstance(archived, dict):
            continue
        if turn_event_id and archived.get("turn_event_id") not in (None, turn_event_id):
            continue
        tok = archived.get("final_token")
        if isinstance(tok, str) and tok.strip():
            final_token = tok
            break
    if not final_token:
        return None, None
    for old in reversed(state.get("contract_history") or []):
        if not isinstance(old, dict) or "body" not in old or not old.get("hash") or not old.get("revision"):
            continue
        if contract_identity.token(old) == final_token:
            return old, final_token
    return None, None


def compute(state: RunState) -> dict[str, Any] | None:
    """Compute ``revision_scope`` for a newly started planning cycle on ``state``, or None when not a feedback revision."""
    contract = state.get("goal_contract")
    if not isinstance(contract, dict) or not isinstance(contract.get("body"), dict):
        return None
    active_feedback, rerun_after_feedback = _has_turn_revises_plan_feedback(state)
    if rerun_after_feedback:
        return {"mode": "full_redraft", "reason": "requirements_rerun"}
    if not active_feedback:
        return None
    base_contract, base_token = _prior_reviewed_contract(state)
    if base_contract is None or not isinstance(base_contract.get("body"), dict):
        return {"mode": "full_redraft", "reason": "no_prior_reviewed_plan"}

    base_body = _unsealed_body(base_contract["body"])
    new_body = _unsealed_body(contract["body"])
    base_rev = base_contract.get("revision")

    if str(base_body.get("intended_outcome") or "").strip() != str(new_body.get("intended_outcome") or "").strip():
        return {
            "mode": "full_redraft",
            "reason": "intended_outcome_changed",
            "base_revision": base_rev,
        }

    old_rows = {
        str(row["id"]): row
        for row in (base_body.get("acceptance_criteria") or [])
        if isinstance(row, dict) and row.get("id")
    }
    new_rows = {
        str(row["id"]): row
        for row in (new_body.get("acceptance_criteria") or [])
        if isinstance(row, dict) and row.get("id")
    }
    unchanged_criteria = [cid for cid, row in new_rows.items() if cid in old_rows and old_rows[cid] == row]
    changed_criteria = [cid for cid, row in new_rows.items() if cid in old_rows and old_rows[cid] != row]
    added_criteria = [cid for cid in new_rows if cid not in old_rows]
    removed_criteria = [cid for cid in old_rows if cid not in new_rows]

    if old_rows and not unchanged_criteria:
        return {
            "mode": "full_redraft",
            "reason": "all_criteria_replaced",
            "base_revision": base_rev,
            "changed_criteria": changed_criteria,
            "added_criteria": added_criteria,
            "removed_criteria": removed_criteria,
            "unchanged_criteria": [],
        }

    changed_fields = sorted(key for key in (set(base_body) | set(new_body)) if base_body.get(key) != new_body.get(key))
    return {
        "mode": "targeted",
        "base_revision": base_rev,
        "base_token": base_token,
        "changed_criteria": changed_criteria,
        "added_criteria": added_criteria,
        "removed_criteria": removed_criteria,
        "unchanged_criteria": unchanged_criteria,
        "changed_fields": changed_fields,
    }


def record(state: RunState) -> dict[str, Any] | None:
    """Compute and attach ``planning['revision_scope']`` when ``state`` starts a post-feedback planning cycle."""
    planning = state.get("planning")
    if not isinstance(planning, dict):
        return None
    scope = compute(state)
    if scope is not None:
        planning["revision_scope"] = copy.deepcopy(scope)
    return scope


def mark_requirements_rerun(state: RunState) -> dict[str, Any]:
    """Record that the Planner sent feedback on a shown plan back to ``requirements_gather``."""
    scope = {"mode": "full_redraft", "reason": "requirements_rerun"}
    planning = state.get("planning")
    if isinstance(planning, dict):
        planning["revision_scope"] = copy.deepcopy(scope)
    return scope
