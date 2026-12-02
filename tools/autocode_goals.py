"""Versioned goals and user events for the extracted runner (no provider calls)."""

from __future__ import annotations

try:
    from . import autocode_assumption_ledger as assumption_ledger
    from . import autocode_plan_chat as plan_chat
    from . import autocode_prompts as prompts
    from . import autocode_roles as roles
    from . import autocode_run_messages as run_messages
    from .autocode_role_schema import STRING, STRINGS, obj
    from .autocode_role_schema import USER_REQUEST as USER_REQUEST
    from .autocode_role_schema import role_schema as role_schema
except ImportError:
    import autocode_assumption_ledger as assumption_ledger
    import autocode_plan_chat as plan_chat
    import autocode_prompts as prompts
    import autocode_roles as roles
    import autocode_run_messages as run_messages
    from autocode_role_schema import STRING, STRINGS, obj
    from autocode_role_schema import USER_REQUEST as USER_REQUEST
    from autocode_role_schema import role_schema as role_schema

import copy
import json
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

# The contract: schemas, tokens, validation and invalidation. The steps that act on it (install,
# present, approve, assign, ask the user) are in autocode_goal_lifecycle, which imports this module,
# never the other way round.
try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_answer_options as answer_options
    from . import autocode_brief_literals as brief_literals
    from . import autocode_changeset_barrier as changeset_barrier
    from . import autocode_component_plan as component_plan
    from . import autocode_finding_cause as finding_cause
    from . import autocode_human_review_artifact as human_review_artifact
    from . import autocode_human_review_flow as human_review_flow
    from . import autocode_operational_change as operational_change
    from . import autocode_planning_feedback as planning_feedback
    from . import autocode_requirement_quotes as requirement_quotes
    from . import autocode_requirement_retention as requirement_retention
    from . import autocode_requirements_review as requirements_review
    from . import autocode_run_status as run_status
    from . import autocode_scope_question as scope_question
    from . import autocode_source_log as source_log
    from . import autocode_util as s
    from . import autocode_workflows as workflows
    from .autocode_contract_revision import PLANNER_ORIGINS as PLANNER_ORIGINS
    from .autocode_contract_revision import feedback_interpretation_context as feedback_interpretation_context
    from .autocode_contract_revision import protected_contract_snapshot as protected_contract_snapshot
    from .autocode_contract_revision import revision_guard as revision_guard
    from .autocode_contract_revision import saved_user_basis as _saved_user_basis
    from .autocode_git_delivery_policy import SCHEMA as GIT_DELIVERY
    from .autocode_requirement_coverage import missing_sentences
    from .autocode_requirement_coverage import requirement_coverage_text as requirement_coverage_text
    from .autocode_requirement_cues import coverage_checklist, earlier_job_handoff, scan_texts, source_texts
    from .autocode_trace_coverage import coverage_errors, recorded_conflict_sets, unrecorded_conflict_error
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_answer_options as answer_options
    import autocode_brief_literals as brief_literals
    import autocode_changeset_barrier as changeset_barrier
    import autocode_component_plan as component_plan
    import autocode_finding_cause as finding_cause
    import autocode_human_review_artifact as human_review_artifact
    import autocode_human_review_flow as human_review_flow
    import autocode_operational_change as operational_change
    import autocode_planning_feedback as planning_feedback
    import autocode_requirement_quotes as requirement_quotes
    import autocode_requirement_retention as requirement_retention
    import autocode_requirements_review as requirements_review
    import autocode_run_status as run_status
    import autocode_scope_question as scope_question
    import autocode_source_log as source_log
    import autocode_util as s
    import autocode_workflows as workflows  # noqa: F401 - goal compatibility API
    from autocode_contract_revision import PLANNER_ORIGINS as PLANNER_ORIGINS
    from autocode_contract_revision import feedback_interpretation_context as feedback_interpretation_context
    from autocode_contract_revision import protected_contract_snapshot as protected_contract_snapshot
    from autocode_contract_revision import revision_guard as revision_guard
    from autocode_contract_revision import saved_user_basis as _saved_user_basis
    from autocode_git_delivery_policy import SCHEMA as GIT_DELIVERY
    from autocode_requirement_coverage import missing_sentences
    from autocode_requirement_coverage import requirement_coverage_text as requirement_coverage_text
    from autocode_requirement_cues import coverage_checklist, earlier_job_handoff, scan_texts, source_texts
    from autocode_trace_coverage import coverage_errors, recorded_conflict_sets, unrecorded_conflict_error

# The state keys under which a Resolver proposal waits for the user and the request shown to them.
# autocode_resolver_human owns those records and re-exports these as PRIVATE and PUBLIC; they are
# defined here so invalidating a contract can clear them without importing that module.
RESOLVER_PROPOSAL_KEY: Final = "resolver_human_proposal"
RESOLVER_REQUEST_KEY: Final = "resolver_human_request"


