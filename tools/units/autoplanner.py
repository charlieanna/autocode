"""Autoplanner owns requirements, draft plans and independent plan review."""

from __future__ import annotations

try:
    from .. import autocode_agent_context as agent_context
    from .. import autocode_ambiguity_audit as ambiguity_audit
    from .. import autocode_catalog_context as source_catalog
    from .. import autocode_code_citations as code_citations
    from .. import autocode_discussion_scope as discussion_scope
    from .. import autocode_gate_chat as gate_chat
    from .. import autocode_packet_events as packet_events
    from .. import autocode_plan_chat as plan_chat
    from .. import autocode_plan_retention as retention
    from .. import autocode_plan_revision_scope as revision_scope
    from .. import autocode_planning_recovery_observations as recovery_observations
    from .. import autocode_planning_recovery_policy as planning_recovery_policy
    from .. import autocode_planning_time as planning_time
    from .. import autocode_prompts as prompts
    from .. import autocode_requirements_faults as requirements_faults
    from .. import autocode_requirements_observations as requirements_observations
    from .. import autocode_requirements_triage as requirements_triage
    from .. import autocode_review_only as review_only
except ImportError:
    import autocode_agent_context as agent_context
    import autocode_ambiguity_audit as ambiguity_audit
    import autocode_catalog_context as source_catalog
    import autocode_code_citations as code_citations
    import autocode_discussion_scope as discussion_scope
    import autocode_gate_chat as gate_chat
    import autocode_packet_events as packet_events
    import autocode_plan_chat as plan_chat
    import autocode_plan_retention as retention
    import autocode_plan_revision_scope as revision_scope
    import autocode_planning_recovery_observations as recovery_observations
    import autocode_planning_recovery_policy as planning_recovery_policy
    import autocode_planning_time as planning_time
    import autocode_prompts as prompts
    import autocode_requirements_faults as requirements_faults
    import autocode_requirements_observations as requirements_observations
    import autocode_requirements_triage as requirements_triage
    import autocode_review_only as review_only


import copy
import functools
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from ..autocode_run_state import RunState

try:
    from .. import autocode_acceptance_policy as acceptance_policy
    from .. import autocode_adaptive_planning as adaptive
    from .. import autocode_approach_sketch as approach_sketch
    from .. import autocode_brief_acceptance as brief_acceptance
    from .. import autocode_brief_literals as brief_literals
    from .. import autocode_brief_obligations as brief_obligations
    from .. import autocode_compact_planning as compact_planning
    from .. import autocode_context
    from .. import autocode_design_plan as design_plan
    from .. import autocode_discussion_answer as discussion_answer
    from .. import autocode_draft_examples as examples
    from .. import autocode_draft_failure_correction as failure_correction
    from .. import autocode_failures as failures
    from .. import autocode_follow_up as follow_up
    from .. import autocode_goals as goals
    from .. import autocode_native_test_names as native_test_names
    from .. import autocode_planner_escalation as planner_escalation
    from .. import autocode_planning_artifacts as artifacts
    from .. import autocode_planning_metadata as metadata  # noqa: F401 - planning API
    from .. import autocode_planning_report_policy as report_policy
    from .. import autocode_planning_review_usage as review_usage
    from .. import autocode_planning_scope as planning_scope
    from .. import autocode_progressive_state as progressive
    from .. import autocode_prompt_layout as prompt_layout
    from .. import autocode_regression_reference as regression_reference
    from .. import autocode_requirement_cues as requirement_cues
    from .. import autocode_requirement_retention as requirement_retention
    from .. import autocode_requirements_file as requirements_file
    from .. import autocode_requirements_prompt as requirements_prompt
    from .. import autocode_risk_obligations as risk_obligations
    from .. import autocode_roles as role_names
    from .. import autocode_scope_question as scope_question
    from .. import autocode_source_trace as source_trace
    from .. import autocode_stage_context as stage_context
    from .. import autocode_stage_gate as stage_gate
    from .. import autocode_stuck_job as stuck_job
    from .. import autocode_support as s
    from .. import autocode_task_authority as task_authority
    from .. import autocode_test_cases as test_cases
    from .. import autocode_trace_coverage as trace_coverage
    from .. import autocode_util as util
    from .. import autocode_verification_plan as verification_plan
    from .. import autocode_workflows as workflows
    from .. import autocode_workspace_inventory as workspace_inventory_impl
    from .. import autocode_workspace_scope as workspace_scope
except ImportError:
    import autocode_acceptance_policy as acceptance_policy
    import autocode_adaptive_planning as adaptive
    import autocode_approach_sketch as approach_sketch
    import autocode_brief_acceptance as brief_acceptance
    import autocode_brief_literals as brief_literals
    import autocode_brief_obligations as brief_obligations
    import autocode_compact_planning as compact_planning
    import autocode_context
    import autocode_design_plan as design_plan
    import autocode_discussion_answer as discussion_answer
    import autocode_draft_examples as examples
    import autocode_draft_failure_correction as failure_correction
    import autocode_failures as failures
    import autocode_follow_up as follow_up
    import autocode_goals as goals
    import autocode_native_test_names as native_test_names
    import autocode_planner_escalation as planner_escalation
    import autocode_planning_artifacts as artifacts
    import autocode_planning_metadata as metadata  # noqa: F401 - planning API
    import autocode_planning_report_policy as report_policy
    import autocode_planning_review_usage as review_usage
    import autocode_planning_scope as planning_scope
    import autocode_progressive_state as progressive
    import autocode_prompt_layout as prompt_layout
    import autocode_regression_reference as regression_reference
    import autocode_requirement_cues as requirement_cues
    import autocode_requirement_retention as requirement_retention
    import autocode_requirements_file as requirements_file
    import autocode_requirements_prompt as requirements_prompt
    import autocode_risk_obligations as risk_obligations
    import autocode_roles as role_names
    import autocode_scope_question as scope_question
    import autocode_source_trace as source_trace
    import autocode_stage_context as stage_context
    import autocode_stage_gate as stage_gate
    import autocode_stuck_job as stuck_job
    import autocode_support as s
    import autocode_task_authority as task_authority
    import autocode_test_cases as test_cases
    import autocode_trace_coverage as trace_coverage
    import autocode_util as util
    import autocode_verification_plan as verification_plan
    import autocode_workflows as workflows
    import autocode_workspace_inventory as workspace_inventory_impl
    import autocode_workspace_scope as workspace_scope
# Which role and engine run a stage, and the planning cycle, live below this unit so the stage context and the
# goal lifecycle use them without importing it back; they keep their names here (autocode_planning, autopilot).
try:
    from ..autocode_planning_cycle import (  # noqa: F401 - planning API
        admit_requirements,
        draft_waits,
        new_cycle,
        planning_inputs,
        remaining_reviews,
        start,
    )
    from ..autocode_stage_roles import (
        STAGES,
        V2_STAGE_ROLES,
        V2_STAGES,
        enabled,
        engine_for,
        is_planning,
        role_for,
    )
except ImportError:
    from autocode_planning_cycle import (  # noqa: F401 - planning API
        admit_requirements,
        draft_waits,
        new_cycle,
        planning_inputs,
        remaining_reviews,
        start,
    )
    from autocode_stage_roles import (
        STAGES,
        V2_STAGE_ROLES,
        V2_STAGES,
        enabled,
        engine_for,
        is_planning,
        role_for,
    )
from .model_request import ModelRequest

# A build that implements an approved design (autocode_design_check_job) skips requirements
# gathering; every planning stage gets this rule and the design's binding decisions.
APPROVED_DESIGN_RULE = prompts.get("fragments/autoplanner/approved-design-rule.md")
# A follow-up that acts on an earlier review in the same run (autocode_follow_up) is planned
# from the review's findings; requirements gathering is skipped.
REVIEW_FINDINGS_RULE = prompts.get("fragments/autoplanner/review-findings-rule.md")
# Features get the bug-fix proof too: the plan states testable criteria as concrete
# examples marked "test:", and the runner proves each one at its milestone (autocode_test_cases).
# A test: criterion must be new behavior: a live parallel-diamond plan made "the contract package is
# importable" one, which passes before the change (a namespace package), so the milestone could never
# be proven and the run stalled on it (2026-09-29).
# Tests must check behavior, not the repository's file listing: a live port-policy-go plan turned
# "deliver these four files" into a test that failed once its checker built policy.bin (2026-09-29).
EXAMPLE_CRITERIA_RULE = prompts.get("fragments/autoplanner/example-criteria-rule.md") + test_cases.NAMED_PROOF_NOTE
# Two live ladder runs (Claude models, 2026-09-30) approved an example that contradicted its own rule: "2024-02-28
# to 2024-03-01 is 4 dates", and an entry with a TTL of 2**63 still present at time 1e300. Both plan reviews passed
# it, the Builder bent its test to fit, and the run stopped for a person after the build.
EXAMPLE_CHECK_RULE = prompts.get("fragments/autoplanner/example-check-rule.md")
# A live greenfield run (2026-10-01, docs/bugs/2026-10-01-reliability-live-cases.md) transcribed the brief's
# literal "ID TEXT [open|done]" into examples without the brackets; the Builder, the tests, the Validator and
# the completion gate then all honestly served the corrupted criteria and the run completed falsely. Every
# other handoff has an independent check; the brief-to-criteria transcription had none. The runner now
# rejects a draft that drops a backticked brief literal (autocode_brief_literals); this rule asks the
# reviewer whether the examples agree with it, which no mechanical check can decide.
BRIEF_TRACE_RULE = prompts.get("fragments/autoplanner/brief-trace-rule.md")
# The same question the runner raises mechanically (autocode_trace_coverage.proxy_gaps, #2068): a
# criterion traced to a user-visible requirement may prove an internal value while a note places
# the visible result outside this checkout, and only the person can confirm the connection.
OUT_OF_CHECKOUT_PROXY_RULE = prompts.get("fragments/autoplanner/out-of-checkout-proxy-rule.md")
# A live cent-drift plan (2026-09-30) required a 175,712-cart enumeration to "finish in under about 10 seconds". The
# Builder asserted elapsed time, the test took 10.39 s on a loaded machine, and the run stopped after two retries
# with correct billing code: no code change could make the criterion hold.
NO_TIMING_RULE = prompts.get("fragments/autoplanner/no-timing-rule.md")
# The stages that write or review the plan keep it small (owner decision 2026-12-03).
SIMPLE_PLAN_RULE = prompts.get("fragments/autoplanner/simple-plan-rule.md")
SIMPLE_PLAN_STAGES = (
    "draft_plan",
    "revise_plan",
    "review_plan",
    "finalize_plan",
    "plan",
    "plan_review",
    "plan_revise",
    "plan_finalize",
)
# A design job delivers documents only (autocode_test_cases.design_only), so it gets this instead of the
# example-criteria rule, which made a live design run plan every criterion as a test and add tests/.
DESIGN_DELIVERABLES_RULE = prompts.get("fragments/autoplanner/design-deliverables-rule.md")
# Planning is otherwise never told how execution captures test evidence, so plans invented
# scratch copies outside the workspace and reviewers blocked them for a "missing capture
# command" (bugfix-cent-drift, 2026-09-28: three planning rounds).
EVIDENCE_FACTS = (
    prompts.get("fragments/autoplanner/evidence-facts-02.md")
    + verification_plan.GIT_STATUS_RULE
    + "\n"
    + verification_plan.SHELL_SYNTAX_RULE
    + prompts.get("fragments/autoplanner/evidence-facts.md")
)
REVISION_CONFLICT_RULE = prompts.get("fragments/autoplanner/revision-conflict-rule.md")
PRIOR_REJECTION_RULE = prompts.get("fragments/autoplanner/prior-rejection-rule.md")
RESPONSE_EVIDENCE_RULE = prompts.get("fragments/autoplanner/response-evidence-rule.md")
# A live review-then-fix plan (2026-09-29) marked "the diff touches only the two fixes" for human
# review although its own verification method was "Validator reads git diff"; the run then
# stopped for an approval nobody needed.
HUMAN_REVIEW_NOTE = prompts.get("fragments/autoplanner/human-review-note.md")


CONTRACT_FIELDS_RULE = prompts.get("fragments/autoplanner/contract-fields-rule.md") + HUMAN_REVIEW_NOTE + "\n"
# Planner reports were sent back for repair with "Planner dropped requirements with no trace" in
# several live runs (Claude models, 2026-09-29): the report's requirement_trace was [] although the
# handoff listed R1..Rn, buried in requirements_handoff. The stages that must trace them get the
# IDs as a short list (requirement_trace_rows) and this rule; the runner's check is unchanged.
REQUIREMENT_TRACE_RULE = prompts.get("fragments/autoplanner/requirement-trace-rule.md")
# #1822: a greenfield Requirements handoff stated behaviors but cited nothing, though README.md existed.
# The validator required a citation and neither the stage prompt nor the repair handoff said so; the
# repair then cited an archived .autocode/ log. Both prompts now carry this one rule.
SOURCE_REFS_RULE = prompts.get("fragments/autoplanner/source-refs-rule.md")
# #2487: discovery and revision cite code_refs under the validator's runner-owned boundary;
# their prompts and repairs state it, including the read-versus-cite distinction a joint
# task's candidate inputs need, instead of teaching it per rejection.
CODE_REFS_RULE = prompts.get("fragments/autoplanner/code-refs-rule.md")
CODE_REFS_STAGES = ("draft_plan", "revise_plan")
TRACE_STAGES = ("draft_plan", "revise_plan", "finalize_plan")
REVIEW_SOURCE_TRACE_STAGES = source_trace.REVIEW_STAGES
# Stages that draft or review contract criteria cite and check source traces (#595).
CITATION_STAGES = (
    "requirements",
    "draft_plan",
    "revise_plan",
    "review_plan",
    "finalize_plan",
    "plan",
    "plan_review",
    "plan_revise",
    "plan_finalize",
)


