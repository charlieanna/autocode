"""Evidence-bound first serial repair assignment; ambiguity still goes to the Resolver."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_source_scope as source_scope
except ImportError:
    import autocode_source_scope as source_scope


import copy
from pathlib import Path

try:
    from . import autocode_builder_failure as builder_failure
    from . import autocode_changed_code_review as changed_code_review
    from . import autocode_check_refs as check_refs
    from . import autocode_failure_classification as classification
    from . import autocode_proof_findings as proof_findings
    from . import autocode_tool_containment as containment
    from . import autocode_util as util
    from . import autocode_visual_evidence as visual
except ImportError:
    import autocode_builder_failure as builder_failure
    import autocode_changed_code_review as changed_code_review
    import autocode_check_refs as check_refs
    import autocode_failure_classification as classification
    import autocode_proof_findings as proof_findings
    import autocode_tool_containment as containment
    import autocode_util as util
    import autocode_visual_evidence as visual


def _require(condition, reason):
    if not condition:
        raise util.Paused("PAUSED_STALE_HANDOFF", reason)


def _run_root(output):
    if not isinstance(output, str) or not output:
        return None
    path = Path(output)
    return next(
        (
            parent
            for parent in path.parents
            if parent.parent.name == "runs" and parent.parent.parent.name == ".autocode"
        ),
        None,
    )


def owned(path, workspace, run_dir, *, settings=None, scratch=()):
    """Whether a pinned file is this run's evidence: the one rule for acceptance and every later repair.

    A file outside workspace/.autocode/ is the project's. Inside it, only these belong to this run: its
    run directory; .autocode/evidence/, the shared area capture commands name; its own permission-recovery
    directory; the tool-containment `scratch` its launch records name (#419); its retained design reference
    (.autocode/design-inputs/<manifest hash>/); and a capture bundle file that the bundle's manifest names
    for that design (.autocode/captures/<id>/). Anything else there may be another run's.
    """
    target, private, settings = Path(path), Path(workspace) / ".autocode", settings or {}
    if not target.is_relative_to(private):
        return True
    retained = [
        Path(row["root"])
        for row in (settings.get("design_manifest"), *(settings.get("design_manifest_history") or ()))
        if isinstance(row, dict)
        and isinstance(row.get("root"), str)
        and Path(row["root"]) == private / "design-inputs" / str(row.get("manifest_hash"))
    ]
    roots = (
        Path(run_dir),
        private / "evidence",
        private / "recovery-evidence" / util.digest(str(Path(run_dir).resolve())),
        *scratch,
        *retained,
    )
    return any(target.is_relative_to(root) for root in roots) or visual.bundle_file(settings, workspace, target)


def require_owned(pins, state: RunState, record, workspace, run_dir):
    """Refuse, when a validation is accepted, a pin that a later repair would refuse to re-verify.

    route() and resolver recovery re-verify the accepted validation's pins through owned(). Refused only
    then, a pin would pause every REWORK, and the Completion Reviewer cannot change the Validator's pins;
    refused here, it is an ordinary rejected report. Only the stage's own launch made its containment scratch.
    """
    workspace, run_dir = Path(workspace).resolve(), Path(run_dir).resolve()
    scratch = containment.recorded_scratch([record], workspace)
    for path in pins:
        if not owned(path, workspace, run_dir, settings=state.get("settings"), scratch=scratch):
            # #3892: name the run the receipt was expected to belong to, so a mistyped run id under
            # .autocode/runs/ is readable in the rejection itself.
            raise ValueError(
                f"Evidence under .autocode/ does not belong to this run: {path}. The expected run is "
                f"{Path(run_dir).name}; a later repair re-verifies every "
                "evidence pin, so cite .autocode/ files only from this run directory, .autocode/evidence/"
                + (f", this stage's tool_containment.scratch ({scratch[0]})" if scratch else "")
                + ", a capture bundle's manifest.json and the artifacts it lists, or the retained design inputs."
            )


def _owned(path, workspace, run_dir, *, artifact=False, settings=None, scratch=()):
    _require(isinstance(path, str) and bool(path), "Repair evidence has no file path")
    target = Path(path)
    target = target if target.is_absolute() else workspace / target
    _require(".." not in target.parts and target.is_relative_to(workspace), "Repair evidence is outside this workspace")
    _require(not artifact or target.is_relative_to(run_dir), "Stage evidence belongs to another run")
    _require(
        owned(target, workspace, run_dir, settings=settings, scratch=scratch),
        f"Repair evidence belongs to another run; the expected run is {Path(run_dir).name}",
    )
    _require(
        not any(parent.is_symlink() for parent in (target, *target.parents) if parent.is_relative_to(workspace)),
        "Repair evidence traverses a symlink",
    )
    _require(target.is_file(), "Repair evidence is missing")
    return target


def _report(path):
    try:
        return util.read_object(path)
    except (OSError, ValueError, RuntimeError) as error:
        raise util.Paused("PAUSED_STALE_HANDOFF", "Saved repair report is unreadable") from error


def _hash(path):
    try:
        return util.file_hash(path)
    except OSError as error:
        raise util.Paused("PAUSED_STALE_HANDOFF", "Repair evidence cannot be read") from error


def _seal(record, value, workspace, run_dir):
    fields = ("stage", "task_id", "source_revision", "contract_hash", "contract_revision")
    binding = {field: record.get(field) for field in fields}
    _require(
        all(isinstance(binding[field], str) and binding[field] for field in fields[:-1])
        and type(binding["contract_revision"]) is int
        and binding["contract_revision"] > 0,
        "Repair report has incomplete runner provenance",
    )
    _require(
        all(value.get(field) == binding[field] for field in ("task_id", "contract_hash", "contract_revision")),
        "Repair report does not match its runner provenance",
    )
    paths = {
        key: str(_owned(record[key], workspace, run_dir, artifact=True))
        for key in ("output", "events", "reported_output")
        if record.get(key)
    }
    _require("output" in paths and "events" in paths, "Repair report lacks saved events")
    _require(
        util.digest(_report(paths["output"])) == util.digest(value),
        "Saved normalized repair report differs from the accepted value",
    )
    return {
        "version": 1,
        "run_dir": str(run_dir),
        "binding": binding,
        "paths": paths,
        "hashes": {path: _hash(path) for path in paths.values()},
        "report_digest": util.digest(value),
    }


def _repaired(record):
    return any(record.get(key) for key in ("report_only", "report_repaired", "repaired_by", "applied_original_events"))


def verify_existing(record):
    """Verify existing authority before a report loader can parse or overwrite it."""
    if "rework_evidence" not in record or _repaired(record):
        return
    seal = record["rework_evidence"]
    _require(
        isinstance(seal, dict) and isinstance(seal.get("run_dir"), str) and bool(seal["run_dir"]),
        "Existing repair seal lost its run provenance",
    )
    root = Path(seal["run_dir"])
    _require(
        root.is_absolute()
        and root.parent.name == "runs"
        and root.parent.parent.name == ".autocode"
        and _run_root(record.get("output")) == root,
        "Existing repair seal belongs to a different run",
    )
    _verify(record, root.parent.parent.parent, root)


def capture(record, value):
    """Seal normalized, unrepaired modern reports at the report-loader boundary."""
    if record.get("stage") not in ("tester", "review_completion") or _repaired(record):
        return value
    if not isinstance(value, dict) or not all(
        value.get(key) for key in ("contract_hash", "contract_revision", "task_id")
    ):
        _require("rework_evidence" not in record, "A sealed report lost its accepted provenance")
        return value
    root = _run_root(record.get("output"))
    if root is None or not all(
        record.get(key) for key in ("task_id", "source_revision", "contract_hash", "contract_revision")
    ):
        # Old reports without runner provenance remain usable, but cannot earn this optimization.
        _require("rework_evidence" not in record, "A sealed report lost its runner provenance")
        return value
    workspace = root.parent.parent.parent
    sealed = _seal(record, value, workspace, root)
    if "rework_evidence" in record:
        _require(record["rework_evidence"] == sealed, "Sealed repair evidence changed; it cannot be repinned")
    else:
        # Sole writer: capture. Readers: route and report reconciliation through capture.
        record["rework_evidence"] = sealed
    return value


def _verify(record, workspace, run_dir, value=None):
    if "rework_evidence" not in record or _repaired(record):
        return None
    seal = record["rework_evidence"]
    _require(isinstance(seal, dict) and bool(seal), "Existing repair seal is incomplete")
    _require(run_dir.is_relative_to(workspace / ".autocode" / "runs"), "Repair run does not belong to this workspace")
    paths = {
        key: _owned(record[key], workspace, run_dir, artifact=True)
        for key in ("output", "events", "reported_output")
        if record.get(key)
    }
    _require("output" in paths and "events" in paths, "Sealed repair report lost its artifact paths")
    report = _report(paths["output"]) if value is None else value
    _require(_seal(record, report, workspace, run_dir) == seal, "Saved repair seal or evidence changed")
    return report


def _eligible(state: RunState, decision, record, previous_criteria, prior_request, pending_human, retry_policy):
    settings = state.get("settings", {})
    body = cast(dict, state["goal_contract"])["body"]
    task = state.get("current_task") or {}
    spec = decision.get("next_task") or {}
    milestones = body.get("milestones") or []
    stages = state.get("stages", [])
    builders = [row for row in stages if row.get("stage") == "builder"]
    retry = settings.get("builder_retry") or {}
    ordinary = retry.get("ordinary_retries")
    if (
        state.get("version", 2) < 3
        or settings.get("workflow")
        or state.get("progressive")
        or state.get("parent_run")
        or state.get("parent_batch")
        or state.get("orchestration_batch")
        or state.get("orchestration_history")
        or task.get("milestone_ids")
        or pending_human
        or prior_request
        or state.get("direct_rework_assignments")
        or state.get("resolution_history")
        or state.get("recovery_context")
        or state.get("automatic_timeout_recoveries")
        or state.get("pending_report_repair")
        or state.get("report_repair_history")
        or state.get("builder_retry_decisions")
        or any(
            row.get("stage") == "resolve" or _repaired(row) or row.get("timed_out") or row.get("interrupted")
            for row in stages
        )
        or any(row.get("needs_replan") for row in state.get("milestone_progress", {}).values())
        # The one build a review sent back, plus any round the failing proof sent back before the Tester
        # (proof_findings.builder_round): that round was no review's rework, so it leaves this first repair.
        or len(builders) != 1 + proof_findings.builder_rounds_taken(state)
        or any(
            row.get("rejected")
            or row.get("batch_id")
            or row.get("task_id") != task.get("id")
            or row.get("exit_code") != 0
            or row.get("role") != "builder"
            for row in builders
        )
        or _repaired(record)
        or record.get("timed_out")
        or record.get("interrupted")
        or type(record.get("exit_code")) is not int
        or record["exit_code"] != 0
        or not retry_policy.enabled(state)
        or type(ordinary) is not int
        or not 1 <= ordinary <= 3
        or any(lane.get("failures") or lane.get("action") for lane in state.get("builder_retries", {}).values())
    ):
        return False
    if (
        len(milestones) != 1
        or task.get("milestone_id") != milestones[0].get("id")
        or spec.get("milestone_id") != task.get("milestone_id")
        or spec.get("kind") != "implement"
        or task.get("kind") != "implement"
        or decision.get("user_request", {}).get("kind") != "none"
        or body.get("open_blocking_questions")
        or not isinstance(decision.get("next_objective"), str)
        or not decision["next_objective"].strip()
    ):
        return False
    for key in ("requirements", "acceptance_criteria", "validation_plan"):
        entries = spec.get(key)
        if (
            not isinstance(entries, list)
            or not entries
            or any(not isinstance(item, str) or not item.strip() for item in entries)
        ):
            return False
    identity = lambda rows: [
        {key: value for key, value in row.items() if key not in ("evidence", "status")} for row in rows
    ]
    reviewed = decision.get("acceptance_criteria", [])
    # A reviewer can report blocked/unverified without changing the criterion.
    # New verified/other statuses still require the ordinary diagnosis path.
    status_safe = all(
        new.get("status") == old.get("status") or new.get("status") in ("unverified", "blocked")
        for old, new in zip(previous_criteria, reviewed, strict=False)
    )
    approved = body.get("acceptance_criteria") or []
    if (
        identity(previous_criteria) != identity(reviewed)
        or not status_safe
        or {row["id"]: row["criterion"] for row in previous_criteria}
        != {row["id"]: row["criterion"] for row in approved}
        or spec["acceptance_criteria"] != task.get("acceptance_criteria")
        or spec["acceptance_criteria"] != milestones[0].get("acceptance_criteria")
        or len(set(spec["acceptance_criteria"])) != len(spec["acceptance_criteria"])
    ):
        return False
    paths = decision.get("affected_paths") or []
    if (
        not paths
        or len(set(paths)) != len(paths)
        or set(paths) != set(task.get("affected_paths") or [])
        or set(paths) != set(milestones[0].get("affected_paths") or [])
        or any(not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts for path in paths)
    ):
        return False
    evidence, findings = decision.get("evidence"), decision.get("findings")
    return (
        isinstance(evidence, list)
        and bool(evidence)
        and all(isinstance(item, str) and item.strip() for item in evidence)
        and isinstance(findings, list)
        and bool(findings)
        and any(row.get("blocking") is True for row in findings)
        and all(
            isinstance(row.get("evidence"), str)
            and row["evidence"].strip()
            and isinstance(row.get("finding"), str)
            and row["finding"].strip()
            for row in findings
        )
    )


def guard_pending_human(state: RunState):
    """A completed repair proposal cannot consume an unanswered human decision."""
    pending = state.get("status") in ("WAITING_FOR_USER", "AWAITING_GOAL_APPROVAL") or any(
        state.get(key) for key in ("user_request", "pending_questions", "resolver_human_proposal")
    )
    if pending:
        raise util.Paused(
            "PAUSED_RESOLVER", "Resolve the existing human decision before assigning or diagnosing this repair"
        )


def route(runtime, state: RunState, decision, record, queue, retry_policy, *, run_dir):
    """Preserve human holds; queue other repairs and replace only a proven first repair."""
    _require(
        record.get("stage") in (None, "review_completion") and decision.get("status") == "REWORK",
        "Repair routing requires a Completion REWORK report",
    )
    task = state.get("current_task") or {}
    previous_criteria = copy.deepcopy(state.get("acceptance_criteria", []))
    prior_request = bool(state.get("resolution_request"))
    # A historical display receipt may remain after domain-level goal approval.
    # Hold actual waiting states, unresolved questions/requests and queued proposals.
    guard_pending_human(state)
    pending_human = False
    root = Path(run_dir)
    workspace = Path(state["workspace"])
    completion = _verify(record, workspace, root, decision)
    validation = state.get("validation") or {}
    validators = [
        row
        for row in state.get("stages", [])
        if row.get("stage") == "tester" and not row.get("rejected") and row.get("output") == validation.get("output")
    ]
    accepted: Any = validators[0] if len(validators) == 1 else None
    report = _verify(accepted, workspace, root) if accepted is not None else None
    if report is not None:
        # apply_review_result resolves runner-owned check:<n> aliases after loading.
        # Compare that accepted representation while retaining the original sealed file.
        report = check_refs.resolve(
            copy.deepcopy(report),
            current_proof=changed_code_review.proof_path(
                state.get("regression_proof"), (accepted or {}).get("source_revision")
            ),
        )
        _require(
            all(validation.get(key) == value for key, value in report.items()),
            "Accepted Validator body no longer matches its sealed report",
        )
        _require(
            all(
                validation.get(key) == accepted.get(key)
                for key in ("task_id", "contract_hash", "contract_revision", "source_revision")
            ),
            "Validator provenance differs from its accepted stage",
        )
    current_validation = all(
        validation.get(key) == expected
        for key, expected in (
            ("task_id", task.get("id")),
            ("contract_hash", cast(dict, state["goal_contract"])["hash"]),
            ("contract_revision", cast(dict, state["goal_contract"])["revision"]),
            ("source_revision", record.get("source_revision")),
        )
    )
    pins = validation.get("evidence_hashes") or {}
    # Pins are re-verified only through a sealed accepted Validator: only its own launch made the
    # containment scratch it may cite, as at acceptance (require_owned). Another stage's or run's is not.
    rule = {"settings": state.get("settings"), "scratch": containment.recorded_scratch([accepted or {}], workspace)}
    if report is not None and current_validation:
        for path, digest in pins.items():
            _require(_hash(_owned(path, workspace, root, **rule)) == digest, "Validator evidence changed before repair")
    queue(state, decision, record)
    _require(
        not any(row.get("source_output") == record.get("output") for row in state.get("direct_rework_assignments", [])),
        "This Completion repair was already assigned; reconcile its existing handoff",
    )
    if (
        completion is None
        or report is None
        or not current_validation
        or validation.get("verdict") != "FAIL"
        or not _eligible(state, decision, record, previous_criteria, prior_request, pending_human, retry_policy)
    ):
        return False
    # Queue admission must not turn a concurrent edit into fresh authoritative pins.
    _verify(record, workspace, root, decision)
    _verify(accepted, workspace, root)
    builders = [row for row in state["stages"] if row.get("stage") == "builder"]
    builder = builders[0]
    roles = state["settings"].get("roles", {})
    builder_model = (builder.get("launch_route") or roles.get("builder") or {}).get("model")
    validator_model = (accepted.get("launch_route") or roles.get("tester") or {}).get("model")
    if (
        accepted.get("role") != "tester"
        or validation.get("reviewer_role") != "tester"
        or accepted.get("changed_files")
        or accepted.get("report_only")
        or type(accepted.get("exit_code")) is not int
        or accepted["exit_code"] != 0
        or not all(isinstance(model, str) and model for model in (builder_model, validator_model))
        or cast(str, builder_model).rsplit("/", 1)[-1] == cast(str, validator_model).rsplit("/", 1)[-1]
        or (builder.get("thread_id") and builder.get("thread_id") == accepted.get("thread_id"))
    ):
        return False
    failed = [
        check
        for check in validation.get("checks", [])
        if type(check.get("exit_code")) is int and check["exit_code"] != 0
    ]
    if not failed or not pins:
        return False
    shared_receipt = False
    for check in failed:
        ref = check.get("evidence_ref") or ""
        if ref.startswith("event:"):
            if accepted["events"] not in pins:
                return False
        else:
            receipt_path = _owned(ref, workspace, root, **rule)
            receipt = _report(receipt_path)
            raw = _owned(receipt.get("full_output"), workspace, root, **rule)
            if str(receipt_path) not in pins or str(raw) not in pins:
                return False
            shared_receipt |= not receipt_path.is_relative_to(root) or not raw.is_relative_to(root)
    try:
        verified_checks = copy.deepcopy(validation["checks"])
        runtime.support.verify_checks(
            verified_checks,
            workspace,
            accepted["events"],
            hidden_exit=[],  # an accepted report's hidden exit codes were seen by its replay (#4165)
            **runtime.check_evidence_options(accepted),
        )
    except ValueError as error:
        raise util.Paused("PAUSED_STALE_HANDOFF", "Failed check lacks an executed Validator receipt") from error
    facts = builder_failure.check_facts(verified_checks, accepted, workspace, read_events=runtime.support.events)
    if classification.classify({"record": accepted, "checks": facts, "checks_verified": True}) != "execution":
        return False  # Keep the sealed queued handoff; no operational failure buys a writer retry.
    if shared_receipt:
        return False  # Captures outside the run directory still need ordinary Resolver admission.
    current = source_scope.snapshot(workspace, state, base_snapshot=runtime.support.snapshot)
    _require(current["revision"] == record["source_revision"], "Source changed while admitting the repair")
    probe = copy.deepcopy(state)
    probe["iteration"] += 1
    try:
        runtime.lifecycle.assign_task(probe, decision, current)
    except ValueError:
        return False  # A valid rejection may still need the Resolver to formulate its task.
    except util.Paused as error:
        if not error.status.startswith("PAUSED_MILESTONE_"):
            raise
    candidate = copy.deepcopy(state)
    candidate["iteration"] += 1
    reason = "Completion Owner supplied a bounded REWORK assignment: " + decision["next_objective"]
    action = retry_policy.failure(candidate, record["output"], reason, classification="execution")
    if action != "retry":
        return False  # Only a verified ordinary execution retry is a direct assignment.
    _require(action == "retry", "Direct repair must not manufacture an escalation allowance")
    try:
        runtime.lifecycle.assign_task(candidate, decision, current)
    except ValueError:
        return False
    except util.Paused as error:
        if not error.status.startswith("PAUSED_MILESTONE_"):
            raise
        runtime.milestones.handle_gate(
            candidate,
            error,
            current,
            origin={"stage": "review_completion", "output": record["output"]},
            ask_user=runtime.lifecycle.wait_for_user,
        )
        runtime.goals.record_decision(candidate, decision)
        cast(dict, state).clear()
        state.update(candidate)
        return True
    runtime.goals.record_decision(candidate, decision)
    request = cast(dict, candidate.pop("resolution_request"))
    # Sole writer: route. Readers: route's replay guard and the public run view.
    candidate.setdefault("direct_rework_assignments", []).append(
        {
            "source_task_id": task["id"],
            "assigned_task_id": cast(dict, candidate["current_task"])["id"],
            "contract_hash": cast(dict, state["goal_contract"])["hash"],
            "contract_revision": cast(dict, state["goal_contract"])["revision"],
            "source_revision": record["source_revision"],
            "source_output": record["output"],
            "source_stage": "review_completion",
            "provenance": "completion_direct_assignment",
            "report_digest": record["rework_evidence"]["report_digest"],
            "evidence_hashes": {
                **request["evidence_hashes"],
                **record["rework_evidence"]["hashes"],
                **accepted["rework_evidence"]["hashes"],
            },
            "retry_charge": {"action": action, "evidence": record["output"], "iteration": candidate["iteration"]},
            "reason": reason,
            "assigned_at": util.now(),
        }
    )
    candidate.pop("agent_request", None)
    candidate.update(
        {
            "status": "RUNNING",
            "phase": "EXECUTING",
            "next_action": decision["next_objective"],
            "next_stage": runtime.dispatch.build_stage(candidate),
        }
    )
    cast(dict, state).clear()
    state.update(candidate)
    return True
