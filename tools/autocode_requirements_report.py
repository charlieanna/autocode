"""Canonical report normalizations for a Requirements response before schema validation.

An unanswered clarification cannot start planning: handoff acceptance waits for its
answer and returns to Requirements. Omitting the empty tests list here is therefore
formatting, not missing test evidence. Likewise, structured ``proposed_assumptions``
entries that state the assumption in ``rationale`` and omit ``text`` copy ``rationale``
into ``text`` while still rejecting empty assumptions. Work-bearing reports keep the
strict schema; the report loader preserves the raw response and validates the
canonical report.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_ambiguity_audit as ambiguity_audit
    from . import autocode_assumption_ledger as assumption_ledger
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_requirements_review as requirements_review
    from . import autocode_review_only as review_only
    from . import autocode_workflows as workflows
except ImportError:
    import autocode_ambiguity_audit as ambiguity_audit
    import autocode_assumption_ledger as assumption_ledger
    import autocode_discussion_scope as discussion_scope
    import autocode_requirements_review as requirements_review
    import autocode_review_only as review_only
    import autocode_workflows as workflows

ASSUMPTION_TEXT_ALIASES = ("statement", "assumption", "description", "summary")
MAX_OPEN_QUESTIONS = 5
_PROMOTED_DIMENSION = {
    "requested_outcome": "outcome_scope",
    "cost": "state_and_side_effects",
    "quota": "state_and_side_effects",
    "permission": "state_and_side_effects",
    "external_side_effect": "state_and_side_effects",
}


def backfill_assumption_text(report: dict) -> dict:
    """Populate a structured assumption's missing ``text`` from synonymous keys or ``rationale`` (#4393)."""
    if not isinstance(report, dict) or not isinstance(report.get("proposed_assumptions"), list):
        return report
    updated = False
    rows = []
    for row in report["proposed_assumptions"]:
        if not isinstance(row, dict):
            rows.append(row)
            continue
        cleaned = dict(row)
        alias_text = ""
        row_updated = False
        for alias in ASSUMPTION_TEXT_ALIASES:
            if alias in cleaned:
                raw = cleaned.pop(alias)
                row_updated = True
                if not alias_text and isinstance(raw, str) and raw.strip():
                    alias_text = raw.strip()
        if not str(cleaned.get("text") or "").strip():
            fallback = alias_text or (
                cleaned["rationale"].strip()
                if isinstance(cleaned.get("rationale"), str) and cleaned["rationale"].strip()
                else ""
            )
            if fallback:
                cleaned["text"] = fallback
                row_updated = True
        if row_updated:
            rows.append(cleaned)
            updated = True
        else:
            rows.append(row)
    return {**report, "proposed_assumptions": rows} if updated else report


def promote_non_inferable_assumptions(report: dict) -> tuple[dict, list[str]]:
    """Promote non-inferable ``proposed_assumptions`` into blocking ``open_questions`` (#4393).

    Returns ``(updated_report, promoted_ids)``. Respects ``MAX_OPEN_QUESTIONS`` (schema maxItems=5)
    and keeps ``ambiguity_audit`` consistent when present."""
    if not isinstance(report, dict) or not isinstance(report.get("proposed_assumptions"), list):
        return report, []
    existing_questions = report.get("open_questions")
    if existing_questions is not None and not isinstance(existing_questions, list):
        return report, []
    questions = list(existing_questions or [])
    used_ids = {str(q.get("id") or "") for q in questions if isinstance(q, dict) and q.get("id")}
    kept_assumptions = []
    promoted: list[tuple[str, str]] = []
    for index, row in enumerate(report["proposed_assumptions"], 1):
        if (
            isinstance(row, dict)
            and row.get("category") in assumption_ledger.NON_INFERABLE_CATEGORIES
            and str(row.get("text") or "").strip()
            and len(questions) < MAX_OPEN_QUESTIONS
        ):
            text = str(row["text"]).strip()
            category = str(row["category"])
            rationale = str(row.get("rationale") or "").strip()
            raw_id = str(row.get("id") or "").strip()
            base_qid = f"Q_{raw_id}" if raw_id else f"Q_assumption_{index}"
            qid = base_qid
            suffix = 2
            while qid in used_ids:
                qid = f"{base_qid}_{suffix}"
                suffix += 1
            used_ids.add(qid)
            questions.append(
                {
                    "id": qid,
                    "question": f"Please confirm ({category}): {text}",
                    "why": rationale or f"A {category} choice cannot be assumed without your confirmation.",
                    "options": [text, "Specify a different behavior"],
                    "proposed_default": "",
                    "kind": "decision",
                    "category": category,
                    "delegable": False,
                }
            )
            promoted.append((qid, category))
        else:
            kept_assumptions.append(row)
    if not promoted:
        return report, []
    updated = {**report, "proposed_assumptions": kept_assumptions, "open_questions": questions}
    audit = report.get(ambiguity_audit.FIELD)
    if isinstance(audit, dict) and set(audit) == set(ambiguity_audit.DIMENSIONS):
        patched_audit = {dim: dict(val) if isinstance(val, dict) else val for dim, val in audit.items()}
        for qid, category in promoted:
            dim = _PROMOTED_DIMENSION.get(category, "outcome_scope")
            entry = patched_audit.get(dim)
            if isinstance(entry, dict):
                if entry.get("status") == "open_question":
                    refs = [ref for ref in entry.get("refs") or [] if isinstance(ref, str) and ref.strip()]
                    if qid not in refs:
                        refs.append(qid)
                    patched_audit[dim] = {**entry, "refs": refs}
                else:
                    patched_audit[dim] = {"status": "open_question", "refs": [qid]}
        updated[ambiguity_audit.FIELD] = patched_audit
    return updated, [qid for qid, _ in promoted]