def source_inventory(state: RunState):
    """The handoff list models quote in criterion sources (#595); shared by prepare and report repair."""
    return [
        {"id": row["id"], "kind": row["kind"], "text": row["text"]}
        for row in source_trace.quotable(brief_obligations.sources(state))
    ]


def repair_source_inventory(state: RunState, stage):
    """Citation stages keep source_inventory on report-repair handoffs (#595 / #1201)."""
    return source_inventory(state) if stage in CITATION_STAGES else None


def repair_citation_context(state: RunState, stage, workspace, schema=None):
    """The handoff's citation context: source sentences, plus the citable files a repair may name.

    The Requirements handoff check requires a complete report to cite an existing workspace file (#1822);
    the repair previously repeated only its error, and a greenfield repair then cited an archived
    .autocode/ log. workspace_inventory names the files the runner will accept, and SOURCE_REFS_RULE
    states the same rule the stage prompt carries. Discovery and revision repairs cite code_refs under
    the same runner-owned boundary (#2487), so they get the inventory and CODE_REFS_RULE: a joint
    brief's candidate inputs stay readable task inputs, never source citations.
    """
    context = {"source_inventory": repair_source_inventory(state, stage)}
    if stage in REVIEW_SOURCE_TRACE_STAGES:
        context["review_source_sentences"] = review_source_sentence_rows(state)
    if (
        stage == "review_plan"
        and failure_correction.offered(schema or {})
        and (correction_snapshot := failure_correction.snapshot(state))
    ):
        context["draft_failure_correction_snapshot"] = correction_snapshot
    if stage == "requirements_gather":
        context["workspace_inventory"] = workspace_inventory(workspace, state.get("task", ""))
        context["source_refs_rule"] = SOURCE_REFS_RULE
    if stage in CODE_REFS_STAGES:
        context["workspace_inventory"] = workspace_inventory(workspace, state.get("task", ""))
        context["code_refs_rule"] = CODE_REFS_RULE
    return context


# Stages that write criteria, which cite sentences by id; the reviewing stages only check coverage.
SENTENCE_ID_STAGES = tuple(
    stage for stage in CITATION_STAGES if stage not in ("review_plan", "finalize_plan", "plan_review", "plan_finalize")
)


def source_sentences(state: RunState, stage):
    """The numbered sentences a drafting stage's criteria must cover, with the requirement rows each supports."""
    if stage not in SENTENCE_ID_STAGES:
        return []
    return source_trace.sentence_rows(state, brief_obligations.sources(state), trace_rows(state, stage))


def review_source_sentence_rows(state: RunState):
    """Map each source sentence to the existing criteria that cite it for Plan Reviewer context."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    rows = source_trace.sentence_rows(
        state,
        brief_obligations.sources(state),
        criteria=body.get("acceptance_criteria") or [],
    )
    return [
        {"source_id": row["source_id"], "sentence": row["text"], "criterion_ids": row["criterion_ids"]} for row in rows
    ]


def resolve_sentence_citations(state: RunState, contract):
    """Turn a report's sentence-id citations into the verbatim quotes the rest of the runner checks."""
    if isinstance(contract, dict):
        source_trace.resolve_sentence_ids(contract, brief_obligations.sources(state))


def record_uncited_sentences(state: RunState, contract):
    """Save the source sentences ``contract``'s criteria leave uncited, for the next stage's handoff (#1630)."""
    if isinstance(state.get("planning"), dict):
        state["planning"]["uncited_sentences"] = source_trace.uncited_sentences(
            state, contract, brief_obligations.sources(state)
        )


def check_revision_coverage(state: RunState, contract):
    """A revision may not re-leave a sentence the last draft left uncited and its review did not excuse.

    The handoff already named those sentences to the Plan Reviewer, who excuses one only through out_of_scope.
    Refusing here costs no reviewer call; a first draft is never refused, since only the reviewer can say a
    sentence is out of scope (#595)."""
    planning = state.get("planning") or {}
    previous = planning.get("uncited_sentences") or []
    if not previous:
        return
    review = ((planning.get("reports") or {}).get("review_plan") or {}).get("report") or {}
    left = source_trace.unexcused_repeats(
        state,
        contract,
        brief_obligations.sources(state),
        previous,
        (review.get("source_trace") or {}).get("out_of_scope"),
    )
    if left:
        raise ValueError(
            "The revision still leaves source sentences uncited that the Plan Reviewer did not place out of scope: "
            + "; ".join(f"[{row['source_id']}] {row['sentence'][:100]!r}" for row in left)
            + ". Cite each in a criterion's sources."
        )


def traces_coverage(contract):
    """Whether a planner report's covered trace rows must cite this contract's criteria or behaviors.

    Not while the draft still has open_blocking_questions: such a draft may have no acceptance criteria yet
    (a clarification-only draft), so "covered" can only mean pending the answer. Every live plan that opened
    with a question paid a report repair for that (feature-refund-window, 2026-09-29). The trace must still
    list every requirement exactly once, exclusions and supersessions still need a saved user event, the
    draft cannot be approved, and the next draft, written after the answer, is checked in full.
    """
    return not (contract or {}).get("open_blocking_questions")


def trace_rows(state: RunState, stage):
    """The requirements a stage's requirement_trace must cover, one row each; [] when there are none."""
    if stage not in (*TRACE_STAGES, "review_plan"):
        return []
    handoff = (state.get("requirements_handoff") or {}).get("report") or {}
    # Feedback on a shown plan that no Requirements report has read yet is traced like a requirement.
    return [
        {"requirement_id": row["id"], "requirement": row.get("text", ""), "source_quote": row.get("source_quote", "")}
        for row in (handoff.get("requirements") or []) + adaptive.feedback_requirements(state)
        if isinstance(row, dict) and row.get("id")
    ]


# A late question (the final review returned an unresolved concern to the user, usually permission to change
# a protected criterion) restarts planning after the answer, and the next review saw only the new draft:
# 11 of 31 answer-driven re-drafts in live runs (2026-09-28..10-01) reviewed a whole plan again from scratch.
REREVIEW_RULE = prompts.get("fragments/autoplanner/rereview-rule.md")
SENTENCE_ID_RULE = prompts.get("fragments/autoplanner/source-sentence-ids-rule.md")
UNCITED_REVIEW_RULE = prompts.get("fragments/autoplanner/uncited-sentences-review.md")
UNCITED_REVISE_RULE = prompts.get("fragments/autoplanner/uncited-sentences-revise.md")


def previous_review(state: RunState):
    """The last planning cycle's review when it ended in questions that have since been answered, so the next
    review checks the answers instead of reviewing the plan from scratch; None otherwise.

    An answer is the person's (``answers``) or AutoCode's own technical default (a ``technical_decision`` event,
    autocode_technical_questions.settle): after an internal-answer restart the redraft applies that default, and a
    review given nothing of its first review judged a live redraft cold (2026-10-20). Each answered question
    names who answered it, so the reviewer weighs a default as the Planner's choice, not the person's."""
    history = state.get("planning_history") or []
    reports = ((history[-1] if history else None) or {}).get("reports") or {}
    last: dict = next(
        (
            reports[stage]["report"]
            for stage in ("finalize_plan", "revise_plan")
            if (reports.get(stage) or {}).get("report")
        ),
        {},
    )
    questions = (last.get("contract") or {}).get("open_blocking_questions") or []
    answers = {
        qid: {"text": row.get("text", ""), "answered_by": "user"}
        for qid, row in (state.get("answers") or {}).items()
        if isinstance(row, dict)
    }
    for event in state.get("user_events") or []:
        if event.get("kind") == "technical_decision" and event.get("actor") == "autocode" and event.get("question_id"):
            answers.setdefault(event["question_id"], {"text": event.get("text", ""), "answered_by": "autocode"})
    if not questions or any(question.get("id") not in answers for question in questions):
        return None
    concerns = ((reports.get("review_plan") or {}).get("report") or {}).get("concerns") or []
    return {
        "concerns": [{key: row.get(key) for key in ("id", "concern", "blocking")} for row in concerns],
        "decisions": [
            {key: row.get(key) for key in ("concern_id", "decision", "resolved")} for row in last.get("decisions") or []
        ],
        "answered_questions": [
            {
                "id": question["id"],
                "question": question.get("question", ""),
                "answer": answers[question["id"]]["text"],
                "answered_by": answers[question["id"]]["answered_by"],
            }
            for question in questions
        ],
    }


def fill_trace_id(state: RunState, stage, value):
    """Name the one requirement_trace row a Planner report left without requirement_id, when exactly one
    requirement it must trace is missing from the trace: that row can only be for it, so no report repair is
    spent on the missing field (GLM 5.3 left it out when tracing feedback, 2026-10-02; 16 repairs to date).
    When nothing must be traced, rows without an ID are dropped. Anything ambiguous is left for the schema
    and trace checks to refuse, and a named row's evidence is still checked."""
    if not adaptive.enabled(state):
        return value
    trace = value.get("requirement_trace") if stage in TRACE_STAGES else None
    if not isinstance(trace, list) or not all(isinstance(row, dict) for row in trace):
        return value
    unnamed = [index for index, row in enumerate(trace) if "requirement_id" not in row]
    expected = trace_rows(state, stage)
    if unnamed and not expected:
        return {**value, "requirement_trace": [row for row in trace if "requirement_id" in row]}
    ids = [row["requirement_id"] for row in expected]
    assigned = [row["requirement_id"] for row in trace if "requirement_id" in row]
    if (
        len(set(ids)) != len(ids)
        or len(trace) != len(ids)
        or any(not isinstance(rid, str) or rid not in ids for rid in assigned)
        or len(set(assigned)) != len(assigned)
    ):
        return value
    untraced = [rid for rid in ids if rid not in assigned]
    if len(unnamed) != 1 or len(untraced) != 1:
        return value
    trace = [dict(row) for row in trace]
    trace[unnamed[0]]["requirement_id"] = untraced[0]
    return {**value, "requirement_trace": trace}


