"""The goal lifecycle: install a drafted contract, present it, approve it, assign its tasks, and ask the
user when a decision is needed.

These steps drive the milestone, finding, dispatch, planning and Resolver-request machinery. The
contract itself (schemas, tokens, validation, invalidation) is autocode_goals, which imports nothing
from here, so a module that only reads a contract does not pull that machinery in. See AGENTS.md.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_assumption_ledger as assumption_ledger
    from . import autocode_auto_lane as auto_lane
    from . import autocode_component_plan as component_plan
    from . import autocode_criteria_wording as criteria_wording
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_expected_exit_conflicts as expected_exit
    from . import autocode_fail_first as fail_first
    from . import autocode_git_delivery_policy as git_delivery_policy
    from . import autocode_plan_consistency as plan_consistency
    from . import autocode_plan_defects as plan_defects
    from . import autocode_planning_faults as planning_faults
    from . import autocode_review_only as review_only
    from . import autocode_roles as roles
    from . import autocode_source_scope as source_scope
    from . import autocode_stage_gate as stage_gate
    from . import autocode_stop_kinds as stop_kinds
    from . import autocode_task_archive as task_archive
    from . import autocode_technical_questions as technical_questions
except ImportError:
    import autocode_assumption_ledger as assumption_ledger
    import autocode_auto_lane as auto_lane
    import autocode_component_plan as component_plan
    import autocode_criteria_wording as criteria_wording
    import autocode_discussion_scope as discussion_scope
    import autocode_expected_exit_conflicts as expected_exit
    import autocode_fail_first as fail_first
    import autocode_git_delivery_policy as git_delivery_policy
    import autocode_plan_consistency as plan_consistency
    import autocode_plan_defects as plan_defects
    import autocode_planning_faults as planning_faults
    import autocode_review_only as review_only
    import autocode_roles as roles
    import autocode_source_scope as source_scope
    import autocode_stage_gate as stage_gate
    import autocode_stop_kinds as stop_kinds
    import autocode_task_archive as task_archive
    import autocode_technical_questions as technical_questions


import copy

try:
    from . import autocode_base_examples as base_examples
    from . import autocode_draft_examples as examples
except ImportError:
    import autocode_base_examples as base_examples
    import autocode_draft_examples as examples
import difflib
import json
import re
import uuid
from pathlib import Path

try:
    from . import autocode_interaction_timing as interaction_timing
except ImportError:
    import autocode_interaction_timing as interaction_timing

SUPPORTED_VERSION = 3

try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_approval_view as approval_view
    from . import autocode_brief_obligations as brief_obligations
    from . import autocode_criterion_changes as criterion_changes
    from . import autocode_current_behavior as current_behavior
    from . import autocode_design_plan as design_plan
    from . import autocode_efficiency as efficiency
    from . import autocode_finding_rescope as finding_rescope
    from . import autocode_findings as findings
    from . import autocode_goal_file as goal_file
    from . import autocode_limit_events as limit_events
    from . import autocode_milestones as checkpoints
    from . import autocode_native_test_names as native_test_names
    from . import autocode_open_work as open_work
    from . import autocode_operational_change as operational_change
    from . import autocode_operational_settle as operational_settle
    from . import autocode_phase_timing as phase_timing
    from . import autocode_plan_base_guards as plan_base_guards
    from . import autocode_plan_chat as plan_chat
    from . import autocode_plan_interpreter as plan_interpreter
    from . import autocode_plan_retention as plan_retention
    from . import autocode_plan_test_suite as plan_test_suite
    from . import autocode_plan_tool_admission as plan_tool_admission
    from . import autocode_planning_cycle as planning_cycle
    from . import autocode_progressive_state as progressive_state
    from . import autocode_proof_declarations as proof_declarations
    from . import autocode_recovery_context as recovery_context
    from . import autocode_requirements_file as requirements_file
    from . import autocode_requirements_review as requirements_review
    from . import autocode_resolver_human as human
    from . import autocode_resolver_recommendation as recommendation
    from . import autocode_review_routing as review_routing
    from . import autocode_risk_obligations as risk_obligations
    from . import autocode_run_status as run_status
    from . import autocode_runner_check as runner_check
    from . import autocode_scope_question as scope_question
    from . import autocode_source_log as source_log
    from . import autocode_suite_flakes as suite_flakes
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_task_feasibility as task_feasibility
    from . import autocode_test_cases as test_cases
    from . import autocode_trace_coverage as trace_coverage
    from . import autocode_util as s
    from . import autocode_verification_plan as verification_plan
    from . import autocode_workflows as workflows
    from . import autocode_worktree_inventory as worktree_inventory
    from .autocode_contract_identity import equivalent_reviewed_body, historical_approval
    from .autocode_goals import (
        BODY_SCHEMA,
        BRIEF_FIELDS,
        LEGACY_BODY_SCHEMA,
        PLANNING_BODY_SCHEMA,
        approved,
        check_delegable,
        handoff_ref,
        initial_decision,
        invalidate,
        missing_human_reviews,
        open_obligations,
        plan_preview,
        record_decision,
        requested_review_criteria,
        review_token,
        revision_guard,
        sealed,
        source_texts,
        start_clarification_episode,
        token,
        validate_requirements_body,
    )
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_approval_view as approval_view
    import autocode_brief_obligations as brief_obligations
    import autocode_criterion_changes as criterion_changes
    import autocode_current_behavior as current_behavior
    import autocode_design_plan as design_plan
    import autocode_efficiency as efficiency
    import autocode_finding_rescope as finding_rescope
    import autocode_findings as findings
    import autocode_goal_file as goal_file
    import autocode_limit_events as limit_events
    import autocode_milestones as checkpoints
    import autocode_native_test_names as native_test_names
    import autocode_open_work as open_work
    import autocode_operational_change as operational_change
    import autocode_operational_settle as operational_settle
    import autocode_phase_timing as phase_timing
    import autocode_plan_base_guards as plan_base_guards
    import autocode_plan_chat as plan_chat
    import autocode_plan_interpreter as plan_interpreter
    import autocode_plan_retention as plan_retention
    import autocode_plan_test_suite as plan_test_suite
    import autocode_plan_tool_admission as plan_tool_admission
    import autocode_planning_cycle as planning_cycle
    import autocode_progressive_state as progressive_state
    import autocode_proof_declarations as proof_declarations
    import autocode_recovery_context as recovery_context
    import autocode_requirements_file as requirements_file
    import autocode_requirements_review as requirements_review
    import autocode_resolver_human as human
    import autocode_resolver_recommendation as recommendation
    import autocode_review_routing as review_routing
    import autocode_risk_obligations as risk_obligations
    import autocode_run_status as run_status
    import autocode_runner_check as runner_check
    import autocode_scope_question as scope_question
    import autocode_source_log as source_log
    import autocode_suite_flakes as suite_flakes
    import autocode_superseded_tests as superseded_tests
    import autocode_task_feasibility as task_feasibility
    import autocode_test_cases as test_cases
    import autocode_trace_coverage as trace_coverage
    import autocode_util as s
    import autocode_verification_plan as verification_plan
    import autocode_workflows as workflows
    import autocode_worktree_inventory as worktree_inventory
    from autocode_contract_identity import equivalent_reviewed_body, historical_approval
    from autocode_goals import (
        BODY_SCHEMA,
        BRIEF_FIELDS,
        LEGACY_BODY_SCHEMA,
        PLANNING_BODY_SCHEMA,
        approved,
        check_delegable,
        handoff_ref,
        initial_decision,
        invalidate,
        missing_human_reviews,
        open_obligations,
        plan_preview,
        record_decision,
        requested_review_criteria,
        review_token,
        revision_guard,
        sealed,
        source_texts,
        start_clarification_episode,
        token,
        validate_requirements_body,
    )


def validate_body(state: RunState, body, *, ready=False, allow_legacy=False, origin=None):
    """Refuse a contract body this run cannot hold. ``origin`` is the draft's (install_draft's, or the saved
    contract's at approval): the user's own edit is not held to the Go test names read from their brief."""
    legacy = allow_legacy and not any(key in body for key in BRIEF_FIELDS)
    schema = PLANNING_BODY_SCHEMA if "initial_task" in body else LEGACY_BODY_SCHEMA if legacy else BODY_SCHEMA
    cases = review_only.evidence.required_cases(state)
    if cases:
        schema = review_only.evidence.body_schema(schema)
    s.validate_schema(body, design_plan.body_schema(schema, (state.get("settings") or {}).get("design_manifest")))
    component_plan.validate(
        state.get("task", ""), (state.get("settings") or {}).get("regression", {}).get("test_root"), body
    )
    if refused := discussion_scope.empty_change_set_refusal(
        body, read_only=discussion_scope.is_read_only_discussion(state)
    ):
        raise ValueError(refused)
    if (
        not legacy
        and (origin in PLANNER_DRAFT_ORIGINS or ready)
        and (
            refused := git_delivery_policy.delivery_refusal(
                body,
                workflow_kind=(state.get("workflow") or {}).get("kind"),
                review_only=review_only.enabled(state),
                read_only_discussion=discussion_scope.is_read_only_discussion(state),
                workflow_mode=((state.get("settings") or {}).get("workflow") or {}).get("mode"),
            )
        )
    ):
        raise ValueError(refused)
    brief_obligations.validate_body(state, body, ready=ready)
    risk_obligations.validate_body(state, body, ready=ready)
    if "initial_task" in body and not (body["initial_task"]["kind"] == "none" and body["open_blocking_questions"]):
        first = body["initial_task"]
        verification_plan.require_scaffolding(state.get("workspace"), first["affected_paths"], first["validation_plan"])
    questions = body["open_blocking_questions"]
    check_delegable(questions)
    if not allow_legacy and (origin is None or origin in PLANNER_DRAFT_ORIGINS):
        exempt = (
            set((state.get("clarification_episode") or {}).get("converted_to_decision") or ())
            | set(plan_defects.SINGLE_ROUND_IDS)
            | {
                str(row["id"])
                for row in (((state.get("requirements_handoff") or {}).get("report") or {}).get("open_questions") or [])
                if isinstance(row, dict) and row.get("id")
            }
            | {
                str(row["id"])
                for row in (state.get("deferred_obligations") or [])
                if isinstance(row, dict) and row.get("id") and row.get("status") != "resolved"
            }
        )
        if refused := plan_defects.question_refusal(
            body,
            exempt=exempt,
            greenfield=assumption_ledger.verifier(state, None)("") is None,
            source_texts=source_texts(state),
            flaky_tests=suite_flakes.observed_flaky_tests(state),
        ):
            raise ValueError(refused)
    criteria = body["acceptance_criteria"]
    milestones = body.get("milestones", [])
    if not questions and not criteria:
        raise ValueError("Each required criterion needs a stable ID, behavior and verification method")
    for rows in (questions, criteria, milestones):
        ids = [r["id"] for r in rows]
        if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", x) for x in ids):
            raise ValueError("Question, criterion and milestone IDs must be nonempty and unique")
    if not test_cases.non_build(state):
        proof_declarations.validate(criteria)
    superseded_tests.validate(state, criteria)
    criterion_ids = {row["id"] for row in criteria}
    for milestone in milestones:
        covered = milestone["acceptance_criteria"]
        if (
            not milestone["objective"].strip()
            or not covered
            or len(set(covered)) != len(covered)
            or not set(covered) <= criterion_ids
        ):
            raise ValueError("Each milestone needs an objective and existing acceptance criterion IDs")
        verification_plan.require_scaffolding(
            state.get("workspace"),
            milestone.get("affected_paths", []),
            [row["verification_method"] for row in criteria if row["id"] in covered],
        )
    if any("depends_on" in milestone for milestone in milestones):
        if any("depends_on" not in milestone for milestone in milestones):
            raise ValueError("Every milestone must declare depends_on when dependencies are planned")
        graph = {milestone["id"]: milestone["depends_on"] for milestone in milestones}
        visiting, visited = set(), set()

        def visit(milestone_id):
            if milestone_id in visiting:
                raise ValueError("Milestone dependencies contain a cycle")
            if milestone_id in visited:
                return
            visiting.add(milestone_id)
            for dependency in graph[milestone_id]:
                if dependency not in graph:
                    raise ValueError(f"Milestone {milestone_id} depends on an unknown milestone")
                visit(dependency)
            visiting.remove(milestone_id)
            visited.add(milestone_id)

        for milestone_id in graph:
            visit(milestone_id)
        first = body.get("initial_task", {})
        if first.get("kind") in ("implement", "validate") and graph.get(first["milestone_id"]):
            raise ValueError(
                f"initial_task milestone {first['milestone_id']} has unmet prerequisites; "
                "start with a milestone whose depends_on is []"
            )
    if "initial_task" in body and not (body["initial_task"]["kind"] == "none" and body["open_blocking_questions"]):
        validate_initial_task(state, body)
        if not legacy:
            reqs = run_requirements(state)
            if criteria_wording.bare_requirement_ids(body["initial_task"]["requirements"], reqs):
                raise ValueError(
                    criteria_wording.requirement_refusal(
                        "initial_task.requirements", body["initial_task"]["requirements"], reqs
                    )
                )
    for key, value in body.items():
        if isinstance(value, list) and any(isinstance(x, str) and not x.strip() for x in value):
            raise ValueError(f"{key} contains an empty entry")
    for q in questions:
        if not q["question"].strip() or not q["why"].strip():
            raise ValueError("A blocking question needs its decision and consequence")
        if q["id"] in state.get("answers", {}):
            raise ValueError(f"Question {q['id']} already answered; use the saved answer")
    for row in body["accepted_assumptions"] + body["delegated_decisions"]:
        if row["basis"] in ("user_answer", "delegated"):
            answer = state.get("answers", {}).get(row["answer_id"])
            if not answer or (row["basis"] == "delegated" and answer["kind"] != "delegated"):
                raise ValueError("A claimed user decision needs an actual saved user event")
        elif row["basis"] == "user_feedback":
            if not any(
                event.get("id") == row["answer_id"] and event in state.get("user_events", [])
                for event in state.get("brief_feedback", [])
            ):
                raise ValueError("A feedback-based decision needs an actual saved feedback event")
        elif row["answer_id"]:
            raise ValueError("An inferred decision cannot cite a fabricated answer")
    if any(row["basis"] != "delegated" for row in body["delegated_decisions"]):
        raise ValueError("Delegation must be explicitly recorded by the user")
    if ready or not questions:
        if cases and (problems := review_only.evidence.plan_problems(criteria, cases)):
            raise ValueError(" ".join(problems))
        if not criteria or any(
            not row["criterion"].strip() or not row["verification_method"].strip() for row in criteria
        ):
            raise ValueError("Each required criterion needs a stable ID, behavior and verification method")
        for key in ("intended_outcome", "intended_user", "deliverables", "required_behaviors", "permission_boundaries"):
            if not body[key] or (isinstance(body[key], str) and not body[key].strip()):
                raise ValueError(f"Contract is missing {key}")
        if not legacy:
            for key in BRIEF_FIELDS:
                if not body[key]:
                    raise ValueError(f"Build brief is missing {key}")
            if set(c for m in milestones for c in m["acceptance_criteria"]) != criterion_ids:
                raise ValueError("Implementation milestones must cover every acceptance criterion")
        # A Go test the user asked for is proven only under its own name (#498), whatever a review accepted.
        native_test_names.check(state, body, origin=origin)
        # Every planned test is one the proof's suite runs (#2889), known now rather than after a Builder round.
        plan_test_suite.check(state, body, origin=origin)
    if milestones and not questions:
        # Every bug-fix checkpoint gives its proof something that can fail first, as the gate reads it (#3962).
        fail_first.refuse(state, body)
    design_plan.validate((state.get("settings") or {}).get("design_manifest"), body, ready=ready)
    if refused := source_scope.path_refusal(body):
        raise ValueError(refused)
    if origin != native_test_names.USER_EDIT and (
        refused := plan_consistency.refusal(
            body,
            workspace=state.get("workspace"),
            authorized_texts=plan_consistency.authorized_texts(state),
            check_script_binaries=origin in plan_consistency.MODEL_PLAN_ORIGINS,
        )
    ):
        raise ValueError(refused)


def _concrete_plan_body_at_cap(state: RunState, body: dict, *, origin=None) -> dict | None:
    """At the hard review cap on finalize_plan, ensure the draft presented for approval is a
    complete, ready, executable plan (adopting missing brief fields, milestones, and initial_task
    from the prior Planner revision when finalize_plan emitted an empty kind='none' shell beside
    a plan_defect)."""

    def _valid(candidate: dict) -> bool:
        first = candidate.get("initial_task")
        if not isinstance(first, dict) or first.get("kind") not in ("implement", "validate"):
            return False
        if not str(first.get("milestone_id") or "").strip():
            return False
        try:
            validate_body(state, candidate, ready=True, origin=origin)
            validate_initial_task(state, candidate)
        except (ValueError, KeyError, TypeError):
            return False
        return not (
            plan_tool_admission.defect(state, candidate)
            or plan_base_guards.defect(state, candidate)
            or verification_plan.worktree_git_inventory_problems(candidate)
        )

    direct = {**copy.deepcopy(body), "open_blocking_questions": []}
    if _valid(direct):
        return direct
    reports = (state.get("planning") or {}).get("reports") or {}
    required_fill = (
        "intended_outcome",
        "intended_user",
        "deliverables",
        "required_behaviors",
        "permission_boundaries",
        *BRIEF_FIELDS,
    )
    for stage_name in ("revise_plan", "plan_revise", "draft_plan", "plan"):
        prior = ((reports.get(stage_name) or {}).get("report") or {}).get("contract")
        if not isinstance(prior, dict):
            continue
        prior_task = prior.get("initial_task")
        if not isinstance(prior_task, dict) or prior_task.get("kind") not in ("implement", "validate"):
            continue
        candidate = copy.deepcopy(direct)
        for key in required_fill:
            if not candidate.get(key) and prior.get(key):
                candidate[key] = copy.deepcopy(prior[key])
        if not candidate.get("milestones") and prior.get("milestones"):
            candidate["milestones"] = copy.deepcopy(prior["milestones"])
        candidate["initial_task"] = copy.deepcopy(prior_task)
        if _valid(candidate):
            return candidate
        if prior.get("acceptance_criteria"):
            candidate["acceptance_criteria"] = copy.deepcopy(prior["acceptance_criteria"])
            if _valid(candidate):
                return candidate
    return None


def validate_initial_task(state: RunState, body):
    """Preflight the first assignment with draft ownership, without approving or admitting work."""
    first = body.get("initial_task")
    if not first or (first["kind"] == "none" and body.get("open_blocking_questions")):
        return
    slice_definition = progressive_state.draft_slice(state, body)
    # Draft structure does not grant the native launch or image authority needed
    # by an actual first assignment. Keep progressive ownership checks pure too.
    paths = task_feasibility.first_task(
        body,
        state.get("settings") or {},
        workspace=state.get("workspace"),
        owned_paths=slice_definition["paths"] if slice_definition is not None else None,
    )
    if slice_definition is not None:
        progressive_state.guard_slice_assignment(body, first, paths, slice_definition)


def apply_requirements_report(state: RunState, value, *, artifact_sha256, record=None):
    """Accept a v2 report and retain only its advisory project-question tags."""
    try:
        from . import autocode_project_memory_lifecycle as project_memory_lifecycle
    except ImportError:
        import autocode_project_memory_lifecycle as project_memory_lifecycle
    apply_requirements(state, value["requirements"], artifact_sha256=artifact_sha256, record=record)
    project_memory_lifecycle.capture(state, value)


def apply_requirements(state: RunState, body, *, artifact_sha256, record=None):
    """Install a v2 requirements handoff and privately stage any clarification."""
    validate_requirements_body(state, body)
    state["requirements_artifact_token"] = "requirements:" + artifact_sha256
    state["requirements_body"] = copy.deepcopy(body)
    state["pending_questions"] = []
    state.pop("user_request", None)
    questions = copy.deepcopy(body["open_blocking_questions"])
    remaining = technical_questions.settle(state, questions, state["requirements_artifact_token"], stage="requirements")
    if len(remaining) != len(questions):
        state.update({"status": "RUNNING", "phase": "DISCOVERING", "next_stage": "requirements"})
        return
    if questions:
        record = record or {}
        origin = {
            "stage": record.get("stage") or "requirements",
            **{key: record[key] for key in ("output", "source_revision", "task_id") if key in record},
        }
        output = record.get("output")
        evidence = {"hashes": {output: s.file_hash(Path(output))} if output and Path(output).is_file() else {}}
        human.queue(
            state,
            "clarification",
            origin,
            questions=questions,
            evidence=evidence,
            phase="DISCOVERING",
            next_stage="requirements",
        )
    else:
        state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": "plan"})


# Drafts no model writes at install, so a refusal of their wording has no author to repair it: the Plan
# Reviewer's adaptive approval installs the draft the Planner already handed in (checked then, or saved before
# verification_plan.refuse_new_plan existed), and a spec-first run's correction relabels test: cases the runner saw
# already pass as guard:, and guard: cases it saw fail on the original code as test: (autocode_acceptance_tests_job.ORIGIN);
# plan review and the user's approval still follow.
# The compact bug-fix draft (autocode_compact_planning.ORIGIN) is the runner's too (#2021), and so is the
# supersedes list for an original test the gate saw a fix change in place (autocode_superseded_correction.ORIGIN),
# and a saved bug-fix plan with its unprovable milestones merged (autocode_fail_first.ORIGIN).
UNAUTHORED_DRAFTS = (
    "adaptive_review_approval",
    "acceptance_tests_correction",
    "assignment_scope_correction",
    "bugfix_compact_draft",
    "superseded_tests_correction",
    fail_first.ORIGIN,
)


# Drafts the Planner wrote, in the joint (v3) and the v2 flow: their own assumptions are checked at install.
PLANNER_DRAFT_ORIGINS = frozenset(examples.PLANNER_ORIGINS | {"plan", "plan_revise", "plan_finalize"})


def _confirmed_handoff_texts(state: RunState) -> frozenset[str]:
    """Assumption texts from the current requirements handoff that the person confirmed and did not reject."""
    handoff_fn = getattr(requirements_review, "current_turn_handoff", None)
    handoff = handoff_fn(state) if callable(handoff_fn) else (state.get("requirements_handoff") or {})
    report = handoff.get("report") if isinstance(handoff, dict) else None
    if not isinstance(report, dict):
        return frozenset()
    confirmed_fn = getattr(requirements_review, "confirmed_assumption_ids", None)
    confirmed = set(confirmed_fn(state)) if callable(confirmed_fn) else set()
    review_answer = (state.get("answers") or {}).get(requirements_review.review_question(state)["id"]) or {}
    review_confirmed = requirements_review.approves(state, review_answer)
    rejected = {row.get("assumption_id") for row in state.get("deferred_obligations") or [] if isinstance(row, dict)}
    texts = set()
    for raw in report.get("proposed_assumptions") or []:
        row = assumption_ledger.normalize(raw)
        if row["id"] in rejected or not row["text"].strip():
            continue
        if review_confirmed or (row["id"] and row["id"] in confirmed):
            texts.add(row["text"].strip())
    return frozenset(texts)


def check_planner_assumptions(state: RunState, body):
    """A Planner's own assumption rests on code it read, never on a guess about what the person sees (#3603).

    An ``agent_proposed`` row about user-visible behavior, or a protected or unclassified choice, is the
    person's to decide, so the draft must ask it as an open_blocking_question unless Requirements already
    had the person confirm that assumption; a technical one must cite code a planning stage of this turn
    read. The rule is the assumption ledger's, as for Requirements. A row with no category (a saved draft,
    or one written before rows were classified) is not judged."""
    verify = assumption_ledger.verifier(state, None)
    person = assumption_ledger.cites_person(state)
    confirmed_texts = _confirmed_handoff_texts(state)
    for row in body.get("accepted_assumptions", []):
        if not isinstance(row, dict) or row.get("basis") != "agent_proposed" or "category" not in row:
            continue
        if str(row.get("text", "")).strip() in confirmed_texts:
            continue
        normalized = assumption_ledger.normalize({**row, "id": "planner"})
        why = assumption_ledger.reason(normalized, verify=verify, cites_person=person)
        if why:
            raise ValueError(
                f"Planner assumption {row.get('text', '')!r} ({row['category']}): {why}. Ask it as an "
                "open_blocking_question with options and a proposed_default, or, for an engineering "
                "convention, cite in convention_ref the code you read"
            )


def run_requirements(state: RunState) -> list[dict]:
    """The run's gathered and feedback requirement rows (``id`` and ``text``) for task grounding (#4507)."""
    handoff = ((state.get("requirements_handoff") or {}).get("report") or {}).get("requirements") or []
    return [row for row in [*handoff, *adaptive.feedback_requirements(state)] if isinstance(row, dict)]