QUESTION = obj({"id": STRING, "question": STRING, "why": STRING, "options": STRINGS, "proposed_default": STRING})
# Optional classification of an unknown; absent reports (and any question the
# runner itself generates, e.g. permission/blocker checkpoints) are read as
# kind="decision", category="requested_outcome", delegable=False. These three
# fields are never in QUESTION["required"], so older saved reports validate
# unchanged. A "discoverable" question must never reach the user (see
# AutoPlanner's requirements-clarification investigation pass); it is either
# resolved from the workspace, reclassified to "decision", or turned into an
# access blocker.
# The categories and who may infer each are the assumption ledger's (autocode_assumption_ledger).
ASSUMPTION_CATEGORIES = assumption_ledger.ASSUMPTION_CATEGORIES
NON_INFERABLE_CATEGORIES = assumption_ledger.NON_INFERABLE_CATEGORIES
# "plan_defect": the plan contradicts itself or a criterion cannot run; the Planner corrects it (#3818, plan_defects).
QUESTION["properties"]["kind"] = {"type": "string", "enum": ["discoverable", "inferable", "decision", "plan_defect"]}
QUESTION["properties"]["category"] = {"type": "string", "enum": list(ASSUMPTION_CATEGORIES)}
QUESTION["properties"]["delegable"] = {"type": "boolean"}
# Optional evidence for a technical question's default: a workspace citation the stage read. Only a
# default it verifies is settled by AutoCode (autocode_technical_questions); otherwise the person decides.
QUESTION["properties"]["convention_ref"] = STRING
DECISION = obj(
    {
        "text": STRING,
        "basis": {
            "type": "string",
            "enum": ["original_request", "user_answer", "user_feedback", "agent_proposed", "delegated"],
        },
        "answer_id": STRING,
    }
)
CRITERION = obj({"id": STRING, "criterion": STRING, "verification_method": STRING, "human_review": {"type": "boolean"}})
DELTA_CONCERN = obj(
    {
        "id": STRING,
        "concern": STRING,
        "evidence_refs": STRINGS,
        "requested_change": STRING,
        "acceptance_test": STRING,
        "blocking": {"type": "boolean"},
    }
)
DELTA_RESPONSE = obj(
    {"concern_id": STRING, "response": STRING, "evidence_refs": STRINGS, "change": STRING, "acceptance_test": STRING}
)
DELTA_DECISION = obj(
    {
        "concern_id": STRING,
        "decision": STRING,
        "rationale": STRING,
        "acceptance_test": STRING,
        "resolved": {"type": "boolean"},
    }
)
GRAPH_NODE_DIFF = obj({"id": STRING, "change": STRING})
GRAPH_EDGE_DIFF = obj({"from": STRING, "to": STRING, "change": STRING})
BODY_SCHEMA = obj(
    {
        "intended_outcome": STRING,
        "intended_user": STRING,
        "deliverables": STRINGS,
        "required_behaviors": STRINGS,
        "important_failure_cases": STRINGS,
        "scope_exclusions": STRINGS,
        "constraints": STRINGS,
        "permission_boundaries": STRINGS,
        "accepted_assumptions": {"type": "array", "items": DECISION},
        "delegated_decisions": {"type": "array", "items": DECISION},
        "acceptance_criteria": {"type": "array", "items": CRITERION},
        "open_blocking_questions": {"type": "array", "maxItems": 5, "items": QUESTION},
    }
)
# Keep existing, sealed v3 briefs readable without silently changing their contract.
LEGACY_BODY_SCHEMA = copy.deepcopy(BODY_SCHEMA)
# Optional per-criterion verbatim source trace (#595; autocode_source_trace). Kept out of LEGACY_BODY_SCHEMA.
CRITERION["properties"]["sources"] = {"type": "array", "items": obj({"source_id": STRING, "quote": STRING})}
# Optional: what happens today, which the criterion replaces (#2133; autocode_current_behavior). Not in LEGACY_BODY_SCHEMA.
CRITERION["properties"]["current_behavior"] = STRING
CRITERION["properties"]["supersedes"] = {"type": "array", "items": obj({"file": STRING, "test": STRING})}  # 2748
# Optional: what a Planner's own (agent_proposed) assumption is about and the code it rests on (#3603). A
# behavior or protected one must be a question instead; a technical one needs a citation the Planner read.
DECISION["properties"]["category"] = {"type": "string", "enum": list(ASSUMPTION_CATEGORIES)}
DECISION["properties"]["convention_ref"] = STRING
REQUIREMENTS_BODY_SCHEMA = copy.deepcopy(BODY_SCHEMA)
MILESTONE = obj({"id": STRING, "objective": STRING, "acceptance_criteria": STRINGS})
MILESTONE["properties"]["depends_on"] = STRINGS
MILESTONE["properties"]["affected_paths"] = STRINGS
BRIEF_FIELDS = {
    "end_to_end_flow": STRINGS,
    "technical_approach": STRINGS,
    "milestones": {"type": "array", "items": MILESTONE},
}
BODY_SCHEMA["properties"].update(BRIEF_FIELDS)
BODY_SCHEMA["required"] += list(BRIEF_FIELDS)
INITIAL_TASK = obj(
    {
        "objective": STRING,
        "affected_paths": STRINGS,
        "kind": {"type": "string", "enum": ["implement", "validate", "none"]},
        "milestone_id": STRING,
        "requirements": STRINGS,
        "acceptance_criteria": STRINGS,
        "validation_plan": STRINGS,
    }
)
PLANNING_BODY_SCHEMA = copy.deepcopy(BODY_SCHEMA)
PLANNING_BODY_SCHEMA["properties"]["initial_task"] = INITIAL_TASK
PLANNING_BODY_SCHEMA["required"].append("initial_task")
DELTA_SCHEMA = obj(
    {
        "schema_version": {"type": "integer", "enum": [1]},
        "stage": STRING,
        "input_path": STRING,
        "input_sha256": STRING,
        "changed_paths": STRINGS,
        "answers_consumed": STRINGS,
        "feedback_consumed": STRINGS,
        "concerns": {"type": "array", "items": DELTA_CONCERN},
        "responses": {"type": "array", "items": DELTA_RESPONSE},
        "decisions": {"type": "array", "items": DELTA_DECISION},
        "graph_node_diffs": {"type": "array", "items": GRAPH_NODE_DIFF},
        "graph_edge_diffs": {"type": "array", "items": GRAPH_EDGE_DIFF},
    }
)
# Optional job type. "bugfix" makes the runner prove the fix with a regression test
# (it must fail on the base revision and pass on the fix) before completion. It is
# part of the hashed body, so changing it requires approving the brief again. Old
# bodies without it are "build".
TASK_KINDS = ("build", "bugfix")
TASK_KIND = {"type": "string", "enum": list(TASK_KINDS)}
for _schema in (LEGACY_BODY_SCHEMA, REQUIREMENTS_BODY_SCHEMA, BODY_SCHEMA, PLANNING_BODY_SCHEMA):
    _schema["properties"]["task_kind"] = TASK_KIND
    # Runner-owned provenance is checked by the brief obligation policy, not the model schema.
    _schema["properties"]["brief_acceptance"] = {"type": "object"}
    _schema["properties"]["risk_acceptance"] = {"type": "object"}
for _schema in (REQUIREMENTS_BODY_SCHEMA, BODY_SCHEMA, PLANNING_BODY_SCHEMA):
    _schema["properties"]["source_trace"] = {"type": "object"}
for _schema in (BODY_SCHEMA, PLANNING_BODY_SCHEMA):
    _schema["properties"]["git_delivery"] = GIT_DELIVERY
DISCOVERY_SCHEMA = obj({"contract": BODY_SCHEMA, "summary": STRING})
JOB_TYPE_POLICY = prompts.get("fragments/goals/job-type-policy.md")


try:
    from .autocode_contract_identity import approved, token
    from .autocode_contract_identity import sealed as sealed
except ImportError:
    from autocode_contract_identity import approved, token
    from autocode_contract_identity import sealed as sealed


def validate_requirements_body(state: RunState, body):
    """Validate the nontechnical v2 handoff without creating a goal contract."""
    s.validate_schema(body, REQUIREMENTS_BODY_SCHEMA)
    questions = body["open_blocking_questions"]
    criteria = body["acceptance_criteria"]
    for rows in (questions, criteria):
        ids = [row["id"] for row in rows]
        if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", item) for item in ids):
            raise ValueError("Question and criterion IDs must be nonempty and unique")
    if not criteria or any(not row["criterion"].strip() or not row["verification_method"].strip() for row in criteria):
        raise ValueError("Each required criterion needs a stable ID, behavior and verification method")
    for question in questions:
        if not question["question"].strip() or not question["why"].strip():
            raise ValueError("A blocking question needs its decision and consequence")
        if question["id"] in state.get("answers", {}):
            raise ValueError(f"Question {question['id']} already answered; use the saved answer")
    for row in body["accepted_assumptions"] + body["delegated_decisions"]:
        if row["basis"] in ("user_answer", "delegated"):
            answer = state.get("answers", {}).get(row["answer_id"])
            if not answer or (row["basis"] == "delegated" and answer.get("kind") != "delegated"):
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
    for key in ("intended_outcome", "intended_user", "deliverables", "required_behaviors", "permission_boundaries"):
        if not body[key] or (isinstance(body[key], str) and not body[key].strip()):
            raise ValueError(f"Requirements are missing {key}")