S, SS, obj = goals.STRING, goals.STRINGS, goals.obj
CONCERN = obj(
    {
        "id": S,
        "concern": S,
        "evidence_refs": SS,
        "requested_change": S,
        "acceptance_test": S,
        "blocking": {"type": "boolean"},
    }
)
FIRST_CONCERN = copy.deepcopy(CONCERN)
FIRST_CONCERN["properties"][failure_correction.FIELD] = failure_correction.RECEIPT_SCHEMA
RESPONSE = obj({"concern_id": S, "response": S, "evidence_refs": SS, "change": S, "acceptance_test": S})
DECISION = obj({"concern_id": S, "decision": S, "rationale": S, "acceptance_test": S, "resolved": {"type": "boolean"}})
REQUIREMENT = obj({"id": S, "text": S, "source_quote": S})
CONFLICT = obj({"requirement_ids": SS, "description": S})
CONFLICT_RESOLUTION = obj(
    {
        "requirement_ids": SS,
        "basis": {"type": "string", "enum": ["user_answer", "user_feedback"]},
        "answer_id": S,
        "source_quote": S,
        "resolution": S,
    }
)
CHANGE = obj(
    {
        "item": S,
        "change": {"type": "string", "enum": ["removed", "reworded", "permission_changed"]},
        "basis": {"type": "string", "enum": ["user_answer", "user_feedback", "agent_proposed"]},
        "answer_id": S,
        "replacement": S,
    }
)
# Only a draft example correction carries a receipt. Generation schemas require every field, so a change
# that is not one says null; as a plain object field GLM 5.3's null failed every report declaring a
# contract change (2026-10-02). Readers treat anything but an object as no correction.
CHANGE["properties"]["example_correction"] = {**examples.RECEIPT_SCHEMA, "type": ["object", "null"]}
TRACE = obj(
    {
        "requirement_id": S,
        "disposition": {"type": "string", "enum": ["covered", "proxied", "excluded", "superseded"]},
        "evidence": S,
    }
)
# A proxied row's criteria prove a stand-in for what the user sees, rendered by code outside this checkout
# (#2068); proxy_reason says why, and autocode_trace_coverage holds it to the person's confirmation. Every
# other row says null, as CHANGE's example_correction does.
TRACE["properties"]["proxy_reason"] = {"type": ["string", "null"]}
# New reports use the structured form; this is also the generation schema, so
# the model needs a concrete item shape. A report produced before structured
# assumptions (a plain string item) is still accepted by apply_planning, which
# validates only the structured items; goals.normalize_assumption reads both.
ASSUMPTION = obj(
    {
        "id": S,
        "text": S,
        "kind": goals.QUESTION["properties"]["kind"],
        "category": goals.QUESTION["properties"]["category"],
        "convention_ref": S,
        "rationale": S,
        "supports": SS,
    }
)
# #3939: when an assumption claims the project suite already exercises named examples, it proposes
# that claim's exact scope here so the runner can bind it to what the command really collects. Added
# after obj() so it stays optional: a report produced before this field (no suite_claim) still
# validates. null or absent when the assumption makes no suite-coverage claim; a runner flag alone is
# not coverage — the recorded collection answer decides, and the claim stays unverified.
ASSUMPTION["properties"]["suite_claim"] = {
    "type": ["object", "null"],
    "properties": {
        "kind": {"type": "string", "enum": ["all_suite_pass", "named_tests_pass"]},
        "node_ids": SS,
        "collection_command": S,
    },
    "required": ["kind", "node_ids", "collection_command"],
    "additionalProperties": False,
}
ASSUMPTIONS = {"type": "array", "items": ASSUMPTION}
IGNORED_REQUIREMENT = obj(
    {
        "requirement_id": S,
        "reason": S,
        "basis": {"type": "string", "enum": ["user_answer", "user_feedback"]},
        "event_id": S,
    }
)
SCHEMAS = {
    "requirements_gather": obj(
        {
            "summary": S,
            "intended_outcome": S,
            "required_behaviors": SS,
            "constraints": SS,
            "acceptance_tests": SS,
            "source_refs": SS,
            "proposed_assumptions": ASSUMPTIONS,
            "open_questions": {"type": "array", "maxItems": 5, "items": goals.QUESTION},
            "requirements": {"type": "array", "items": REQUIREMENT},
            "ignored_statements": SS,
            "conflicts": {"type": "array", "items": CONFLICT},
        }
    ),
    "draft_plan": obj(
        {
            "contract": goals.BODY_SCHEMA,
            "summary": S,
            "code_refs": SS,
            "alternatives": SS,
            "uncertainties": SS,
            "contract_changes": {"type": "array", "items": CHANGE},
            "conflict_resolutions": {"type": "array", "items": CONFLICT_RESOLUTION},
            "requirement_trace": {"type": "array", "items": TRACE},
        }
    ),
    "review_plan": obj({"summary": S, "concerns": {"type": "array", "items": FIRST_CONCERN}}),
    "revise_plan": obj(
        {
            "contract": goals.BODY_SCHEMA,
            "summary": S,
            "code_refs": SS,
            "responses": {"type": "array", "items": RESPONSE},
            "contract_changes": {"type": "array", "items": CHANGE},
            "conflict_resolutions": {"type": "array", "items": CONFLICT_RESOLUTION},
            "requirement_trace": {"type": "array", "items": TRACE},
        }
    ),
    "finalize_plan": obj(
        {
            "contract": goals.PLANNING_BODY_SCHEMA,
            "summary": S,
            "decisions": {"type": "array", "items": DECISION},
            "contract_changes": {"type": "array", "items": CHANGE},
            "conflict_resolutions": {"type": "array", "items": CONFLICT_RESOLUTION},
            "requirement_trace": {"type": "array", "items": TRACE},
        }
    ),
}
SCHEMAS.update(
    {
        "requirements": obj({"requirements": goals.REQUIREMENTS_BODY_SCHEMA, "summary": S}),
        "plan": obj({"contract": goals.PLANNING_BODY_SCHEMA, "summary": S}),
        "plan_review": obj({"summary": S, "concerns": {"type": "array", "items": CONCERN}}),
        "plan_revise": obj(
            {"contract": goals.PLANNING_BODY_SCHEMA, "summary": S, "responses": {"type": "array", "items": RESPONSE}}
        ),
        "plan_finalize": obj(
            {"contract": goals.PLANNING_BODY_SCHEMA, "summary": S, "decisions": {"type": "array", "items": DECISION}}
        ),
    }
)
# Only independent reviewers may propose executable observations; the runner seals their provenance.
BRIEF_OBSERVATION_CHANGE = obj({"previous_hash": S, "declaration_id": S, "source_event_id": S})
for _stage in ("review_plan", "finalize_plan", "plan_finalize"):
    SCHEMAS[_stage]["properties"]["brief_observations"] = brief_obligations.PROPOSALS_SCHEMA
    SCHEMAS[_stage]["properties"]["risk_observations"] = risk_obligations.PROPOSALS_SCHEMA
    SCHEMAS[_stage]["properties"]["risk_observation_changes"] = {"type": "array", "items": BRIEF_OBSERVATION_CHANGE}
    SCHEMAS[_stage]["properties"]["brief_observation_changes"] = {"type": "array", "items": BRIEF_OBSERVATION_CHANGE}
# The final reviewer pins which source sentences the plan deliberately leaves
# uncovered, and which quoted negations it accepts dropping (#595); the runner
# seals that judgment with the review's provenance (autocode_source_trace).
SOURCE_TRACE_ENTRY = obj({"source_id": S, "quote": S, "reason": S})
SOURCE_TRACE_SCHEMA = obj(
    {
        "out_of_scope": {"type": "array", "items": SOURCE_TRACE_ENTRY},
        "negation_waivers": {"type": "array", "items": SOURCE_TRACE_ENTRY},
    }
)
for _stage in ("review_plan", "finalize_plan", "plan_finalize"):
    SCHEMAS[_stage]["properties"]["source_trace"] = SOURCE_TRACE_SCHEMA

# Live planning reports were rejected, each costing a report repair, for a contract whose deliverables,
# required_behaviors or permission_boundaries was an empty list (VALIDATION.md 2026-09-26; two Claude-model
# trials, 2026-09-29). The field was present, so requiring it changes nothing, and a hard minItems would refuse a
# draft that still has open_blocking_questions, where empty lists are legitimate. The model is told what each
# list is for, in the schema it is given and in CONTRACT_FIELDS_RULE. Descriptions do not affect validation.
CONTRACT_FIELD_NOTES = {
    "deliverables": prompts.get("fragments/autoplanner/contract-field-notes.md"),
    "required_behaviors": prompts.get("fragments/autoplanner/contract-field-notes-02.md"),
    "permission_boundaries": prompts.get("fragments/autoplanner/contract-field-notes-03.md"),
    "important_failure_cases": prompts.get("fragments/autoplanner/contract-field-notes-04.md"),
    "scope_exclusions": prompts.get("fragments/autoplanner/contract-field-notes-05.md"),
    "constraints": prompts.get("fragments/autoplanner/contract-field-notes-06.md"),
}
CURRENT_BEHAVIOR_NOTE = prompts.get("fragments/autoplanner/contract-field-notes-07.md")
SUPERSEDES_NOTE = prompts.get("fragments/autoplanner/contract-field-notes-08.md")


def _described(body):
    body = copy.deepcopy(body)
    for key, note in CONTRACT_FIELD_NOTES.items():
        body["properties"][key] = {**body["properties"][key], "description": note}
    criteria = body["properties"]["acceptance_criteria"]["items"]["properties"]
    criteria["human_review"] = {**criteria["human_review"], "description": HUMAN_REVIEW_NOTE}
    criteria["current_behavior"] = {**criteria["current_behavior"], "description": CURRENT_BEHAVIOR_NOTE}
    criteria["supersedes"] = {**criteria["supersedes"], "description": SUPERSEDES_NOTE}
    return body


for _stage in ("draft_plan", "revise_plan", "finalize_plan", "plan", "plan_revise", "plan_finalize"):
    SCHEMAS[_stage]["properties"]["contract"] = _described(SCHEMAS[_stage]["properties"]["contract"])
# Optional for old saved reports; new prompts require this whenever intent must change.
SCHEMAS["requirements_gather"]["properties"]["proposed_reframes"] = {
    "type": "array",
    "items": obj({"requirement_id": S, "proposal": S, "question_id": S}),
}
# Optional tags name actual Requirements questions, never model-authored human statements.
for _requirements_stage in ("requirements_gather", "requirements"):
    SCHEMAS[_requirements_stage]["properties"]["project_conventions"] = {
        "type": "array",
        "maxItems": 32,
        "uniqueItems": True,
        "items": {"type": "string", "minLength": 1, "maxLength": 128},
    }
# Optional; required only when a refreshed handoff drops a requirement the
# previous handoff had (goals.check_requirement_handoff enforces the citation).
SCHEMAS["requirements_gather"]["properties"]["ignored_requirements"] = {"type": "array", "items": IGNORED_REQUIREMENT}
SCHEMAS["requirements_gather"]["properties"]["assistant_reply"] = S
# Requirements names the job it understood (#1846, #1860; workflows.from_requirements), or "none"
# while no software outcome is named yet. Optional for saved reports; asked for in every run.
SCHEMAS["requirements_gather"]["properties"]["job"] = {
    "type": "string",
    "enum": [*workflows.WORKFLOWS, "none", "publish"],  # publish: autocode_publish_turn
}
SCHEMAS["requirements_gather"]["properties"]["design_document"] = S
# Judged with the job in an adaptive run (adaptive.requirements_judge_clarity).
SCHEMAS["requirements_gather"]["properties"]["clarity"] = {"type": "string", "enum": list(adaptive.CLARITY)}
# A discoverable question is answered from the workspace, never by the user.
# machine_resolutions are accepted only during the runner's one investigation
# pass, bound to the report that raised the question (handoff_hash). An
# access_blocker records that the source needed is missing or unreadable; the
# question must then remain as a kind="decision" question for the user.
MACHINE_RESOLUTION = obj({"question_id": S, "resolution": S, "source_refs": SS, "handoff_hash": S})
ACCESS_BLOCKER = obj({"question_id": S, "reason": S})
INVESTIGATION_STAGES = ("requirements_gather", "draft_plan", "revise_plan")
for _stage in INVESTIGATION_STAGES:
    SCHEMAS[_stage]["properties"]["machine_resolutions"] = {"type": "array", "items": MACHINE_RESOLUTION}
    SCHEMAS[_stage]["properties"]["access_blockers"] = {"type": "array", "items": ACCESS_BLOCKER}
# A rejected assumption becomes a runner-owned obligation. The Planner proposes
# how the requirements it supported are still met (remediation_records); only a
# Plan Reviewer decision bound to that exact record's hash discharges it.
REMEDIATION = obj(
    {
        "obligation_id": S,
        "assumption_id": S,
        "approach": S,
        "evidence_refs": SS,
        "covered_requirements": SS,
        "episode_id": S,
    }
)
OBLIGATION_DECISION = obj(
    {"obligation_id": S, "remediation_hash": S, "resolved": {"type": "boolean"}, "rationale": S, "evidence_refs": SS}
)
for _stage in ("draft_plan", "revise_plan"):
    SCHEMAS[_stage]["properties"]["remediation_records"] = {"type": "array", "items": REMEDIATION}
for _stage in ("review_plan", "finalize_plan"):
    SCHEMAS[_stage]["properties"]["obligation_decisions"] = {"type": "array", "items": OBLIGATION_DECISION}
# Optional progressive proposal for goals that only succeed as several useful
# end-to-end slices. The runner validates it, generates the plan-card disclosure
# from it and seals it at ordinary approval; a report without one keeps the
# ordinary path. Old saved reports remain valid.
PROGRESSIVE_CHECK = obj(
    {
        "id": S,
        "method": S,
        "relation": {"type": "string", "enum": ["contributes_to", "fully_verify"]},
        "criterion_ids": SS,
    }
)
PROGRESSIVE_SLICE = obj(
    {
        "id": S,
        "intended_result": S,
        "criterion_ids": SS,
        "paths": SS,
        "depends_on": SS,
        "checks": {"type": "array", "items": PROGRESSIVE_CHECK},
        "tentative": {"type": "boolean"},
    }
)
PROGRESSIVE_PROPOSAL = obj(
    {
        "version": {"type": "integer"},
        "needed_because": S,
        "shared_decisions": SS,
        "outstanding_criteria": SS,
        "done_slices": SS,
        "slices": {"type": "array", "items": PROGRESSIVE_SLICE},
    }
)
for _stage in ("draft_plan", "revise_plan", "finalize_plan", "plan", "plan_revise", "plan_finalize"):
    SCHEMAS[_stage]["properties"]["progressive_proposal"] = PROGRESSIVE_PROPOSAL


# The job type travels requirements -> contract -> approval. Every planning stage still runs;
# for a bug fix they plan and review a small, defect-shaped plan instead of a feature.
SCHEMAS["requirements_gather"]["properties"]["task_kind"] = goals.TASK_KIND
# Work that belongs to another repository, validated on acceptance (autocode_workspace_scope, #2066).
SCHEMAS["requirements_gather"]["properties"]["workspace_scope"] = workspace_scope.SCHEMA
# Where each dimension of the change's behavior comes from (autocode_ambiguity_audit): optional for
# saved reports, required on the wire, checked against its refs on acceptance.
SCHEMAS["requirements_gather"]["properties"][ambiguity_audit.FIELD] = ambiguity_audit.SCHEMA
# How the work would be achieved, confirmed with the understanding (autocode_approach_sketch, #4171): optional
# for saved reports, required on the wire.
SCHEMAS["requirements_gather"]["properties"][approach_sketch.FIELD] = approach_sketch.SCHEMA
# What a discussion Requirements answers itself found, each row answering requirement ids
# (autocode_discussion_answer, #4237): optional for saved reports, required on the wire.
SCHEMAS["requirements_gather"]["properties"][discussion_answer.FIELD] = discussion_answer.SCHEMA
for _stage in planning_scope.STAGES:
    SCHEMAS[_stage]["properties"]["workspace_scope"] = workspace_scope.SCHEMA