def queue_goal_approval(
    state: RunState,
    record: dict | None = None,
    *,
    origin: str = "",
    questions: list | None = None,
) -> None:
    """Queue clarification or exact-token plan approval at the planning-to-execution boundary (#4552)."""
    record = record or {}
    if questions is None:
        questions = list(((state.get("goal_contract") or {}).get("body") or {}).get("open_blocking_questions") or [])
    if not questions:
        body = (state.get("goal_contract") or {}).get("body")
        if missing := plan_test_suite.environment_prerequisites(state, body):
            run_status.record_missing_prerequisites(state, missing)
            state.pop(human.PRIVATE, None)
            run_status.pause(
                state,
                "PAUSED_TASK_PREFLIGHT",
                plan_test_suite.format_missing_prerequisites(missing),
                next_stage="plan_task",
                pending_questions=[],
            )
            return
        run_status.clear_missing_prerequisites(state)
    if (
        not questions
        and isinstance(state.get("planning"), dict)
        and isinstance(state.get("goal_contract"), dict)
        and ((state["planning"].get("adaptive") or {}).get("approved_at"))
    ):
        state["planning"]["final_token"] = token(state["goal_contract"])
    proposed_by = {
        "stage": record.get("stage") or origin,
        **{key: record[key] for key in ("output", "source_revision", "task_id") if key in record},
    }
    output = record.get("output")
    evidence = {"hashes": {output: s.file_hash(Path(output))} if output and Path(output).is_file() else {}}
    human.queue(
        state,
        "clarification" if questions else "goal_approval",
        proposed_by,
        questions=questions,
        evidence=evidence,
        status="WAITING_FOR_USER" if questions else "AWAITING_GOAL_APPROVAL",
        phase="DISCOVERING" if questions else "AWAITING_GOAL_APPROVAL",
        next_stage=("requirements" if roles.planning_flow(state) == "v2" else "draft_plan")
        if questions
        else "plan_task",
    )


