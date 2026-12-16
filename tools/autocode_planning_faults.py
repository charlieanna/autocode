"""Decidable pre-submit and multi-fault planning checks shared by report-check and install_draft (#4308).

Before #4308, ``autocode report-check`` only verified a subset of the checks the runner
enforces when admitting a ``draft_plan`` / ``revise_plan`` report, so drafts could pass
``report-check`` and still be rejected into serial ``draft_plan_report_repair`` rounds.
This module projects the runner's pure and read-only planning checks from one place
(AGENTS.md rule 8) so shell-capable Planner stages catch them before submitting, and so a
rejected draft names every decidable fault in a single rejection instead of one per round.

Imports only lower-level domain/utility modules; never imports ``autocode``, ``autopilot``,
``autocode_goal_lifecycle``, or ``units``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_brief_literals as brief_literals
    from . import autocode_code_citations as code_citations
    from . import autocode_draft_examples as examples
    from . import autocode_goals as goals
    from . import autocode_native_test_names as native_test_names
    from . import autocode_plan_consistency as plan_consistency
    from . import autocode_plan_defects as plan_defects
    from . import autocode_proof_declarations as proof_declarations
    from . import autocode_suite_flakes as suite_flakes
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_task_feasibility as task_feasibility
    from . import autocode_test_cases as test_cases
    from . import autocode_trace_coverage as trace_coverage
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_brief_literals as brief_literals
    import autocode_code_citations as code_citations
    import autocode_draft_examples as examples
    import autocode_goals as goals
    import autocode_native_test_names as native_test_names
    import autocode_plan_consistency as plan_consistency
    import autocode_plan_defects as plan_defects
    import autocode_proof_declarations as proof_declarations
    import autocode_suite_flakes as suite_flakes
    import autocode_superseded_tests as superseded_tests
    import autocode_task_feasibility as task_feasibility
    import autocode_test_cases as test_cases
    import autocode_trace_coverage as trace_coverage
    import autocode_verification_plan as verification_plan

SPEC_KEY = "planning_faults"
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_REQUIRED_READY_KEYS = (
    "intended_outcome",
    "intended_user",
    "deliverables",
    "required_behaviors",
    "permission_boundaries",
)


def context(state: RunState, stage: str) -> dict[str, Any]:
    """JSON-serializable public inputs ``faults()`` needs, read from ``state``."""
    handoff = (state.get("requirements_handoff") or {}).get("report") or {}
    if not isinstance(handoff, dict):
        handoff = {}
    requirements = [
        {"id": str(row["id"]), "text": str(row.get("text") or "")}
        for row in [*(handoff.get("requirements") or []), *adaptive.feedback_requirements(state)]
        if isinstance(row, dict) and row.get("id")
    ]
    answers = state.get("answers") or {}
    saved_answers = {str(qid): (row.get("kind") if isinstance(row, dict) else None) for qid, row in answers.items()}
    user_events = state.get("user_events") or []
    feedback_ids = sorted(
        {
            str(event["id"])
            for event in (state.get("brief_feedback") or [])
            if isinstance(event, dict) and event.get("id") and event in user_events
        }
    )
    user_event_ids = sorted(
        {
            *(str(qid) for qid in answers),
            *(str(event["id"]) for event in user_events if isinstance(event, dict) and event.get("id")),
        }
    )
    pending_handoff_questions = [
        str(row["id"])
        for row in (handoff.get("open_questions") or [])
        if isinstance(row, dict) and row.get("id") and str(row["id"]) not in answers
    ]
    deferred_obligation_ids = [
        str(row["id"])
        for row in (state.get("deferred_obligations") or [])
        if isinstance(row, dict) and row.get("id") and row.get("status") != "resolved"
    ]
    settings = state.get("settings") or {}
    protected_files = sorted((settings.get("protected_tests") or {}).get("files") or [])
    prior_body = (state.get("goal_contract") or {}).get("body") or {}
    inv = state.get("investigation_request")
    return {
        "workspace": str(state.get("workspace") or ""),
        "has_inventory": not code_citations.greenfield(state),
        "brief_literals": list(brief_literals.literals(goals.scan_texts(state))),
        "design_only": bool(test_cases.design_only(state)),
        "milestone_checkpoints_enabled": bool((settings.get("milestone_checkpoints") or {}).get("enabled")),
        "saved_answers": saved_answers,
        "feedback_ids": feedback_ids,
        "user_event_ids": user_event_ids,
        "requirements": requirements,
        "requested_native_test_names": list(native_test_names.requested(state)),
        "pending_handoff_question_ids": pending_handoff_questions,
        "deferred_obligation_ids": deferred_obligation_ids,
        "has_protected_tests_config": "protected_tests" in settings,
        "protected_test_files": protected_files,
        "has_investigation_request": isinstance(inv, dict) and inv.get("stage") == stage,
        "prior_contract_body": prior_body if isinstance(prior_body, dict) else {},
        "authorized_texts": plan_consistency.authorized_texts(state),
        "source_texts": goals.source_texts(state),
        "flaky_tests": suite_flakes.observed_flaky_tests(state),
    }


def _check_requirement_trace(
    data: dict[str, Any], contract: dict[str, Any], ctx: dict[str, Any], errors: list[str]
) -> None:
    requirements = ctx.get("requirements") or []
    if not requirements:
        return
    trace = data.get("requirement_trace")
    if not isinstance(trace, list):
        errors.append("Planner report needs requirement_trace")
        return
    req_ids = {str(row["id"]) for row in requirements if isinstance(row, dict) and row.get("id")}
    by_id: dict[str, dict[str, Any]] = {}
    for row in trace:
        if not isinstance(row, dict) or row.get("disposition") not in ("covered", "proxied", "excluded", "superseded"):
            errors.append("requirement_trace entries need requirement_id, disposition and evidence")
            return
        rid = str(row.get("requirement_id") or "")
        if rid in by_id or rid not in req_ids:
            errors.append(
                "requirement_trace must hold each of these exactly once: "
                + ", ".join(str(r["id"]) for r in requirements if isinstance(r, dict) and r.get("id"))
            )
            return
        by_id[rid] = row
    missing = [str(row["id"]) for row in requirements if isinstance(row, dict) and str(row.get("id")) not in by_id]
    if missing:
        errors.append("Planner dropped requirements with no trace: " + ", ".join(missing))
        return
    questions = contract.get("open_blocking_questions") or []
    coverage = not (
        questions and not (contract.get("milestones") or []) and not (contract.get("technical_approach") or [])
    )
    event_ids = set(ctx.get("user_event_ids") or [])

    def cites_user_event(evidence: str) -> bool:
        text = str(evidence or "")
        return any(re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(eid)}(?![A-Za-z0-9_.-])", text) for eid in event_ids)

    if isinstance(contract.get("acceptance_criteria"), list) and all(
        isinstance(row, dict) and "id" in row for row in contract["acceptance_criteria"]
    ):
        errors.extend(
            trace_coverage.coverage_errors(
                requirements, by_id, contract, covered=coverage, cites_user_event=cites_user_event
            )
        )


def _check_body_structure(contract: dict[str, Any], ctx: dict[str, Any], errors: list[str]) -> None:
    questions = contract.get("open_blocking_questions") or []
    criteria = contract.get("acceptance_criteria") or []
    milestones = contract.get("milestones") or []
    try:
        goals.check_delegable(questions)
    except ValueError as exc:
        errors.append(str(exc))
    exempt_qids = (
        set(ctx.get("pending_handoff_question_ids") or ())
        | set(ctx.get("deferred_obligation_ids") or ())
        | set(plan_defects.SINGLE_ROUND_IDS)
    )
    if refused := plan_defects.question_refusal(
        contract,
        exempt=exempt_qids,
        greenfield=not ctx.get("has_inventory", True),
        source_texts=ctx.get("source_texts"),
        flaky_tests=ctx.get("flaky_tests") or (),
    ):
        errors.append(refused)
    if not questions and not criteria and "acceptance_criteria" in contract:
        errors.append("Each required criterion needs a stable ID, behavior and verification method")
    for rows in (questions, criteria, milestones):
        ids = [str(r.get("id") or "") for r in rows if isinstance(r, dict)]
        if len(set(ids)) != len(ids) or any(not _ID_RE.fullmatch(x) for x in ids):
            errors.append("Question, criterion and milestone IDs must be nonempty and unique")
            break
    criteria_with_methods = [row for row in criteria if isinstance(row, dict) and "verification_method" in row]
    if not ctx.get("design_only") and criteria_with_methods:
        try:
            proof_declarations.validate(criteria_with_methods)
        except ValueError as exc:
            errors.append(str(exc))
    for key, value in contract.items():
        if isinstance(value, list) and any(isinstance(x, str) and not x.strip() for x in value):
            errors.append(f"{key} contains an empty entry")
    saved_answers = ctx.get("saved_answers") or {}
    feedback_ids = set(ctx.get("feedback_ids") or [])
    for q in questions:
        if not isinstance(q, dict):
            continue
        if not str(q.get("question") or "").strip() or not str(q.get("why") or "").strip():
            errors.append("A blocking question needs its decision and consequence")
        qid = str(q.get("id") or "")
        if qid and qid in saved_answers:
            errors.append(f"Question {qid} already answered; use the saved answer")
    for row in [*(contract.get("accepted_assumptions") or []), *(contract.get("delegated_decisions") or [])]:
        if not isinstance(row, dict):
            continue
        basis = row.get("basis")
        answer_id = str(row.get("answer_id") or "")
        if basis in ("user_answer", "delegated"):
            if answer_id not in saved_answers or (basis == "delegated" and saved_answers.get(answer_id) != "delegated"):
                errors.append("A claimed user decision needs an actual saved user event")
        elif basis == "user_feedback":
            if answer_id not in feedback_ids:
                errors.append("A feedback-based decision needs an actual saved feedback event")
        elif answer_id:
            errors.append("An inferred decision cannot cite a fabricated answer")
    if any(
        isinstance(row, dict) and row.get("basis") != "delegated" for row in (contract.get("delegated_decisions") or [])
    ):
        errors.append("Delegation must be explicitly recorded by the user")
    if not questions:
        if criteria and any(
            ("criterion" in row and not str(row.get("criterion") or "").strip())
            or ("verification_method" in row and not str(row.get("verification_method") or "").strip())
            for row in criteria
            if isinstance(row, dict)
        ):
            errors.append("Each required criterion needs a stable ID, behavior and verification method")
        if all(key in contract for key in _REQUIRED_READY_KEYS):
            for key in _REQUIRED_READY_KEYS:
                value = contract.get(key)
                if not value or (isinstance(value, str) and not value.strip()):
                    errors.append(f"Contract is missing {key}")
        for key in goals.BRIEF_FIELDS:
            if key in contract and not contract[key]:
                errors.append(f"Build brief is missing {key}")
        first = contract.get("initial_task")
        if isinstance(first, dict) and first.get("kind") in ("implement", "validate") and "milestone_id" in first:
            try:
                task_feasibility.first_task(
                    contract,
                    {"milestone_checkpoints": {"enabled": bool(ctx.get("milestone_checkpoints_enabled"))}},
                    workspace=ctx.get("workspace") or None,
                )
            except ValueError as exc:
                errors.append(str(exc))
    protected_files = set(ctx.get("protected_test_files") or [])
    check_protected = bool(ctx.get("has_protected_tests_config"))
    for row in criteria:
        if not isinstance(row, dict):
            continue
        supersedes = row.get("supersedes") or []
        if not supersedes:
            continue
        if not superseded_tests.may_supersede(row, criteria):
            errors.append(f"Criterion {row.get('id', '?')} lists supersedes without a test: verification_method")
            continue
        if check_protected and not protected_files:
            errors.append(
                f"Criterion {row.get('id', '?')} lists supersedes, but this project has no protected test files"
            )
            continue
        for entry in supersedes:
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("file") or "").strip()
            name = str(entry.get("test") or "")
            if not name.strip() or "\n" in name or "\r" in name:
                errors.append(f"Criterion {row.get('id', '?')} supersedes entry needs a single-line test name")
            elif check_protected and path and path not in protected_files:
                errors.append(f"Criterion {row.get('id', '?')} supersedes {path}, which is not a protected test file")
    if refused := superseded_tests.superseded_twice(criteria):
        errors.append(refused)


def faults(stage: str, data: dict[str, Any], contract: dict[str, Any] | None, ctx: dict[str, Any]) -> list[str]:
    """Return all decidable pure/read-only faults for a planning report (``draft_plan`` / ``revise_plan`` / ``finalize_plan``)."""
    errors: list[str] = []
    if not isinstance(ctx, dict):
        return errors

    if isinstance(contract, dict):
        questions = contract.get("open_blocking_questions") or []
        if (
            stage == "draft_plan"
            and questions
            and (
                contract.get("milestones")
                or contract.get("technical_approach")
                or (
                    isinstance(contract.get("initial_task"), dict)
                    and contract["initial_task"].get("kind") in ("implement", "validate")
                )
            )
        ):
            errors.append(
                "Unresolved blocking questions require a clarification-only draft: "
                "technical_approach=[] and milestones=[]; no executable initial_task"
            )

        _check_body_structure(contract, ctx, errors)
        errors.extend(
            plan_consistency.faults(
                contract,
                workspace=ctx.get("workspace") or None,
                authorized_texts=ctx.get("authorized_texts") or (),
                check_script_binaries=True,
            )
        )

        # Verification plan command syntax & git status guard (runs in install_draft at :459).
        criteria = [row for row in (contract.get("acceptance_criteria") or []) if isinstance(row, dict)]
        steps, reqs = verification_plan.task_rows(contract.get("initial_task"), "initial_task")
        try:
            verification_plan.refuse_new_plan(
                [
                    (
                        f"Acceptance criterion {row.get('id', '?')}'s verification_method",
                        str(row.get("verification_method") or ""),
                    )
                    for row in criteria
                ]
                + steps,
                reqs,
            )
        except ValueError as exc:
            errors.append(str(exc))

        if not questions:
            has_full_contract = any(key in contract for key in _REQUIRED_READY_KEYS)
            literals = ctx.get("brief_literals") or []
            if literals and has_full_contract:
                missing = brief_literals.missing(literals, contract)
                if missing:
                    errors.append(brief_literals.error(missing))
            native_names = ctx.get("requested_native_test_names") or []
            if native_names:
                errors.extend(native_test_names.problems(contract, native_names))

        if stage in ("draft_plan", "revise_plan"):
            complete_criteria = [row for row in criteria if "id" in row and "criterion" in row]
            if complete_criteria or contract.get("end_to_end_verification"):
                prior = ctx.get("prior_contract_body") or {}
                prior_criteria = [
                    row
                    for row in (prior.get("acceptance_criteria") or [])
                    if isinstance(row, dict) and "id" in row and "criterion" in row
                ]
                try:
                    examples.refuse_unterminated_outputs(
                        {**contract, "acceptance_criteria": complete_criteria},
                        {**prior, "acceptance_criteria": prior_criteria},
                    )
                except ValueError as exc:
                    errors.append(str(exc))
            _check_requirement_trace(data, contract, ctx, errors)

    if stage in ("draft_plan", "revise_plan"):
        workspace = str(ctx.get("workspace") or "")
        code_refs = data.get("code_refs")
        if workspace and Path(workspace).is_dir() and isinstance(code_refs, list):
            if ctx.get("has_inventory") and not [r for r in code_refs if str(r).strip()]:
                errors.append("Planner report must cite inspected repository files in code_refs")
            for ref in code_refs:
                if problem := code_citations.citation_problem(workspace, str(ref), "code_refs"):
                    errors.append(problem)

        resolutions = data.get("machine_resolutions") or []
        if resolutions and not ctx.get("has_investigation_request"):
            errors.append(
                "machine_resolutions are accepted only in the investigation pass for outstanding discoverable questions"
            )
        pending_handoff = ctx.get("pending_handoff_question_ids") or []
        if pending_handoff and isinstance(contract, dict):
            carried = {
                str(q.get("id"))
                for q in (contract.get("open_blocking_questions") or [])
                if isinstance(q, dict) and q.get("id")
            }
            resolved_ids = {
                str(r.get("question_id")) for r in resolutions if isinstance(r, dict) and r.get("question_id")
            }
            dropped = [qid for qid in pending_handoff if qid not in carried and qid not in resolved_ids]
            if dropped:
                errors.append("Planner dropped unresolved Requirements open_questions: " + ", ".join(dropped))

    return list(dict.fromkeys(err for err in errors if err))


def augment_install_error(state: RunState, origin: str, body: dict[str, Any], error: ValueError) -> ValueError:
    """Append any other decidable contract faults to a Planner install ValueError so one rejection lists them all (#4308)."""
    stage_map = {
        "planner_draft": "draft_plan",
        "draft_plan": "draft_plan",
        "revise_plan": "revise_plan",
        "finalize_plan": "finalize_plan",
        "plan": "draft_plan",
        "plan_revise": "revise_plan",
        "plan_finalize": "finalize_plan",
    }
    stage = stage_map.get(origin)
    if not stage or not isinstance(body, dict):
        return error
    try:
        ctx = context(state, stage)
        # Skip report-level requirement_trace / code_refs since install_draft sees only body.
        body_ctx = {**ctx, "requirements": [], "pending_handoff_question_ids": []}
        extra = faults(stage, {"contract": body}, body, body_ctx)
    except Exception:
        return error
    base = str(error)
    novel = [item for item in extra if item not in base]
    if not novel:
        return error
    return ValueError("; ".join([base, *novel]))