JOB_TYPE_POLICY = goals.JOB_TYPE_POLICY


def entry_stage(state: RunState):
    if requirements_file.has_outer_handoff(state):
        return requirements_file.first_stage_for(state)
    return "requirements" if role_names.planning_flow(state) == "v2" else "requirements_gather"


def next_after(state: RunState, stage):
    if role_names.planning_flow(state) == "v2":
        return dict(zip(V2_STAGES, V2_STAGES[1:], strict=False)).get(stage)
    return {
        "requirements_gather": "draft_plan",
        "draft_plan": "review_plan",
        "review_plan": "revise_plan",
        "revise_plan": "finalize_plan",
    }.get(stage)


# Workflow stages that run on a route of their own (their unit's prepare() creates it). run_role
# derives engine, effort and session from route_for, so without this they silently ran on the
# Plan Reviewer's route: its effort, and its saved session (context leaking between stages).
JOB_ROUTES = {
    "check_design": "architect",
    "investigate_stuck": "stuck_investigator",
    "resolve_repair": "repair_resolver",
    "write_acceptance_tests": "acceptance_tester",
    "write_wrong_implementations": "acceptance_tester",
}


def _resolve_route(state: RunState, stage, role=None):
    """Return the saved model route for a semantic workflow role.

    Completion remains a Plan Reviewer-format decision stage, but it intentionally has
    its own model, reasoning level, and session so plan review and completion
    ownership can be tuned independently.
    """
    if stage in ("resolve", "diagnose"):
        return "resolver"
    if JOB_ROUTES.get(stage) in state.get("settings", {}).get("roles", {}):
        return JOB_ROUTES[stage]
    if stage == "requirements_gather":
        return "requirements"
    if role_names.planning_flow(state) == "v2" and stage in V2_STAGE_ROLES:
        route = V2_STAGE_ROLES[stage]
        if route not in state.get("settings", {}).get("roles", {}):
            raise s.Paused("PAUSED_PLANNING_ROUTE", f"v2 planning requires the configured {route} role")
        return route
    role = role or role_for(state, stage)
    roles = state.get("settings", {}).get("roles", {})
    if stage in ("review_plan", "finalize_plan") and "plan_reviewer" in roles:
        return "plan_reviewer"
    if stage in ("review_completion", "review_checkpoint") and "completion" in roles:
        return "completion"
    return role


def route_for(state: RunState, stage, role=None):
    """The saved route for a stage. The Plan Reviewer always runs at its saved level: the reduced-depth
    tier for small clear briefs (#1564) was removed on the owner's decision of 2026-11-11."""
    return _resolve_route(state, stage, role)


# Independent Plan Reviewer route (user 2026-09-26): never the Planner's model.
# Astra is too expensive and only for the Resolver (user 2026-09-28).
PINNED_REVIEWER_MODEL = "openai/gpt-6-sol"


def renew_for_revision(state: RunState, stage, limit) -> bool:
    """Track A1: Never silently renew review_call_limit past the configured cap."""
    del state, stage, limit
    return False


def review_call_limit(state: RunState):
    limit = cast(dict, state.get("planning", {})).get(
        "review_call_limit", state.get("settings", {}).get("planning_review_call_limit", 2)
    )
    if type(limit) is not int or (limit != 0 and limit < 2):
        raise ValueError("Planning review call limit must be 0 (unlimited) or an integer of at least 2")
    return limit


def set_review_call_limit(state: RunState, limit):
    """An explicit allowance, preserving usage and approval boundaries."""
    try:
        from .. import autocode_resolver_human as human
    except ImportError:
        import autocode_resolver_human as human
    published = human.current(state)
    issued_pause = None
    if published and published["scope"] == "operational_exhaustion":
        issued_pause = state["resolver"]["human_escalations"][published["request_id"]]["identity"]["proposal"][
            "origin"
        ].get("pause_status")
    unlimited_checkpoint = (
        type(limit) is int and limit == 0 and state.get("status") in ("PAUSED_STAGE_ABANDONED", "PAUSED_REQUESTED")
    )
    if (
        not enabled(state)
        or not state.get("planning")
        or (
            not unlimited_checkpoint
            and (
                (limit == 0 and state.get("status") != "PAUSED_PLANNING_BUDGET")
                or (
                    limit != 0
                    and (state.get("status") != "PAUSED_PLANNING_BUDGET" and issued_pause != "PAUSED_PLANNING_BUDGET")
                )
                or state.get("next_stage") not in ("review_plan", "finalize_plan")
            )
        )
        or any(state.get(key) for key in ("active_stage", "pending_report_repair", "uncertain_artifacts"))
    ):
        raise ValueError("Planning allowance requires a reconciled PAUSED_PLANNING_BUDGET checkpoint")
    previous = review_call_limit(state)
    if type(limit) is not int or (
        limit != 0 and (limit < 2 or limit < previous or limit < state["planning"]["plan_review_calls"])
    ):
        raise ValueError(
            "Planning review call limit must be 0 (unlimited) or an integer no smaller than the current limit and usage"
        )
    if limit == previous and state["planning"].get("review_call_limit_origin") == "user_explicit":
        return
    state["planning"]["review_call_limit"] = limit
    progressive.set_explicit_limits(state, review_calls=limit)
    state["planning"]["review_call_limit_origin"] = "user_explicit"
    if limit == 0:
        state["settings"]["planning_review_call_limit"] = 0
    human.supersede_operational(state, "Operator explicitly selected the planning review allowance")
    state.setdefault("user_events", []).append(
        {
            "kind": "planning_budget_change",
            "actor": "user_cli",
            "at": s.now(),
            "previous_limit": previous,
            "limit": limit,
            "calls_used": state["planning"]["plan_review_calls"],
            "stage": state["next_stage"],
            "contract_token": goals.token(state["goal_contract"]),
        }
    )


def refund_unreported(state: RunState, planning):
    """Only a review that returned a report counts against the allowance (user decision, 2026-09-29).

    A call is charged at admission, before anyone knows how it ends. An attempt that timed out or whose
    provider failed returned no review, so its call is given back here, before the next admission. The
    repeated-failure limit, not this allowance, stops a review that keeps failing. planning["review_charges"]
    holds the charge IDs of this planning cycle's ordinarily admitted calls (a recovery grant is never
    refunded), so a restarted cycle never refunds an earlier cycle's attempts.
    """
    charges = planning.get("review_charges") or []
    for row in state.get("stages", []):
        if row.get("planning_review_charge") in charges and (
            row.get("timed_out") or (type(row.get("exit_code")) is int and row["exit_code"] != 0)
        ):
            charges.remove(row["planning_review_charge"])
            planning["plan_review_calls"] -= 1
            row["planning_review_refunded"] = True


def charge(state: RunState, stage, record=None, workspace=None):
    if (message := gate_chat.pending(state)) and message["stage"] == stage:
        return  # conversational interpretation is not another full plan review
    if (message := plan_chat.pending(state)) and (message.get("context") or {}).get("kind") == "coordinated_plan":
        return  # the saved reviewer is interpreting a reply, not reviewing another draft
    if stage not in ("review_plan", "finalize_plan", "plan_review", "plan_finalize"):
        return
    if progressive.charge_review(state, stage, record):
        return
    planning = state["planning"]
    # Every plan gets the configured allowance per cycle (owner decision 2026-11-11). A run saved while the
    # removed small-brief total (#1564) was active keeps its saved total; only its proven counter fix applies.
    review_usage.reconcile(state, at=s.now())
    refund_unreported(state, planning)
    limit = review_call_limit(state)
    if (
        limit
        and planning["plan_review_calls"] >= limit
        and not planning.get("recovery_review_grants")
        and renew_for_revision(state, stage, limit)
    ):
        limit = review_call_limit(state)
        if record is not None:
            record["planning_revision_renewal"] = True
    if limit and planning["plan_review_calls"] >= limit:
        if planning.get("recovery_review_grants"):
            try:
                from .. import autocode_resolver_runtime as resolver
            except ImportError:
                import autocode_resolver_runtime as resolver
            grant = resolver.validate_operational_grant(state, stage, workspace)
            if (
                not record
                or not record.get("output")
                or record.get("stage") != stage
                or planning.get("recovery_review_calls_used", 0) >= resolver.MAX_PLANNING_RECOVERY_GRANTS
                or planning["plan_review_calls"] >= limit + resolver.MAX_PLANNING_RECOVERY_GRANTS
            ):
                raise s.Paused("PAUSED_RESOLVER_OPERATIONAL", "Planning recovery admission is exhausted or unbound")
            grant.update(
                consumed=True,
                consuming_output=record["output"],
                consuming_iteration=record.get("iteration"),
                consumed_at=s.now(),
            )
            record["planning_recovery_grant"] = grant["id"]
            record["resolver_receipt_id"] = grant["id"]
            planning["recovery_review_calls_used"] = planning.get("recovery_review_calls_used", 0) + 1
            planning["plan_review_calls"] += 1
            return
        if planning.get("source_change_exhausted"):
            raise s.Paused(
                "PAUSED_APPROVAL_DEFERRED",
                f"The checkout changed after the plan used its review allowance ({planning['plan_review_calls']}/{limit} calls), "
                "so the previous review is stale and no approval is implied. "
                "Inspect the workspace changes or provide direction with --feedback TEXT to review against the current checkout.",
            )
        raise s.Paused(
            "PAUSED_PLANNING_BUDGET",
            f"{planning['plan_review_calls']}/{limit} plan-review calls used. "
            "AutoResolver could not authorize another safe operational call. "
            "Retained requirements and review evidence are unchanged; no approval is implied. "
            "Allow more reviews with --resume-paused --planning-review-call-limit N (more than the calls used), "
            "or give the Planner direction with --feedback TEXT.",
        )
    planning["plan_review_calls"] += 1
    if record is not None:
        record["planning_review_charge"] = uuid.uuid4().hex
        planning.setdefault("review_charges", []).append(record["planning_review_charge"])


def _coverage(rows, concerns):
    """Return the rows that answer plan-review concerns: exactly one substantive row per concern.

    A row for something that is not a concern (a question ID, or an empty placeholder row) answers
    nothing. It is neither an error nor checked, and callers keep only the returned rows, so no
    later step (unresolved decisions, progressive activation, the plan shown for approval) reads it.
    """
    concern_ids = {c["id"] for c in concerns}
    answers = [row for row in rows if row["concern_id"] in concern_ids]
    ids = [row["concern_id"] for row in answers]
    if len(ids) != len(set(ids)) or set(ids) != concern_ids:
        raise ValueError("Every plan-review concern needs exactly one response/decision using its ID")
    for row in answers:
        if any(isinstance(value, str) and not value.strip() for value in row.values()):
            raise ValueError("Planning responses and decisions must be substantive")
    return answers


def stamp_final_token(state: RunState, unresolved) -> None:
    queued = state.get(goals.RESOLVER_PROPOSAL_KEY) or {}
    awaiting_approval = state.get("status") == "AWAITING_GOAL_APPROVAL" or (
        state.get("status") == "RESOLVER_PENDING" and queued.get("scope") == "goal_approval"
    )
    contract = state.get("goal_contract")
    at_review_cap = remaining_reviews(state, state.get("planning") or {}) == 0
    if (
        isinstance(contract, dict)
        and (not unresolved or at_review_cap)
        and not (contract.get("body") or {}).get("open_blocking_questions")
        and awaiting_approval
    ):
        state["planning"]["final_token"] = goals.token(contract)


PROMPTS = {
    "requirements_gather": prompts.get("requirements-gather.md"),
    "draft_plan": prompts.get("discovery.md"),
    "review_plan": prompts.get("plan-challenge.md"),
    "revise_plan": prompts.get("requirements-revise.md") + RESPONSE_EVIDENCE_RULE,
    "finalize_plan": prompts.get("plan-finalize.md"),
}
PROMPTS.update(
    {
        "requirements": """You are the independently configured Requirements Planner. Return only the strict
requirements artifact. Do not create a technical approach, milestones, dependency graph, or implementation.
Blocking human questions are proposals for AutoResolver adjudication; never claim they were issued or answered.
""",
        "plan": """You are the independently configured Technical Planner. Read the exact verified requirements
artifact and delta. Return a complete technical plan with declared dependencies and affected_paths. Do not implement.
""",
        "plan_review": """You are the independently configured Plan Reviewer. Read the exact verified plan artifact
and delta. Return concise evidence-based concerns. Do not ask the human directly and do not implement.
""",
        "plan_revise": """You are the Technical Planner. Read the exact verified review artifact and delta, respond
to every concern, and return the revised complete plan. Do not implement.
""",
        "plan_finalize": """You are the independent Plan Reviewer. Read the exact verified revision artifact and
delta, settle every concern, and return the final plan. Blocking questions remain private proposals for AutoResolver.
Do not implement.
""",
    }
)


QUESTION_POLICY = prompts.get("fragments/autoplanner/question-policy.md")

ASSUMPTION_POLICY = prompts.get("fragments/autoplanner/assumption-policy.md")