def drain_planning(state: RunState, stage: str, record: dict | None = None) -> bool:
    """Drain skipped planning spine stages and queue goal approval at the Stage 5 -> Stage 6 gate."""
    return stage_gate.drain(
        state,
        after=stage,
        record=record,
        queue_approval=lambda current, rec: queue_goal_approval(current, rec, origin=stage),
    )


def install_draft(
    state: RunState,
    body,
    *,
    origin,
    allow_legacy=False,
    changes=None,
    record=None,
    queue_human=True,
    defer_approval=False,
):
    # On the auto lane the Planner's first complete draft picks the lane; a fast one discloses the combined review.
    # A first task listing a criterion by the plan's own wording lists it by its id.
    body, _ = criteria_wording.name_initial_task(body)
    body, expanded_reqs = criteria_wording.expand_initial_task_requirements(body, run_requirements(state))
    if expanded_reqs and isinstance(record, dict):
        record["task_requirements_expanded"] = sorted(
            set(record.get("task_requirements_expanded", [])) | set(expanded_reqs)
        )
    if isinstance(body, dict) and "task_kind" in body:
        effective = workflows.effective_task_kind(state, body.get("task_kind"))
        if effective != body.get("task_kind"):
            body = {**body, "task_kind": effective}
    lane = auto_lane.choose(state, body, origin)
    body = review_routing.contract_body(state, body, combined=auto_lane.combined(lane))
    body = brief_obligations.prepare_body(state, body, origin, record)
    body = risk_obligations.prepare_body(state, body, origin, record)
    if not allow_legacy or any(key in body for key in BRIEF_FIELDS):  # a legacy body has no such box
        body = current_behavior.prepare_body(state, body, origin)
    merges = []
    if origin in plan_consistency.MODEL_PLAN_ORIGINS:
        body = plan_interpreter.apply(state, body, origin=origin)
    if origin in PLANNER_DRAFT_ORIGINS and not body.get("open_blocking_questions"):
        # A milestone whose checkpoint the regression proof can never accept joins the next one that can (#3962);
        # an unsafe merge refuses the draft with the correction, which goes back to the Planner as a report repair.
        body, merges = fail_first.correct(state, body)
    try:
        validate_body(state, body, allow_legacy=allow_legacy, origin=origin)
        if origin in PLANNER_DRAFT_ORIGINS:
            check_planner_assumptions(state, body)
        if origin in examples.PLANNER_ORIGINS:
            examples.refuse_unterminated_outputs(body, (state.get("goal_contract") or {}).get("body") or {})
        # Here, not in validate_body, which approval runs again on a saved draft. Human-review criteria too:
        # autocode_dispatch.task_for puts their methods in other milestones' task plans, which reach the Validator.
        if origin not in UNAUTHORED_DRAFTS:
            steps, requirements = verification_plan.task_rows(body.get("initial_task"), "initial_task")
            verification_plan.refuse_new_plan(
                [
                    (f"Acceptance criterion {row['id']}'s verification_method", row["verification_method"])
                    for row in body["acceptance_criteria"]
                ]
                + steps,
                requirements,
            )
            if refused := expected_exit.refusal(*expected_exit.contract_rows(body)):
                raise ValueError(refused)
    except ValueError as error:
        if origin in PLANNER_DRAFT_ORIGINS:
            raise planning_faults.augment_install_error(state, origin, body, error) from error
        raise
    changes = revision_guard(progressive_state.planning_revision_state(state), body, changes or [], origin)
    progressive_state.finish_draft(state)
    if queue_human and origin not in UNAUTHORED_DRAFTS:
        # A command the contained code stages would refuse (#4015), and a guard the original code contradicts,
        # are the Planner's to correct before approval.
        measured_stage = (record or {}).get("stage") if isinstance(record, dict) else None
        raw_attempt = (record or {}).get("attempt") if isinstance(record, dict) else None
        out_match = (
            re.search(r"-(\d+)\.json$", str((record or {}).get("output") or ""))
            if isinstance(record, dict) and raw_attempt is None
            else None
        )
        measured_attempt = (
            raw_attempt if isinstance(raw_attempt, int) else (int(out_match.group(1)) if out_match else None)
        )
        with phase_timing.measure(state, "plan_checks", stage=measured_stage or origin, attempt=measured_attempt):
            for found in (plan_tool_admission.defect(state, body), plan_base_guards.defect(state, body)):
                if found:
                    held = [q for q in body.get("open_blocking_questions") or [] if q.get("id") != found["id"]]
                    body = {**body, "open_blocking_questions": [*held, found]}
    previous = state.get("goal_contract")
    if previous:
        state.setdefault("contract_history", []).append(copy.deepcopy(previous))
    # Numbering continues past contracts a follow-up archived (autocode_follow_up.plan_afresh).
    revision = 1 + max(
        [0, *(row.get("revision") or 0 for row in state.get("contract_history", []) if isinstance(row, dict))]
    )
    contract = {"task_id": state["task_id"], "revision": revision, "body": copy.deepcopy(body)}
    contract.update(
        hash=s.digest(contract),
        approval_status="draft",
        approval_event=None,
        origin=origin,
        created_at=s.now(),
        declared_changes=copy.deepcopy(changes or []),
    )
    # The only authenticated record of a person-authorized exact exclusion reword: each
    # row is validated against the current assignment and the installed body, whatever
    # the revision guard did or skipped for this origin (#2467).
    scope_question.record_installed_corrections(state, body, changes or [], revision)
    if merges:
        state.setdefault("fail_first_corrections", []).append(
            {"contract_revision": revision, "origin": origin, "merged": merges, "at": contract["created_at"]}
        )
    state["goal_contract"] = contract
    efficiency.observe_plan_revision(state, previous, contract, record=record)
    if not body.get("open_blocking_questions"):
        auto_lane.commit(state, lane)
    if origin == "user_cli_edit" and (pending := state.pop("pending_report_repair", None)):
        # A public edit supersedes the rejected report; keeping its repair would
        # dispatch the old stage against the new draft instead of reviewing it.
        state.setdefault("report_repair_archive", []).append(
            {
                "reason": "superseded_by_goal_edit",
                "at": s.now(),
                "contract_hash": contract["hash"],
                "contract_revision": revision,
                "repair": copy.deepcopy(pending),
            }
        )
    if origin in ("user_cli_edit", "resolver_recommendation"):
        # An authenticated scope change is new user intent.
        start_clarification_episode(
            state, ("edit_goal" if origin == "user_cli_edit" else origin) + ":r" + str(revision)
        )
    invalidate(state, "Contract revision changed; revalidate the current artifact")
    task_archive.archive_current(state)
    state.pop("next_action", None)
    state["acceptance_criteria"] = [
        {"id": c["id"], "criterion": c["criterion"], "status": "unverified", "evidence": ""}
        for c in body["acceptance_criteria"]
    ]
    state["criteria_revision"] = s.digest(s.criteria_definition(state["acceptance_criteria"]))
    state["pending_questions"] = []
    state.pop("user_request", None)
    questions = body["open_blocking_questions"]
    joint = state.get("settings", {}).get("joint_planning")
    if not queue_human:
        return
    # Track A1: At the hard review cap on finalize_plan / plan_finalize, never bounce back into
    # another draft_plan + review-cap renewal cycle. Surface remaining plan_defect concerns beside
    # the plan at AWAITING_GOAL_APPROVAL (when initial_task is present) so the person can accept,
    # steer, or stop; genuine non-defect human questions still route straight to clarification.
    at_review_cap = (
        origin in ("finalize_plan", "plan_finalize")
        and planning_cycle.remaining_reviews(state, state.get("planning") or {}) == 0
    )
    if isinstance(state.get("planning"), dict):
        state["planning"].pop("cap_plan_defects", None)
    if at_review_cap and questions:
        non_defect = [q for q in questions if not (isinstance(q, dict) and q.get("kind") == plan_defects.KIND)]
        defect_questions = [q for q in questions if isinstance(q, dict) and q.get("kind") == plan_defects.KIND]
        non_defect = technical_questions.settle(state, non_defect, token(contract))
        has_defect = bool(defect_questions)
        adopted = _concrete_plan_body_at_cap(state, body, origin=origin) if not non_defect else None
        if adopted is not None:
            contract["body"] = adopted
            contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
            state["acceptance_criteria"] = [
                {"id": c["id"], "criterion": c["criterion"], "status": "unverified", "evidence": ""}
                for c in adopted["acceptance_criteria"]
            ]
            state["criteria_revision"] = s.digest(s.criteria_definition(state["acceptance_criteria"]))
            if isinstance(state.get("planning"), dict):
                state["planning"]["cap_plan_defects"] = [
                    {
                        "id": str(q.get("id") or "?"),
                        "question": str(q.get("question") or "").strip(),
                        "why": str(q.get("why") or "").strip(),
                    }
                    for q in defect_questions
                ]
            questions = []
        elif not non_defect:
            first = questions[0] if isinstance(questions[0], dict) else {}
            run_status.pause(
                state,
                plan_defects.STALLED_STATUS,
                f"Planning review cap reached with unresolved question {first.get('id', '?')} and no concrete initial_task: "
                f"{str(first.get('question') or '').strip()}",
                next_stage="requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
                pending_questions=[],
            )
            contract["body"]["open_blocking_questions"] = []
            contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
            state.pop(human.PRIVATE, None)
            return
        else:
            if has_defect and isinstance(state.get("planning"), dict):
                state["planning"]["cap_plan_defects"] = [
                    {
                        "id": str(q.get("id") or "?"),
                        "question": str(q.get("question") or "").strip(),
                        "why": str(q.get("why") or "").strip(),
                    }
                    for q in defect_questions
                ]
            contract["body"]["open_blocking_questions"] = copy.deepcopy(non_defect)
            contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
            queue_goal_approval(state, record, origin=origin, questions=non_defect)
            return
    # A question about the plan's own contradiction or unexecutable criterion is the Planner's to
    # correct (#3818); a technical default with read evidence is AutoCode's own (#3603).
    remaining = plan_defects.settle(state, questions, body, token(contract))
    if state.get("status") == plan_defects.STALLED_STATUS:
        contract["body"]["open_blocking_questions"] = copy.deepcopy(remaining)
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        state.pop(human.PRIVATE, None)
        return
    remaining = technical_questions.settle(state, remaining, token(contract))
    if remaining != questions:
        contract["body"]["open_blocking_questions"] = copy.deepcopy(remaining)
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        questions = remaining
        if not questions:
            # The default is planning input, never a ready or approved plan.
            planning_cycle.internal_answer_restart(state)
            state.update(
                {
                    "status": "RUNNING",
                    "phase": "DISCOVERING",
                    "next_stage": "requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
                }
            )
            return
    if not questions and discussion_scope.complete_evidenced_draft(state, body, record, origin=origin):
        return
    if (
        joint
        and not questions
        and origin
        in ("planner_draft", "revise_plan", "user_cli_edit", "resolver_recommendation", "plan", "plan_revise")
    ):
        if origin == "plan":
            state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": "plan_review"})
            return
        if origin == "plan_revise":
            state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": "plan_finalize"})
            return
        if origin == "revise_plan":
            state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": "finalize_plan"})
        else:
            planning_cycle.start(state)
        return
    if not questions and _retain_equivalent_approval(state, origin, record):
        return
    if not questions and defer_approval and origin in ("adaptive_review_approval", "finalize_plan"):
        next_stage = "revise_plan" if origin == "adaptive_review_approval" else "plan_task"
        state.update({"status": "RUNNING", "phase": "PLANNING", "next_stage": next_stage, "pending_questions": []})
        return
    queue_goal_approval(state, record, origin=origin, questions=questions)


