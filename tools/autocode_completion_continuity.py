"""Completion review verdict continuity across same-source reviews (#4329).

When the Completion Reviewer evaluates the same unchanged source revision and
validation more than once (for example after an environment or blocker question
is answered), criteria that were already ``verified`` on that source should stay
``verified`` unless the source, validation, or their cited evidence became
invalid.

This module provides one shared, pure implementation read by:
- ``autocode_stage_context`` (hands ``prior_completion_review`` to the reviewer),
- ``autocode_decision_routes`` and ``autocode_report_check`` (rejects ungrounded
  downgrades on unchanged source+validation with one shared predicate, Rule 8),
- ``autocode_run_view`` and ``autocode_progress_view`` (keeps ``evidence.acceptance``
  and ``progress.requirements`` aligned with the latest accepted Completion
  Review, including ``REWORK`` queued for resolution).

Imports only stdlib so any layer can call it without introducing import cycles.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

SPEC_KEY = "completion_continuity"
COMPLETION_STAGES = frozenset({"review_completion", "review_checkpoint", "astra_review", "astra_checkpoint"})
TESTER_STAGES = frozenset(
    {
        "tester",
        "tester_report_repair",
        "review_checkpoint",
        "review_checkpoint_report_repair",
        "sol",
        "sol_report_repair",
        "astra_checkpoint",
    }
)

_MAX_EVIDENCE_CHARS = 320
_REF_TOKEN = re.compile(
    r"(?:event:(item_\d+)|check:(\d+)|\b(item_\d+)\b|"
    r"([A-Za-z0-9_.-]+\.(?:json|py|go|ts|tsx|js|jsx|rs|rb|java|md|txt|log|toml|ya?ml|sh|sql)))",
    re.IGNORECASE,
)
_PASS_CONCESSION = re.compile(
    r"\b(?:base-fail/candidate-pass|passes?|passed|passing|still\s+valid|verified|confirmed|succeeded|green)\b",
    re.IGNORECASE,
)
_EXTERNAL_PROOF_BLAME = re.compile(
    r"(?:\brunner\s+proof\b|\bregression_proof\b|\bproof-\d+\b|\bcase_tests\b.{0,40}\bempty\b)",
    re.IGNORECASE,
)
_PRIOR_DEFECT_CLAIM = re.compile(
    r"\b(?:invalid|stale|tampered|forged|missing\s+receipt|mismatch|do(?:es)?\s+not\s+(?:establish|prove|cover|test|verify)|"
    r"insufficient|incomplete|only\s+measures|contradicts?|wrong\s+exit|failed\s+contrast|unsubstantiated)\b",
    re.IGNORECASE,
)


def _trim(text: str, limit: int = _MAX_EVIDENCE_CHARS) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def extract_refs(text: str) -> list[str]:
    """Extract replay-safe normalized concrete evidence references (basenames, item_N, check:N)."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _REF_TOKEN.finditer(str(text or "")):
        event_item, check_num, bare_item, filename = match.groups()
        if event_item:
            token = event_item.lower()
        elif check_num:
            token = f"check:{check_num}"
        elif bare_item:
            token = bare_item.lower()
        elif filename:
            token = filename.rsplit("/", 1)[-1].lower()
        else:
            continue
        if token not in seen:
            seen.add(token)
            found.append(token)
    return found


def _mentions_any_ref(text: str, refs: list[str]) -> bool:
    lowered = str(text or "").lower()
    for ref in refs:
        token = ref.lower()
        if token in lowered:
            return True
        if token.endswith(".json"):
            stem = token[: -len(".json")]
            if len(stem) >= 4 and stem in lowered:
                return True
    return False


def _load_decision_from_stage(record: dict[str, Any]) -> dict[str, Any] | None:
    stage = str(record.get("stage") or "")
    for key in ("output", "reported_output"):
        raw = record.get(key)
        if not raw:
            continue
        path = Path(str(raw))
        if not path.is_file():
            continue
        try:
            loaded = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(loaded, dict):
            continue
        if stage in ("review_checkpoint", "astra_checkpoint"):
            decision = loaded.get("decision")
            return decision if isinstance(decision, dict) else None
        return loaded
    return None