INVESTIGATION_POLICY = prompts.get("fragments/autoplanner/investigation-policy.md")


OBLIGATION_POLICY = prompts.get("fragments/autoplanner/obligation-policy.md")


def obligation_policy(stage):
    """Request only obligation fields this planning stage can return."""
    if stage in ("draft_plan", "revise_plan"):
        return OBLIGATION_POLICY + prompts.get("fragments/autoplanner/obligation-planner-policy.md")
    if stage == "review_plan":
        return OBLIGATION_POLICY + prompts.get("fragments/autoplanner/obligation-review-policy.md")
    if stage != "finalize_plan":
        return OBLIGATION_POLICY
    return """
REJECTED ASSUMPTIONS. deferred_obligations lists assumptions the user rejected; never rely on a
rejected assumption again, even reworded. An open obligation of kind human_decision must be asked
as a kind="decision" question whose id is the obligation id; the plan stays clarification-only
until the user answers it. Review the Planner's saved remediation proposals. Add one
obligation_decisions entry {obligation_id, remediation_hash, resolved, rationale, evidence_refs}
for every pending_review obligation, using its current remediation_hash and substantive evidence.
Any obligation still unresolved is asked as a decision question under its id in
contract.open_blocking_questions, and contract.initial_task.kind must be "none".
When no obligations await review, use [] for obligation_decisions. Omit remediation_records;
the finalization report does not propose remediations.
"""


PROGRESSIVE_POLICY = prompts.get("fragments/autoplanner/progressive-policy.md")


def progressive_policy(stage, state: RunState | None = None):
    """A concern-only review checks proposals; it cannot return one."""
    if stage == "review_plan" and state is not None and progressive.ordinary_initial_draft(state):
        return (
            "\nThe saved draft has no progressive proposal. Raise a concern if the proposed milestone is too broad "
            "to deliver and verify as planned.\n"
        )
    if (
        stage == "draft_plan"
        and state is not None
        and not prompt_layout.is_legacy_layout(state)
        and (state.get("workflow") or {}).get("kind") == "bugfix"
        and not progressive.enabled(state)
        and not (state.get("planning") or {}).get("progressive")
    ):
        return (
            "\nProgressive planning does not apply to this bug fix; "
            "return the empty progressive_proposal (version 0).\n"
        )
    instruction = (
        prompts.get("fragments/autoplanner/progressive-review-policy.md")
        if stage == "review_plan"
        else prompts.get("fragments/autoplanner/progressive-proposal-policy.md")
    )
    return instruction + PROGRESSIVE_POLICY


def _draft_failure_correction_rule(stage: str, *, legacy: bool = False) -> str:
    """Scope draft-failure correction guidance to only the active planning stage."""
    full = prompts.get("fragments/autoplanner/draft-failure-correction.md")
    if legacy:
        return full
    paragraphs = [line for line in full.splitlines() if line.strip()]
    if len(paragraphs) != 4:
        return full
    if stage in ("review_plan", "plan_review"):
        return "\n" + paragraphs[0] + "\n" + paragraphs[1] + "\n"
    if stage in ("revise_plan", "plan_revise"):
        return "\n" + paragraphs[2] + "\n"
    if stage in ("finalize_plan", "plan_finalize"):
        return "\n" + paragraphs[3] + "\n"
    return full


def repair_rules(stage, schema):
    """Repeat planning semantics only for fields allowed by the saved repair schema."""
    fields = schema.get("properties", {})
    if stage == "review_plan":
        return _draft_failure_correction_rule(stage) if failure_correction.offered(schema) else ""
    if stage not in (*TRACE_STAGES, "plan", "plan_revise", "plan_finalize") or "contract" not in fields:
        return ""
    if "retain_contract" in fields["contract"].get("properties", {}):
        return (
            "Use clarification_context.retained_contract as the current reference and "
            "clarification_context.retained_criteria for retained criterion identities.\n"
            + retention.final_rule(schema)
            + (_draft_failure_correction_rule(stage) if stage == "finalize_plan" else "")
            + report_policy.concern_rule(schema)
        )
    return (
        REVISION_CONFLICT_RULE
        + (_draft_failure_correction_rule(stage) if stage in ("revise_plan", "finalize_plan") else "")
        + report_policy.concern_rule(schema)
        + (retention.revision_reference.rule(schema) if retention.revision_reference.offered(schema) else "")
        + (retention.delta_rule(schema) if retention.allows_delta(schema) else "")
        + prompts.get("fragments/autoplanner/repair-citations.md")
        + (RESPONSE_EVIDENCE_RULE if "responses" in fields else "")
        + (progressive_policy(stage) if "progressive_proposal" in fields else "")
    )


def split_code_ref(root, ref):
    """(path, line citation) of a cited source entry. A line citation follows a colon ("path:12",
    "path:12-20 why"). Prose after an existing path ("path — why", "path: why") is the model's explanation,
    not a malformed citation: the runner checks the file, so the entry is not rejected for it."""
    return code_citations.split_ref(root, ref)


# Paths the runner or the tools own: a plan may not cite them as evidence. They are transient (a run's
# active-processes.json is gone when the run ends), so a plan built on one breaks when the citation is
# re-read (VALIDATION.md, 2026-09-26: a bugfix plan cited .autocode/active-processes.json).
RUNNER_OWNED_PARTS = workspace_inventory_impl.RUNNER_OWNED_PARTS


def cited_file(root, path, field, ref):
    """The workspace file a citation names, or ValueError: it must exist inside the workspace and must not
    be one the runner or a tool owns or generates."""
    return code_citations.cited_file(root, path, field, ref)


def workspace_inventory(workspace, task, limit=40, scan_limit=5000):
    """Bounded navigation hints shared by planning and standalone jobs."""
    return workspace_inventory_impl.inventory(workspace, task, limit, scan_limit)


def capture_command():
    """The command execution stages are given (autocode_stage_context.context_packet), shown to planning too."""
    import shlex
    import sys

    return shlex.join([sys.executable, str(Path(s.__file__).with_name("autocode.py")), "capture"])


BRIEF_OBSERVATION_REVIEW_RULE = prompts.get("fragments/autoplanner/brief-observation-review-rule.md")


def _compact_draft_saved_answers(answers):
    """Stub verbose requirements-review prompts already present in requirements_handoff (#4308)."""
    if not isinstance(answers, dict):
        return answers
    compacted = {}
    for qid, row in answers.items():
        if (
            isinstance(qid, str)
            and qid.startswith("requirements-review-")
            and isinstance(row, dict)
            and isinstance(row.get("question"), dict)
            and isinstance(row["question"].get("question"), str)
            and len(row["question"]["question"]) > 300
        ):
            compacted[qid] = {**row, "question": {**row["question"], "question": "(see requirements_handoff)"}}
        else:
            compacted[qid] = row
    return compacted


def _compact_investigation_request(request):
    """Keep investigation summary and questions inline when the full prior report is on disk (#4308)."""
    if not (
        isinstance(request, dict) and request.get("prior_output") and isinstance(request.get("prior_report"), dict)
    ):
        return request
    prior = request["prior_report"]
    compact_prior = {
        "summary": str(prior.get("summary") or "")[:600],
        "open_blocking_questions": prior.get("open_blocking_questions") or [],
        "prior_report_omitted": "see prior_output",
    }
    return {**request, "prior_report": compact_prior}


def _handoff_has_source_refs(state: RunState) -> bool:
    report = (state.get("requirements_handoff") or {}).get("report")
    if not isinstance(report, dict):
        return False
    return any(isinstance(ref, str) and ref.strip() for ref in (report.get("source_refs") or ()))


BRIEF_ACCEPTANCE_CARRY_RULE = prompts.get("fragments/autoplanner/brief-acceptance-carry-rule.md")


RISK_OBSERVATION_REVIEW_RULE = prompts.get("fragments/autoplanner/risk-observation-review-rule.md")