def apply_resolver_recommendation(state: RunState, *, run_dir=None):
    """Apply one authenticated acceptance as an unapproved, ordinarily reviewed draft.

    The caller owns the transaction's candidate copy and persistence. No files are
    written here: v2 planning artifacts are prepared for its normal atomic commit.
    Other information and leave-paused responses retain their ordinary hold path.
    """
    resolver = state.get("resolver") or {}
    response = resolver.get("pending_human_response")
    if (
        not isinstance(response, dict)
        or response.get("action") != "provide_information"
        or not recommendation.accepts(response.get("text"))
    ):
        return False
    entry = (resolver.get("human_escalations") or {}).get(response.get("request_id")) or {}
    identity = entry.get("identity") or {}
    proposal = identity.get("proposal") or {}
    origin, evidence = proposal.get("origin") or {}, proposal.get("evidence") or {}
    selected = (proposal.get("request") or {}).get("recommended_revision")
    if proposal.get("scope") != "blocker" or origin.get("stage") != "resolve" or selected is None:
        raise ValueError("Accept recommended revision requires a current Resolver criterion recommendation")
    request_id = response.get("request_id")
    binding = identity.get("binding")
    previous = origin.get("pause_status") or proposal.get("previous_status")
    paused = previous if str(previous).startswith("PAUSED_") else "PAUSED_RESOLVER"
    if (
        identity.get("version") != human.VERSION
        or identity.get("issuer") != "resolver"
        or identity.get("action") != "escalate"
        or request_id != s.digest(identity)
        or entry.get("receipt_hash") != request_id
        or entry.get("status") != "consumed"
        or entry.get("response") != response
        or response not in resolver.get("human_responses", [])
        or response.get("actor") != "user_cli"
        or response.get("request_token") != s.digest({"request_id": request_id, "binding": binding})
        or state.get("status") != paused
        or binding != human._binding(state)
        or not human._evidence_valid(proposal)
    ):
        raise ValueError("Recommended revision acceptance has a stale or unauthenticated request binding")
    current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
    output = evidence.get("output")
    contract = state.get("goal_contract") or {}
    record = next(
        (
            row
            for row in reversed(state.get("stages", []))
            if row.get("stage") == "resolve" and row.get("output") == output
        ),
        None,
    )
    if (
        not approved(state)
        or not output
        or origin.get("output") != output
        or not (evidence.get("hashes") or {}).get(output)
        or not record
        or record.get("exit_code") != 0
        or record.get("rejected")
        or record.get("changed_files")
        or record.get("source_revision") != current["revision"]
        or origin.get("source_revision") != current["revision"]
    ):
        raise ValueError("Recommended revision requires the current approved contract and read-only Resolver evidence")
    raw = s.read_object(Path(output))
    if (
        raw.get("status") != "BLOCKED"
        or raw.get("contract_revision") != contract["revision"]
        or raw.get("contract_hash") != contract["hash"]
        or raw.get("task_id") != (state.get("current_task") or {}).get("id", "")
        or raw.get("diagnosis") != evidence.get("diagnosis")
        or (raw.get("user_request") or {}).get("recommended_revision") != selected
    ):
        raise ValueError("Recommended revision no longer matches the retained Resolver report and contract")
    revised = recommendation.compose(contract["body"], selected)
    event_id = "feedback-resolver-" + request_id
    feedback = {
        "kind": "brief_feedback",
        "id": event_id,
        "actor": "user_cli",
        "at": s.now(),
        "text": response["text"].strip()
        + "\nAccepted acceptance-criterion wording:\n"
        + "\n".join(row["id"] + ": " + row["criterion"] for row in selected["acceptance_criteria"]),
        "contract_token": token(contract),
        "resolver_request_id": request_id,
        "resolver_response": copy.deepcopy(response),
        "recommended_revision": copy.deepcopy(selected),
        "resolver_output": output,
        "resolver_output_sha256": evidence["hashes"][output],
    }
    changes = [
        {"item": row["id"], "change": "reworded", "basis": "user_feedback", "answer_id": event_id}
        for row in selected["acceptance_criteria"]
    ]
    # First retain the old response audit at its old frontier. Installing the
    # draft then changes that frontier; its approval gate must not inherit a hold.
    human.review_operational_response(state)
    source_log.save_feedback(state, feedback)
    install_draft(state, revised, origin="resolver_recommendation", changes=changes)
    state.pop("stop_reason", None)
    try:
        from . import autocode_planning_artifacts as planning_artifacts
    except ImportError:
        import autocode_planning_artifacts as planning_artifacts
    planning_artifacts.prepare_resolver_recommendation(state, run_dir=run_dir)
    return True


def require_supported_checkpoint(state: RunState):
    """Refuse a checkpoint this runner cannot safely interpret (#338).

    ``version`` is the state format. A number above SUPPORTED_VERSION was written
    by a newer AutoCode; migrating or resuming it here can invent a launch. The
    registry already classifies those as ``checkpoint_unsupported``.
    """
    version = state.get("version", 2)
    if type(version) is not int or isinstance(version, bool) or version < 1:
        raise s.Paused(
            "PAUSED_UNSUPPORTED_CHECKPOINT", f"Checkpoint version {version!r} is malformed; expected a positive integer"
        )
    if version > SUPPORTED_VERSION:
        raise s.Paused(
            "PAUSED_UNSUPPORTED_CHECKPOINT",
            f"Checkpoint version {version} is from a newer AutoCode than this runner "
            f"(supports up to {SUPPORTED_VERSION}); upgrade AutoCode or use a matching checkpoint",
        )