def _verified_rows(decision: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in decision.get("acceptance_criteria") or []:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        if not cid or str(item.get("status") or "").lower() != "verified":
            continue
        evidence = str(item.get("evidence") or "").strip()
        rows.append({"id": cid, "evidence": _trim(evidence), "refs": extract_refs(evidence)})
    return rows


def _current_source_revision(state: RunState) -> str | None:
    for container in (state.get("validation"), state.get("implementation")):
        if isinstance(container, dict) and container.get("source_revision"):
            return str(container["source_revision"])
    for row in reversed(state.get("stages") or []):
        if isinstance(row, dict) and not row.get("rejected") and row.get("source_revision"):
            return str(row["source_revision"])
    return None


def _decision_report(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    report = value.get("report")
    if isinstance(report, dict):
        return report
    if "acceptance_criteria" in value or "status" in value:
        return value
    return None


def latest_review_report(state: RunState) -> dict[str, Any] | None:
    """Return the newest accepted Completion Review report, including REWORK queued for resolution (#4329)."""
    req = state.get("resolution_request")
    queued_review = req.get("review") if isinstance(req, dict) and isinstance(req.get("review"), dict) else None
    last_decision = state.get("last_decision")
    last_report = _decision_report(last_decision)

    if queued_review and queued_review.get("acceptance_criteria"):
        # queue_resolution records the fresh review under resolution_request["review"] without
        # overwriting state["last_decision"]. Prefer it whenever it is at least as recent.
        req_at = str(req.get("created_at") or req.get("at") or "") if isinstance(req, dict) else ""
        last_at = str(last_decision.get("at") or "") if isinstance(last_decision, dict) else ""
        if not last_report or not last_at or not req_at or req_at >= last_at:
            return queued_review
    return last_report


def current_review_verdicts(
    state: RunState, *, contract: dict[str, Any], validation: dict[str, Any], rebuilt: bool
) -> dict[str, str] | None:
    """Per-criterion Completion Review verdicts for the current contract and validated source, or None."""
    if rebuilt or not isinstance(validation, dict) or not validation:
        return None
    val_rev = validation.get("source_revision")
    chash = contract.get("hash") if isinstance(contract, dict) else None

    stages = [row for row in (state.get("stages") or []) if isinstance(row, dict) and not row.get("rejected")]
    latest_review_idx = -1
    latest_tester_idx = -1
    latest_review_rec: dict[str, Any] | None = None
    for idx, row in enumerate(stages):
        stage = str(row.get("stage") or "")
        row_chash = row.get("contract_hash")
        if chash and row_chash and row_chash != chash:
            continue
        if stage in TESTER_STAGES and (not val_rev or row.get("source_revision") == val_rev):
            latest_tester_idx = idx
        if stage in COMPLETION_STAGES and (not val_rev or row.get("source_revision") == val_rev):
            latest_review_idx = idx
            latest_review_rec = row

    report: dict[str, Any] | None = None
    if latest_review_rec is not None and latest_review_idx >= latest_tester_idx:
        report = _load_decision_from_stage(latest_review_rec)
        if report is None:
            report = latest_review_report(state)
    else:
        # Handle in-memory states without full stage logs when resolution_request or last_decision
        # explicitly matches the current validated source revision.
        req = state.get("resolution_request")
        if (
            isinstance(req, dict)
            and isinstance(req.get("review"), dict)
            and (not val_rev or req.get("source_revision") == val_rev)
        ):
            report = req["review"]
    if not isinstance(report, dict):
        return None
    verdicts: dict[str, str] = {}
    for row in report.get("acceptance_criteria") or []:
        if isinstance(row, dict) and row.get("id") and row.get("status"):
            verdicts[str(row["id"])] = str(row["status"]).lower()
    return verdicts or None


def prior_review_context(state: RunState) -> dict[str, Any] | None:
    """Compact summary of the most recent accepted Completion Review on the same source & contract."""
    chash = (state.get("goal_contract") or {}).get("hash")
    current_rev = _current_source_revision(state)
    if not current_rev:
        return None

    stages = [row for row in (state.get("stages") or []) if isinstance(row, dict) and not row.get("rejected")]
    prior_idx = -1
    prior_rec: dict[str, Any] | None = None
    for idx in range(len(stages) - 1, -1, -1):
        row = stages[idx]
        if str(row.get("stage") or "") not in COMPLETION_STAGES:
            continue
        if chash and row.get("contract_hash") and row.get("contract_hash") != chash:
            continue
        if row.get("source_revision") != current_rev:
            continue
        prior_idx = idx
        prior_rec = row
        break

    validation_changed = False
    decision: dict[str, Any] | None = None
    stage_name = "review_completion"
    if prior_rec is not None:
        stage_name = str(prior_rec.get("stage") or stage_name)
        validation_changed = any(str(row.get("stage") or "") in TESTER_STAGES for row in stages[prior_idx + 1 :])
        decision = _load_decision_from_stage(prior_rec)
        if decision is None:
            decision = latest_review_report(state)
    else:
        # Fallback for unit tests with in-memory state lacking stage history files.
        req = state.get("resolution_request")
        if isinstance(req, dict) and req.get("source_revision") == current_rev and isinstance(req.get("review"), dict):
            decision = req["review"]

    if not isinstance(decision, dict):
        return None
    verified = _verified_rows(decision)
    if not verified:
        return None
    proof = state.get("regression_proof")
    proof_verdict = proof.get("verdict") if isinstance(proof, dict) else None
    return {
        "stage": stage_name,
        "source_revision": current_rev,
        "contract_hash": chash,
        "status": decision.get("status"),
        "validation_changed": validation_changed,
        "regression_proof_verdict": proof_verdict,
        "verified_criteria": verified,
        "note": (
            "A prior Completion review on this unchanged source already verified the listed criteria. "
            "Keep each verified criterion 'verified' unless the source, validation, or its cited evidence "
            "became invalid; if downgrading a previously verified criterion, name which previously cited "
            "evidence is invalid or insufficient and why. A separate failing regression_proof or another "
            "criterion's blocker prevents COMPLETE, not the 'verified' status of already-verified criteria."
        ),
    }


def downgrade_problems(decision: dict[str, Any], continuity: dict[str, Any] | None) -> list[str]:
    """Refuse ungrounded verified -> unverified/blocked downgrades on unchanged source+validation (#4329).

    Returns a list of error messages (empty when acceptable). Shared identically by runner
    admission and ``autocode report-check`` (AGENTS.md rule 8).
    """
    if not isinstance(continuity, dict) or not isinstance(decision, dict):
        return []
    if continuity.get("validation_changed"):
        return []
    verified = continuity.get("verified_criteria") or []
    if not verified:
        return []

    current_by_id: dict[str, dict[str, Any]] = {
        str(row["id"]): row
        for row in (decision.get("acceptance_criteria") or [])
        if isinstance(row, dict) and row.get("id")
    }
    errors: list[str] = []
    for prior in verified:
        if not isinstance(prior, dict):
            continue
        cid = str(prior.get("id") or "")
        current = current_by_id.get(cid)
        if not cid or current is None:
            continue
        new_status = str(current.get("status") or "").lower()
        if new_status not in ("unverified", "blocked"):
            continue
        prior_refs = [str(r) for r in (prior.get("refs") or []) if str(r).strip()]
        if not prior_refs:
            continue
        new_evidence = str(current.get("evidence") or "").strip()
        mentions_prior = _mentions_any_ref(new_evidence, prior_refs)
        preview = ", ".join(prior_refs[:4])
        if not new_evidence or not mentions_prior:
            errors.append(
                f"Criterion {cid} was previously verified on this unchanged source citing {preview} "
                f"and cannot be downgraded to {new_status} without naming which cited evidence became invalid "
                "or insufficient and why."
            )
            continue
        if (
            _EXTERNAL_PROOF_BLAME.search(new_evidence)
            and _PASS_CONCESSION.search(new_evidence)
            and not _PRIOR_DEFECT_CLAIM.search(new_evidence)
        ):
            errors.append(
                f"Criterion {cid} was previously verified on this unchanged source ({preview}) and cannot be "
                f"downgraded to {new_status} solely because a separate runner proof failed while its cited "
                f"receipts still pass; keep {cid} verified and report the runner proof failure separately."
            )
    return errors
