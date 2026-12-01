"""The combined review's own consistency rules, read in one place by the runner and by report-check (2026-12-01).

The combined review (``review_checkpoint``) returns the Tester's report (``validation``), the Completion
Reviewer's decision (``decision``) and an optional escalation to the separate Tester (``consult_sol``) in one
answer. The runner refuses an answer whose halves disagree (autocode_workflow.apply_checkpoint), but report-check
did not know these rules, so a stage could pass its own check and lose the answer. In the stage ablation a GLM-5.3
combined review had two report repairs refused this way in a row ("Validation and decision must agree on the
pending user decision", then "Unused Validator escalation must be empty"), and the run paused.

``normalize`` makes the one mechanical correction with no model call: an escalation that is not requested
carries no question or reason, so any text left in them is dropped. ``problems`` lists every remaining
inconsistency at once, for report-check and for the runner's refusal.

Pure: imports nothing from AutoCode and writes no state.
"""

from __future__ import annotations

from typing import Any

DISAGREE = "Validation and decision must agree on the pending user decision"
ESCALATION = "A Validator escalation requires a concrete question and a non-completion validate decision"


def normalize(value: Any) -> Any:
    """``value`` with an unrequested escalation's question and reason emptied; anything else unchanged."""
    if not isinstance(value, dict):
        return value
    consult = value.get("consult_sol")
    if (
        isinstance(consult, dict)
        and consult.get("requested") is False
        and (consult.get("question") or consult.get("reason"))
    ):
        return {**value, "consult_sol": {**consult, "question": "", "reason": ""}}
    return value


def problems(value: Any) -> list[str]:
    """Every rule a combined review's answer breaks between its halves, after ``normalize``."""
    if not isinstance(value, dict):
        return []
    validation, decision, consult = value.get("validation"), value.get("decision"), value.get("consult_sol")
    if not (isinstance(validation, dict) and isinstance(decision, dict) and isinstance(consult, dict)):
        return []  # the schema names the missing half
    found = []
    if validation.get("user_request") != decision.get("user_request"):
        found.append(
            DISAGREE + ": give validation.user_request and decision.user_request the same value (both kind none "
            "when nothing is asked of the person)"
        )
    task, request = decision.get("next_task"), decision.get("user_request")
    task, request = (task if isinstance(task, dict) else {}), (request if isinstance(request, dict) else {})
    if consult.get("requested") and (
        not str(consult.get("question") or "").strip()
        or not str(consult.get("reason") or "").strip()
        or decision.get("status") != "CONTINUE"
        or task.get("kind") != "validate"
        or request.get("kind") != "none"
    ):
        found.append(ESCALATION)
    return found