def migrate(state: RunState, *, fresh=False):
    """Call only at a saved, idle boundary. Preserve artifacts and execution history.
    A fresh run (``fresh``) then starts at Requirements, or as a build where it has none."""
    require_supported_checkpoint(state)
    if state.get("active_stage") or state.get("uncertain_artifacts"):
        raise s.Paused("PAUSED_UNCERTAIN_STAGE", "Reconcile the prior request before goal migration")
    if state.get("version", 2) >= 3:
        return
    state.setdefault("task_id", str(uuid.uuid4()))
    state.setdefault("answers", {})
    state.setdefault("user_events", [])
    state.setdefault("deferred_backlog", [])
    state["pre_goal_checkpoint"] = {
        k: copy.deepcopy(state.get(k))
        for k in ("status", "next_stage", "acceptance_criteria", "criteria_revision", "plan", "next_action")
    }
    # A new request has no saved work to reconstruct. Its first real draft must
    # come from planning; inventing a blocking question here makes models ask
    # for redundant migration permission. Saved legacy runs remain conservative.
    if not fresh:
        body: dict = {
            k: []
            for k in BODY_SCHEMA["properties"]
            if k not in ("task_kind", "brief_acceptance", "risk_acceptance", "source_trace", "git_delivery")
        }
        body.update(
            intended_outcome=state["task"],
            intended_user="Unconfirmed",
            acceptance_criteria=[
                {
                    "id": c["id"],
                    "criterion": c["criterion"],
                    "verification_method": "Unconfirmed; reconstruct from saved evidence",
                    "human_review": False,
                }
                for c in state.get("acceptance_criteria", [])
            ],
            open_blocking_questions=[
                {
                    "id": "migration-context",
                    "question": "Reconstruct the goal from the request and saved work",
                    "why": "Existing criteria and agent assumptions have no user approval event",
                    "options": [],
                    "proposed_default": "",
                }
            ],
        )
        install_draft(state, body, origin="migration_draft; no inferred user approval", queue_human=False)
    outer_handoff = requirements_file.has_outer_handoff(state)
    first_stage = (
        requirements_file.first_stage_for(state)
        if outer_handoff
        else "requirements"
        if roles.planning_flow(state) == "v2"
        else "requirements_gather"
        if "requirements" in state.get("settings", {}).get("roles", {})
        else "draft_plan"
    )
    state.update(
        {
            "version": 3,
            "phase": "PLANNING" if outer_handoff else "DISCOVERING",
            "status": "RUNNING",
            "pending_questions": [],
            "next_stage": first_stage,
        }
    )
    if fresh and not outer_handoff and workflows.requirements_first(state):
        # Requirements is the front door of every run that has it: its report names the job (#1860).
        workflows.begin_requirements(state)
    elif fresh:
        workflows.begin(state, first_stage)


ANSWER_KINDS = {
    "delegated": "the proposed default, delegated",
    "permission_answer": "a permission decision",
    "checkpoint_answer": "a checkpoint decision",
}


def answer_lines(answers) -> list[str]:
    """One line per saved answer, the question and what was answered (#2363). The record itself,
    with its token and timestamps, stays in the run state and the source log."""
    lines = []
    for key, row in answers.items() if isinstance(answers, dict) else []:
        if not isinstance(row, dict):
            lines.append(f"  - {key}: {row}")
            continue
        question = row.get("question")
        asked = str(question.get("question") or "").strip() if isinstance(question, dict) else ""
        how = ANSWER_KINDS.get(str(row.get("kind") or ""))
        answered = str(row.get("text") or "").strip() or "(no text)"
        lines.append(f"  - {key}: {asked} -> {answered}" if asked else f"  - {key} -> {answered}")
        if how:
            lines[-1] += f" ({how})"
    return lines


def _no_contract_header(state: RunState, fallback: str) -> str:
    """Name the stage that works on the plan next, not Requirements, once Requirements is done.

    After the person confirmed the Requirements summary the run's next stage is the Planner, yet the
    header still told them to resume to interview with Requirements (live VS Code test, 2026-11-18)."""
    stage = state.get("next_stage")
    queued = human.current(state) or human.internal_questions(state)
    if queued or not isinstance(stage, str) or not stage or stage == "requirements_gather":
        return fallback
    return f"No contract yet; the {roles.screen_name(stage, state)} works on it next."


def _understood(state: RunState, questions) -> list[str]:
    """What Requirements said it understood, above questions it asked: the readings it offers are read
    against it. The runner's own confirmation question already restates the handoff, so alone it gets none."""
    if not questions or all(str(q.get("id") or "").startswith(requirements_review.PREFIX) for q in questions):
        return []
    text = requirements_review.understood(state)
    return ["Requirements: " + text.replace("\n", "\n  ")] if text else []


def _render_no_contract(state: RunState) -> str:
    public = human.current(state)
    if roles.planning_flow(state) == "v2":
        questions = public["questions"] if public else human.internal_questions(state)
        lines = [_no_contract_header(state, "No contract yet; resume with Requirements.")]
        lines += _understood(state, public["questions"] if public else ())
        for question in questions:
            if not public:
                lines.append("  Unissued proposal (not an actionable question):")
            lines += [f"  [{question['id']}] {question['question']}", f"    Why: {question['why']}"]
        if public:
            # The request is named so it can be answered; its token is read back from the run
            # by `--resolver-token -`, so no printed line carries the value (#2958).
            lines.append(f"Resolver request ID: {public['request_id']}")
        return "\n".join(lines)
    header = _no_contract_header(state, "No contract yet; resume to interview with the Requirements Gatherer.")
    if not public or not public.get("questions"):
        return header
    lines = [header, *_understood(state, public["questions"])]
    for question in public["questions"]:
        lines.append(f"Answer ID: {question['id']} - {question['question']}")
        if question.get("why"):
            lines.append(f"  Why: {question['why']}")
        lines += [f"  Option: {option}" for option in question.get("options") or ()]
        if question.get("proposed_default"):
            lines.append(f"  Proposed default: {question['proposed_default']}")
    lines.append(f"Resolver request ID: {public['request_id']}")
    return "\n".join(lines)


def render(state: RunState, run_dir=None, *, details=True):
    """The brief as a person reads it; ``run_dir``, when given, completes the approve command.

    Without ``details``, a plan waiting for approval shows only its short approval screen
    (``approval_screen``, #2535); every other stop, and ``details``, show the full brief."""
    if not details and (screen := approval_screen(state, run_dir)):
        return screen
    contract = state.get("goal_contract")
    if not contract:
        return _render_no_contract(state)
    body = contract["body"]
    public = human.current(state)
    asks_approval = bool(public and public["scope"] == "goal_approval")
    lines = [f"Build brief r{contract['revision']} ({contract['approval_status']})"]
    if asks_approval:
        lines.append(approval_view.intro(contract["revision"]))
    if public:
        # The request ID names what to answer; `--resolver-token -` reads the token from this run,
        # so the brief screen never prints the value into a terminal or a log (#2958).
        lines.append(f"AutoResolver request: {public['request_id']}")
    if asks_approval:
        lines += [f"Approval token: {token(contract)}", approval_view.token_note()]
    if workflows.approval_note(state):
        lines += ["", workflows.approval_note(state)]
    if state.get("discovery_summary"):
        lines += ["", "Planning: " + state["discovery_summary"]]
    lines += plan_preview(state)
    if workflows.effective_task_kind(state, body.get("task_kind")) == "bugfix":
        lines += [
            "",
            "Job type: bug fix. Before completion the runner itself checks that a new or changed",
            "test fails on the original code and passes with the fix, and that no test that",
            "passed before now fails.",
        ]
    elif "task_kind" in body and test_cases.non_build(state):
        workflow_kind = "review" if review_only.enabled(state) else (state.get("workflow") or {}).get("kind")
        job_label = workflow_kind if workflow_kind in ("design", "review", "discuss") else "design"
        lines += ["", f"Job type: {job_label} (not a bug fix): {approval_view.DESIGN}."]
    elif "task_kind" in body:
        lines += [
            "",
            'Job type: build (not a bug fix). Criteria verified by "test: ..." are proven by the runner at their milestone and at completion: each named test '
            + approval_view.RESTORE["build"]
            + ".",
        ]
    display_order = (
        "intended_user",
        "intended_outcome",
        "end_to_end_flow",
        "deliverables",
        "scope_exclusions",
        "constraints",
        "permission_boundaries",
        "accepted_assumptions",
        "delegated_decisions",
        "required_behaviors",
        "important_failure_cases",
        "acceptance_criteria",
        "technical_approach",
        "git_delivery",
        "milestones",
        "initial_task",
        "open_blocking_questions",
    )
    for key in display_order:
        if key not in body or body[key] is None:
            continue
        value = body[key]
        lines += ["", key.replace("_", " ").capitalize() + ":"]
        if isinstance(value, dict):
            for name, item in value.items():
                label = "  " + name.replace("_", " ").capitalize() + ":"
                if isinstance(item, list):
                    lines += [label + ("" if item else " (none)")] + [f"    - {row}" for row in item]
                else:
                    lines.append(f"{label} {item}")
        elif not isinstance(value, list):
            lines.append(value)
        elif not value:
            lines.append("  (none declared)")
        else:
            for row in value:
                if isinstance(row, str):
                    lines.append("  - " + row)
                elif key == "acceptance_criteria":
                    lines += [
                        f"  [{row['id']}] {row['criterion']}",
                        f"    Verify: {row['verification_method']}",
                        "    Human review: " + ("required" if row["human_review"] else "not required"),
                    ]
                elif key == "open_blocking_questions":
                    if row["id"] in state.get("answers", {}):
                        lines.append(f"  [{row['id']}] Answer saved; draft will be refreshed on resume.")
                        continue
                    if not public or row not in public["questions"]:
                        lines.append("  Unissued proposal (not an actionable question):")
                    lines += [f"  [{row['id']}] {row['question']}", f"    Why: {row['why']}"]
                    lines += ["    Option: " + option for option in row["options"]]
                    if row["proposed_default"]:
                        lines.append("    Proposed default: " + row["proposed_default"])
                elif key == "milestones":
                    lines += [
                        f"  [{row['id']}] {row['objective']}",
                        "    Acceptance criteria: " + ", ".join(row["acceptance_criteria"]),
                    ]
                    if "depends_on" in row:
                        lines.append(
                            "    Depends on: " + (", ".join(row["depends_on"]) or "none; can start independently")
                        )
                    if "affected_paths" in row:
                        lines.append(
                            "    Owned paths: " + (", ".join(row["affected_paths"]) or "unspecified; serial dispatch")
                        )
                else:
                    lines.append(f"  - {row['text']} (basis: {row['basis']}; answer: {row['answer_id'] or 'none'})")
    lines += design_plan.render((state.get("settings") or {}).get("design_manifest"), body)
    lines += ["", "Verification obligations (declarations, not execution proof):"]
    lines += approval_view.field_lines(
        verification_plan.obligations(state, progressive_context=progressive_state.context(state))
    )
    lines += examples.review_notes(state)
    lines += base_examples.notes(state)
    declared = list(contract.get("declared_changes") or [])
    # A line of the Planner's own changed as the Plan Reviewer's blocking concern asked (revision guard) stays on
    # the approval screen when the final review keeps it without declaring it again: the person approving this
    # plan is the first to see it. Only this cycle's drafts count, back to the draft the cycle began with.
    for revision in reversed(state.get("contract_history") or []):
        if (
            not isinstance(revision, dict)
            or revision.get("approval_status") != "draft"
            or revision.get("approval_event")
            or revision.get("origin") == "user_cli_edit"
        ):
            break
        declared += [
            dict(row, revision=revision.get("revision"))
            for row in revision.get("declared_changes") or []
            if isinstance(row, dict) and (row.get("review_concerns") or row.get("change") == current_behavior.CHANGE)
        ]
        if revision.get("origin") in ("planner_draft", "draft_plan", "plan"):
            break
    if declared:
        lines += ["", "Declared contract changes:"]
        ordered = sorted(declared, key=lambda row: row.get("change") != "permission_changed")
        for row in ordered:
            replaced = (
                f" -> {row['replacement']}"
                if row.get("change") in ("permission_changed", "reworded", current_behavior.CHANGE)
                and row.get("replacement")
                else ""
            )
            asked = (
                "; Plan Reviewer concern " + ", ".join(str(cid) for cid in row["review_concerns"])
                if row.get("review_concerns")
                else ""
            )
            earlier = f"; revision {row['revision']}" if row.get("revision") else ""
            lines.append(
                f"  - {row.get('change')}: {row.get('item')}{replaced} (basis: {row.get('basis')}{asked}{earlier})"
            )
            correction = row.get("draft_failure_correction")
            if isinstance(correction, dict):
                lines.append(
                    "    First reviewer judged this an unapproved model inference: "
                    + correction["rationale"]
                    + " (draft/source snapshot: "
                    + correction["snapshot"]
                    + ")"
                )
    history = state.get("contract_history", [])
    if history:
        lines += ["", "Contract delta:"] + list(
            difflib.unified_diff(
                json.dumps(history[-1]["body"], indent=2, sort_keys=True).splitlines(),
                json.dumps(body, indent=2, sort_keys=True).splitlines(),
                fromfile="previous",
                tofile="current",
                lineterm="",
            )
        )
    if state.get("answers"):
        lines += ["", "Saved user answers:"] + answer_lines(state["answers"])
    if state.get("brief_feedback"):
        lines += ["", "Saved brief feedback:"] + ["  - " + row["text"] for row in state["brief_feedback"]]
    if public:
        if (public["request"] or {}).get("kind") == "human_review":
            lines += [""] + approval_view.review_request(
                body,
                public["request"],
                state.get("validation"),
                criterion_changes.attribute(body, state.get("code_checkpoints")),
                run_dir if run_dir is not None else state.get("run_dir"),
            )
        elif public["request"]:
            lines += ["", "Decision needed:", json.dumps(public["request"], indent=2)]
        lines += [f"Answer ID: {q['id']} - {q['question']}" for q in public["questions"]]
        # `--resolver-token -` reads the token from this run, so the request ID names it and
        # nothing printed here carries the value (#2958).
        lines.append(f"Resolver request ID: {public['request_id']}")
    if state.get("planning"):
        total = state["planning"]["plan_review_calls"]
        recovered = state["planning"].get("recovery_review_calls_used", 0)
        limit = state["planning"].get(
            "review_call_limit", state.get("settings", {}).get("planning_review_call_limit", 2)
        )
        budget = (
            f"{total - recovered}/{limit} ordinary plan-review calls used; "
            f"AutoResolver recovery calls used: {recovered}; {total} total calls"
            if recovered
            else f"{total}/{limit} plan-review calls used"
        )
        if limit == 0:
            budget = f"{total} plan-review calls used; unlimited"
        origin = (state.get("settings") or {}).get("planning_review_call_limit_origin")
        if origin:
            budget += f" (allowance from {origin})"
        if (state.get("planning") or {}).get("review_depth_reduced"):
            budget += "; counts across revisions (small clear brief)"
        lines += ["", f"Joint planning: {budget}"]
        for stage, report in state["planning"]["reports"].items():
            lines.append(f"  {stage}: {report['output']}")
        reports = state["planning"]["reports"]
        final = (reports.get("plan_finalize") or reports.get("finalize_plan") or {}).get("report", {})
        for decision in final.get("decisions", []):
            lines += [
                f"  [{decision['concern_id']}] {decision['decision']}",
                "    Why: " + decision["rationale"],
                "    Test: " + decision["acceptance_test"],
            ]
        lines += adaptive.review_notes(state["planning"])
    review = review_token(state) if public else None
    if review:
        lines += ["", f"Review token (current validated artifact): {review}"]
        lines += approval_view.validation_summary(state["validation"] or {})
    if asks_approval:
        # The last screen: the decision in brief, then the limits and the commands (#381).
        lines += [""] + approval_summary(state)
        lines += goal_file.approval_lines(state)
        lines += [""] + approval_view.actions(
            token(contract), state.get("settings") or {}, state.get("iteration", 0), run_dir
        )
    lines += ["", f"State: {state.get('phase')} / {state['status']}"]
    return "\n".join(lines)


