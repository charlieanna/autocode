"""One authoritative list of reviewer findings.

The Validator reports findings in every validation; the Plan Reviewer reports them in review and
checkpoint decisions.  Both land here with a runner-owned identity, the task assigned
to fix them, and the report that resolved them.  The identity is not derived
from the wording or the evidence, so two defects with the same description stay
separate until a report cites one existing id.  Only the reviewer who raised a
finding can resolve it, and only through an explicit disposition on that
finding's ID in a fresh report: ``resolved`` with verification evidence, or
``retracted`` when the finding itself was wrong.  A report that simply omits a
finding leaves it open and marks it as not rechecked, and a report-only repair
can never close one.  A BLOCKED review records the defects it has already found
and does not close any.  The resolver diagnoses findings; it never reconciles
them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_source_scope as source_scope


import copy
import re

try:
    from . import autocode_finding_scope as finding_scope
    from . import autocode_milestone_scope as milestone_scope
    from . import autocode_report_findings as report_findings
    from . import autocode_review_gate as review_gate
    from . import autocode_util as s
except ImportError:
    import autocode_finding_scope as finding_scope
    import autocode_milestone_scope as milestone_scope
    import autocode_report_findings as report_findings
    import autocode_review_gate as review_gate
    import autocode_util as s

# "runner": the runner's own check, which only its module opens or closes: a failed lifecycle observation
# (autocode_risk_findings) or a package run's change outside its package (autocode_package_writes).
SOURCES = ("tester", "task_planner", "runner")
SEVERITIES = ("critical", "high", "medium", "low")
DISPOSITIONS = ("resolved", "retracted")


def allocate_id(state: RunState) -> str:
    """A runner-owned id. Wording and evidence are not part of it, so two defects
    with the same description stay distinct until a report cites one id."""
    taken = {row.get("id") for row in state.get("findings_ledger", [])}
    # Findings a follow-up archived with an earlier turn's contract (autocode_follow_up.plan_afresh).
    taken |= {
        row.get("id")
        for turn in state.get("turns") or []
        if isinstance(turn, dict)
        for row in (turn.get("fresh_plan") or {}).get("findings") or []
        if isinstance(row, dict)
    }
    seq = int(state.get("findings_seq", 0))
    while True:
        seq += 1
        candidate = "F-" + s.digest({"n": seq})[:10]
        if candidate not in taken:
            state["findings_seq"] = seq
            return candidate


def ledger(state: RunState) -> list:
    return state.setdefault("findings_ledger", [])


def settle(row, status, **fields) -> dict:
    """Move one ledger row to ``status`` (resolved, retracted) with the fields that explain it.

    A finding's status is not the run's: this is the one place besides the dispositions that sets it.
    """
    row.update(status=status, **fields)
    return row


def open_entries(state: RunState, source=None) -> list:
    return [
        row
        for row in state.get("findings_ledger", [])
        if row.get("status") == "open" and (source is None or row.get("source") == source)
    ]


def blocking_entries(state: RunState) -> list:
    return [row for row in open_entries(state) if row.get("blocking", True)]


def recheck_by_validator(state: RunState, value, source_revision):
    """The Completion Owner's decision, as VALIDATE when only the Validator's own findings block completion.

    Only the Validator closes the findings it raised, and a report repair cannot (_record). Live
    greenfield and architecture runs (Claude models, 2026-09-29) deadlocked there: the Validator's
    closing report was repaired, its findings stayed open, and every Completion Owner COMPLETE was
    rejected until the run stopped. The run goes back to the Validator for a fresh review only when its
    latest validation passed and did not report these findings again: a FAIL, or a finding raised in
    that same report, is the Validator's current word and the gate refuses completion as before, unless
    that FAIL judged a failed proof the runner has since settled as a flaky test (#2942). At
    most once per source revision and set of findings; ``validator_rechecks`` records each (_recheck_due).
    """
    if value.get("status") not in ("COMPLETE", "TASK_COMPLETE"):
        return value
    blocking = blocking_entries(state)
    if not blocking or any(row.get("source") != "tester" for row in blocking):
        return value
    if not _recheck_due(state, blocking, source_revision):
        return value
    return {**value, "status": "VALIDATE"}


def milestone_recheck_by_tester(state: RunState, blocking, source_revision) -> list:
    """The Tester findings a refused milestone advancement sends back to the Tester, or [] (#3036).

    ``blocking`` is blocking_for_milestone for the current scope. A report-only repair of a passing
    Tester report cannot close the Tester's own findings (_record), and the Completion Reviewer cannot
    close another reviewer's finding, so returning the refusal to the Completion Reviewer only repeats
    it until the milestone stops for replanning. The Tester reviews again instead, on the same terms as
    recheck_by_validator: its latest validation passed and did not report these findings again, at most
    once per source revision and set of findings. A blocking finding of the Completion Reviewer's own
    keeps the refusal with that reviewer first, and nothing here closes a finding.
    """
    if any(row.get("source") == "task_planner" for row in blocking):
        return []
    rows = [row for row in blocking if row.get("source") == "tester"]
    return rows if rows and _recheck_due(state, rows, source_revision) else []


def _recheck_due(state: RunState, rows, source_revision) -> bool:
    """Record one fresh Tester review of ``rows`` on ``source_revision``; False when it is not owed.

    It is owed when the Tester's latest validation passed without reporting these findings again, or
    when its FAIL judged a proof the runner has since settled as a flake (_judged_a_settled_flake), and
    not yet asked for this source and set of findings. ``validator_rechecks`` (read only here)
    bounds it for both the completion and the milestone gate.
    """
    validation = state.get("validation") or {}
    if (
        validation.get("verdict") != "PASS"
        or any(row.get("last_reported_in") == validation.get("output") for row in rows)
    ) and not _judged_a_settled_flake(state, validation, rows, source_revision):
        return False
    key = {"source_revision": source_revision, "findings": sorted(row["id"] for row in rows)}
    asked = state.setdefault("validator_rechecks", [])
    if key in asked:
        return False
    asked.append(key)
    return True


def _judged_a_settled_flake(state: RunState, validation, rows, source_revision) -> bool:
    """Whether the Tester's FAIL on this source judged a failed proof the runner has since settled as a flake.

    A pre-existing suite test that fails once makes the runner's first proof of a source FAIL; the Tester,
    reviewing in between, reports that as a blocking finding; the runner's next proof of the same source
    passes and settles its own finding as a flaky test (autocode_proof_findings.flake_settled, #2942). The
    Tester's FAIL then rested on a proof that is no longer the run's word, but only the Tester can close its
    finding, so without a fresh review the completion gate stopped the run on it (live Kilo run,
    2026-11-12). It is owed only when the latest validation is of this source, the current proof of this
    source passes, a runner proof finding was settled as a flake by that proof, and every one of ``rows``
    was last reported before that settlement: a Tester that reports them again after it keeps its word.
    The ``regression_proof`` and ``flaky_revisions`` keys are written by autocode_proof_findings.
    """
    proof = state.get("regression_proof") or {}
    if (
        validation.get("source_revision") != source_revision
        or proof.get("source_revision") != source_revision
        or proof.get("verdict") != "PASS"
    ):
        return False
    settled = [
        str(row.get("resolved_at") or "")
        for row in state.get("findings_ledger", [])
        if row.get("source") == "runner"
        and row.get("regression_proof")
        and row.get("status") == "resolved"
        and source_revision in (row.get("flaky_revisions") or {})
        and row.get("resolved_in") == proof.get("path")
        and row.get("resolved_at")
    ]
    return bool(settled) and all(
        row.get("last_reported_at") and str(row["last_reported_at"]) < min(settled) for row in rows
    )


def blocking_for_milestone(state: RunState, current_scope) -> list:
    """Open blockers relevant to partial acceptance, without closing later findings."""
    approved = (state.get("goal_contract") or {}).get("body", {}).get("milestones", [])
    return finding_scope.relevant_blockers(blocking_entries(state), current_scope, approved)


def _normalize(source, raw):
    if not isinstance(raw, dict):
        raise ValueError(f"{source} findings must be objects")
    text = str(raw.get("finding", "")).strip()
    if not text:
        raise ValueError(f"{source} findings need a non-empty finding text")
    severity = raw.get("severity", "medium")
    if severity not in SEVERITIES:
        raise ValueError(f"{source} finding severity must be one of {', '.join(SEVERITIES)}")
    return {
        "source": source,
        "severity": severity,
        "finding": text,
        "evidence": str(raw.get("evidence", "")),
        "blocking": bool(raw.get("blocking", True)),
        "cited_id": str(raw.get("id") or "").strip(),
    }


def report_scope(state: RunState):
    """The milestone criteria the current report reviewed, or None for runs without milestones."""
    body = (state.get("goal_contract") or {}).get("body", {})
    if not body.get("milestones") or not state.get("current_task"):
        return None
    scope = milestone_scope.scope(state)
    criteria = sorted(set(scope.get("acceptance_criteria", [])))
    if not criteria:
        return None
    return {"milestone_id": scope.get("id", ""), "criteria": criteria}


def _initial_task_scope(contract, task):
    """An initial planner's findings belong to its explicit approved task scope."""
    if task.get("kind") != "implement" or task.get("milestone_ids"):
        return None
    body = contract.get("body", {})
    milestone = next((m for m in body.get("milestones", []) if m["id"] == task.get("milestone_id")), None)
    criteria = task.get("acceptance_criteria", [])
    if (
        not milestone
        or not criteria
        or len(criteria) != len(set(criteria))
        or not set(criteria) <= set(milestone["acceptance_criteria"])
        or not set(criteria) <= {c["id"] for c in body.get("acceptance_criteria", [])}
    ):
        return None
    return {"milestone_id": milestone["id"], "criteria": sorted(criteria)}


def restore_initial_plan_scopes(state: RunState):
    """Recover only proven initial-plan scope; never infer scope from later assignment.

    Older runners recorded the first Plan Reviewer plan before assigning its task, leaving
    scope null. The accepted plan, first assignment and sealed contract jointly
    identify that scope. Unknown/global findings retain the full-review rule.
    """
    current = state.get("goal_contract") or {}
    current_criteria = {c["id"]: c for c in current.get("body", {}).get("acceptance_criteria", [])}
    tasks = [*state.get("task_archive", []), state.get("current_task") or {}]
    contracts = [*state.get("contract_history", []), current]
    for row in ledger(state):
        history = row.get("assigned_history", [])
        if (
            row.get("source") != "task_planner"
            or row.get("status") != "open"
            or row.get("scope") is not None
            or not history
        ):
            continue
        plans = [
            r
            for r in state.get("stages", [])
            if r.get("output") == row.get("opened_in")
            and r.get("stage") == "plan_task"
            and not r.get("task_id")
            and r.get("exit_code") == 0
            and not r.get("timed_out")
            and not r.get("interrupted")
            and not r.get("rejected")
            and not r.get("abandoned")
        ]
        assigned = [t for t in tasks if t.get("id") == history[0].get("task_id") and row["id"] in t.get("findings", [])]
        if len(plans) != 1 or len(assigned) != 1:
            continue
        plan, task = plans[0], assigned[0]
        identity = (plan.get("contract_hash"), plan.get("contract_revision"))
        if not all(identity) or identity != (task.get("contract_hash"), task.get("contract_revision")):
            continue
        matched = [c for c in contracts if (c.get("hash"), c.get("revision")) == identity]
        token = f"r{identity[1]}:{identity[0]}"
        # Feedback can archive an old contract after resetting its approval flag;
        # the exact original approval event remains authoritative history.
        approved_event = any(
            e.get("kind") == "goal_approval" and e.get("token") == token for e in state.get("user_events", [])
        )
        if len(matched) != 1 or not (matched[0].get("approval_status") == "approved" or approved_event):
            continue
        scope = _initial_task_scope(matched[0], task)
        old_criteria = {c["id"]: c for c in matched[0].get("body", {}).get("acceptance_criteria", [])}
        if not scope or any(current_criteria.get(cid) != old_criteria[cid] for cid in scope["criteria"]):
            continue
        row.update(
            scope=scope,
            scope_restored_from={
                "plan_output": plan["output"],
                "task_id": task["id"],
                "contract_hash": identity[0],
                "contract_revision": identity[1],
                "approval_token": token,
            },
        )


def _covers(report, row_scope, all_criteria):
    """True when a report reviewed everything the finding was raised against."""
    if report is None:
        return True
    reviewed = set(report["criteria"])
    if row_scope is None:
        # A finding saved before scopes were recorded closes only on a full review.
        return bool(all_criteria) and reviewed >= all_criteria
    return set(row_scope["criteria"]) <= reviewed


def _apply_dispositions(
    state: RunState, source, dispositions, record, scope, all_criteria, can_resolve, validation=None
):
    rows = ledger(state)
    report = record.get("output")
    open_rows = {row["id"]: row for row in rows if row.get("source") == source and row.get("status") == "open"}
    if not isinstance(dispositions, list):
        raise ValueError(f"{source} finding_dispositions must be an array")
    for raw in dispositions:
        if not isinstance(raw, dict):
            raise ValueError(f"{source} finding_dispositions entries must be objects")
        target = raw.get("id")
        disposition = raw.get("disposition")
        evidence = str(raw.get("evidence", "")).strip()
        if disposition not in DISPOSITIONS:
            raise ValueError(f"{source} finding dispositions must be one of {', '.join(DISPOSITIONS)}")
        if not evidence:
            raise ValueError(f"{source} finding dispositions need evidence")
        row = open_rows.get(target)
        if row is None:
            # The finding may already be closed, or the original report may have
            # been rejected before its findings were recorded. A disposition for a
            # finding that was never recorded or is already closed is a no-op.
            continue
        # The runner derives this source-specific allowlist from the pinned
        # original review, never from a repairer's newly supplied claims.
        preserved = record.get("preserved_finding_dispositions", {}).get(source, [])
        if not can_resolve and raw not in preserved:
            # Name every row the repair may not keep, not only this first one, so one repair can fix them all.
            raise ValueError(
                report_findings.refusal(
                    source,
                    [
                        other["id"]
                        for other in dispositions
                        if isinstance(other, dict)
                        and isinstance(other.get("id"), str)
                        and other["id"] in open_rows
                        and other not in preserved
                    ],
                    record,
                )
            )
        if not _covers(scope, row.get("scope"), all_criteria):
            raise ValueError(f"{source} disposition {target} belongs to work this report did not review")
        if disposition == "resolved" and all_criteria:
            required = set((row.get("scope") or scope or {}).get("criteria", all_criteria))
            results = (validation or {}).get("criterion_results", [])
            passed = {r.get("id") for r in results if r.get("status") == "PASS" and r.get("evidence_refs")}
            uncertain = {r.get("id") for r in results if r.get("status") != "PASS"}
            if not required <= passed - uncertain:
                # Preserve newly found defects even when an old closure claim is
                # unsupported. Source inspection alone cannot close runtime gaps.
                row["pending_resolution"] = {
                    "report": report,
                    "evidence": evidence,
                    "reason": "Finding scope lacks fully passing verification",
                    "unverified_criteria": sorted(required - (passed - uncertain)),
                }
                continue
        row.update(status=disposition, resolved_at=s.now(), resolved_in=report, resolution_evidence=evidence)
        row.pop("pending_resolution", None)
        row.pop("not_rechecked_in", None)


def _record(state: RunState, source, reported, record, initial_scope=None):
    """Reconcile one reviewer's latest report against that reviewer's open findings."""
    rows = ledger(state)
    at = s.now()
    report = record.get("output")
    restore_initial_plan_scopes(state)
    scope = initial_scope or report_scope(state)
    # A repair only reformats an earlier report; it is not a fresh review of the work.
    open_ids = {row["id"] for row in rows if row.get("source") == source and row.get("status") == "open"}
    seen = {}
    for raw in reported:
        entry = _normalize(source, raw)
        cited = entry.pop("cited_id")
        if cited:
            if cited not in open_ids or cited in seen:
                raise ValueError(f"{source} finding id {cited} is not one open finding of this reviewer")
            entry["id"] = cited
        else:
            entry["id"] = allocate_id(state)
        seen[entry["id"]] = entry
    for row in rows:
        if row.get("source") != source or row.get("status") != "open":
            continue
        if row["id"] in seen:
            latest = seen.pop(row["id"])
            row.update(
                severity=latest["severity"],
                evidence=latest["evidence"],
                blocking=latest["blocking"],
                times_reported=row.get("times_reported", 1) + 1,
                last_reported_at=at,
                last_reported_in=report,
            )
            row.pop("not_rechecked_in", None)
        else:
            row["not_rechecked_in"] = report
    for entry in seen.values():
        rows.append(
            {
                **entry,
                "status": "open",
                "opened_at": at,
                "opened_in": report,
                "scope": scope,
                "times_reported": 1,
                "last_reported_at": at,
                "last_reported_in": report,
                "assigned_task": None,
            }
        )


def record_validation(state: RunState, validation, record):
    """The Validator's findings open or refresh Validator entries; its dispositions close them."""
    _record(state, "tester", validation.get("findings", []), record)
    if validation.get("verdict") == "BLOCKED":
        return
    _apply_dispositions(
        state,
        "tester",
        validation.get("finding_dispositions", []),
        record,
        report_scope(state),
        {c["id"] for c in (state.get("goal_contract") or {}).get("body", {}).get("acceptance_criteria", [])},
        not (record.get("report_repaired") or record.get("report_only")),
        validation,
    )


def record_decision(state: RunState, decision, record):
    """The Plan Reviewer's structured findings behave like the Validator's.

    A BLOCKED review closes findings only when its sole missing decision is a
    declared human artifact review and the independent validation is fresh.
    """
    initial_scope = (
        _initial_task_scope(state.get("goal_contract") or {}, decision.get("next_task") or {})
        if record.get("stage") == "plan_task" and not state.get("current_task")
        else None
    )
    _record(state, "task_planner", decision.get("findings", []), record, initial_scope)
    if decision.get("status") == "BLOCKED":
        required = {
            row["id"]
            for row in (state.get("goal_contract") or {}).get("body", {}).get("acceptance_criteria", [])
            if row.get("human_review") and row["id"] in (report_scope(state) or {}).get("criteria", [])
        }
        if not review_gate.review_only_permission(
            decision, decision.get("user_request", {}), required
        ) or not milestone_scope.fresh_validation(
            state, source_scope.snapshot(state["workspace"], state, base_snapshot=s.snapshot)
        ):
            return
    _apply_dispositions(
        state,
        "task_planner",
        decision.get("finding_dispositions", []),
        record,
        report_scope(state),
        {c["id"] for c in (state.get("goal_contract") or {}).get("body", {}).get("acceptance_criteria", [])},
        not (record.get("report_repaired") or record.get("report_only")),
        state.get("validation"),
    )


# The two halves one combined review writes (autocode_workflow.apply_checkpoint) and the source each records.
CHECKPOINT_HALVES = {"tester": "validation", "task_planner": "decision"}


def route_checkpoint_dispositions(state: RunState, value: dict, record: dict) -> tuple[dict, dict]:
    """Give each finding disposition of a combined review to the half whose ledger holds the finding.

    One call (``review_checkpoint``) writes a validation, recorded as the Tester's, and a decision, recorded as
    the Completion Reviewer's, so the same reviewer owns open findings in both ledgers. Each half closes only its
    own source's rows (_apply_dispositions), so a resolution written in the other half was a no-op: in a live
    fast-lane run (2026-11-29) the reviewer resolved both defects in each half, under the decision's ids, the
    validation's copies of them stayed open, and completion paused for the person. The runner moves each row to
    the half that owns its id, read from the ledger, never from the model; a row for an id no open finding has
    stays where it was. A report repair may keep a row the original review wrote verbatim in either half.
    """
    halves: dict[str, dict] = {}
    for half in CHECKPOINT_HALVES.values():
        report = value.get(half)
        if not isinstance(report, dict):
            return value, record
        halves[half] = report
    rows = {half: report.get("finding_dispositions", []) for half, report in halves.items()}
    if not all(isinstance(found, list) for found in rows.values()):
        return value, record
    owner = {row["id"]: CHECKPOINT_HALVES.get(row.get("source")) for row in open_entries(state)}
    routed: dict[str, list] = {half: [] for half in rows}
    placed: set = set()
    # Rows already in their owner's half first, so a duplicate written in the other half never replaces one.
    ordered = sorted(
        ((half, raw) for half, found in rows.items() for raw in found),
        key=lambda item: not (isinstance(item[1], dict) and owner.get(item[1].get("id")) == item[0]),
    )
    for half, raw in ordered:
        target = owner.get(raw.get("id")) if isinstance(raw, dict) else None
        if target is None:
            routed[half].append(raw)
            continue
        if raw["id"] in placed:
            continue
        placed.add(raw["id"])
        routed[target].append(raw)
    if routed == rows:
        return value, record
    value = {**value, **{half: {**halves[half], "finding_dispositions": routed[half]} for half in routed}}
    preserved = record.get("preserved_finding_dispositions")
    if isinstance(preserved, dict):
        union = [row for source in CHECKPOINT_HALVES for row in preserved.get(source) or []]
        record = {**record, "preserved_finding_dispositions": {**preserved, **dict.fromkeys(CHECKPOINT_HALVES, union)}}
    return value, record


FINDING_ID = re.compile(r"F-[0-9a-f]{10}")


def correct_checkpoint_task_findings(state: RunState, value: dict, record: dict) -> tuple[dict, dict]:
    """Assign every open finding when a combined review names its correction task's findings in words.

    A finding gets its id from the runner only when the report that raises it is recorded, so the one combined
    review cannot cite the id of a finding it raises in the same report. In a live fast-lane run (2026-11-29) it
    wrote the finding's description in ``next_task.findings``; ``assign`` refused it, two report repairs repeated
    it and the run stopped. An entry that is neither an open ledger id nor shaped like a finding id is such a
    description, so the list becomes empty, which assigns every open finding (``assign``), the new ones among
    them. A wrong id stays and is still refused. The correction is recorded on the stage record.
    """
    decision = value.get("decision")
    if not isinstance(decision, dict) or not isinstance(decision.get("next_task"), dict):
        return value, record
    task: dict = decision["next_task"]
    named = task.get("findings")
    if not isinstance(named, list) or not named:
        return value, record
    open_ids = {row["id"] for row in open_entries(state)}
    words = [item for item in named if not (isinstance(item, str) and (item in open_ids or FINDING_ID.fullmatch(item)))]
    if not words:
        return value, record
    value = {**value, "decision": {**decision, "next_task": {**task, "findings": []}}}
    note = {
        "field": "decision.next_task.findings",
        "replaced": copy.deepcopy(named),
        "with": [],
        "reason": "the combined review named findings in words, not ids; an empty list assigns every open finding",
    }
    return value, {**record, "checkpoint_corrections": [*(record.get("checkpoint_corrections") or []), note]}


def batch_limit(state: RunState):
    value = state.get("settings", {}).get("limits", {}).get("max_findings_per_task")
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("max_findings_per_task must be a nonnegative integer or null")
    return value or None


def assign(state: RunState, task, spec, decision):
    """Link open findings to the correction task; refuse a batch above the saved limit."""
    if spec.get("kind") != "implement":
        task["findings"] = []
        return
    open_ids = {row["id"] for row in open_entries(state)}
    requested = spec.get("findings")
    # The generation schema always includes the field, so an empty list means
    # "every open finding", the same as omitting it.
    if not requested:
        selected = sorted(open_ids)
    else:
        selected = list(dict.fromkeys(requested))
        unknown = [fid for fid in selected if fid not in open_ids]
        if unknown:
            raise ValueError("Task findings must name open ledger IDs: " + ", ".join(unknown))
    limit = batch_limit(state)
    if limit is not None and decision.get("status") == "REWORK" and len(selected) > limit:
        raise ValueError(
            f"Correction batch names {len(selected)} open findings; the saved limit is {limit}. "
            "Split the rework into smaller tasks, each addressing a few findings."
        )
    task["findings"] = selected
    for row in ledger(state):
        if row["id"] in selected and row.get("status") == "open":
            row["assigned_task"] = task["id"]
            row.setdefault("assigned_history", []).append({"task_id": task["id"], "at": s.now()})


def milestone(row):
    return (row.get("scope") or {}).get("milestone_id") or None


def handoff(state: RunState) -> list:
    """Compact open findings for role prompts: identity, source, text, milestone, fix task, repeat count."""
    return [
        {
            **{
                key: row.get(key)
                for key in (
                    "id",
                    "source",
                    "severity",
                    "finding",
                    "evidence",
                    "blocking",
                    "assigned_task",
                    "times_reported",
                )
            },
            "milestone": milestone(row),
            "not_rechecked": bool(row.get("not_rechecked_in")),
        }
        for row in open_entries(state)
    ]


def summary(state: RunState) -> dict:
    rows = state.get("findings_ledger", [])
    open_rows = [row for row in rows if row.get("status") == "open"]
    return {
        "open": len(open_rows),
        "resolved": sum(1 for row in rows if row.get("status") == "resolved"),
        "retracted": sum(1 for row in rows if row.get("status") == "retracted"),
        "by_source": {source: sum(1 for row in open_rows if row.get("source") == source) for source in SOURCES},
        "repeated": sum(1 for row in open_rows if row.get("times_reported", 1) > 1),
        "not_rechecked": sum(1 for row in open_rows if row.get("not_rechecked_in")),
        "entries": [
            copy.deepcopy(
                {
                    **{
                        key: row.get(key)
                        for key in (
                            "id",
                            "source",
                            "severity",
                            "finding",
                            "status",
                            "assigned_task",
                            "times_reported",
                            "opened_at",
                            "resolved_at",
                        )
                    },
                    "milestone": milestone(row),
                }
            )
            for row in rows
        ],
    }
