"""Adaptive planning: planning depth set by evidence, not a fixed stage sequence.

On by default for new runs that use joint planning on the default flow (since
2026-10-02, after two live comparisons); ``--no-adaptive-planning`` opts out, and
``--adaptive-planning`` insists on it. Saved as ``settings["adaptive_planning"]``; a
saved run keeps its planning flow. Without it the build pipeline is the fixed one:
requirements, draft, challenge, revise, finalize. With it, each decision is made by
the first stage that has the evidence:

- Clarity no longer skips anything. Requirements is the first stage of every run and
  follow-up turn (owner decision 2026-10-22, #1860), so a build request judged ``clear``
  is gathered like any other. The judgment is still made, by the stage that names the
  job, Requirements (``requirements_judge_clarity``). It lowers the Tester's and Completion
  Reviewer's level on a small task (autocode_review_effort), never the Plan Reviewer's (2026-11-11).
- Convergence, from the Plan Reviewer. The Planner's draft carries its initial_task,
  so a first review with no blocking concern approves an ordinary draft as written and it
  goes to the user. Progressive delegations retain revision and final independent review.
  Blocking concerns get a revision, then another review while the
  allowance leaves room for a final one.
- Size, from the draft itself, computed here rather than asked of a model: its
  milestones and the files they touch. A large plan gets one more review call than
  the default allowance.
- Feedback on a shown plan, from the run's own status. Feedback sent while a complete
  plan waits for approval goes to the Planner, which revises that plan, instead of
  restarting from Requirements. The runner checks the revision covers the feedback
  (it becomes a traced requirement), and the Planner can send feedback that changes
  what is being built back to the Requirements stage.

Nothing is skipped that a later gate would not cover: the user still approves every
build plan, and the Validator and Completion Owner still judge the work.

This module is pure. It imports nothing from the runner; callers pass state in.

State keys written by callers from these decisions:
    workflow.clarity: "clear" | "vague", saved by autocode_workflows.apply. Read by
        autocode_review_effort.small_clear and, from state.json, by
        scenarios/harness/plan_compare.py.
    workflow.requirements_skipped: whether clarity sent the turn straight to the Planner. Written
        only by runs from before 2026-10-22; the status view still shows a saved value.
    planning.adaptive: {"size", "signals", "review_limit", "challenges", "approved_at",
        "final_stage"}, saved by units.autoplanner.after_challenge. Read by
        units.autoplanner.after_revise (challenges), autocode_resolver_human._decision
        (final_stage: which review is the final planning evidence), review_notes here (for
        autocode_goal_lifecycle.render), and plan_compare.summarize via state.json. The status
        view (autocode_run_view) shows these decisions as ``planning_depth`` through ``view`` here.
    revises_plan, on a brief_feedback event: {"requirements_handoff": the output path of the
        requirements handoff the feedback was given against, or ""}, saved by
        autocode_goals.feedback from feedback_marker. Read by feedback_requirements here, which
        autocode_goals.check_requirement_trace and units.autoplanner.trace_rows use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_prompts as prompts
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
except ImportError:
    import autocode_prompts as prompts
    import autocode_roles as roles
    import autocode_run_status as run_status


import copy

SETTING = "adaptive_planning"
CLARITY = ("clear", "vague")
# Every plan uses the default two-call review allowance (challenge and finalize); a third cold
# review invented hypothetical blockers on untouched criteria (owner decision 2026-12-03).
LARGE_PLAN_REVIEW_LIMIT = 2
# With an unlimited allowance (0), stop re-reviewing after this many challenges.
MAX_CHALLENGES = 3

# Requirements names the job (#1846, #1860), so it judges clarity too.
REQUIREMENTS_CLARITY_RULE = prompts.get("fragments/adaptive-planning/requirements-clarity-rule.md")

PLANNER_RULE = prompts.get("fragments/adaptive-planning/planner-rule.md")

NO_REQUIREMENTS_RULE = prompts.get("fragments/adaptive-planning/no-requirements-rule.md")

REVIEW_RULE = prompts.get("fragments/adaptive-planning/review-rule.md")

# Feedback on a shown plan. The rows are requirement_trace_rows whose requirement_id is a feedback event ID.
FEEDBACK_RULE = prompts.get("fragments/adaptive-planning/feedback-rule.md")

RERUN_RULE = prompts.get("fragments/adaptive-planning/rerun-rule.md")

FEEDBACK_TRACE_RULE = prompts.get("fragments/adaptive-planning/feedback-trace-rule.md")

FEEDBACK_REVIEW_RULE = prompts.get("fragments/adaptive-planning/feedback-review-rule.md")
# A review approved the draft, but the runner could not install it (autoplanner.after_challenge, #1630).
APPROVAL_REFUSED_RULE = prompts.get("fragments/adaptive-planning/approval-refused-rule.md")
FEEDBACK = "revises_plan"


def enabled(state: RunState) -> bool:
    return bool((state.get("settings") or {}).get(SETTING))


def new_run_setting(requested, joint: bool, v2: bool) -> bool:
    """Whether a new run plans adaptively. ``requested`` is the flag: None (not given) means whenever the run can,
    which is joint planning on the default flow; False opts out; True insists, and is refused where it cannot
    apply."""
    if requested is True and (not joint or v2):
        raise ValueError("--adaptive-planning needs joint planning and the default planning flow")
    return requested is not False and joint and not v2


def resume_refused(saved_settings: dict, requested) -> bool:
    """Whether the adaptive-planning flag on a resumed run would change it. A saved run keeps its planning flow:
    --adaptive-planning on one that lacks it, or --no-adaptive-planning on an adaptive one, is refused; repeating
    the run's own choice is harmless (drivers pass the same launch flags on every resume), and no flag changes
    nothing."""
    if requested is None:
        return False
    return bool(requested) != bool(saved_settings.get(SETTING))


def _turn_judged_requirements(state: RunState) -> bool:
    """Whether the current turn already completed its initial software-goal Requirements pass."""
    workflow = state.get("workflow")
    if isinstance(workflow, dict) and (
        workflow.get("clarity") in CLARITY
        or workflow.get("source") in ("model", "default")
        or (workflow.get("kind") is not None and workflow.get("source") != "user")
    ):
        return True
    handoff = state.get("requirements_handoff")
    if not isinstance(handoff, dict):
        return False
    turns = state.get("turns") or []
    if turns and isinstance(turns[-1], dict):
        prior_output = (turns[-1].get("previous") or {}).get("requirements_output")
        if (
            prior_output
            and handoff.get("output") == prior_output
            and not any(
                isinstance(row, dict) and row.get("output") == prior_output
                for row in state.get("requirements_history") or ()
            )
        ):
            return False
        stage_index = turns[-1].get("stage_index")
        if prior_output is None and isinstance(stage_index, int) and len(state.get("stages") or ()) <= stage_index:
            return False
    report = handoff.get("report")
    if not isinstance(report, dict):
        return False
    questions = [row for row in report.get("open_questions") or () if isinstance(row, dict)]
    answers = state.get("answers") or {}
    return not (
        questions
        and not str(report.get("intended_outcome") or "").strip()
        and not any(report.get(key) for key in ("requirements", "required_behaviors", "acceptance_tests"))
        and all(
            str(row.get("id") or "").startswith("outcome-")
            or (isinstance(answers.get(row.get("id")), dict) and answers[row["id"]].get("actor") == "technical_default")
            for row in questions
        )
    )


def _has_new_human_answers(state: RunState) -> bool:
    """Whether the person answered at least one question after the latest Requirements handoff."""
    answers = state.get("answers") or {}
    if not isinstance(answers, dict) or not answers:
        return False
    handoff = state.get("requirements_handoff")
    seen = set((handoff or {}).get("answers_seen") or ()) if isinstance(handoff, dict) else set()
    return any(
        qid not in seen and (not isinstance(entry, dict) or entry.get("actor") != "technical_default")
        for qid, entry in answers.items()
    )


def requirements_judge_clarity(state: RunState) -> bool:
    """Whether Requirements reports clarity: on the current turn's first software-goal pass (#3651),
    and when re-running after the person answers clarifying questions on a vague request (#4414)."""
    workflow = state.get("workflow")
    if not (enabled(state) and isinstance(workflow, dict)):
        return False
    if not _turn_judged_requirements(state):
        return True
    return workflow.get("clarity") == "vague" and _has_new_human_answers(state)


def report_schema(state: RunState, stage: str, base: dict, planning_body: dict) -> dict:
    """A Planner report schema whose contract carries initial_task in adaptive runs. A draft that revises
    the shown plan from feedback may also send it back to Requirements (requirements_rerun, optional)."""
    if not enabled(state) or stage not in ("draft_plan", "revise_plan"):
        return base
    schema = copy.deepcopy(base)
    schema["properties"]["contract"] = copy.deepcopy(planning_body)
    if stage == "draft_plan" and can_rerun(state):
        schema["properties"]["requirements_rerun"] = {"type": "string"}
    return schema


def prompt_rule(state: RunState, stage: str) -> str:
    if not enabled(state):
        return ""
    feedback = bool(feedback_requirements(state))
    if stage == "draft_plan":
        return (
            PLANNER_RULE
            + ("" if state.get("requirements_handoff") else NO_REQUIREMENTS_RULE)
            + (FEEDBACK_RULE if feedback else "")
            + (RERUN_RULE if can_rerun(state) else "")
        )
    if stage == "revise_plan":
        refused = ((state.get("planning") or {}).get("adaptive") or {}).get("approval_refused")
        return PLANNER_RULE + (FEEDBACK_TRACE_RULE if feedback else "") + (APPROVAL_REFUSED_RULE if refused else "")
    if stage == "review_plan":
        return REVIEW_RULE + (FEEDBACK_REVIEW_RULE if feedback else "")
    if stage == "finalize_plan":
        return FEEDBACK_TRACE_RULE if feedback else ""
    if stage == "requirements_gather" and requirements_judge_clarity(state):
        return REQUIREMENTS_CLARITY_RULE
    return ""


def _handoff(state: RunState) -> str:
    """The current requirements handoff, by its report's output path; "" when Requirements has not run."""
    return str((state.get("requirements_handoff") or {}).get("output") or "")


def feedback_marker(state: RunState) -> dict:
    """What to save on a brief_feedback event given now: {FEEDBACK: ...} when it revises the plan the user was
    shown (an adaptive run, on the default joint-planning flow, waiting for approval or at the approved
    acceptance-test hold), else {}. A correction revokes approval in the caller; it does not discard the
    stable requirements. The Planner can still return a genuine requirements change to Requirements.
    Feedback while questions are open, or queued during execution, keeps the full pipeline."""
    settings = state.get("settings") or {}
    if (
        enabled(state)
        and settings.get("joint_planning")
        and roles.planning_flow(settings) != "v2"
        and (
            state.get("status") == "AWAITING_GOAL_APPROVAL"
            or state.get("status") == "PAUSED_ACCEPTANCE_TESTS"
            and (state.get("goal_contract") or {}).get("approval_status") == "approved"
        )
        and (state.get("goal_contract") or {}).get("body")
    ):
        return {FEEDBACK: {"requirements_handoff": _handoff(state)}}
    return {}


def feedback_stage(event: dict, default: str) -> str:
    """The first stage after a brief_feedback event: the Planner when the feedback revises the shown plan."""
    return "draft_plan" if event.get(FEEDBACK) else default


def feedback_start_stage(state: RunState, event: dict) -> str:
    """Choose the same correction route for direct and queued feedback."""
    outer_handoff = (state.get("requirements_handoff") or {}).get("source") == "outer_agent"
    default = (
        ("plan" if outer_handoff else "requirements")
        if roles.planning_flow(state) == "v2"
        else "draft_plan"
        if outer_handoff or "requirements" not in state.get("settings", {}).get("roles", {})
        else "requirements_gather"
    )
    return feedback_stage(event, default)


def feedback_pause_reason(event: dict) -> str:
    """Explain the saved feedback checkpoint using the same plan-revision marker as its route."""
    stage = "Planner revision" if event.get(FEEDBACK) else "Requirements discovery"
    return f"{run_status.APPLIED_FEEDBACK_PREFIX} explicitly continue to {stage}."


def feedback_requirements(state: RunState) -> list[dict]:
    """Feedback the Planner must trace as requirements, as requirements-handoff rows quoting the user: each
    feedback that revised a shown plan and that no Requirements report has read since (a later one takes it in).

    Only feedback on this turn's plans: feedback given before the newest follow-up revised an earlier job's
    plan. A handoff that follow-up archived (autocode_follow_up.plan_afresh) would otherwise make feedback
    marked with no handoff, which a Requirements report has since read, match again."""
    current = _handoff(state)
    turns = [turn for turn in state.get("turns") or [] if isinstance(turn, dict)]
    since = str(turns[-1].get("at") or "") if turns else ""
    return [
        {"id": event["id"], "text": event.get("text", ""), "source_quote": event.get("text", "")}
        for event in state.get("brief_feedback") or []
        if isinstance(event, dict)
        and event.get("id")
        and isinstance(event.get(FEEDBACK), dict)
        and event[FEEDBACK].get("requirements_handoff") == current
        and str(event.get("at") or "") >= since
    ]


def can_rerun(state: RunState) -> bool:
    """Whether a Planner draft may send the feedback it revises from back to Requirements: only while there is
    such feedback and the run has a Requirements stage to send it to."""
    return bool(feedback_requirements(state)) and "requirements" in ((state.get("settings") or {}).get("roles") or {})


def requirements_rerun(state: RunState, value: dict) -> str:
    """The Planner's reason to gather requirements again instead of revising the shown plan; "" to revise."""
    reason = str(value.get("requirements_rerun") or "").strip() if enabled(state) else ""
    return reason if reason and can_rerun(state) else ""


def plan_size(body: dict) -> dict:
    """Size a drafted contract from the scope it declares (milestones and the files they touch), not from a
    model's estimate. Acceptance criteria are reported but do not count: they measure how thoroughly a plan is
    tested, not how much it changes, and counting them made 6 of 11 live plans "large", 3 of them one-milestone
    changes (2026-09-30)."""
    milestones = body.get("milestones") or []
    paths = {path for row in milestones for path in row.get("affected_paths") or []}
    paths.update((body.get("initial_task") or {}).get("affected_paths") or [])
    signals = {
        "milestones": len(milestones),
        "affected_paths": len(paths),
        "acceptance_criteria": len(body.get("acceptance_criteria") or []),
        "dependency_edges": sum(len(row.get("depends_on") or []) for row in milestones),
    }
    large = signals["milestones"] >= 3 or signals["affected_paths"] >= 10
    small = signals["milestones"] <= 1 and signals["affected_paths"] <= 4
    return {"size": "large" if large else "small" if small else "medium", "signals": signals}


def blocking(concerns: list) -> list:
    return [concern for concern in concerns if concern.get("blocking")]


def approvable(body: dict) -> bool:
    """Whether a draft is complete enough to go to the user without a final review."""
    task = body.get("initial_task") or {}
    return not body.get("open_blocking_questions") and task.get("kind") in ("implement", "validate")


def review_limit(size: str, current: int) -> int:
    """The allowance for a plan of this size; never lowers the current one, and 0 stays unlimited."""
    if current == 0:
        return 0
    return max(current, LARGE_PLAN_REVIEW_LIMIT) if size == "large" else current


def review_notes(planning: dict) -> list[str]:
    """Display lines for a plan the Plan Reviewer approved early: its non-blocking concerns, as notes."""
    if not (planning.get("adaptive") or {}).get("approved_at"):
        return []
    concerns = ((planning.get("reports") or {}).get("review_plan") or {}).get("report", {}).get("concerns") or []
    lines = []
    for concern in concerns:
        lines += [
            f"  Reviewer note [{concern['id']}]: {concern['concern']}",
            "    Suggested: " + concern["requested_change"],
        ]
    return lines


def after_revise(limit: int, calls_used: int, challenges: int) -> str:
    """After a revision: review it again while that leaves a call for the final decision."""
    remaining = None if limit == 0 else limit - calls_used
    if (remaining is None or remaining >= 2) and challenges < MAX_CHALLENGES:
        return "review_plan"
    return "finalize_plan"


def view(state: RunState) -> dict:
    """The planning-depth decisions this run has made, as the status view shows them (``planning_depth``, #697).

    A copy of saved records, never a recomputation: a value the run has not decided, or saved malformed, is None
    (or 0 / False for the counters), so an old or corrupt checkpoint still has a view."""

    def mapping(value: object) -> dict:
        return value if isinstance(value, dict) else {}

    workflow = mapping(state.get("workflow"))
    record = mapping(mapping(state.get("planning")).get("adaptive"))
    limit, challenges = record.get("review_limit"), record.get("challenges")
    uncited = mapping(state.get("planning")).get("uncited_sentences")
    return {
        "adaptive": bool(mapping(state.get("settings")).get(SETTING)),
        "clarity": workflow.get("clarity") if workflow.get("clarity") in CLARITY else None,
        "requirements_skipped": workflow.get("requirements_skipped")
        if isinstance(workflow.get("requirements_skipped"), bool)
        else None,
        "plan_size": record.get("size") if record.get("size") in ("small", "medium", "large") else None,
        "size_signals": copy.deepcopy(record["signals"]) if isinstance(record.get("signals"), dict) else None,
        "review_limit": limit if type(limit) is int else None,
        "challenges": challenges if type(challenges) is int else 0,
        "approved_early": bool(record.get("approved_at")),
        "uncited_sentences": len(uncited) if isinstance(uncited, list) else 0,
    }