def approval_summary(state: RunState, *, above=True) -> list[str]:
    contract = cast(dict, state["goal_contract"])
    non_build_kind = (
        ("review" if review_only.enabled(state) else (state.get("workflow") or {}).get("kind") or "design")
        if test_cases.non_build(state)
        else None
    )
    lines = approval_view.summary(
        contract["body"],
        contract["revision"],
        test_cases.proof_cases(state, all_due=True),
        design_only=test_cases.design_only(state),
        non_build_kind=non_build_kind,
        proxied=trace_coverage.proxied_rows(plan_retention.validated_trace(state)),
        above=above,
    )
    if (state.get("settings") or {}).get(review_routing.SETTING) == "combined":
        lines += ["", review_routing.POLICY]
    return lines


def approval_screen(state: RunState, run_dir=None) -> str:
    """The plan approval stop as a person first reads it (#2535): the decision in plain words, the
    limits, one line naming the full brief (``render``), then the commands. The machinery (the contract
    diff, file hashes, request tokens) is only in the full brief, and approval still binds to the token
    of this exact plan. '' when no plan waits for approval."""
    contract = state.get("goal_contract")
    public = human.current(state)
    if not contract or not public or public["scope"] != "goal_approval":
        return ""
    lines = approval_summary(state, above=False)
    if workflows.approval_note(state):
        lines += ["", workflows.approval_note(state)]
    if state.get("workspace") and (
        other := open_work.found(state["workspace"], open_work.plan_paths(contract["body"]))
    ):
        lines += ["", *open_work.note(other)]
    if isinstance(state.get("planning"), dict):
        reports = state["planning"].get("reports") or {}
        final = (reports.get("plan_finalize") or reports.get("finalize_plan") or {}).get("report") or {}
        open_decisions = [
            row for row in final.get("decisions") or () if isinstance(row, dict) and not row.get("resolved")
        ]
        cap_defects = [row for row in state["planning"].get("cap_plan_defects") or () if isinstance(row, dict)]
        if open_decisions or cap_defects:
            lines += ["", "Open Plan Reviewer concerns (review cap reached — accept as-is, revise, or stop):"]
            for row in open_decisions:
                detail = str(row.get("rationale") or row.get("decision") or "").strip()
                lines.append(f"  - [{row.get('concern_id', '?')}] {detail}")
            for row in cap_defects:
                q_text = str(row.get("question") or "").strip()
                why_text = str(row.get("why") or "").strip()
                detail = f"{q_text} ({why_text})" if q_text and why_text else (q_text or why_text)
                lines.append(f"  - [{row.get('id', '?')}] {detail}")
    lines += [
        "",
        approval_view.limits(state.get("settings") or {}, state.get("iteration", 0)),
        "",
        approval_view.details(run_dir),
        "",
        approval_view.intro(contract["revision"]),
    ]
    lines += approval_view.commands(token(contract), run_dir)
    lines += ["", f"State: {state.get('phase')} / {state['status']}"]
    return "\n".join(lines)


def present(state: RunState, run_dir=None, *, details=True):
    try:
        from . import autocode_changeset_barrier as changeset_barrier
    except ImportError:
        import autocode_changeset_barrier as changeset_barrier
    public = human.current(state)
    if not (plan_chat.pending(state) or plan_chat.gate_chat.pending(state)):
        state.pop("displayed_goal", None)
    # Preserve the historical display acknowledgement for exact, already-recorded
    # review replays. Rendering still hides controls without current authority.
    recorded_review = any(
        isinstance(row, dict)
        and row.get("actor") == "user_cli"
        and row.get("token") == state.get("displayed_review")
        and row in state.get("user_events", [])
        for row in state.get("human_reviews", {}).values()
    )
    if not recorded_review:
        state.pop("displayed_review", None)
    # Any current request is shown against the contract: --delegate-all and
    # --reject-assumption act on that display at clarification and permission
    # stops. Approval itself still requires the goal-approval status.
    if (public or changeset_barrier.held_approval(state)) and state.get("goal_contract"):
        state["displayed_goal"] = token(state["goal_contract"])
    if state.get("goal_contract"):
        # Question actions bind to the displayed handoff even without a
        # published request; goal approval keeps its stricter display binding.
        state["displayed_handoff"] = handoff_ref(state)
    if public:
        state["displayed_review"] = review_token(state)
    if state.get("goal_contract"):
        # Advisory base-revision check (#676): runs the planned commands on the base revision once for each
        # distinct set of planned examples; render() only reads what this recorded.
        if base_examples.needs_check(state):
            with phase_timing.measure(state, "plan_base_examples", stage="goal_approval"):
                if runner_check.PROGRESS.get() is not None:
                    runner_check.report_progress("Checking planned base-revision examples", phase="plan_base_examples")
                    base_examples.check(state)
                elif run_dir is not None and Path(run_dir).is_dir():
                    with runner_check.track(
                        state,
                        run_dir,
                        "goal_approval",
                        "Checking planned base-revision examples",
                        s.atomic_json,
                    ):
                        base_examples.check(state)
                else:
                    base_examples.check(state)
        else:
            base_examples.check(state)
    rendered = render(state, run_dir, details=details)
    interaction_timing.presented(state, public, at=s.now())
    return rendered


def approve(state: RunState, selected, *, initial_assignment_proof=None, source=None):
    # Assignment/eligibility may still reject after seal preflight. Publish no
    # approval, retirement or active pointer unless the whole boundary succeeds.
    # ``source`` marks an approval the person chose when starting the run (--skip-to-build, #1731).
    candidate = copy.deepcopy(state)
    _approve(candidate, selected, initial_assignment_proof=initial_assignment_proof, source=source)
    cast(dict, state).clear()
    state.update(candidate)


def approval_boundary_refusal(state: RunState):
    """Read-only boundary check; approval still validates the contract, token and issued request."""
    # Resuming after an environment failure can reach the execution guard with
    # the same reviewed draft. Keep exact-token approval available in that pause.
    if state.get("status") not in ("AWAITING_GOAL_APPROVAL", "PAUSED_GOAL_UNAPPROVED") or any(
        state.get(key) for key in ("active_stage", "uncertain_artifacts", "pending_report_repair")
    ):
        return "Approve only the current displayed draft token; show the goal again"
    return None