def default_question_refs(value: dict, schema: dict) -> dict:
    """Strict generation requires the optional reference, even on a promoted decision.
    An empty reference supplies no evidence for settling a default.
    """
    required = schema.get("properties", {}).get("open_questions", {}).get("items", {}).get("required", [])
    questions = value.get("open_questions")
    if "convention_ref" not in required or not isinstance(questions, list):
        return value
    rows = [
        dict(row, convention_ref="") if isinstance(row, dict) and "convention_ref" not in row else row
        for row in questions
    ]
    return {**value, "open_questions": rows} if rows != questions else value


def normalize(value, state: RunState | None, schema, record):
    stage = str(record.get("original_stage") or record.get("stage", "")).removesuffix("_report_repair")
    if isinstance(value, dict) and state is not None:
        workflow = state.get("workflow") or {}
        pinned_kind = (
            "review"
            if review_only.enabled(state)
            else workflow.get("kind")
            if workflow.get("source") == "user" and workflow.get("kind") in workflows.WORKFLOWS
            else None
        )
        if stage == "requirements_gather" and "job" in value:
            target_job = pinned_kind if pinned_kind is not None else workflows.named_by_requirements(value, state)
            if target_job is not None and value.get("job") not in ("publish", target_job):
                value = {**value, "job": target_job}
                record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "job"})
        if pinned_kind == "bugfix":
            if "task_kind" in value and value.get("task_kind") != "bugfix":
                value = {**value, "task_kind": "bugfix"}
                record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "task_kind"})
            contract = value.get("contract")
            if isinstance(contract, dict) and "task_kind" in contract and contract.get("task_kind") != "bugfix":
                value = {**value, "contract": {**contract, "task_kind": "bugfix"}}
                record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "contract.task_kind"})
        if value.get("task_kind") == "bugfix" and workflows.effective_task_kind(state, "bugfix") != "bugfix":
            value = {**value, "task_kind": "build"}
            record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "task_kind"})
        contract = value.get("contract")
        if (
            isinstance(contract, dict)
            and contract.get("task_kind") == "bugfix"
            and workflows.effective_task_kind(state, "bugfix") != "bugfix"
        ):
            value = {**value, "contract": {**contract, "task_kind": "build"}}
            record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "contract.task_kind"})
        contract = value.get("contract")
        if (
            isinstance(contract, dict)
            and contract.get("git_delivery") is not None
            and (review_only.enabled(state) or discussion_scope.is_read_only_discussion(state))
        ):
            value = {**value, "contract": {**contract, "git_delivery": None}}
            record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "contract.git_delivery"})
    if stage == "requirements_gather" and isinstance(value, dict):
        backfilled = backfill_assumption_text(value)
        if backfilled is not value:
            value = backfilled
            record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "proposed_assumptions.text"})
        promoted_value, promoted_ids = promote_non_inferable_assumptions(value)
        if promoted_ids:
            value = promoted_value
            record["defaulted_fields"] = sorted(
                {*record.get("defaulted_fields", []), "proposed_assumptions.promoted_to_open_questions"}
            )
        normalized = default_question_refs(value, schema)
        if normalized is not value:
            value = normalized
            record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "open_questions.convention_ref"})
    if (
        stage != "requirements_gather"
        or state is None
        or requirements_review.current_turn_has_contract(state)
        or "acceptance_tests" in value
        or schema.get("properties", {}).get("acceptance_tests", {}).get("type") != "array"
        or value.get("required_behaviors") != []
    ):
        return value
    questions = value.get("open_questions")
    if not isinstance(questions, list) or not any(
        isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row["id"].strip()
        and row["id"] not in (state.get("answers") or {})
        and isinstance(row.get("question"), str)
        and row["question"].strip()
        for row in questions
    ):
        return value
    record["defaulted_fields"] = sorted({*record.get("defaulted_fields", []), "acceptance_tests"})
    return {**value, "acceptance_tests": []}