def context(state: RunState, stage, state_path, *, response_schema=None):
    if (message := gate_chat.pending(state)) and message["stage"] == stage:
        return gate_chat.context(state)
    if (
        stage in ("requirements_gather", "finalize_plan")
        and plan_chat.pending(state)
        and state.get("next_stage") == stage
    ):
        return plan_chat.context(state)
    predecessor = None
    if stage in V2_STAGES:
        predecessor = artifacts.verify_predecessor(state, stage, Path(state_path).parent)
    report_recovery = planning_recovery_policy.active(state, stage)
    exchange: dict = copy.deepcopy(state.get("planning", {}))
    current_body = (state.get("goal_contract") or {}).get("body")
    has_contract_ref = False
    for entry in exchange.get("reports", {}).values():
        report = entry.get("report") or {}
        # Current contract is included once. Older full drafts stay retrievable
        # via the artifact path; every concern, response and decision remains in
        # the handoff because later review stages must account for every ID.
        if not report_recovery:
            report.pop("contract", None)
        elif (
            current_body
            and report.get("contract") == current_body
            and util.digest(report["contract"]) == util.digest(current_body)
        ):
            # A tool-free recovery still needs all distinct historical drafts.
            del report["contract"]
            report["contract_ref"] = "#/goal_contract/body"
            has_contract_ref = True
        # Trim verbose fields from older reports to keep the prompt bounded.
        for key in () if report_recovery else ("code_refs", "alternatives", "uncertainties", "summary"):
            if isinstance(report.get(key), list) and len(report[key]) > 5:
                report[key] = report[key][:5]
            elif isinstance(report.get(key), str) and len(report[key]) > 500:
                report[key] = report[key][:500] + "…"
    route = route_for(state, stage)
    packet = {
        "task": state["task"],
        "workspace": state["workspace"],
        "state_file": str(state_path),
        "joint_planning": True,
        **({"spec_first": True} if stage == "requirements_gather" and state["settings"].get("spec_first") else {}),
        "execution_engine": engine_for(state["settings"], route),
        "stage": stage,
        "goal_contract": None if stage == "requirements_gather" else state.get("goal_contract"),
        "requirements_handoff": None if stage == "requirements_gather" else state.get("requirements_handoff"),
        "requirements_history": None
        if stage == "requirements_gather"
        else [
            {
                "output": entry.get("output"),
                "requirements": [
                    {"id": row["id"], "source_quote": row.get("source_quote", "")}
                    for row in (entry.get("report") or {}).get("requirements", [])
                ],
                "conflicts": (entry.get("report") or {}).get("conflicts", []),
            }
            for entry in state.get("requirements_history", [])
            if (entry.get("report") or {}).get("conflicts")
        ],
        "saved_answers": state.get("answers", {}),
        "brief_feedback": state.get("brief_feedback", []),
        "planning": exchange,
        "budget": prompts.get("fragments/autoplanner/context.md").format(review_call_limit(state) or "Unlimited"),
        "execution_budget": planning_time.context(state),
        **(
            {"private_source_exceptions": state["private_source_exceptions"]}
            if state.get("private_source_exceptions")
            else {}
        ),
        "recovery_context": state.get("recovery_context"),
    }
    if inv_guidance := stuck_job.guidance_payload(state, stage):
        packet["investigator_guidance"] = inv_guidance
    if stage == "requirements_gather":
        previous_requirements = ((state.get("requirements_handoff") or {}).get("report") or {}).get("requirements", [])
        if previous_requirements:
            packet["previous_requirements"] = [
                {key: row.get(key) for key in ("id", "text", "source_quote")}
                for row in previous_requirements
                if isinstance(row, dict)
            ]
            packet["requirements_correction_sources"] = requirement_retention.correction_sources(
                state, previous_requirements
            )
    if stage == "review_plan" and (correction_snapshot := failure_correction.snapshot(state)):
        packet["draft_failure_correction_snapshot"] = correction_snapshot
    coordinated = stage_context.coordination_context.context(state)
    if coordinated:
        packet["coordinated_member"] = coordinated
    elif peers := stage_context.changeset_context.context(state):
        packet["changeset_member"] = peers
    if (
        not coordinated
        and stage in ("requirements_gather", "requirements")
        and (catalog := source_catalog.context(state))
    ):
        packet["source_catalog"] = catalog
    interpretations = goals.feedback_interpretation_context(state)
    if interpretations:
        packet["feedback_interpretations"] = interpretations
    if stage in ("requirements_gather", "requirements"):
        try:
            from .. import autocode_project_memory_lifecycle as project_memory
        except ImportError:
            import autocode_project_memory_lifecycle as project_memory
        packet["project_memory"] = project_memory.context(state)
    try:
        from .. import autocode_living_context as living_context
        from .. import autocode_project_notes_lifecycle as project_notes
        from .. import autocode_source_log as source_log
    except ImportError:
        import autocode_living_context as living_context
        import autocode_project_notes_lifecycle as project_notes
        import autocode_source_log as source_log
    if notes := project_notes.for_stage(state, stage):
        packet["project_notes"] = notes  # what earlier runs learned about the repository (#2943)
    source_log.add_linked_context(state, packet, stage)
    if stage != "requirements_gather" and (catalog_evidence := source_catalog.review_evidence(state)):
        packet["catalog_evidence"] = catalog_evidence
    if living := living_context.for_stage(state, packet.get("linked_issues", ())):
        packet["living_context"] = living
    if outer_context := agent_context.for_stage(state, stage):
        packet["outer_agent_context"] = outer_context
    turn = requirement_cues.new_workflow_turn(state)
    if turn:
        packet["task"] = turn["say"]
        packet["previous_turn"] = {key: turn["previous"].get(key) for key in ("task", "workflow", "wrote")}
    if stage in ("review_plan", "finalize_plan", "plan_review", "plan_finalize"):
        packet["brief_declaration_inventory"] = brief_obligations.inventory(state)
        packet["risk_declaration_inventory"] = risk_obligations.inventory(state)
        if isinstance(rev_scope := exchange.get("revision_scope"), dict):
            packet["revision_scope"] = copy.deepcopy(rev_scope)
    uncited = exchange.pop("uncited_sentences", None)  # carried once, as uncited_source_sentences
    if uncited and stage in ("review_plan", "revise_plan", "finalize_plan"):
        packet["uncited_source_sentences"] = uncited
    sentences = source_sentences(state, stage)
    if sentences:
        packet["source_sentences"] = sentences
    if stage in REVIEW_SOURCE_TRACE_STAGES:
        review_sentences = review_source_sentence_rows(state)
        if review_sentences:
            packet["review_source_sentences"] = review_sentences
    if stage in CITATION_STAGES:
        # The model quotes these verbatim in criterion sources (#595); the fake
        # provider reads the same list to build its scripted citations. The full
        # brief stays only here when it already matches an inventory row (#1337).
        inventory = source_inventory(state)
        packet["source_inventory"] = inventory
        packet["task"] = brief_obligations.handoff_task(packet["task"], inventory)
    if predecessor:
        packet["predecessor_artifact"] = predecessor["artifact"]["path"]
        packet["predecessor_delta"] = predecessor["delta"]["path"]
    retained_requirements = requirements_observations.context(
        state,
        stage,
        Path(state_path).parent,
        lambda: stage_context.source_scope.snapshot(Path(state["workspace"]), state),
    )
    if retained_requirements:
        packet["requirements_observations"] = retained_requirements
    recovery_instruction = ""
    grants = [
        grant
        for grant in exchange.get("recovery_review_grants", [])
        if not grant.get("consumed") and grant.get("binding", {}).get("stage") == stage
    ]
    current_source = None
    if stage in ("review_plan", "finalize_plan") and (report_recovery or packet["recovery_context"]):
        current_source = stage_context.source_scope.snapshot(Path(state["workspace"]), state)
        retained = recovery_observations.context(state, stage, Path(state_path).parent, current_source["revision"])
        if retained:
            packet["retained_review_observations"] = retained
    elif stage == "finalize_plan":
        prior_examples = retention.prior_review_examples(
            state, route, lambda: stage_context.source_scope.snapshot(Path(state["workspace"]), state)["revision"]
        )
        if prior_examples:
            packet["prior_review_examples"] = prior_examples
            exchange["reports"]["review_plan"]["report"].pop("summary", None)
    if (
        not report_recovery
        and packet.get("recovery_context")
        and not (packet.get("recovery_context") or {}).get("report_only")
        and any(
            isinstance(r, dict)
            and r.get("stage") == stage
            and not r.get("runner_owned")
            and not r.get("report_only")
            and (r.get("timed_out") or r.get("abandoned") or r.get("rejected") or r.get("exit_code") not in (0, None))
            for r in state.get("stages") or ()
        )
    ):
        try:
            from .. import autocode_stall_recovery as stall_recovery
        except ImportError:
            import autocode_stall_recovery as stall_recovery
        if stall_recovery.carries_executed_work(stage, stage):
            current_source = current_source or stage_context.source_scope.snapshot(Path(state["workspace"]), state)
            if retained_work := stall_recovery.pending(state, stage, current_source["revision"]):
                packet["retained_executed_work"] = retained_work
    if report_recovery:
        try:
            from ..autocode_resolver_runtime import OPERATIONAL_INSTRUCTION
        except ImportError:
            from autocode_resolver_runtime import OPERATIONAL_INSTRUCTION
        packet["resolver_remediation"] = {
            "receipt_id": grants[0]["id"] if grants else None,
            "instruction": OPERATIONAL_INSTRUCTION,
            "report_only": True,
        }
        recovery_instruction = "\n" + OPERATIONAL_INSTRUCTION + "\n"
        if has_contract_ref:
            recovery_instruction += (
                "Resolve contract_ref within this handoff. It points to the identical saved draft.\n"
            )
    rc = packet.get("recovery_context")
    if (
        isinstance(rc, dict)
        and rc.get("kind") == "output_cap_reasoning"
        and isinstance(rc.get("instruction"), str)
        and rc["instruction"].strip()
    ):
        recovery_instruction = "\n" + rc["instruction"].strip() + "\n" + recovery_instruction
    if stage in ("review_plan", "finalize_plan") and (grants or packet["recovery_context"]):
        packet["workspace_inventory"] = workspace_inventory(state["workspace"], state["task"], limit=20)
    if stage == "requirements_gather":
        packet["requirement_coverage_checklist"] = requirement_cues.coverage_checklist(state)
        try:
            from .. import autocode_first_reply_budget as first_reply_budget
        except ImportError:
            import autocode_first_reply_budget as first_reply_budget
        packet["reply_budget"] = first_reply_budget.handoff_spec(
            state, read_only_discussion=discussion_scope.is_read_only_discussion(state)
        )
    if stage == "draft_plan" and (budget_meta := (state.get("requirements_handoff") or {}).get("first_reply_budget")):
        packet["requirements_reply_budget"] = {
            **budget_meta,
            "note": (
                "Requirements finished under its first-reply budget after bounded exploration; "
                "inspect any remaining repository files needed to complete the implementation plan."
            ),
        }
    rows = trace_rows(state, stage)
    if rows:
        packet["requirement_trace_rows"] = rows
    left_out = list(dict.fromkeys(scope_question.effective_exclusions(state)))
    if left_out and stage in TRACE_STAGES:
        # The person kept this run to this repository (#2066): each entry goes in scope_exclusions
        # verbatim. An installed person-authorized exact rewording contributes its corrected text
        # instead of the superseded one (#2467).
        packet["scope_exclusions_required"] = left_out
    earlier = previous_review(state) if stage == "review_plan" else None
    if earlier:
        packet["previous_review"] = earlier
    if state["settings"].get("figma_file"):
        packet["figma_file"] = state["settings"]["figma_file"]
    try:
        from .. import autocode_test_environment as test_environment
    except ImportError:
        import autocode_test_environment as test_environment
    if stage in CITATION_STAGES and (
        project_python := test_environment.resolved_project_python(state, state.get("workspace"))
    ):
        packet["project_test_interpreter"] = project_python
    packet["user_events"] = packet_events.reference_repeats(
        state.get("user_events", []), packet.get("brief_feedback"), packet.get("saved_answers")
    )
    legacy = prompt_layout.is_legacy_layout(state)
    if stage in ("draft_plan", "revise_plan") and not legacy:
        packet["saved_answers"] = _compact_draft_saved_answers(packet.get("saved_answers"))
    try:
        from ..autocode_component_runtime import architecture_contract
    except ImportError:
        from autocode_component_runtime import architecture_contract
    runtime_contract = architecture_contract(state["task"])
    if runtime_contract:
        packet["architecture_runtime_contract"] = runtime_contract
    if state.get("design_constraint"):
        packet["approved_design"] = state["design_constraint"]
    findings = follow_up.review_findings(state)
    if findings:
        packet["review_findings"] = findings
    fallback = compact_planning.fallback_context(state)
    if fallback:  # the Plan Reviewer refused the runner's compact draft: the Planner drafts afresh (#2021)
        packet["compact_draft_fallback"] = fallback
    if stage == "requirements_gather":
        packet["previous_requirements_handoff"] = state.get("requirements_handoff")
        # Requirements names a follow-up's job (#1860) from the earlier turn.
        earlier_turn = workflows.follow_up(state)
        if earlier_turn:
            packet["follow_up"] = earlier_turn
    if stage == "requirements_gather":
        packet["workspace_inventory"] = workspace_inventory(
            state["workspace"], agent_context.inventory_query(state["task"], state)
        )
    elif stage == "draft_plan":
        query = agent_context.inventory_query(state["task"], state)
        if not legacy and _handoff_has_source_refs(state):
            packet["workspace_inventory"] = workspace_inventory(state["workspace"], query, limit=15)
        else:
            packet["workspace_inventory"] = workspace_inventory(state["workspace"], query)
    packet["regression_reference"] = regression_reference.context(state)
    try:
        from .. import autocode_design_manifest as design_manifest
        from .. import autocode_figma as figma
    except ImportError:
        import autocode_design_manifest as design_manifest
        import autocode_figma as figma
    figma_instruction = (
        figma.instructions(state["settings"]) + review_only.instruction(state) + discussion_scope.instruction(state)
    )
    manifest_context = design_manifest.planning_context(state["settings"], role=route_for(state, stage))
    if manifest_context:
        packet["design_manifest"] = manifest_context
        figma_instruction += design_manifest.INSTRUCTION
    author_rules, audit_context, audit_instruction = report_policy.scope_contract_rules(
        retention.model_schema(schema_for(state, stage), state, stage),
        {
            "decision_provenance": goals.DECISION_PROVENANCE,
            "contract_references": goals.CONTRACT_REFERENCES,
            "revision_conflicts": REVISION_CONFLICT_RULE,
            "example_criteria": DESIGN_DELIVERABLES_RULE if test_cases.design_only(state) else EXAMPLE_CRITERIA_RULE,
            "milestone_handoff": s.MILESTONE_POLICY,
        },
        contract=packet["goal_contract"],
    )
    packet.update(audit_context)
    compact_final = stage in retention.FINAL and bool(retention.token(state))
    fresh_draft = (
        stage == "draft_plan"
        and not legacy
        and not packet.get("goal_contract")
        and not (exchange.get("reports") or {}).get("review_plan")
    )
    fresh_bugfix_draft = fresh_draft and (state.get("workflow") or {}).get("kind") == "bugfix"
    planning_policy = (
        ""
        if stage == "requirements_gather"
        else (
            author_rules["decision_provenance"]
            + author_rules["contract_references"]
            + ("" if compact_final or fresh_draft else examples.RULE)
            + author_rules["milestone_handoff"]
            + EVIDENCE_FACTS
            + ("" if stage == "requirements" else "\n" + verification_plan.WORKTREE_GIT_METADATA_RULE)
            + ("" if fresh_bugfix_draft else author_rules["revision_conflicts"])
            + ("" if compact_final or stage in ("review_plan", "plan_review") else CONTRACT_FIELDS_RULE)
        )
    )
    if stage in ("review_plan", "revise_plan", "finalize_plan"):
        planning_policy += _draft_failure_correction_rule(stage, legacy=legacy)
    if stage != "requirements_gather":
        planning_policy += prompts.get("fragments/autoplanner/proof-reference-rule.md")
    if stage in SIMPLE_PLAN_STAGES:
        planning_policy += s.SIMPLICITY + SIMPLE_PLAN_RULE
    progressive_rule = (
        progressive_policy(stage, state)
        if stage
        in (
            "draft_plan",
            "revise_plan",
            "review_plan",
            "finalize_plan",
            "plan",
            "plan_revise",
            "plan_finalize",
        )
        else ""
    )
    if stage != "requirements_gather":
        packet["capture_command"] = capture_command()
    clarification_policy = ("" if stage == "review_plan" else QUESTION_POLICY) + (
        ASSUMPTION_POLICY if stage == "requirements_gather" else ""
    )
    if stage != "requirements_gather":
        packet["deferred_obligations"] = state.get("deferred_obligations", [])
        packet["clarification_episode"] = state.get("clarification_episode")
        clarification_policy += obligation_policy(stage)
    request = state.get("investigation_request")
    if request and request.get("stage") == stage:
        # Correctness must not depend on provider-session memory: the pass gets
        # everything it needs explicitly.
        packet["investigation_request"] = (
            _compact_investigation_request(request) if stage == "draft_plan" and not legacy else request
        )
        clarification_policy += INVESTIGATION_POLICY
    design_rule = APPROVED_DESIGN_RULE if state.get("design_constraint") else ""
    design_rule += REVIEW_FINDINGS_RULE if findings else ""
    design_rule += compact_planning.fallback_rule(state)
    design_rule += project_notes.RULE if packet.get("project_notes") else ""
    design_rule += agent_context.RULE if packet.get("outer_agent_context") else ""
    design_rule += requirements_file.planner_rule(state) if stage != "requirements_gather" else ""
    design_rule += task_authority.instruction(test_cases.current_diagnosis(state))
    if turn:
        design_rule += prompts.get("fragments/autoplanner/context-02.md")
    if stage == "requirements_gather":
        design_rule += SOURCE_REFS_RULE
    if stage in CODE_REFS_STAGES:
        design_rule += CODE_REFS_RULE
    if stage != "requirements_gather":
        design_rule += author_rules["example_criteria"]
        # #498: the Go tests the user named are declared under those names; the runner refuses a prose alias.
        native = native_test_names.requested(state)
        design_rule += native_test_names.rule(native) if native else ""
        if stage in ("review_plan", "finalize_plan", "plan_review", "plan_finalize"):
            design_rule += (
                EXAMPLE_CHECK_RULE
                + acceptance_policy.DISCRIMINATING_REVIEW
                + acceptance_policy.EXTERNAL_CONTRACTS_REVIEW
            )
        if packet.get("prior_review_examples"):
            design_rule += retention.REVIEWED_EXAMPLES_RULE
        design_rule += BRIEF_TRACE_RULE if stage in ("review_plan", "finalize_plan") else ""
        if stage in ("review_plan", "finalize_plan"):
            design_rule += stage_context.coordination_context.proxy_rule(state, OUT_OF_CHECKOUT_PROXY_RULE)
        design_rule += NO_TIMING_RULE
    design_rule += acceptance_policy.COVERAGE
    # One discriminating-criterion policy for every stage that writes or checks acceptance examples.
    design_rule += acceptance_policy.DISCRIMINATING
    # One rule for data whose shape another system defines: asked, never guessed into a plan.
    design_rule += acceptance_policy.EXTERNAL_CONTRACTS
    if stage != "requirements_gather" and not test_cases.design_only(state):
        design_rule += acceptance_policy.DOMAIN
    if rows and stage in TRACE_STAGES:
        design_rule += REQUIREMENT_TRACE_RULE
    # Per-run citation lists go after the static policy so planning prompts share
    # the longest static prefix a provider can cache (#2136).
    citation_rule = ""
    if stage in TRACE_STAGES:
        literals = brief_literals.literals(goals.scan_texts(state))
        citation_rule += brief_literals.rule(literals) if literals else ""
    if stage in CITATION_STAGES:
        records = brief_obligations.sources(state)
        citation_rule += source_trace.rule(records) if records else ""
    if stage != "requirements_gather" and not (
        stage == "draft_plan"
        and not legacy
        and not brief_obligations.inventory(state)
        and not ((state.get("goal_contract") or {}).get("body") or {}).get(brief_obligations.KEY)
    ):
        design_rule += BRIEF_ACCEPTANCE_CARRY_RULE
    if packet.get("source_sentences"):
        design_rule += SENTENCE_ID_RULE
    if packet.get("uncited_source_sentences"):
        design_rule += UNCITED_REVISE_RULE if stage == "revise_plan" else UNCITED_REVIEW_RULE
    if packet.get("brief_declaration_inventory"):
        design_rule += BRIEF_OBSERVATION_REVIEW_RULE
    if packet.get("risk_declaration_inventory"):
        design_rule += RISK_OBSERVATION_REVIEW_RULE
    design_rule += adaptive.prompt_rule(state, stage) + (REREVIEW_RULE if earlier else "")
    memory_rule = (
        prompts.get("fragments/autoplanner/project-memory.md")
        if stage in ("requirements_gather", "requirements")
        else ""
    )
    rejection = failures.recent_rejection(state, stage)
    rejection_rule = ""
    if rejection:
        packet["prior_rejection"] = {
            "attempts": rejection.get("count"),
            "last_error": str(rejection.get("last_error") or "")[:2000],
        }
        rejection_rule = PRIOR_REJECTION_RULE
    retain_rule = ""
    if stage in retention.AUTHORS and retention.token(state):
        if stage != "revise_plan":
            packet["retained_criteria"] = retention.inventory(state)
        packet["retained_contract"] = retention.token(state)
        if stage in retention.FINAL:
            # The reference form takes no per-row references; its criteria delta is in the final rule.
            packet["retained_requirement_trace_available"] = retention.validated_trace(state) is not None
            retention.compact_final_packet(packet)
            retain_rule = retention.final_rule()
        elif stage == "revise_plan":
            retain_rule = retention.revision_reference.rule(response_schema) + retention.delta_rule()
            packet["retained_requirement_trace_available"] = retention.validated_trace(state) is not None
        else:
            effective_schema = (
                response_schema
                if response_schema is not None
                else retention.model_schema(schema_for(state, stage), state, stage)
            )
            if retention.revision_reference.offered(effective_schema):
                retain_rule = retention.revision_reference.rule(effective_schema) + retention.delta_rule(
                    effective_schema
                )
                packet["retained_requirement_trace_available"] = retention.validated_trace(state) is not None
            else:
                retain_rule = retention.RULE + retention.delta_rule()
    progress_rule = (
        prompts.get("fragments/autoplanner/review-progress.md")
        if stage in ("review_plan", "finalize_plan", "plan_review", "plan_finalize")
        else ""
    )
    instruction = PROMPTS[stage]
    if stage == "requirements_gather":
        instruction = requirements_prompt.render(
            instruction, response_schema if response_schema is not None else _requirements_model_schema(state)
        )
    retained_obs_rule = (
        (
            prompts.get("fragments/autoplanner/requirements-round-observations.md")
            if stage == "requirements_gather"
            else prompts.get("fragments/autoplanner/requirements-observation-reuse.md")
        )
        if retained_requirements
        else ""
    )
    full_packet_bytes = len(json.dumps(packet, indent=2).encode("utf-8"))
    state_file = Path(state_path) if state_path is not None else None
    if state_file is not None and (
        state_file.exists() or (state_file.parent.is_dir() and os.access(state_file.parent, os.W_OK))
    ):
        packet, externalized, budgeted_fields = autocode_context.compact_with_metrics(packet, state_path, stage=stage)
    else:
        externalized, budgeted_fields = [], []
    context_tail = prompts.get("fragments/autoplanner/context-03.md")
    if legacy:
        prompt = (
            retained_obs_rule
            + (retention.FINAL_PROMPT if compact_final else instruction)
            + progress_rule
            + prompts.get("fragments/autoplanner/time-budget.md")
            + (prompts.get("fragments/autoplanner/late-repository-scope.md") if stage in planning_scope.STAGES else "")
            + audit_instruction
            + memory_rule
            + JOB_TYPE_POLICY
            + design_rule
            + recovery_instruction
            + rejection_rule
            + figma_instruction
            + planning_policy
            + clarification_policy
            + progressive_rule
            + citation_rule
            + s.COMMON
            + retain_rule
            + context_tail
            + json.dumps(packet, separators=(",", ":"))
        )
    else:
        marker = "CURRENT HANDOFF DATA\n"
        context_prefix = context_tail[: -len(marker)].rstrip("\n") if context_tail.endswith(marker) else context_tail
        static_prefix = (
            (retention.FINAL_PROMPT if compact_final else instruction)
            + progress_rule
            + prompts.get("fragments/autoplanner/time-budget.md")
            + (prompts.get("fragments/autoplanner/late-repository-scope.md") if stage in planning_scope.STAGES else "")
            + audit_instruction
            + memory_rule
            + JOB_TYPE_POLICY
            + design_rule
            + planning_policy
            + clarification_policy
            + progressive_rule
            + retained_obs_rule
            + recovery_instruction
            + rejection_rule
            + figma_instruction
            + citation_rule
            + s.COMMON
            + retain_rule
            + context_prefix
        )
        prompt = prompt_layout.build_stage_prompt(static_prefix, packet, legacy=False)
    return prompt, {
        **prompt_layout.refresh_metrics(prompt),
        "soft_budget_tokens": state["settings"].get("context_soft_tokens", 10000),
        "externalized_fields": externalized,
        "budgeted_fields": budgeted_fields,
        "handoff_bytes_saved": full_packet_bytes - len(json.dumps(packet, separators=(",", ":")).encode("utf-8")),
    }