def _seal_and_assign_approved_goal(
    state: RunState,
    selected: str,
    event: dict,
    *,
    current=None,
    initial_assignment_proof=None,
):
    contract = cast(dict, state["goal_contract"])
    joint = state.get("settings", {}).get("joint_planning")
    prepared_progressive = progressive_state.prepare_seal(state, selected)
    recorded_under = finding_rescope.previous_approved(state)
    state.setdefault("user_events", []).append(event)
    contract.update(approval_status="approved", approval_event=event)
    auto_lane.settle_at_approval(state)
    review_routing.bind_approval(state)
    progressive_state.seal(state, selected, prepared=prepared_progressive)
    # Open findings follow the criteria this revision moved to other milestones (#447).
    finding_rescope.on_approval(
        state, recorded_under, contract_token=selected, at=event["at"], new_id=lambda: findings.allocate_id(state)
    )
    state.update({"phase": "READY_TO_EXECUTE", "status": "RUNNING", "next_stage": "plan_task"})
    # Approval authorizes the selected inventory, including Git-ignored deliverables.
    if joint and current is None:
        current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
    carried = []
    if checkpoints.enabled(state):
        current = current or source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
        carried = checkpoints.carryforward.carry(state, current)
    if joint:
        if contract["body"]["initial_task"]["milestone_id"] in carried:
            contract["approval_dispatch"] = {"target_stage": "review_completion", "mode": "carried_milestone"}
            state["next_action"] = "Preserve carried milestones; assign unfinished work or final integration validation"
            stage_gate.drain(state, after="finalize_plan")
            recovery_context.revision_approved(state)
            return
        decision = initial_decision(contract["body"])
        proof = initial_assignment_proof(state, snapshot=current) if initial_assignment_proof is not None else None
        kind = assign_task(state, decision, current, visual_proof=proof)
        try:
            from . import autocode_dispatch as dispatch
        except ImportError:
            import autocode_dispatch as dispatch
        target = (
            "tester"
            if kind == "validate"
            else "builder"
            if progressive_state.enabled(state)
            else dispatch.build_stage(state)
        )
        contract["approval_dispatch"] = {
            "target_stage": target,
            "mode": "validate" if kind == "validate" else "implement",
        }
        state["next_action"] = decision["next_objective"]
        stage_gate.drain(state, after="finalize_plan")
        record_decision(state, decision)
    recovery_context.revision_approved(state)


def _retain_equivalent_approval(state: RunState, origin, record) -> bool:
    """Carry an authenticated person approval forward when a runner-only re-review leaves every contract term and review judgment unchanged."""
    for event in reversed(state.get("user_events") or []):
        if not isinstance(event, dict):
            continue
        if event.get("kind") == "goal_approval" and event.get("actor") == "user_cli":
            break
        if event.get("kind") == "source_catalog_reconciled":
            return False
    if origin not in workflows.FINAL_REVIEW_ORIGINS:
        return False
    settings = state.get("settings") or {}
    if not settings.get("joint_planning") or settings.get("design_manifest"):
        return False
    if progressive_state.enabled(state) or (state.get("planning") or {}).get("progressive"):
        return False
    if any(
        state.get(key)
        for key in ("active_stage", "uncertain_artifacts", "pending_report_repair", "changeset_approval", "parent_run")
    ):
        return False
    try:
        from . import autocode_changeset_barrier as changeset_barrier
    except ImportError:
        import autocode_changeset_barrier as changeset_barrier
    if changeset_barrier.refusal(state):
        return False
    contract = state.get("goal_contract") or {}
    body = contract.get("body") or {}
    if (
        not contract
        or not sealed(contract)
        or body.get("open_blocking_questions")
        or state.get("pending_questions")
        or open_obligations(state)
        or "initial_task" not in body
    ):
        return False
    record = record or {}
    if record.get("rejected") or not record.get("source_revision"):
        return False
    last = limit_events.last_decision(state)
    if not isinstance(last, dict) or last.get("kind") != "goal_approval":
        return False
    root_token = (
        last.get("token")
        if last.get("actor") == "user_cli"
        else last.get("retained_from_token")
        if last.get("actor") == "workflow_policy" and last.get("source") == workflows.RETAINED_APPROVAL_SOURCE
        else None
    )
    if not isinstance(root_token, str) or not root_token:
        return False
    history = state.get("contract_history") or []
    matches = [
        row
        for row in history
        if isinstance(row, dict)
        and row.get("task_id") == contract.get("task_id")
        and type(row.get("revision")) is int
        and isinstance(row.get("hash"), str)
        and token(row) == root_token
    ]
    if len(matches) != 1:
        return False
    prior = matches[0]
    if any(
        isinstance(row, dict)
        and (row.get("revision") or 0) > prior["revision"]
        and row.get("origin") in ("user_cli_edit", "resolver_recommendation")
        for row in history
    ):
        return False
    prior_event = historical_approval(state, prior)
    if prior_event is None or prior_event.get("actor") != "user_cli":
        return False
    if not equivalent_reviewed_body(body, prior.get("body") or {}):
        return False
    workspace = state.get("workspace")
    if not workspace:
        return False
    try:
        current = source_scope.snapshot(Path(workspace), state, base_snapshot=s.snapshot)
    except (ValueError, s.Paused, OSError):
        return False
    if record.get("source_revision") != current.get("revision"):
        return False
    candidate = copy.deepcopy(state)
    try:
        candidate_contract = cast(dict, candidate["goal_contract"])
        validate_body(candidate, candidate_contract["body"], ready=True, allow_legacy=True, origin=origin)
        selected = token(candidate_contract)
        if isinstance(candidate.get("planning"), dict):
            candidate["planning"]["final_token"] = selected
        event = {
            "kind": "goal_approval",
            "actor": "workflow_policy",
            "source": workflows.RETAINED_APPROVAL_SOURCE,
            "retained_from_token": root_token,
            "at": s.now(),
            "token": selected,
        }
        _seal_and_assign_approved_goal(candidate, selected, event, current=current)
    except ValueError:
        return False
    cast(dict, state).clear()
    state.update(candidate)
    return True


def _approve(state: RunState, selected, *, initial_assignment_proof=None, source=None):
    if reason := approval_boundary_refusal(state):
        raise ValueError(reason)
    contract = cast(dict, state["goal_contract"])
    if not sealed(contract) or selected != token(contract) or state.get("displayed_goal") != selected:
        raise ValueError("Approve only the current displayed draft token; show the goal again")
    validate_body(state, contract["body"], ready=True, allow_legacy=True, origin=contract.get("origin"))
    if contract["body"]["open_blocking_questions"] or state.get("pending_questions"):
        raise ValueError("Blocking questions still need answers")
    if open_obligations(state):
        raise ValueError(
            "Rejected assumptions still have unresolved obligations: "
            + ", ".join(ob["id"] for ob in open_obligations(state))
        )
    if missing := plan_test_suite.environment_prerequisites(state, contract["body"]):
        raise ValueError(plan_test_suite.format_missing_prerequisites(missing))
    run_status.clear_missing_prerequisites(state)
    joint = state.get("settings", {}).get("joint_planning")
    if joint and (
        cast(dict, state.get("planning", {})).get("final_token") != selected or "initial_task" not in contract["body"]
    ):
        raise ValueError("Joint planning requires the Plan Reviewer's final plan before approval")
    event = {"kind": "goal_approval", "actor": "user_cli", "at": s.now(), "token": selected}
    if source:
        event["source"] = source
    _seal_and_assign_approved_goal(state, selected, event, initial_assignment_proof=initial_assignment_proof)


def resolve_passing_checkpoint(state: RunState, question_id, text):
    """Record the user's explicit reconciliation choice for a now-passing gate."""
    request = state.get("user_request") or {}
    questions = state.get("pending_questions") or []
    choices = request.get("options") or []
    if (
        state.get("status") != "WAITING_FOR_USER"
        or state.get("next_stage") != "review_completion"
        or request.get("kind") != "blocker"
        or request.get("proposed_delta")
        or len(questions) != 1
        or questions[0].get("id") != question_id
        or not choices
        or text != choices[0]
        or not choices[0].startswith("Reconcile ")
        or ("Sol evidence" not in choices[0] and "Validator evidence" not in choices[0])
        or question_id in state.get("answers", {})
        or not approved(state)
    ):
        raise ValueError("Checkpoint reconciliation requires the explicit saved choice and approved goal")
    description = str(request.get("discovered", "")).lower()
    if not all(word in description for word in ("checkpoint", "evidence")) or not (
        "tester" in description or "validator" in description
    ):
        raise ValueError("The pending request is not a Validator milestone checkpoint")
    current = source_scope.snapshot(Path(state["workspace"]), state, base_snapshot=s.snapshot)
    if not checkpoints.evidence_ready(state, current) or missing_human_reviews(state):
        raise ValueError("Current independent evidence or a required human review is still missing")
    event = {
        "kind": "checkpoint_answer",
        "actor": "user_cli",
        "at": s.now(),
        "question_id": question_id,
        "question": questions[0],
        "text": text,
        "contract_token": token(state["goal_contract"]),
        "validation_source_revision": cast(dict, state["validation"])["source_revision"],
    }
    state.setdefault("user_events", []).append(event)
    state.setdefault("answers", {})[question_id] = event
    state.update({"status": "RUNNING", "phase": "READY_TO_EXECUTE", "pending_questions": []})
    state.pop("user_request", None)
    state.pop("milestone_blocker", None)


def ask_planning_question(state: RunState, question, why, *, origin, evidence=None) -> bool:
    """The Investigator's question about a stuck planning stage, asked as planning asks its own (#3993).

    It becomes an open blocking question of the current draft (the plan, or before one the Requirements
    handoff), the only questions a clarification may ask, and is asked as one: the person answers it with
    ``--answer`` (``needs.kind`` ``answer``), the answer is saved as their own (``goals.answer``), so a
    revision may cite it as the basis for changing a protected item, and planning starts again with it.
    Restoring the stage's pause instead offered only a resume, which reran the stage into the same
    conflict with the question left in the pause reason. False, and nothing changed, without a draft."""
    contract = state.get("goal_contract") or {}
    body = contract.get("body") if isinstance(contract.get("body"), dict) else state.get("requirements_body")
    if not isinstance(body, dict):
        return False
    evidence = copy.deepcopy(evidence or {})
    output = origin.get("output")
    if output and Path(output).is_file():
        evidence.setdefault("hashes", {})[output] = s.file_hash(Path(output))
    row = {
        "id": "investigation-" + uuid.uuid4().hex[:12],
        "question": question,
        "why": why,
        "options": [],
        "proposed_default": "",
    }
    body["open_blocking_questions"] = [*(body.get("open_blocking_questions") or []), copy.deepcopy(row)]
    if body is contract.get("body"):
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
    human.queue(
        state,
        "clarification",
        origin,
        questions=[row],
        evidence=evidence,
        phase="DISCOVERING",
        next_stage="requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
    )
    return True