def _cites_saved_user_event(state: RunState, evidence):
    """Accept a saved event ID alone or as a whole token in an explanation."""
    ids = {key for key in state.get("answers", {}) if _saved_user_basis(state, "user_answer", key)}
    ids.update(
        event.get("id")
        for event in state.get("brief_feedback", [])
        if _saved_user_basis(state, "user_feedback", event.get("id"))
    )
    known = any(re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", evidence) for key in ids)
    # A valid citation must not mask a fabricated feedback ID alongside it.
    event_tokens = re.findall(r"(?<![\w-])(?:feedback|intervention)-[\w-]+", evidence)
    return known and all(key in ids for key in event_tokens)


_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def check_delegable(questions):
    """The protected-category rule is enforced on model output, not just in the
    prompt: a cost, quota, permission, side-effect or requested-outcome choice,
    or an unclassified one, is never offered as delegable."""
    for question in questions:
        category = question.get("category", "requested_outcome")
        if question.get("delegable") and category in NON_INFERABLE_CATEGORIES:
            raise ValueError(
                f"Question {question['id']} ({category}) cannot be delegable; it is the user's own decision"
            )


normalize_assumption = assumption_ledger.normalize


def validate_assumptions(rows, known_requirement_ids, *, verify=None, cites_person=lambda ref: False):
    """Check a report's proposed_assumptions; the ledger decides who confirms each (#3603).

    A protected choice is never an assumption, whatever ``kind`` the model gave it: it must be an
    open decision question. Every structured assumption needs a rationale. An engineering convention
    (``technical``) must cite a ``convention_ref`` verified against workspace code the stage read
    (``verify``, bound to ``autocode_code_citations.verify_citation``, which accepts an empty
    greenfield workspace with nothing to read), unless it cites a saved person event. User-visible
    behavior (``behavior``, ``other``) is never silently inferred from code: ``unconfirmed`` keeps
    it for the person's confirmation unless confirmed by id or citing a saved person event."""
    if not isinstance(rows, list):
        raise ValueError("proposed_assumptions must be an array")
    normalized = [normalize_assumption(row) for row in rows]
    structured = [row for row in normalized if not row["legacy"]]
    seen_ids = set()
    for row in structured:
        if not row["text"].strip():
            raise ValueError("Each structured assumption needs text")
        if not row["id"] or not _ID_RE.fullmatch(row["id"]):
            raise ValueError("Each structured assumption needs a stable id")
        if row["id"] in seen_ids:
            raise ValueError(f"Duplicate assumption id {row['id']}")
        seen_ids.add(row["id"])
        if row["category"] not in ASSUMPTION_CATEGORIES:
            raise ValueError(f"Assumption {row['id']} has an invalid category")
        if not set(row["supports"]) <= known_requirement_ids:
            raise ValueError(f"Assumption {row['id']} supports an unknown requirement id")
    for row in structured:
        if row["category"] in NON_INFERABLE_CATEGORIES:
            raise ValueError(
                f"Assumption {row['id']} in category {row['category']} cannot be inferable or assumed "
                "under any kind; it must be an open decision question"
            )
        ref = row["convention_ref"].strip()
        if row["category"] in assumption_ledger.CONVENTION_CATEGORIES:
            if not (ref and cites_person(ref)):
                if verify is not None:
                    failure = verify(ref)
                    if failure is not None:
                        raise ValueError(
                            f"Assumption {row['id']} needs a convention_ref verified against read workspace code: "
                            + failure
                        )
                elif not ref:
                    raise ValueError(f"Assumption {row['id']} needs a convention_ref as evidence for the inference")
        elif row["kind"] in ("inferable", "discoverable") and not ref:
            raise ValueError(f"Assumption {row['id']} needs a convention_ref as evidence for the inference")
        if not row["rationale"].strip():
            raise ValueError(f"Assumption {row['id']} needs a rationale for the inference")
    return normalized


def check_requirement_handoff(state: RunState, report):
    sources = source_texts(state)
    requirements = report.get("requirements", [])
    if not isinstance(requirements, list):
        raise ValueError("requirements must be an array")
    previous_handoff = (state.get("requirements_handoff") or {}).get("report") or {}
    previous_requirements = [] if earlier_job_handoff(state, report) else previous_handoff.get("requirements") or []
    previous_by_id = {row["id"]: row for row in previous_requirements}
    ignored_requirements = report.get("ignored_requirements", [])
    replacements = {
        row.get("requirement_id")
        for row in (ignored_requirements if isinstance(ignored_requirements, list) else [])
        if isinstance(row, dict)
    }
    seen, quotes, quote_by_id, unsupported = set(), [], {}, []
    for row in requirements:
        if not isinstance(row, dict) or not str(row.get("id", "")).strip() or not str(row.get("text", "")).strip():
            raise ValueError("Each requirement needs an id, text and source_quote")
        if row["id"] in seen:
            raise ValueError(f"Duplicate requirement id {row['id']}")
        seen.add(row["id"])
        quote = requirement_quotes.ground_cited(row.get("source_quote", ""), sources, state)
        if quote is None:
            unsupported.append(row)
            continue
        quote = requirement_retention.retained_quote(
            row, quote, previous_by_id.get(row["id"]), sources, replacement=row["id"] in replacements
        )
        row["source_quote"] = quote  # the source's own text, even where the report copied the checklist's
        quotes.append(quote)
        quote_by_id[row["id"]] = quote
    if unsupported:
        inherited = bool(state.get("current_task") or state.get("goal_contract"))
        raise ValueError(requirement_quotes.unsupported(unsupported, sources, inherited=inherited))
    ignored = report.get("ignored_statements", [])
    if not isinstance(ignored, list):
        raise ValueError("ignored_statements must be an array")
    missing = missing_sentences(coverage_checklist(state), quotes, ignored)
    if missing:
        raise ValueError(
            "Requirement-like sentences were neither quoted nor explicitly ignored: "
            + json.dumps(missing, ensure_ascii=False)
        )
    questions = {q["id"] for q in report.get("open_questions", [])}
    for reframe in report.get("proposed_reframes", []):
        if reframe["requirement_id"] not in seen or not reframe["proposal"].strip():
            raise ValueError("A proposed reframe must name an existing requirement and a replacement proposal")
        if reframe["question_id"] not in questions and reframe["question_id"] not in state.get("answers", {}):
            raise ValueError("A proposed reframe needs an explicit user acceptance question")
    validate_assumptions(
        report.get("proposed_assumptions", []),
        seen,
        verify=assumption_ledger.verifier(state, "requirements_gather"),
        cites_person=assumption_ledger.cites_person(state),
    )
    check_delegable(report.get("open_questions", []))
    requirement_retention.check(
        previous_requirements,
        report,
        quote_by_id,
        lambda basis, event_id: _saved_user_basis(state, basis, event_id),
        requirement_retention.correction_sources(state, previous_requirements),
    )


def check_requirement_trace(state: RunState, report, contract, *, coverage=True):
    if coverage:
        brief_literals.check(scan_texts(state), contract)
        # the plan lists what the person left out of this run (#2066); the report's own
        # declared corrections count here because this check runs before they install (#2467)
        scope_question.check(state, contract, changes=report.get("contract_changes") or [])
    handoff = (state.get("requirements_handoff") or {}).get("report") or {}
    requirements = (handoff.get("requirements") or []) + adaptive.feedback_requirements(state)
    if not requirements:
        return
    trace = report.get("requirement_trace")
    if not isinstance(trace, list):
        raise ValueError("Planner report needs requirement_trace")
    by_id = {}
    for row in trace:
        if not isinstance(row, dict) or row.get("disposition") not in ("covered", "proxied", "excluded", "superseded"):
            raise ValueError("requirement_trace entries need requirement_id, disposition and evidence")
        rid = row.get("requirement_id")
        if rid in by_id or rid not in {r["id"] for r in requirements}:
            raise ValueError(
                "requirement_trace must hold each of these exactly once: " + ", ".join(r["id"] for r in requirements)
            )
        by_id[rid] = row
    missing = [row["id"] for row in requirements if row["id"] not in by_id]
    if missing:
        raise ValueError("Planner dropped requirements with no trace: " + ", ".join(missing))
    errors = coverage_errors(
        requirements,
        by_id,
        contract,
        covered=coverage,
        cites_user_event=lambda evidence: _cites_saved_user_event(state, evidence),
    )
    if errors:
        raise ValueError("; ".join(errors))
    conflicts = handoff.get("conflicts") or []
    conflict_sets = recorded_conflict_sets(conflicts, requirements, state.get("requirements_history", []))
    resolved = set()
    resolutions = report.get("conflict_resolutions", [])
    if not isinstance(resolutions, list):
        raise ValueError("conflict_resolutions must be an array")
    for resolution in resolutions:
        if not isinstance(resolution, dict):
            raise ValueError("Each conflict resolution needs requirement IDs and a saved user basis")
        ids = resolution.get("requirement_ids")
        if not isinstance(ids, list) or not ids or any(not isinstance(rid, str) for rid in ids):
            raise ValueError("Conflict resolution needs nonempty requirement_ids")
        key = frozenset(ids)
        if len(key) != len(ids) or key not in conflict_sets or not key.issubset(by_id):
            raise ValueError(unrecorded_conflict_error(ids, conflict_sets))
        if key in resolved:
            raise ValueError("Duplicate requirement conflict resolution")
        basis, answer_id = resolution.get("basis"), resolution.get("answer_id")
        if not _saved_user_basis(state, basis, answer_id):
            raise ValueError("Resolving a requirement conflict needs a saved user answer or feedback event")
        event = (
            state["answers"][answer_id]
            if basis == "user_answer"
            else next(row for row in state["brief_feedback"] if row.get("id") == answer_id)
        )
        source = event.get("text", "") if isinstance(event, dict) else ""
        quote = str(resolution.get("source_quote", "")).strip()
        if not quote or quote not in source:
            raise ValueError("Conflict resolution source_quote is not in the cited saved user event")
        if not str(resolution.get("resolution", "")).strip():
            raise ValueError("Conflict resolution needs an explanation of how the saved event settles it")
        resolved.add(key)
    open_questions = contract.get("open_blocking_questions") or []
    for conflict in conflicts:
        ids = conflict.get("requirement_ids") or []
        # A correction replaces the old side, not both sides of a contradiction.
        # For larger conflict sets stay conservative until at most one remains.
        settled = frozenset(ids) in resolved or (
            bool(ids)
            and all(rid in by_id for rid in ids)
            and sum(by_id[rid]["disposition"] != "superseded" for rid in ids) <= 1
            and any(by_id[rid]["disposition"] == "superseded" for rid in ids)
        )
        if not settled and not open_questions:
            raise ValueError(
                "Unresolved requirement conflict must be a blocking question: " + conflict.get("description", "")
            )
    for reframe in handoff.get("proposed_reframes", []):
        qid = reframe["question_id"]
        if qid not in state.get("answers", {}) and qid not in {q["id"] for q in open_questions}:
            raise ValueError("Unaccepted requirement reframe must remain a blocking question: " + qid)


def invalidate(state: RunState, reason):
    state.pop("permission_reuse_context", None)
    state.pop(RESOLVER_PROPOSAL_KEY, None)
    state.pop(RESOLVER_REQUEST_KEY, None)
    if state.get("validation"):
        state.setdefault("validation_archive", []).append({"reason": reason, "validation": state.pop("validation")})
    if state.get("human_reviews"):
        state.setdefault("human_review_archive", []).append(state.pop("human_reviews"))
    state["human_reviews"] = {}
    state.pop("displayed_goal", None)
    state.pop("displayed_handoff", None)
    state.pop("displayed_review", None)
    final = state.pop("planning_final", None)
    if final:
        state.setdefault("planning_final_archive", []).append(
            {
                "reason": reason,
                "invalidated_at": s.now(),
                "final_token": final["final_token"],
                "outputs": {key: copy.deepcopy(final[key]) for key in ("artifact", "delta", "graph")},
            }
        )


def plan_preview(state: RunState):
    """Rule E9 (issue #62): what the run knows, what it would assume, and what only
    the user can decide, at a planning clarification stop. Counts only; no score.
    Bound to the displayed contract revision and the requirements handoff hash.
    Runner-generated permission, blocker and review stops carry a user_request
    and get no preview."""
    contract = state.get("goal_contract")
    questions = state.get("pending_questions") or []
    if not contract or state.get("status") != "WAITING_FOR_USER" or not questions or state.get("user_request"):
        return []
    handoff_entry = state.get("requirements_handoff") or {}
    handoff = handoff_entry.get("report") or {}
    rejected = {ob.get("assumption_id") for ob in state.get("deferred_obligations", [])}
    lines = [
        "",
        f"PLAN PREVIEW for {token(contract)} (requirements handoff {handoff_ref(state)})",
        "Answering nothing leaves execution blocked. Nothing here approves the plan.",
    ]

    lines += ["", "Known from you:"]
    lines += [
        f'  [{row["id"]}] {row["text"]} (you said: "{row["source_quote"]}")' for row in handoff.get("requirements", [])
    ] or ["  (no quoted requirements recorded)"]

    lines += ["", "Known from the codebase:"]
    refs = [ref for ref in handoff.get("source_refs", []) if ref != "task"]
    if refs:
        lines.append("  Files read: " + ", ".join(refs))
    lines += [
        f"  [{row['question_id']}] {row['resolution']} (source: {', '.join(row['source_refs'])})"
        for row in state.get("machine_resolutions", [])
    ]
    if lines[-1] == "Known from the codebase:":
        lines.append("  (nothing cited from the workspace)")

    structured, legacy = [], []
    for row in (normalize_assumption(raw) for raw in handoff.get("proposed_assumptions", [])):
        if row["legacy"]:
            legacy.append(row)
        elif row["id"] not in rejected:
            structured.append(row)
    planner = []
    for row in contract["body"].get("accepted_assumptions", []):
        if row.get("basis") == "agent_proposed" and row["text"] not in planner:
            planner.append(row["text"])
    lines += ["", "Assumptions I would make:"]
    lines += [
        f"  [{row['id']}] {row['text']} ({row['category']}; evidence: {row['convention_ref'] or 'none'})"
        for row in structured
    ]
    lines += [f"  Unstructured, from an older run: {row['text']}" for row in legacy]
    lines += [f"  Planner: {text}" for text in planner]
    if not (structured or legacy or planner):
        lines.append("  (none)")

    lines += ["", "Decisions only you can make:"]
    for question in questions:
        lines += [f"  [{question['id']}] {question['question']}", f"    Why: {question['why']}"]
        lines += ["    Option: " + option for option in question.get("options", [])]
        if question.get("proposed_default"):
            lines.append(
                "    Proposed default: "
                + question["proposed_default"]
                + ("" if question.get("delegable") else " (not delegable)")
            )

    obligations = open_obligations(state)
    criteria = contract["body"].get("acceptance_criteria", [])
    lines += [
        "",
        "Readiness:",
        f"  Blocking decisions: {len(questions)}",
        f"  Assumptions relied on: {len(structured) + len(legacy) + len(planner)}",
        f"  Acceptance tests in requirements: {len(handoff.get('acceptance_tests', []))}",
        f"  Acceptance criteria in the contract: {len(criteria)}"
        f" ({sum(bool(row.get('human_review')) for row in criteria)} need your review)",
        f"  Open obligations: {sum(ob['kind'] == 'human_decision' for ob in obligations)} for your decision, "
        f"{sum(ob['kind'] == 'remediation' for ob in obligations)} awaiting remediation",
    ]
    lines += [
        "",
        "Next: --answer QUESTION_ID=TEXT, --edit-goal body.json, or with "
        f"--review-token '{token(contract)}': --delegate-all or --reject-assumption ASSUMPTION_ID",
    ]
    return lines


def task_kind(state: RunState):
    return workflows.effective_task_kind(state, ((state.get("goal_contract") or {}).get("body") or {}).get("task_kind"))


def handoff_ref(state: RunState):
    """Short, stable reference to the current requirements handoff report."""
    report = (state.get("requirements_handoff") or {}).get("report")
    return s.digest(report)[:12] if report else "none"


def check_displayed(state: RunState, selected):
    """An action the user takes on a preview must name the revision they saw.
    Rejects a stale token, and a requirements handoff refreshed since display."""
    contract = state.get("goal_contract")
    if (
        not contract
        or not selected
        or selected != token(contract)
        or state.get("displayed_goal") != selected
        or state.get("displayed_handoff") != handoff_ref(state)
    ):
        raise ValueError(
            "Act only on the current displayed revision; show the goal again and pass its token with --review-token"
        )


def check_displayed_handoff(state: RunState, selected):
    """Question actions bind to the displayed requirements handoff revision.

    Delegation and assumption rejection never grant approval, so they do not
    require the resolver-published goal display; they still refuse a stale
    token or a handoff refreshed since it was displayed."""
    if requirements_review.check_pre_contract_handoff(state, selected):
        return
    contract = state.get("goal_contract")
    if (
        not contract
        or not selected
        or selected != token(contract)
        or state.get("displayed_handoff") != handoff_ref(state)
    ):
        raise ValueError(
            "Act only on the current displayed revision; show the goal again and pass its token with --review-token"
        )


def initial_decision(body):
    spec = body["initial_task"]
    return {
        "status": "CONTINUE",
        "next_objective": spec["objective"],
        "affected_paths": spec["affected_paths"],
        "next_task": {k: v for k, v in spec.items() if k not in ("objective", "affected_paths")},
    }


def feedback(state: RunState, text, *, interpret=True, semantic_hold=False, requested_hold=False):
    """A free-form brief correction is input to the Plan Reviewer, never authorization to build.

    ``semantic_hold`` is the shared pause-authority predicate for an answered semantic blocker
    (autocode_pause_authority.answered_blocker_decision), passed by the action layer because this
    module importing the authority would join an import cycle; it admits the correction the
    checkpoint catalog alone does not know (#2434). ``requested_hold`` similarly
    admits a clean requested checkpoint, whose pause remains until explicit resume.
    """
    if state.get("status") == "PAUSED_COMPONENT_PLAN":
        need = component_plan.recovery(
            state.get("task", ""), (state.get("settings") or {}).get("regression", {}).get("test_root")
        )
        if need.get("new_run_required"):
            raise ValueError(need["recovery_hint"])
    if (
        not (
            semantic_hold
            or requested_hold
            or planning_feedback.admitted(state)
            or run_messages.correction_admitted(state, text)
        )
        or not text.strip()
    ):
        raise ValueError("Brief feedback needs nonempty text at a conversation checkpoint")
    if cast(dict, state.get("user_request", {})).get("kind") == "human_review":
        raise ValueError("Record the artifact review with --approve-review or --reject-review, not brief feedback")
    if interpret and plan_chat.begin(state, text):
        return
    requested_status = state.get("status") if requested_hold else None
    run_messages.archive_completion(state)
    contract = state.get("goal_contract")
    event = {
        "kind": "brief_feedback",
        "id": "feedback-" + uuid.uuid4().hex[:12],
        "actor": "user_cli",
        "at": s.now(),
        "text": text.strip(),
        "contract_token": token(contract) if contract else state.get("requirements_artifact_token", ""),
        "starts_episode": True,
        **adaptive.feedback_marker(state),
    }
    source_log.save_feedback(state, event)
    start_clarification_episode(state, event["id"])
    # A new user clarification restarts requirements discovery (in an adaptive run, feedback on a shown
    # plan restarts at the Planner instead). The old report-only repair is bound to the preceding
    # task/contract sources and must remain as evidence rather than consuming this episode's allowance.
    pending = state.pop("pending_report_repair", None)
    if pending:
        state.setdefault("report_repair_archive", []).append(
            {"reason": "superseded_by_user_feedback", "feedback_id": event["id"], "repair": copy.deepcopy(pending)}
        )
    if contract:
        contract.update(approval_status="draft", approval_event=None)
        invalidate(state, "Brief feedback requires a refreshed draft and explicit approval")
    elif cast(dict, state.get(RESOLVER_PROPOSAL_KEY) or {}).get("scope") == "clarification":
        # Before any contract, Requirements' understanding can still be an unpublished clarification
        # proposal: a message typed while Requirements ran is taken at that boundary (#3259). This
        # correction restarts discovery, so that question about the old brief is superseded. Kept, the
        # write path rejected it and held the run at RESOLVER_PENDING, showing the old understanding
        # with a continue the core refused.
        state.pop(RESOLVER_PROPOSAL_KEY, None)
    state.update(
        {
            "status": "RUNNING",
            "phase": "DISCOVERING",
            "next_stage": adaptive.feedback_start_stage(state, event),
            "pending_questions": [],
        }
    )
    if requested_status:
        run_status.pause(state, requested_status, adaptive.feedback_pause_reason(event))


def apply_intervention_feedback(state: RunState, receipt, applied_receipt):
    """Save queued feedback; exact reviewed-plan corrections retain the stable requirements."""
    contract = state.get("goal_contract")
    # Queue delivery must not turn feedback on the same reviewed plan into a new
    # Requirements episode. Stale receipts and execution-time input keep the full
    # pipeline; the existing adaptive policy admits only reviewed-plan checkpoints.
    marker = (
        adaptive.feedback_marker(state) if contract and receipt.get("observed_goal_token") == token(contract) else {}
    )
    event = {
        "kind": "brief_feedback",
        "id": "intervention-" + receipt["id"],
        "actor": "user_intervention",
        "at": applied_receipt["applied_at"],
        "text": receipt["text"],
        "contract_token": receipt.get("observed_goal_token"),
        "receipt_id": receipt["id"],
        "retained_work": {
            "current_task": copy.deepcopy(state.get("current_task")),
            "stages": len(state.get("stages", [])),
        },
        "starts_episode": True,
        **marker,
    }
    source_log.save_feedback(state, event)
    start_clarification_episode(state, event["id"])
    if state.get("status") == "TASK_COMPLETE":
        state.setdefault("completion_archive", []).append(
            {
                "completed_at": state.pop("completed_at", None),
                "decision": state.pop("final_decision", None),
                "reason": "Queued feedback arrived before later execution",
            }
        )
        state.pop("completion_actor", None)
    if contract:
        contract.update(approval_status="draft", approval_event=None)
    invalidate(state, "Queued feedback requires Plan Reviewer review, refreshed approval and validation")
    run_status.pause(
        state,
        "PAUSED_INTERVENTION",
        adaptive.feedback_pause_reason(event),
        next_stage=adaptive.feedback_start_stage(state, event),
        pending_questions=[],
    )


def answer(state: RunState, question_id, text, *, delegated=False, source=None, round=None):
    if (state.get("user_request") or {}).get("kind") == "blocker" or (state.get(RESOLVER_REQUEST_KEY) or {}).get(
        "scope"
    ) in ("blocker", "operational_exhaustion"):
        raise ValueError(
            "Operational questions require the exact AutoResolver response path, not a requirements answer"
        )
    matches = [q for q in state.get("pending_questions", []) if q["id"] == question_id]
    # Three different mistakes got one sentence; name the open ids so the person need not look back (#2313).
    open_ids = ", ".join(q["id"] for q in state.get("pending_questions", []) if q["id"] not in state.get("answers", {}))
    if question_id in state.get("answers", {}):
        raise ValueError(f"{question_id} is already answered; open: {open_ids or 'none'}")
    if len(matches) != 1:
        raise ValueError(f"No open question {question_id}; open: {open_ids or 'none'}")
    if not text.strip():
        raise ValueError(f"{question_id} needs text: --answer {question_id}=TEXT")
    q = matches[0]
    scope_question.check_answer(state, q)
    text = text if delegated else answer_options.state_offered(state, q, text)
    if delegated and not q["proposed_default"].strip():
        raise ValueError("This question has no proposed default to delegate")
    if delegated and any(ob["id"] == question_id for ob in open_obligations(state)):
        raise ValueError(f"{question_id} asks about a rejected assumption and cannot be delegated; answer it yourself")
    contract = state.get("goal_contract")
    event = {
        "kind": "delegated" if delegated else "answer",
        "actor": "user_cli",
        "at": s.now(),
        "question_id": question_id,
        "question": q,
        "text": q["proposed_default"] if delegated else text,
        "contract_token": token(contract) if contract else state.get("requirements_artifact_token", ""),
    }
    if len(pending := state.get("pending_questions", ())) > 1:
        event["questions"] = copy.deepcopy(pending)
    event.update({"source": source, "round": round} if source else {})  # --skip-requirements (#1731)
    if not delegated:
        # New user intent; delegation only accepts an already-proposed default.
        event["starts_episode"] = True
    state.setdefault("user_events", []).append(event)
    source_log.save_answer(state, question_id, event)
    if not delegated:
        start_clarification_episode(state, "answer:" + question_id)
        # An obligation returned to the user is asked under its own id; only the
        # user's own answer discharges it, never a delegated default.
        resolve_obligation(state, question_id, "answer:" + question_id)
    state["pending_questions"] = [row for row in state["pending_questions"] if row["id"] != question_id]
    body = cast(dict, state.get("goal_contract", {})).get("body", {})
    if "open_blocking_questions" in body:
        body["open_blocking_questions"] = [
            row for row in body["open_blocking_questions"] if row.get("id") != question_id
        ]
    if not state["pending_questions"]:
        cast(dict, state).update(
            status="RUNNING",
            phase="DISCOVERING",
            next_stage="requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
        )
        state["discovery_summary"] = ""
    # Answers are inputs to a new draft, never goal approvals.
    if contract:
        contract.update(approval_status="draft", approval_event=None)
        # Re-seal the contract after body changes so approve() can accept it.
        contract["hash"] = s.digest({k: contract[k] for k in ("task_id", "revision", "body")})
        invalidate(state, "A new user answer requires a reviewed draft")


def start_clarification_episode(state: RunState, started_by):
    """Begin a new runner-owned clarification episode. Only a saved user event
    that changes intent calls this (a non-delegated answer, brief feedback, an
    applied intervention, or an edited goal). Model output never does, so
    regenerated question IDs or reworded handoffs cannot replenish the one
    investigation pass. A pending investigation from the old episode is moot."""
    state["clarification_episode"] = {
        "id": "episode-" + uuid.uuid4().hex[:12],
        "started_by": started_by,
        "started_at": s.now(),
        "investigation_used": False,
        "used_at": None,
        "used_stage": None,
    }
    state.pop("investigation_request", None)
    # A remediation proposed under the old intent must be proposed again, and
    # reviewed again, under the new one; its old hash can no longer discharge it.
    for ob in open_obligations(state):
        if ob.get("remediation"):
            ob.setdefault("superseded_remediations", []).append(
                {"record": ob["remediation"], "hash": ob.get("remediation_hash"), "by": started_by}
            )
            ob.update(remediation=None, remediation_hash=None, status="open")
    return state["clarification_episode"]


def clarification_episode(state: RunState):
    """The current episode, created on first use. Legacy runs have none."""
    return state.get("clarification_episode") or start_clarification_episode(state, "initial_task")


def open_obligations(state: RunState, kind=None):
    """Unresolved deferred obligations; legacy runs have none."""
    return [
        ob
        for ob in state.get("deferred_obligations", [])
        if ob.get("status") != "resolved" and (kind is None or ob.get("kind") == kind)
    ]


def resolve_obligation(state: RunState, obligation_id, resolved_by):
    for ob in open_obligations(state):
        if ob["id"] == obligation_id:
            ob.update(status="resolved", resolved_by=resolved_by, resolved_at=s.now())
            return ob
    return None


def delegable(state: RunState) -> list:
    """Pending questions a default may answer: delegable, with a default, inferable category, no rejected assumption."""
    obligations = {ob["id"] for ob in open_obligations(state)}
    ok = lambda q: q.get("delegable", False) and q.get("category", "requested_outcome") not in NON_INFERABLE_CATEGORIES
    return [q for q in state.get("pending_questions", []) if q.get("proposed_default", "").strip() and ok(q)
            and q["id"] not in obligations]  # fmt: skip


def delegate_all(state: RunState, selected):
    """Bulk-delegate every currently pending question to its proposed default.
    Conservative by construction: a question with no default, or not explicitly
    marked delegable=True, blocks the whole call rather than being silently
    skipped or silently delegated. Never grants approval; inherits answer()'s
    approval invalidation for each question it delegates."""
    check_displayed_handoff(state, selected)
    pending = state.get("pending_questions", [])
    if not pending:
        raise ValueError("No pending questions to delegate")
    blocked = [q["id"] for q in pending if q not in delegable(state)]
    if blocked:
        raise ValueError(
            "These questions cannot be bulk-delegated (no proposed default, not marked delegable, "
            "a protected or unclassified category, or a rejected assumption): " + ", ".join(blocked)
        )
    for q in list(pending):
        answer(state, q["id"], "accept default", delegated=True)


def reject_assumption(state: RunState, assumption_id, selected):
    """Record that the user rejects a specific structured assumption from the
    current requirements handoff. This never removes or rewords any entry in
    requirements[]: check_requirement_handoff and check_requirement_trace are
    responsible for making sure a requirement the rejected assumption supported
    stays covered, or is dropped only through its own saved user-backed omission.
    Never grants approval; invalidates any existing approval like answer() does."""
    if state["status"] not in ("AWAITING_GOAL_APPROVAL", "WAITING_FOR_USER", "PAUSED_PLANNING_BUDGET"):
        raise ValueError("Rejecting an assumption needs an open conversation checkpoint")
    check_displayed_handoff(state, selected)
    handoff = requirements_review.active_handoff_report(state)
    rows = {
        row["id"]: row
        for row in (normalize_assumption(raw) for raw in handoff.get("proposed_assumptions", []))
        if not row["legacy"] and row["id"]
    }
    row = rows.get(assumption_id)
    if not row:
        raise ValueError(
            "Unknown or legacy assumption id; only a structured assumption from the "
            "current requirements handoff can be rejected"
        )
    if any(
        ob.get("assumption_id") == assumption_id and ob.get("status") != "resolved"
        for ob in state.get("deferred_obligations", [])
    ):
        raise ValueError(f"Assumption {assumption_id} already has an open rejection")
    category = row["category"] if row["category"] in ASSUMPTION_CATEGORIES else "requested_outcome"
    kind = "human_decision" if category in assumption_ledger.PERSON_CATEGORIES else "remediation"
    contract = (state.get("goal_contract") or {}) if requirements_review.current_turn_has_contract(state) else {}
    event = {
        "kind": "reject_assumption",
        "id": "reject-" + uuid.uuid4().hex[:12],
        "actor": "user_cli",
        "at": s.now(),
        "assumption_id": assumption_id,
        "category": category,
        "text": row["text"],
        "contract_token": token(contract) if contract else selected,
    }
    state.setdefault("user_events", []).append(event)
    obligation = {
        "id": "obligation-" + uuid.uuid4().hex[:12],
        "kind": kind,
        "assumption_id": assumption_id,
        "category": category,
        "text": row["text"],
        "supports": list(row["supports"]),
        "contract_revision": contract.get("revision"),
        "created_at": event["at"],
        "status": "open",
        "remediation": None,
        "remediation_hash": None,
        "resolved_by": None,
        "reject_event_id": event["id"],
    }
    state.setdefault("deferred_obligations", []).append(obligation)
    if contract:
        contract.update(approval_status="draft", approval_event=None)
    invalidate(state, "An assumption rejection requires a refreshed draft and explicit approval")
    first_stage = requirements_review.reject_stage(state)
    state.update({"status": "RUNNING", "phase": "DISCOVERING", "next_stage": first_stage, "pending_questions": []})
    return obligation


def is_operational_response(request):
    """True when a pending decision can be answered without revising the
    approved goal: a scoped permission ask, or a blocker whose own
    proposed_delta explicitly states no goal/scope/criterion/product change
    (for example, more execution time or tool/spending budget to finish
    already-approved verification). Both the CLI and interactive chat must
    use this single check so an operational-only answer never takes a
    different route depending on which surface it was given through."""
    request = request or {}
    if request.get("kind") == "permission":
        return True
    if request.get("kind") != "blocker":
        return False
    proposed_delta = str(request.get("proposed_delta", ""))
    return proposed_delta.startswith(
        (
            "No goal, scope, criterion, or behavior change.",
            "No contract, product, acceptance-criterion, implementation-scope, filesystem, provider or spending change.",
        )
    )


def resolve_permission(state: RunState, question_id, text):
    """Record a scoped permission response without revising an approved goal."""
    request = state.get("user_request", {})
    # A blocked execution checkpoint can ask for a scoped retry while keeping
    # the approved goal intact. Only the explicit no-scope-change form uses
    # this path; substantive blocker answers still require a refreshed draft.
    if not is_operational_response(request) or not approved(state):
        raise ValueError("A permission response requires the current approved goal contract")
    matches = [q for q in state.get("pending_questions", []) if q["id"] == question_id]
    if len(matches) != 1 or question_id in state.get("answers", {}) or not text.strip():
        raise ValueError("Permission response must address one unresolved question with nonempty text")
    q = matches[0]
    answer_options.offered(q, text, allow_custom=False)
    event = operational_change.answer_event(state, request, q, text, token(state["goal_contract"]), s.now())
    state.setdefault("user_events", []).append(event)
    finding_cause.resolve_answer(state, request, q, state.get(RESOLVER_REQUEST_KEY), event)
    state.setdefault("answers", {})[question_id] = event
    state["pending_questions"] = [row for row in state["pending_questions"] if row["id"] != question_id]
    state.pop("user_request", None)
    state.pop("permission_reuse_context", None)
    if not state["pending_questions"]:
        state.update({"status": "RUNNING", "phase": "READY_TO_EXECUTE"})


def execution_guard(state: RunState, value=None):
    changeset_barrier.execution_guard(state)
    scope_question.execution_guard(state)
    if not approved(state):
        raise s.Paused("PAUSED_GOAL_UNAPPROVED", "Current goal revision has no valid explicit approval")
    contract = cast(dict, state["goal_contract"])
    try:
        component_plan.validate(
            state.get("task", ""),
            (state.get("settings") or {}).get("regression", {}).get("test_root"),
            contract["body"],
        )
    except ValueError as error:
        raise s.Paused("PAUSED_COMPONENT_PLAN", str(error)) from error
    if value is not None and (
        value.get("contract_revision") != contract["revision"] or value.get("contract_hash") != contract["hash"]
    ):
        raise s.Paused("PAUSED_STALE_GOAL", "Role result belongs to another goal revision")
    if (
        value is not None
        and state.get("current_task")
        and value.get("task_id") != cast(dict, state["current_task"])["id"]
    ):
        raise s.Paused("PAUSED_STALE_TASK", "Role result belongs to another implementation task")


def record_decision(state: RunState, decision):
    saved = {
        "at": s.now(),
        "iteration": state["iteration"],
        "report": copy.deepcopy(decision),
        "next_stage": state["next_stage"],
        "current_task": copy.deepcopy(state.get("current_task")),
    }
    state["last_decision"] = saved
    state.setdefault("decisions", []).append(saved)


def milestone_status(state: RunState, current):
    contract = cast(dict, state.get("goal_contract", {}))
    validation = cast(dict, state.get("validation", {}))
    evidence = validation.get("evidence_hashes", {})
    fresh = (
        validation.get("source_revision") == current["revision"]
        and validation.get("contract_hash") == contract.get("hash")
        and evidence
        and all(Path(p).is_file() and s.file_hash(p) == h for p, h in evidence.items())
    )
    results = {row["id"]: row for row in validation.get("criterion_results", [])} if fresh else {}
    progress = []
    for milestone in contract.get("body", {}).get("milestones", []):
        rows = [results.get(cid, {}) for cid in milestone["acceptance_criteria"]]
        status = "NOT_VERIFIED"
        if any(row.get("status") == "FAIL" for row in rows):
            status = "FAIL"
        elif rows and all(row.get("status") == "PASS" and row.get("evidence_refs") for row in rows):
            status = "PASS"
        progress.append(
            {
                **milestone,
                "status": status,
                "validated_source_revision": validation.get("source_revision") if fresh else None,
            }
        )
    return progress


def render_completion(state: RunState):
    contract = cast(dict, state["goal_contract"])
    validation = cast(dict, state["validation"])
    results = {row["id"]: row for row in validation["criterion_results"]}
    lines = [
        f"COMPLETE — build brief r{contract['revision']}",
        "Validated workspace: " + state["workspace"],
        "Source revision: " + validation["source_revision"],
        "",
        "Acceptance evidence:",
    ]
    for criterion in contract["body"]["acceptance_criteria"]:
        lines += [
            f"  PASS [{criterion['id']}] {criterion['criterion']}",
            "    " + ", ".join(results[criterion["id"]]["evidence_refs"]),
        ]
    flow = validation.get("end_to_end_result")
    if flow:
        status = flow["status"] if flow["status"] == "PASS" else "completed by your review"
        lines += ["", f"End-to-end flow: {status} — {flow['summary']}", "  " + ", ".join(flow["evidence_refs"])]
    lines += ["", "Validation report: " + validation["output"]]
    for limitation in state["final_decision"].get("agreed_limitations", []):
        lines.append("Agreed limitation: " + limitation)
    nonblocking = [
        row
        for row in state.get("findings_ledger") or []
        if isinstance(row, dict) and row.get("status") == "open" and row.get("blocking") is False
    ]
    if nonblocking:
        lines += ["", "Unresolved non-blocking findings:"]
        for row in nonblocking:
            lines.append(f"  [{row.get('id')}] {row.get('severity')}: {row.get('finding')}")
            if row.get("evidence"):
                lines.append("    Evidence: " + str(row["evidence"]))
    return "\n".join(lines)


review_token = human_review_artifact.token


def missing_human_reviews(state: RunState):
    current = review_token(state)
    return [
        c["id"]
        for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"]
        if c["human_review"] and not review_binding_valid(state, c["id"], current)
    ]


def legacy_review_acceptance(state: RunState, criterion, answer_id):
    """Return an authenticated older answer that explicitly accepted a review criterion."""
    answer = state.get("answers", {}).get(answer_id)
    if not isinstance(answer, dict) or answer not in state.get("user_events", []):
        return None
    question = answer.get("question") or {}
    if not isinstance(question, dict):
        return None
    options = question.get("options") or []
    if (
        answer.get("kind") != "permission_answer"
        or answer.get("actor") != "user_cli"
        or answer.get("question_id") != answer_id
        or question.get("id") != answer_id
        or answer.get("contract_token") != token(state["goal_contract"])
        or not isinstance(answer.get("at"), str)
        or not isinstance(options, list)
        or len(options) != 2
        or not isinstance(options[0], str)
        or not options[0].startswith(f"Accept {criterion}:")
        or not isinstance(options[1], str)
        or not options[1].startswith(f"Reject {criterion}:")
        or not isinstance(answer.get("text"), str)
        or not answer["text"].startswith(f"Accept {criterion}.")
    ):
        return None
    return answer


def preserved_review_answers(state: RunState, criterion, original):
    """Find later authenticated instructions carrying the old acceptance forward."""
    result = {}
    for answer_id, answer in state.get("answers", {}).items():
        if (
            not isinstance(answer, dict)
            or answer not in state.get("user_events", [])
            or answer.get("kind") != "permission_answer"
            or answer.get("actor") != "user_cli"
            or answer.get("contract_token") != token(state["goal_contract"])
            or not isinstance(answer.get("at"), str)
            or answer["at"] <= original["at"]
        ):
            continue
        response = answer.get("text")
        if not isinstance(response, str):
            continue
        if (
            f"existing {criterion} acceptance" in response
            and "do not request another human visual approval" in response.lower()
        ):
            result[answer_id] = answer
    return result


def review_binding_valid(state: RunState, criterion, current):
    if not current:
        return False
    binding = state.get("human_reviews", {}).get(criterion)
    if (
        not isinstance(binding, dict)
        or binding.get("token") != current
        or binding.get("criterion") != criterion
        or binding not in state.get("user_events", [])
    ):
        return False
    if binding.get("kind") == "human_review":
        return binding.get("actor") == "user_cli"
    if binding.get("kind") != "review_reconciliation" or binding.get("actor") != "runner":
        return False
    original = legacy_review_acceptance(state, criterion, binding.get("answer_id"))
    if not original or binding.get("answer_hash") != s.digest(original):
        return False
    preserved = preserved_review_answers(state, criterion, original)
    receipts = binding.get("preservation_hashes") or {}
    return bool(receipts) and all(
        answer_id in preserved and s.digest(preserved[answer_id]) == digest for answer_id, digest in receipts.items()
    )


def reconcile_legacy_review(state: RunState, criterion, answer_id, selected, current):
    """Bind an existing user acceptance to current evidence without a new approval."""
    request = state.get("user_request") or {}
    pending = state.get("pending_questions") or []
    required = {c["id"] for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"] if c["human_review"]}
    if (
        criterion not in required
        or state.get("status") != "WAITING_FOR_USER"
        or len(pending) != 1
        or pending[0].get("question") != request.get("decision_needed")
        or request.get("kind") != "blocker"
        or criterion not in request.get("decision_needed", "")
        or "reconcile" not in request.get("decision_needed", "").lower()
        or not request.get("proposed_delta", "").startswith("No contract, criterion, source or permission change.")
        or selected != state.get("displayed_review")
        or selected != review_token(state)
    ):
        raise ValueError("No exact legacy review reconciliation is pending")
    execution_guard(state)
    val = state.get("validation") or {}
    if (
        val.get("verdict") != "PASS"
        or val.get("source_revision") != current["revision"]
        or val.get("contract_revision") != cast(dict, state["goal_contract"])["revision"]
        or val.get("contract_hash") != cast(dict, state["goal_contract"])["hash"]
        or val.get("criteria_revision") != state.get("criteria_revision")
        or (state.get("current_task") and val.get("task_id") != cast(dict, state["current_task"])["id"])
        or (
            state.get("settings", {}).get("milestone_checkpoints", {}).get("enabled")
            and val.get("reviewer_role") != "tester"
        )
        or not val.get("checks")
        or any(check.get("exit_code") != 0 for check in val["checks"])
        or val.get("findings")
        or val.get("unverified_criteria")
        or not any(
            row.get("id") == criterion and row.get("status") == "PASS" and row.get("evidence_refs")
            for row in val.get("criterion_results", [])
        )
        or not val.get("evidence_hashes")
        or any(
            not Path(path).is_file() or s.file_hash(path) != digest for path, digest in val["evidence_hashes"].items()
        )
    ):
        raise ValueError("Review reconciliation requires current passing independent evidence")
    original = legacy_review_acceptance(state, criterion, answer_id)
    preserved = preserved_review_answers(state, criterion, original) if original else {}
    if not original or not preserved:
        raise ValueError("No authenticated acceptance and carry-forward instruction match this criterion")
    binding = {
        "kind": "review_reconciliation",
        "actor": "runner",
        "at": s.now(),
        "criterion": criterion,
        "token": selected,
        "answer_id": answer_id,
        "answer_hash": s.digest(original),
        "preservation_hashes": {key: s.digest(value) for key, value in preserved.items()},
    }
    state.setdefault("user_events", []).append(binding)
    state.setdefault("human_reviews", {})[criterion] = binding
    if missing_human_reviews(state):
        raise ValueError("Existing acceptance did not satisfy the current review gate")
    state["pending_questions"] = []
    state.pop("user_request", None)
    state.update({"status": "RUNNING", "phase": "READY_TO_EXECUTE", "next_stage": "review_completion"})


def requested_review_criteria(state: RunState, request):
    """Bind a review question to the existing artifact token and required IDs."""
    if not approved(state) or not review_token(state):
        return []
    required = {c["id"] for c in cast(dict, state["goal_contract"])["body"]["acceptance_criteria"] if c["human_review"]}
    if request.get("kind") == "human_review":
        claimed = request.get("criteria", [])
        return sorted(set(claimed)) if claimed and set(claimed) <= required else []
    # Older SQL runs expressed an artifact review as a permission question.
    # Only recognize this exact review wording with no requested scope change.
    if request.get("kind") == "permission" and not request.get("proposed_delta"):
        match = re.fullmatch(
            r"Approve or reject ([A-Za-z0-9_.-]+) based on [^\n]+\.", request.get("decision_needed", "")
        )
        if match and match[1] in required:
            return [match[1]]
    return []


def human_only_pending_validation(state: RunState, validation, criterion):
    """A technically complete review awaiting the contract's human acceptance."""
    return human_review_flow.human_only_pending_validation(
        cast(dict, state["goal_contract"])["body"]["acceptance_criteria"], validation, criterion
    )


flow_awaits_only = human_review_flow.flow_awaits_only


def approve_review(state: RunState, criterion, selected, current):
    execution_guard(state)
    human_review_artifact.validate(state, criterion, selected, current)
    request = state.get("user_request") or {}
    requested = set(requested_review_criteria(state, request))
    previous = state.get("human_reviews", {}).get(criterion)
    if previous and previous.get("token") == selected and previous in state.get("user_events", []):
        event = previous
    else:
        event = {"kind": "human_review", "actor": "user_cli", "at": s.now(), "criterion": criterion, "token": selected}
        state.setdefault("user_events", []).append(event)
        state.setdefault("human_reviews", {})[criterion] = event
    missing = set(missing_human_reviews(state))
    pending = []
    closed_review_question = False
    for question in state.get("pending_questions", []):
        bound = set(question.get("review_criteria", [])) if question.get("review_token") == selected else set()
        # Reconcile a question saved before review bindings existed only when
        # it is exactly the current request for this criterion and artifact.
        if not bound and requested and question.get("question") == request.get("decision_needed"):
            bound = requested
        if criterion in bound:
            closed_review_question = True
            continue
        pending.append(question)
    state["pending_questions"] = pending
    if requested and criterion in requested and not requested.intersection(missing):
        state.pop("user_request", None)
    if (
        (requested or closed_review_question)
        and not pending
        and state.get("status") == "WAITING_FOR_USER"
        and not state.get("user_request")
    ):
        state.update({"status": "RUNNING", "phase": "READY_TO_EXECUTE", "next_stage": "review_completion"})


DECISION_PROVENANCE = prompts.get("fragments/goals/decision-provenance.md")

CONTRACT_REFERENCES = prompts.get("fragments/goals/contract-references.md")


DISCOVERY_PROMPT = prompts.get("fragments/goals/discovery-prompt.md")

EXECUTION_PROMPT = prompts.get("fragments/goals/execution-prompt.md")