def _model_report_schema(schema, state: RunState):
    """Protected contract provenance is retained by the runner, never generated by a model."""
    result = copy.deepcopy(schema)
    # assistant_reply only in a chat; job and design_document in every Requirements report (#1860), and
    # clarity with them while an adaptive run's Requirements names the job.
    fields = result.get("properties", {})
    conversational = bool(plan_chat.pending(state) or gate_chat.pending(state))
    dropped = [] if conversational or (state.get("settings") or {}).get("spec_first") else ["assistant_reply"]
    if "job" in fields and not adaptive.requirements_judge_clarity(state):
        dropped.append("clarity")
    for field in dropped:
        fields.pop(field, None)
        if field in result.get("required", []):
            result["required"].remove(field)
    for field in ("contract", "requirements"):
        body = result.get("properties", {}).get(field, {})
        for protected in ("brief_acceptance", "risk_acceptance", "source_trace"):
            body.get("properties", {}).pop(protected, None)
            if protected in body.get("required", []):
                body["required"].remove(protected)
    if not brief_obligations.inventory(state) and not ((state.get("goal_contract") or {}).get("body") or {}).get(
        brief_obligations.KEY
    ):
        # Strict model output schemas require every included property. Unrelated
        # tasks retain their existing report protocol; no empty feature fields.
        for field in ("brief_observations", "brief_observation_changes"):
            result.get("properties", {}).pop(field, None)
            if field in result.get("required", []):
                result["required"].remove(field)
    if not risk_obligations.inventory(state) and not ((state.get("goal_contract") or {}).get("body") or {}).get(
        risk_obligations.KEY
    ):
        for field in ("risk_observations", "risk_observation_changes"):
            result.get("properties", {}).pop(field, None)
            if field in result.get("required", []):
                result["required"].remove(field)
    result = report_policy.conflict_schema(
        result,
        (state.get("requirements_handoff") or {}).get("report"),
        adaptive.feedback_requirements(state),
        state.get("requirements_history", []),
    )
    review_stage = "plan_review" if role_names.planning_flow(state) == "v2" else "review_plan"
    review = (((state.get("planning") or {}).get("reports") or {}).get(review_stage) or {}).get("report")
    return report_policy.concern_schema(result, review)


def _requirements_model_schema(state: RunState):
    stage = "requirements_gather"
    return retention.model_schema(_model_report_schema(schema_for(state, stage), state), state, stage)


def prepare(state: RunState, stage, state_path, schema_dir):
    if progressive.revision_pending(state):
        transition = progressive.view(state)["transition"]
        schema = (
            obj(
                {
                    "summary": S,
                    "progressive_proposal": PROGRESSIVE_PROPOSAL,
                    "initial_task": goals.PLANNING_BODY_SCHEMA["properties"]["initial_task"],
                }
            )
            if transition["phase"] == "detail"
            else obj(
                {
                    "summary": S,
                    "accepted": {"type": "boolean"},
                    "product_changes": {"type": "boolean"},
                    "permission_changes": {"type": "boolean"},
                    "unresolved_product_decisions": {"type": "boolean"},
                }
            )
        )
        packet = {
            "goal_contract": state["goal_contract"],
            "progressive": progressive.context(state),
            "progressive_revision": copy.deepcopy(transition),
            "previous_plan": progressive.view(state)["plan"],
            "stage": stage,
            "task": state["task"],
            "workspace": state["workspace"],
            "current_task": state.get("current_task"),
            "saved_answers": state.get("answers", {}),
        }
        prompt = prompts.get("fragments/autoplanner/prepare.md") + json.dumps(packet, indent=2)
        role = role_for(state, stage)
        return ModelRequest(
            role,
            route_for(state, stage, role),
            prompt,
            {
                **prompt_layout.refresh_metrics(prompt),
                "soft_budget_tokens": state["settings"].get("context_soft_tokens", 10000),
            },
            schema,
            False,
        )
    if stage not in STAGES + V2_STAGES:
        raise ValueError(f"Autoplanner cannot run {stage}")
    joint = is_planning(state, stage)
    state["phase"] = "PLANNING" if joint else "DISCOVERING"
    schema = _requirements_model_schema(state) if joint and stage == "requirements_gather" else None
    try:
        if joint and stage == "requirements_gather":
            prompt, metrics = context(state, stage, state_path, response_schema=schema)
        else:
            prompt, metrics = (
                context(state, stage, state_path) if joint else stage_context.context_packet(state, stage, state_path)
            )
    except ValueError as error:
        if stage in V2_STAGES:
            raise s.Paused("PAUSED_INVALID_PREDECESSOR", str(error)) from error
        raise
    if not joint:
        prompt = BRIEF_ACCEPTANCE_CARRY_RULE + prompt
        metrics = prompt_layout.refresh_metrics(prompt, metrics)
    role = role_for(state, stage)
    if schema is None:
        schema = (
            schema_for(state, stage)
            if joint
            else design_plan.report_schema(goals.DISCOVERY_SCHEMA, (state.get("settings") or {}).get("design_manifest"))
        )
        schema = retention.model_schema(_model_report_schema(schema, state), state, stage)
    return ModelRequest(
        role,
        route_for(state, stage, role),
        prompt,
        metrics,
        schema,
        False,
    )


def schema_for(state: RunState, stage):
    """The report schema for a planning stage in this run (adaptive runs extend two of them)."""
    if (message := gate_chat.pending(state)) and message["stage"] == stage:
        return gate_chat.schema(state)
    if (
        stage in ("requirements_gather", "finalize_plan")
        and plan_chat.pending(state)
        and state.get("next_stage") == stage
    ):
        return plan_chat.message_context.schema(plan_chat.SCHEMA, plan_chat.pending(state))
    schema = design_plan.report_schema(
        adaptive.report_schema(state, stage, SCHEMAS[stage], goals.PLANNING_BODY_SCHEMA),
        (state.get("settings") or {}).get("design_manifest"),
    )
    if stage == "requirements_gather" and (scope := review_only.evidence.scope(state)):
        schema = copy.deepcopy(schema)
        kind = {"type": "string", "enum": ["claim", "example", "tool", "deferred", "context"]}
        schema["properties"]["review_inventory"] = obj(
            {
                "subjects": obj({key: kind for key in scope["subjects"]}),
                "measurements": SS,
                "examples": SS,
                "deferred": SS,
                "consumers": {**SS, "minItems": 1},
            }
        )
        schema["required"].append("review_inventory")
    if "contract" in schema["properties"] and review_only.evidence.required_cases(state):
        schema = copy.deepcopy(schema)
        schema["properties"]["contract"] = review_only.evidence.body_schema(schema["properties"]["contract"])
    return schema