def wait_for_user(state: RunState, request, *, origin=None, evidence=None, next_stage=None):
    request = checkpoints.route_review_only_request(state, request, origin)
    if request is None:
        return
    if not request["decision_needed"].strip() or not request["impact"].strip():
        raise ValueError("A user request needs the smallest decision and its impact")
    if request.get("kind") == "permission" and approved(state):
        for answer_id, answer in state.get("answers", {}).items():
            if (
                answer.get("kind") != "permission_answer"
                or answer.get("actor") != "user_cli"
                or answer not in state.get("user_events", [])
                or answer.get("contract_token") != token(state["goal_contract"])
                or answer.get("request") != request
            ):
                continue
            reused = state.setdefault("permission_reuses", [])
            key = {"answer_id": answer_id, "contract_token": answer["contract_token"]}
            if key in reused:
                raise s.Paused(
                    "PAUSED_PERMISSION_RECONCILIATION",
                    f"The decision in saved answer {answer_id} was already returned to the Completion Reviewer. "
                    "It must honor that answer rather than request the same permission again.",
                )
            reused.append(key)
            state["permission_reuse_context"] = {
                **key,
                "request": copy.deepcopy(request),
                "answer": answer["text"],
                "instruction": "This exact decision was already answered. Honor the saved answer, including "
                "any denial or conditions. It does not authorize broader scope. Continue within the answer "
                "or explain a materially different unresolved decision; do not ask this question again.",
            }
            state.pop("user_request", None)
            state.pop(human.PRIVATE, None)
            state.pop(human.PUBLIC, None)
            state.update(
                {
                    "status": "RUNNING",
                    "phase": "READY_TO_EXECUTE",
                    "pending_questions": [],
                    "next_stage": next_stage or "review_completion",
                }
            )
            return
    state.pop("permission_reuse_context", None)
    if (
        request.get("kind") in ("permission", "blocker")
        and approved(state)
        and worktree_inventory.intercept_user_request(state, request)
    ):
        return
    if request.get("kind") == "permission" and approved(state) and operational_settle.settle(state, request, s.now()):
        # A check's timeout is AutoCode's machinery: settled and recorded, then checked again (#4438).
        state.pop("user_request", None)
        state.pop(human.PRIVATE, None)
        state.pop(human.PUBLIC, None)
        state.update(
            {
                "status": "RUNNING",
                "phase": "READY_TO_EXECUTE",
                "pending_questions": [],
                "next_stage": next_stage or "review_completion",
            }
        )
        return
    origin = origin or {"stage": "goal_request"}
    evidence = copy.deepcopy(evidence or {})
    output = origin.get("output")
    if output and Path(output).is_file():
        evidence.setdefault("hashes", {})[output] = s.file_hash(Path(output))
    question = {
        "id": "decision-" + uuid.uuid4().hex[:12],
        "question": request["decision_needed"],
        "why": request["impact"],
        "options": request["options"],
        "proposed_default": "",
    }
    operational_change.bind(state, request, question)
    review_criteria = requested_review_criteria(state, request)
    if review_criteria:
        question.update(review_criteria=review_criteria, review_token=review_token(state))
        evidence.update(review_token=review_token(state), criteria=review_criteria)
        evidence.setdefault("hashes", {}).update(cast(dict, state.get("validation", {})).get("evidence_hashes", {}))
        if request.get("kind") == "human_review":
            request["criteria"] = review_criteria
    scope = request["kind"] if request["kind"] in ("permission", "goal_change", "human_review") else "blocker"
    human.queue(state, scope, origin, request=request, questions=[question], evidence=evidence, next_stage=next_stage)


def runs_serially(state: RunState) -> bool:
    """Whether the current task runs on its own now: not a batch worker, no live batch, no integrated wave.

    Read from the live task and batch, never from the plan's size or past waves: a six-milestone plan
    whose earlier parallel wave finished runs its later milestones serially, and a serial repair there
    keeps the reviewer's repair paths as one in a single-milestone plan does.
    """
    task = state.get("current_task") or {}
    return len(task.get("milestone_ids") or ()) <= 1 and not any(
        state.get(key) for key in ("parent_run", "parent_batch", "orchestration_batch")
    )


def assign_task(state: RunState, decision, current, *, draft_slice=None, visual_proof=None):
    """Persist one bounded handoff tied to the approved brief, not a second brief."""
    spec = decision.get("next_task")
    if spec is None and "milestones" not in cast(dict, state["goal_contract"])["body"]:
        # A recovered old-format stage still uses its original handoff.
        return "implement"
    if not spec or spec["kind"] not in ("implement", "validate"):
        raise ValueError("CONTINUE or REWORK requires a concrete next task")
    if decision["status"] == "REWORK" and not decision["evidence"]:
        raise ValueError("REWORK requires a correction task with defect evidence")
    for field in ("requirements", "acceptance_criteria", "validation_plan"):
        if not spec[field] or any(not entry.strip() for entry in spec[field]):
            raise ValueError(f"The bounded task needs {field}")
    if not decision["next_objective"].strip():
        raise ValueError("The bounded task needs an objective")
    body = cast(dict, state["goal_contract"])["body"]
    ids = spec["acceptance_criteria"]
    if len(set(ids)) != len(ids):
        raise ValueError("Task criteria must reference the approved brief")
    if not set(ids) <= {c["id"] for c in body["acceptance_criteria"]}:
        raise ValueError(criteria_wording.refusal("next_task.acceptance_criteria", ids, body["acceptance_criteria"]))
    reqs = run_requirements(state)
    if criteria_wording.bare_requirement_ids(spec["requirements"], reqs):
        raise ValueError(criteria_wording.requirement_refusal("next_task.requirements", spec["requirements"], reqs))
    milestones = {m["id"]: m for m in body.get("milestones", [])}
    previous_batch = (state.get("current_task") or {}).get("milestone_ids", [])
    allowed = (
        set(c for mid in previous_batch for c in milestones[mid]["acceptance_criteria"])
        if spec["milestone_id"] in previous_batch
        else set(milestones.get(spec["milestone_id"], {}).get("acceptance_criteria", []))
    )
    if spec["kind"] == "validate":
        allowed |= checkpoints.recheckable(state, current=current, visual_proof=visual_proof)
    if milestones and (spec["milestone_id"] not in milestones or not set(ids) <= allowed):
        raise ValueError("Task must belong to an approved milestone and its acceptance criteria")
    # A review's affected paths may describe the completed milestone, not the next
    # task. Approved ownership permits its new outputs, never the previous owner's.
    task_paths = list(decision.get("affected_paths", []))
    if refused := source_scope.decision_path_refusal(task_paths):
        raise ValueError(refused)
    exact_native_repair = checkpoints.visual_checkpoint.exact_repair_paths(state, current, visual_proof, decision)
    if not task_paths and spec["kind"] == "validate":
        # A validate task writes nothing; it checks what its milestone owns, or in a progressive
        # run what the active slice owns (#615).
        task_paths = list(
            draft_slice["paths"]
            if draft_slice is not None
            else progressive_state.require_active(state)["definition"]["paths"]
            if progressive_state.enabled(state)
            else milestones.get(spec["milestone_id"], {}).get("affected_paths", [])
        )
    if (
        task_paths
        and exact_native_repair is None
        and milestones
        and spec["milestone_id"] not in previous_batch
        and draft_slice is None
        and not progressive_state.enabled(state)
    ):
        owned = milestones.get(spec["milestone_id"], {}).get("affected_paths", [])
        # A serial repair of the current milestone may discover another source
        # file needed for its existing criteria. Do not discard the reviewer's
        # repair paths and send contradictory requirements to the Builder.
        # Advancing milestones and parallel ownership retain the approved paths.
        serial_repair = (
            decision["status"] == "REWORK"
            and spec["milestone_id"] == (state.get("current_task") or {}).get("milestone_id")
            and runs_serially(state)
        )
        if owned:
            # Retain the milestone's existing source scope: replacing it with
            # a narrower repair list invalidates the incident's evidence pins.
            paths = list(owned)
            if serial_repair:
                previous = state.get("current_task") or {}
                paths.extend(previous.get("affected_paths") or [])
                if decision["next_objective"] != previous.get("objective") or any(
                    spec[key] != previous.get(key) for key in ("requirements", "validation_plan")
                ):
                    paths.extend(task_paths)
            task_paths = list(dict.fromkeys(paths))
    if draft_slice is not None:
        progressive_state.guard_slice_assignment(body, spec, task_paths, draft_slice)
    else:
        progressive_state.guard_assignment(state, spec, task_paths)
    verification_plan.require_scaffolding(state.get("workspace"), task_paths, spec["validation_plan"])
    recovery = state.get("recovery_context") or {}
    previous_task = state.get("current_task") or {}
    if (
        spec["kind"] == "implement"
        # a person's stop, or their cost cap reached, needs no new approach
        and recovery.get("timeout_kind") not in (None, "", *stop_kinds.UNFAILED)
        and recovery.get("task_id")
        and recovery["task_id"] == previous_task.get("id")
        and recovery.get("execution_limits")
    ):
        limits = state.get("settings", {}).get("limits", {})
        defaults = {"stage_timeout_seconds": None, "idle_timeout_seconds": 300, "tool_timeout_seconds": 1800}
        failed_limit = {
            "tool": "tool_timeout_seconds",
            "idle": "idle_timeout_seconds",
            "stage": "stage_timeout_seconds",
        }.get(recovery["timeout_kind"])
        recorded_limits = recovery["execution_limits"]
        compared_limits: dict = (
            {failed_limit: recorded_limits[failed_limit]} if failed_limit in recorded_limits else recorded_limits
        )
        same_limits = all(limits.get(key, defaults.get(key)) == value for key, value in compared_limits.items())
        candidate = {**spec, "objective": decision["next_objective"], "affected_paths": task_paths}
        if same_limits and checkpoints.approach(candidate) == checkpoints.approach(previous_task):
            raise ValueError(
                "The timed-out task needs a changed execution plan before another writer; "
                "the task and timeout limits are unchanged. Preserve completed work and "
                "split the remaining work or address the diagnosed stall."
            )
    if checkpoints.enabled(state):
        checkpoints.carryforward.before_assignment(state, spec, decision)
    normalized_decision = {**decision, "affected_paths": task_paths}
    checkpoints.before_assignment(state, normalized_decision, current, visual_proof=visual_proof)
    # After before_assignment, so a milestone accepted while advancing counts.
    checkpoints.require_prerequisites(
        state, spec["milestone_id"], current=current, visual_proof=visual_proof, decision=normalized_decision
    )
    task_archive.archive_current(state, keep=True)
    contract = cast(dict, state["goal_contract"])
    state["current_task"] = {
        **copy.deepcopy(spec),
        "id": "task-" + uuid.uuid4().hex[:12],
        "objective": decision["next_objective"],
        "affected_paths": task_paths,
        "contract_revision": contract["revision"],
        "contract_hash": contract["hash"],
        "assigned_at": s.now(),
        "source_revision": current["revision"],
        "decision": decision["status"],
    }
    progressive_state.bind_task(state)
    if spec["milestone_id"] in previous_batch:
        # Rework stays accountable for every member of the integrated wave.
        cast(dict, state["current_task"])["milestone_ids"] = previous_batch
        cast(dict, state["current_task"])["acceptance_criteria"] = list(
            dict.fromkeys(cid for mid in previous_batch for cid in milestones[mid]["acceptance_criteria"])
        )
    findings.assign(state, state["current_task"], spec, decision)
    if checkpoints.enabled(state):
        checkpoints.progress(state)["rejected_advances"] = 0
        state.pop("milestone_blocker", None)
    state["affected_paths"] = list(task_paths)
    return spec["kind"]
