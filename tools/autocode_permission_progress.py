"""Bound permission handoffs that have no source, contract or validation progress.

A paraphrased permission question is not proof of progress. Three material decisions
may be consumed at one work frontier; a fourth requires corrective feedback or actual
work progress. This bound grants no permission and leaves every receipt intact.
"""

try:
    from .autocode_util import digest
except ImportError:
    from autocode_util import digest

LIMIT = 3
STATUS = "PAUSED_PERMISSION_LOOP"
WORK = ("task_id", "task", "contract", "observed_source")
FIELDS = (*WORK, "current_task", "validation")


def exhausted(resolver, binding):
    """Return public stop details only for authenticated consumed material decisions."""
    count = 0
    for key, entry in (resolver.get("human_escalations") or {}).items():
        if not isinstance(entry, dict) or entry.get("status") != "consumed":
            continue
        identity = entry.get("identity") or {}
        proposal = identity.get("proposal") or {}
        previous = identity.get("binding") or {}
        response = entry.get("response") or {}
        # Only the repeat limit groups new task IDs and reports for the same milestone.
        # Authenticate the full original binding below, including its exact validation.
        fields = (
            (*WORK, "milestone_progress")
            if previous.get("milestone_progress") and binding.get("milestone_progress")
            else FIELDS
        )
        if (
            identity.get("issuer") == "resolver"
            and identity.get("action") == "escalate"
            and proposal.get("scope") == "permission"
            and digest(identity) == key
            and entry.get("receipt_hash") == key
            and response.get("actor") == "user_cli"
            and response.get("action") == "material_decision"
            and response.get("request_id") == key
            and response.get("request_token") == digest({"request_id": key, "binding": previous})
            and all(previous.get(field) == binding.get(field) for field in fields)
        ):
            count += 1
    if count < LIMIT:
        return None
    return {
        "count": count,
        "limit": LIMIT,
        "reason": f"{count} permission decisions were answered without source, contract or validation progress. "
        "Another question would repeat unchanged work. Inspect the saved blocker and repair it; "
        "use --feedback to explain the correction or new scope before continuing. "
        "A plain resume does not authorize another model call.",
    }