def proxy_concerns(state: RunState, value):
    """One blocking concern per covered user-visible requirement a stand-in criterion discharges (#2068),
    appended to the review report before it is stored, so the person sees the question the plan cannot
    answer from this repository."""
    trace = retention.validated_trace(state)
    if not trace:
        return
    handoff = (state.get("requirements_handoff") or {}).get("report") or {}
    body = (state.get("goal_contract") or {}).get("body") or {}
    existing = {str(row.get("id") or "") for row in value.setdefault("concerns", [])}
    # A proxy concern is raised once per requirement (#2068): the person's confirmation is the mechanical
    # exit, so a later round of the same contract is not re-blocked. The prompt rule still covers what
    # this check can no longer ask.
    raised = state["planning"].setdefault("proxy_concerns_raised", [])
    existing |= set(raised)
    for gap in trace_coverage.proxy_gaps(handoff.get("requirements") or [], trace, body):
        cid = "proxy-" + str(gap["requirement_id"])
        if cid in existing:
            continue
        proven = "; ".join(gap["criteria"]) or "no criterion cited"
        said = f"{proven} (the cited criteria)" if gap["criteria"] else proven
        seen = "`" + str(gap["literal"]) + "`"
        value["concerns"].append(
            {
                "id": cid,
                "concern": (
                    f"This proves {said}, the user sees {seen} (the literal), "
                    f"{seen} is rendered by code outside this checkout; confirm {proven} changes {seen}, "
                    "or ask the person"
                ),
                "evidence_refs": [str(gap["requirement_id"]), *gap["criteria"]],
                "requested_change": (
                    f"Trace {gap['requirement_id']} to a criterion that proves what the user sees for {seen}, "
                    "or mark it proxied with a proxy_reason and ask the person, as a blocking decision question, "
                    "whether the cited criteria change it"
                ),
                "acceptance_test": (
                    f"A covered criterion for {gap['requirement_id']} names {seen} in its own text, "
                    "or the row is proxied and a saved user answer or an open decision question settles it"
                ),
                "blocking": True,
            }
        )
        existing.add(cid)
        raised.append(cid)


def validate_concerns(concerns) -> None:
    """Validate Plan Reviewer concern structure and check commands across v2 and v3 reviews."""
    ids = [concern["id"] for concern in concerns]
    if len(ids) != len(set(ids)) or any(not item.strip() for item in ids):
        raise ValueError("Concern IDs must be nonempty and unique")
    if any(
        not concern[key].strip() for concern in concerns for key in ("concern", "requested_change", "acceptance_test")
    ):
        raise ValueError("Each concern needs a concrete change and acceptance test")
    verification_plan.refuse_new_plan(
        [(f"Concern {concern['id']}'s acceptance_test", concern["acceptance_test"]) for concern in concerns]
    )


def after_challenge(state: RunState, value, record):
    """Where the first review leads. In an adaptive run, a review with no blocking concern approves
    the Planner's draft as the final plan (autocode_adaptive_planning); otherwise the Planner revises."""
    failure_correction.receipts(state, value)
    compact = compact_planning.reviewing(state)
    if not adaptive.enabled(state):
        if compact:  # the runner's draft has no Planner to revise it: the full path plans afresh (#2021)
            compact_planning.fall_back(state, "the run does not plan adaptively")
            return
        state["next_stage"] = "revise_plan"
        return
    planning, contract = state["planning"], cast(dict, state["goal_contract"])
    if "adaptive" not in planning:
        planning["adaptive"] = {**adaptive.plan_size(contract["body"]), "approved_at": None, "challenges": 0}
        if planning.get("review_call_limit_origin") != "user_explicit":
            cur = review_call_limit(state)
            if (planning.get("revision_scope") or {}).get("mode") == "targeted":
                if cur > 0 and not planning.get("review_depth_reduced"):
                    planning["review_call_limit"] = min(cur, 2)
            else:
                planning["review_call_limit"] = adaptive.review_limit(planning["adaptive"]["size"], cur)
        planning["adaptive"]["review_limit"] = review_call_limit(state)
    planning["adaptive"]["challenges"] += 1
    if (
        adaptive.blocking(value["concerns"])
        or not adaptive.approvable(contract["body"])
        or progressive.view(state).get("candidate")
    ):
        if compact:
            # The compact draft is not revised: a blocking concern returns the run to the full path, where
            # the Planner drafts with this review in its packet (autocode_compact_planning.fall_back, #2021).
            blocking = adaptive.blocking(value["concerns"])
            compact_planning.fall_back(
                state,
                "the Plan Reviewer raised blocking concerns " + ", ".join(c["id"] for c in blocking)
                if blocking
                else "the Plan Reviewer's review could not approve the draft as written",
            )
            return
        # A progressive delegation is authorized by an accepted revision and final
        # independent review. A challenge cannot supply that approval evidence.
        state["next_stage"] = "revise_plan"
        escalate_planner(state, value)
        return
    try:
        from .. import autocode_goal_lifecycle as lifecycle
    except ImportError:
        import autocode_goal_lifecycle as lifecycle
    # The same path a final review takes: install the approved body and queue the user's approval.
    # The same path a final review takes: install the approved body and queue the user's approval. A refused
    # install is rolled back to the saved state, so no half-installed draft survives it.
    saved = copy.deepcopy(state)
    try:
        body = brief_obligations.reviewed_body(
            state,
            contract["body"],
            value.get("brief_observations") or [],
            record,
            changes=value.get("brief_observation_changes") or [],
            trace=value.get("source_trace"),
        )
        body = risk_obligations.reviewed_body(
            state,
            body,
            value.get("risk_observations") or [],
            record,
            changes=value.get("risk_observation_changes") or [],
        )
        verification_plan.refuse_worktree_git_inventory(body)
        lifecycle.install_draft(state, body, origin="adaptive_review_approval", record=record, defer_approval=True)
    except brief_acceptance.ObservationProposalError:
        # The Reviewer owns these proposals. Let the ordinary bounded report-repair path correct them;
        # sending this to the Planner repeats work without giving it authority to fix the review.
        raise
    except ValueError as error:
        # The draft cannot go to the user as it stands, for example a brief sentence no criterion
        # cites. The Planner owns the contract: rejecting this review sent it to report repair,
        # which cannot change the contract, and the run paused with no plan (#1630). Revise
        # instead, as every first review leads to outside adaptive planning.
        cast(dict, state).clear()
        state.update(saved)
        state["planning"]["adaptive"]["approval_refused"] = str(error)
        if compact:
            compact_planning.fall_back(state, f"the reviewed compact draft was refused: {error}")
            return
        state["next_stage"] = "revise_plan"
        return
    if not ((state.get("status") == "RUNNING" and state.get("next_stage") == "revise_plan") or goals.approved(state)):
        return
    planning = state["planning"]
    planning["adaptive"].update(
        approved_at=f"review_plan#{planning['adaptive']['challenges']}", final_stage="review_plan"
    )
    if goals.approved(state):
        for prev, skipped_stage in (("review_plan", "revise_plan"), ("revise_plan", "finalize_plan")):
            dec = stage_gate.enter(state, skipped_stage)
            if dec.kind == "skip":
                stage_gate.record_skip(
                    state, stage=skipped_stage, after=prev, reason=dec.reason or "", covered_by=dec.covered_by
                )
    else:
        stage_gate.drain(
            state,
            after="review_plan",
            record=record,
            queue_approval=lambda current, rec: lifecycle.queue_goal_approval(
                current, rec, origin="adaptive_review_approval"
            ),
        )
    planning["final_token"] = goals.token(state["goal_contract"])


def escalate_planner(state: RunState, value):
    """A draft the Plan Reviewer blocks moves the Planner once to a stronger model for revise_plan
    (autocode_planner_escalation). Only blocking concerns count: a draft sent back because it could not
    be approved as written, or because a progressive delegation needs a revision, is not the reviewer's verdict."""
    challenges = state["planning"]["adaptive"]["challenges"]
    blocking = adaptive.blocking(value["concerns"])
    if challenges < planner_escalation.CHALLENGE or not blocking:
        return None
    ids = ", ".join(str(concern["id"]) for concern in blocking)
    return planner_escalation.escalate(
        state,
        detail=f"Plan Reviewer challenge {challenges} blocks the plan: {ids}",
        struggle_id=f"planning:{len(state.get('planning_history') or [])}",
    )


def requirements_checks(state: RunState, stage, value, check_code_refs, record=None):
    """Requirements' own acceptance checks, before its handoff: the ambiguity audit holds to its refs, and
    every citation names a file Requirements read (code_citations). Synthetic ``apply_planning`` unit helpers
    that pass only ``{"output": ...}`` with no provider events keep the file-existence check."""
    if stage != "requirements_gather":
        return check_code_refs
    if problems := review_only.evidence.inventory_problems(value):
        raise ValueError("; ".join(problems))
    # A mechanical ref-kind mislabel (a specified_in_source dimension whose refs are all code the
    # stage read) is corrected deterministically before the gate, so it costs no repair or person
    # pause (#3975); the receipt is kept as the stage's evidence. A semantic fault still reaches validate.
    relabels = ambiguity_audit.correct(state, value)
    if relabels and record is not None:
        record["audit_relabels"] = relabels
    ambiguity_audit.validate(state, value)
    if not code_citations.stage_evidenced(state, stage, record):
        return check_code_refs
    return functools.partial(check_code_refs, stage=stage)


def accept_handoff(state: RunState, stage, value, record, check_code_refs, accept_requirements, queue):
    """Run Requirements' audit and read-authenticated citation checks, scope deferral and handoff acceptance
    with ``record`` visible to ``code_citations`` before ``save_record`` appends the attempt to ``stages``."""
    with code_citations.applying(record):
        # The report as the model wrote it: the checks below normalize it (quotes, scope) while they run.
        snapshot = copy.deepcopy(value) if stage == "requirements_gather" else None
        try:
            checked_refs = requirements_checks(state, stage, value, check_code_refs, record)
            value, deferred = planning_scope.prepare_handoff(
                state,
                stage,
                value,
                record,
                investigation_stages=INVESTIGATION_STAGES,
                check_code_refs=checked_refs,
            )
            if deferred:
                return value, True
            if stage == "requirements_gather":
                accept_requirements(state, value, record, check_code_refs=checked_refs, queue=queue)
                return value, True
            return value, False
        except ValueError as error:
            # Only a plain rejection gains the report's other faults: ExecutionEvidenceRequired keeps its type
            # and message, so the stage reruns with its tools instead of starting a report-only repair.
            extra = [] if snapshot is None or type(error) is not ValueError else other_faults(state, record, snapshot)
            extra = [fault for fault in dict.fromkeys(extra) if fault not in str(error)]
            if not extra:
                raise
            raise ValueError("; ".join([str(error), *extra])) from error


def other_faults(state: RunState, record, report) -> list[str]:
    """Every decidable fault of a rejected Requirements report (autocode_requirements_faults), so one rejection
    names them all instead of one per repair round (#3866). Citations are held to what the stage read when it
    read files, as its source_refs check is. Adds nothing for a triage answer, which is checked as one, or when
    the list cannot be computed: the original rejection then stands alone, exactly as before."""
    stage = "requirements_gather"
    try:
        if requirements_triage.due(state) and requirements_triage.is_answer(report):
            return []
        cite = None
        if code_citations.stage_evidenced(state, stage, record) and code_citations.read_paths(state, stage):

            def cite(ref, field):
                return code_citations.verify_citation(state, stage, ref, field=field)

        return requirements_faults.faults(
            report,
            requirements_faults.context(state),
            cite=cite,
            catalog_ok=lambda ref: bool(source_catalog.evidence(state, ref)),
        )
    except Exception:
        return []


def rerun_requirements(state: RunState, value):
    """Whether the Planner sent feedback on the shown plan back to Requirements instead of revising the plan
    (adaptive planning). Its draft is discarded and the Requirements stage, which reads every saved feedback,
    runs next; the pipeline then continues in full, as it would without adaptive planning."""
    reason = adaptive.requirements_rerun(state, value)
    if reason:
        revision_scope.mark_requirements_rerun(state)
        state.update(
            {
                "status": "RUNNING",
                "phase": "DISCOVERING",
                "next_stage": "requirements_gather",
                "discovery_summary": "Planner: " + reason,
            }
        )
    return bool(reason)


def after_revise(state: RunState):
    """After a revision: the final review, or in an adaptive run another first-style review while budget allows."""
    if not adaptive.enabled(state) or progressive.view(state).get("candidate"):
        return "finalize_plan"
    planning = state["planning"]
    return adaptive.after_revise(
        review_call_limit(state), planning["plan_review_calls"], (planning.get("adaptive") or {}).get("challenges", 0)
    )
