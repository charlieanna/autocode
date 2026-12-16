"""Classify pinned failure facts without inspecting files or requesting a model.

The caller verifies receipts and source/task/contract binding before setting
checks_verified or checkpoint_verified. An Investigator can settle an ambiguous
cause only for the current failure and its supplied evidence references. Free
text, a Builder's claims and an empty diff never authorize a stronger route.
"""

CLASSES = frozenset({"plan", "execution", "operational", "unknown"})
_OPERATIONAL = (
    "PAUSED_PROVIDER_",
    "PAUSED_AUTH",
    "PAUSED_QUOTA",
    "PAUSED_TOOL",
    "PAUSED_PROCESS_",
    "PAUSED_VERIFICATION_",
    "PAUSED_INTERRUPTED",
    "PAUSED_UNCERTAIN_STAGE",
    "PAUSED_INVALID_OUTPUT",
    "PAUSED_OUTPUT_CAP",
    "PAUSED_CONTEXT_WINDOW",
    "PAUSED_STARTUP_",
    "PAUSED_OPERATIONAL_",
    "PAUSED_PERMISSION",
    "PAUSED_STALE_HANDOFF",
    "PAUSED_STALE_VALIDATION",
)


def _operational_record(record, *extra_statuses) -> bool:
    statuses = (*extra_statuses, record.get("error_class"))
    return bool(
        any(isinstance(status, str) and status.startswith(_OPERATIONAL) for status in statuses)
        or record.get("timed_out") is True
        or record.get("interrupted") is True
        or (type(record.get("exit_code")) is int and record["exit_code"] < 0)
        or record.get("cleanup_error")
        or record.get("supervision_errors")
    )


def _is_blocking_finding(item) -> bool:
    return (
        isinstance(item, dict)
        and item.get("severity") != "advisory"
        and item.get("blocking", True) is True
        and isinstance(item.get("finding"), str)
        and bool(item["finding"].strip())
    )


def blocking_review_findings(review, validation, *, ledger=(), request=None, record=None):
    """Return blocking finding rows from an accepted REWORK review and its matched validation, or [].

    Only an explicit REWORK review with no user_request and nonempty evidence qualifies; a BLOCKED
    escalation, unaccepted source report, or non-blocking note returns []. When ``request`` or
    ``record`` is given, also requires accepted ``review_completion`` provenance and stage record.
    When a repeated REWORK keeps an earlier open blocking finding in ``ledger`` without re-emitting
    it in ``review['findings']``, that open ledger row still counts.
    """
    if request is not None and (
        not isinstance(request, dict)
        or request.get("provenance") != "completion_review_decision"
        or request.get("source_stage") != "review_completion"
    ):
        return []
    if record is not None and (
        not isinstance(record, dict)
        or record.get("stage") != "review_completion"
        or record.get("rejected")
        or type(record.get("exit_code", 0)) is not int
        or record.get("exit_code", 0) != 0
        or record.get("changed_files")
        or _operational_record(record)
    ):
        return []
    if not isinstance(review, dict) or review.get("status") != "REWORK":
        return []
    user_request = review.get("user_request")
    if (
        (user_request is not None and (not isinstance(user_request, dict) or user_request.get("kind") != "none"))
        or not isinstance(review.get("evidence"), list)
        or not any(isinstance(item, str) and item.strip() for item in review["evidence"])
        or not isinstance(validation, dict)
        or validation.get("verdict") not in ("PASS", "FAIL")
    ):
        return []
    rows = list(review.get("findings") or ())
    if validation.get("verdict") == "FAIL":
        rows.extend(validation.get("findings") or ())
    blocking = [item for item in rows if _is_blocking_finding(item)]
    if blocking:
        return blocking
    return [
        item
        for item in (ledger or ())
        if isinstance(item, dict) and item.get("status") == "open" and _is_blocking_finding(item)
    ]


def classify(evidence):
    """Return plan, execution, operational or unknown from runner-pinned facts."""
    if not isinstance(evidence, dict):
        return "unknown"
    record = evidence.get("record") or {}
    if not isinstance(record, dict):
        record = {}
    if _operational_record(record, evidence.get("error_class"), evidence.get("provider_error_class")):
        return "operational"
    probe = evidence.get("output_probe") or {}
    if isinstance(probe, dict):
        probe = probe.get("result", probe)
        final = probe.get("final_output") if isinstance(probe, dict) else None
        if isinstance(final, dict) and final.get("parse") in ("invalid_or_unreadable", "json_other"):
            return "operational"
    checks = evidence.get("checks") or []
    if evidence.get("checks_verified") is True and isinstance(checks, (list, tuple)):
        for check in checks:
            if not isinstance(check, dict):
                continue
            if (
                check.get("timed_out") is True
                or check.get("interrupted") is True
                or check.get("error")
                or check.get("supervision_errors")
                or (type(check.get("exit_code")) is int and check["exit_code"] < 0)
            ):
                return "operational"
    checkpoint = evidence.get("checkpoint") or {}
    if (
        evidence.get("checkpoint_verified") is True
        and isinstance(checkpoint, dict)
        and checkpoint.get("decision") == "needs_replan"
    ):
        return "plan"
    diagnosis = evidence.get("diagnosis") or {}
    failure_id = evidence.get("failure_id")
    allowed = evidence.get("evidence_refs") or []
    if isinstance(diagnosis, dict):
        refs = diagnosis.get("evidence_refs")
        if (
            isinstance(failure_id, str)
            and failure_id
            and diagnosis.get("failure_id") == failure_id
            and isinstance(diagnosis.get("failure_class"), str)
            and diagnosis["failure_class"] in CLASSES
            and isinstance(allowed, (list, tuple))
            and all(isinstance(ref, str) and ref for ref in allowed)
            and isinstance(refs, list)
            and refs
            and all(isinstance(ref, str) and ref in allowed for ref in refs)
        ):
            if (
                diagnosis["failure_class"] == "unknown"
                and diagnosis.get("recommendation") == "retry"
                and diagnosis.get("cause") != "needs_user"
                and evidence.get("changed_code_evidence")
            ):
                return "operational" if diagnosis.get("cause") == "environment" else "execution"
            return diagnosis["failure_class"]
    if evidence.get("checks_verified") is True and isinstance(checks, (list, tuple)):
        if any(
            isinstance(check, dict) and type(check.get("exit_code")) is int and check["exit_code"] > 0
            for check in checks
        ):
            return "execution"
        findings = evidence.get("review_findings")
        if (
            evidence.get("review_findings_verified") is True
            and checks
            and all(
                isinstance(check, dict) and type(check.get("exit_code")) is int and check["exit_code"] >= 0
                for check in checks
            )
            and isinstance(findings, (list, tuple))
            and any(_is_blocking_finding(item) for item in findings)
        ):
            return "execution"
    return "unknown"
