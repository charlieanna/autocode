"""The kind of job a run is, and where it starts (owner decision 2026-11-10: one path for every task).

Every task takes the same path: Requirements, Planner, Plan Reviewer, Builder, Tester and
Completion Reviewer (#3010). There is no job recognizer and no job with a first stage of its own
any more; the Code Reviewer, the bug Investigator, the Designer and the Analyst were removed. The
kind (``build``, ``bugfix``, ``review``, ``design`` or ``discuss``) labels the run and its report.

Requirements is the front door of every run and follow-up turn whose saved flow has a
Requirements role (``requirements_first``, owner decision 2026-10-22): the run begins there
(``begin_requirements``) and its report names the job (``job``, #1846, #1860).
``from_requirements`` then starts the Planner: at once on a plain CLI run or a follow-up turn,
once the person approves what Requirements understood in a chat run
(autocode_requirements_chat). A flow without Requirements (the v2 planning flow, a run without
a Requirements role) starts as a build at its first planning stage (``begin``). ``--workflow
KIND`` names the kind instead (``pin``), before the first stage runs. A build that names an
existing, approved design document still starts at the Design Reviewer (``check_design``). The
answer is saved under ``state["workflow"]``; the status view reports it as ``workflow``
(docs/task-run.md). This module is pure: it imports nothing from the runner.

State key written here (and read by autocode_run_view, autopilot):
    workflow: {"kind": one of WORKFLOWS or None, "reason": str, "signals": [str],
               "source": "model" | "user" | "default", "then": the build pipeline's entry, the
               stage a build goes to once its kind is known (the Planner when Requirements
               already ran),
               "clarity": "clear" | "vague", only in adaptive-planning runs,
               "brief_size": "small" | "medium", a brief-only size signal (#1564) read by
               autocode_review_effort.small_clear before a plan is sized,
               "requirements_skipped": bool, saved only by runs from before 2026-10-22; read by
               autocode_adaptive_planning.view for the status view,
               "requirements_approved": True, once a chat run's person approved what
               Requirements understood (autocode_requirements_chat); _start then plans a build
               instead of gathering it again,
               "named_by": "requirements_gather", when the Requirements report named the job
               (from_requirements, #1846)}
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import re
from pathlib import Path, PurePosixPath

try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_linked_designs as linked_designs
    from . import autocode_roles as roles
    from . import autocode_saved_names as saved_names
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_linked_designs as linked_designs
    import autocode_roles as roles
    import autocode_saved_names as saved_names

WORKFLOWS = ("build", "bugfix", "review", "design", "discuss")
NON_BUILD_WORKFLOWS = frozenset({"review", "design", "discuss"})


def is_non_build(state: RunState | None) -> bool:
    """True for review-only, review, design, and discuss jobs: none builds product code."""
    if not isinstance(state, dict):
        return False
    return bool(
        (state.get("settings") or {}).get("review_only")
        or (state.get("workflow") or {}).get("kind") in NON_BUILD_WORKFLOWS
    )


def effective_task_kind(state: RunState | None, raw_kind: str | None = None) -> str:
    """Job type for proof and display: review-only and non-building runs never use bugfix (#4416)."""
    if is_non_build(state):
        return "build"
    return raw_kind or "build"


# The stages earlier runtimes ran and this one does not: the job recognizer and the four jobs that
# had a first stage of their own (owner decision 2026-11-10). A run saved at one of them cannot be
# resumed (retired_stage); its status and report stay readable. Their screen names stay in
# autocode_roles, for that saved history.
RETIRED_STAGES = ("recognize_workflow", "review_change", "investigate_bug", "review_design", "answer_question")
# A build that implements an existing, approved design document starts by checking
# the design against the repository (autocode_design_check_job).
DESIGN_CHECK_STAGE = "check_design"
# New runs record that they use the standard implementation sequence (autocode_configure). Runs from
# before it may lack the marker; autocode_compact_planning reads it for those.
IMPLEMENTATION_FLOW = "implementation_flow"
STANDARD_IMPLEMENTATION = "standard"


def retired_stage(state: RunState) -> str | None:
    """Why a saved run cannot continue here, in words for the person, else None.

    A run saved under the old code names (autocode_names) is read with the job names
    (autocode_saved_names, on every read of its state.json) and continues; only one that names a
    route or its review count both ways, which no rename can settle, is still refused here. A run
    waiting at a stage this runtime no longer runs (RETIRED_STAGES) cannot continue either.
    """
    if saved_names.needed(state):
        return (
            "An older AutoCode version saved this chat in a form this version can't read safely, so it "
            "can't pick up where it stopped. Everything it saved stays readable here; start a new chat to "
            "carry on with the task."
        )
    stage = str(state.get("next_stage") or "").removesuffix("_report_repair")
    if stage not in RETIRED_STAGES:
        return None
    job = roles.screen_name(stage)
    return (
        f"This chat stopped at the {job} step, which AutoCode no longer has: every task now takes the same "
        "path (Requirements, Planner, Plan Reviewer, Builder, Tester, Completion Reviewer). Everything it "
        "saved stays readable here; start a new chat to carry on with the task."
    )


# Who may approve a goal contract. Normally only the user (actor "user_cli"). A run an earlier
# runtime saved may hold a contract its bug-fix Investigator built under a policy the user agreed
# to: it carries one of these origins and was approved by actor "workflow_policy", recorded with the
# policy text. No new run creates one. goals.approved and the resolver both ask here.
POLICY_ORIGINS = ("bugfix_small_correction",)
FINAL_REVIEW_ORIGINS = ("finalize_plan", "plan_finalize", "adaptive_review_approval")
RETAINED_APPROVAL_SOURCE = "retained_plan_approval"


def approval_actor_ok(origin, approval) -> bool:
    info = approval or {}
    actor = info.get("actor")
    if actor == "user_cli":
        return True
    if actor != "workflow_policy":
        return False
    if origin in POLICY_ORIGINS:
        return True
    return (
        origin in FINAL_REVIEW_ORIGINS
        and info.get("source") == RETAINED_APPROVAL_SOURCE
        and isinstance(info.get("retained_from_token"), str)
        and bool(info["retained_from_token"])
    )


def follow_up(state: RunState) -> dict | None:
    """The earlier turn, for Requirements to name a follow-up's job while it is not yet known (autocode_follow_up), else None."""
    turns = state.get("turns") or []
    if not turns or kind(state):
        return None
    previous = turns[-1]["previous"]
    review = previous.get("review") or {}
    return {
        "message": turns[-1]["say"],
        "previous_workflow": previous.get("workflow"),
        "previous_request": previous.get("task", ""),
        **(
            {
                "previous_review": {
                    "verdict": review.get("verdict"),
                    "blocking": len(review.get("blocking") or []),
                    "advisory": len(review.get("advisory") or []),
                }
            }
            if review
            else {}
        ),
        # What a design turn produced: a build of it names the document (approved_design checks it).
        **(
            {"previous_design": design_context(previous["design"], state.get("workspace"))}
            if previous.get("design")
            else {}
        ),
        # What the finished turn told the person, what it changed and what its plan checked, so a
        # question about that work ("what did you change?", "was it tested?") is answered from the
        # run's own record rather than from the request alone.
        **outcome_context(previous),
        **earlier_context(turns),
    }


def earlier_context(turns: list) -> dict:
    """The conversation before the finished turn, oldest first and bounded: each message the person sent
    and the result they were shown for it, so "go with your second option" names an answer from several
    turns back (owner decision 2026-11-18). The newest finished turn is previous_request and
    previous_result; with one finished turn there is nothing earlier, and nothing is added."""
    pairs = []
    for index in range(len(turns) - 1):
        said = turns[0]["previous"].get("task", "") if index == 0 else turns[index - 1].get("say", "")
        result = (turns[index].get("previous") or {}).get("chat_response")
        if not isinstance(said, str) or not said.strip():
            continue
        pair = {"message": _clip(said.strip(), EARLIER_MESSAGE_CHARS)}
        if isinstance(result, str) and result.strip():
            pair["result"] = _clip(result.strip(), EARLIER_RESULT_CHARS)
        pairs.append(pair)
    if not pairs:
        return {}
    context: dict = {"earlier_turns": pairs[-EARLIER_TURNS:]}
    if len(pairs) > EARLIER_TURNS:
        context["earlier_turns_omitted"] = len(pairs) - EARLIER_TURNS
    return context


RESULT_CHARS = 4000  # the finished turn's saved result, as the person saw it
CHANGED_PATHS = 30  # files the finished turn changed, named for Requirements to read
PLAN_CRITERIA = 20  # the finished turn's plan criteria and how each was checked
EARLIER_TURNS = 8  # turns before the finished one, newest kept
EARLIER_MESSAGE_CHARS = 1000  # each earlier message the person sent
EARLIER_RESULT_CHARS = 2000  # each earlier result the person was shown


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def outcome_context(previous: dict) -> dict:
    """The finished turn's own record, bounded: its saved result (``chat_response``), the files it
    changed (``wrote``) and its plan's criteria (``plan``). Each is left out when the turn saved none."""
    result = previous.get("chat_response")
    changed = [path for path in previous.get("wrote") or [] if isinstance(path, str) and path]
    plan = [row for row in previous.get("plan") or [] if isinstance(row, dict) and row.get("criterion")]
    context: dict = {}
    if isinstance(result, str) and result.strip():
        context["previous_result"] = _clip(result.strip(), RESULT_CHARS)
    if changed:
        context["previous_changed"] = changed[:CHANGED_PATHS]
        if len(changed) > CHANGED_PATHS:
            context["previous_changed_more"] = len(changed) - CHANGED_PATHS
    if plan:
        context["previous_plan"] = [
            {key: _clip(str(row[key]), 600) for key in ("criterion", "checked_by") if row.get(key)}
            for row in plan[:PLAN_CRITERIA]
        ]
    return context


def design_context(design: dict, workspace) -> dict:
    """What Requirements is told about an earlier design turn: paths, a verdict and counts. The report's
    own text (summaries, questions) stays out of its prompt, as previous_review's does."""
    if design.get("mode") == "propose":
        return {
            "mode": "propose",
            "documents": [path for path in design.get("documents") or [] if workspace_file(workspace, path)],
        }
    reviewed = str(design.get("design_under_review") or "")
    return {
        "mode": "review",
        "design_under_review": reviewed if workspace_file(workspace, reviewed) else "",
        "verdict": design.get("verdict") if design.get("verdict") in ("approve", "request_changes") else None,
        **{key: len(design.get(key) or []) for key in ("blocking", "advisory", "questions")},
    }


REQUIREMENTS_STAGE = "requirements_gather"


def requirements_first(state: RunState) -> bool:
    """Whether this run's saved flow starts every turn at Requirements, which names the job (#1860).

    The v2 planning flow and a run without a Requirements role start as a build instead (begin)."""
    roles_saved = (state.get("settings") or {}).get("roles") or {}
    return roles.planning_flow(state) != "v2" and "requirements" in roles_saved


def begin_requirements(state: RunState) -> None:
    """Make Requirements the first stage of a new run or follow-up turn (owner decision 2026-10-22).

    Its report names the job (``from_requirements``); a build then goes on to the Planner, the
    build pipeline's entry once requirements are gathered."""
    state["workflow"] = {"kind": None, "reason": "", "signals": [], "source": None, "then": planner_stage(state)}
    state["next_stage"] = REQUIREMENTS_STAGE


def begin(state: RunState, then: str) -> None:
    """Start a run or turn without Requirements at ``then``, its first planning stage, as a build.

    No stage names the job on such a flow, and every task takes the same path; ``--workflow`` may
    still name another kind before ``then`` runs (pin)."""
    state["workflow"] = {
        "kind": "build",
        "reason": "No Requirements stage names the job on this flow; planned as a build",
        "signals": [],
        "source": "default",
        "output": None,
        "then": then,
        "brief_size": brief_size(state.get("task") or ""),
    }
    state["next_stage"] = then


def brief_size(task: str) -> str:
    """Size a brief from what exists before planning: its words and numbered asks (#1564).

    Deliberately coarse: it only needs to identify the bug-fix-shaped end of the
    scale, where review depth should shrink. plan_size finalizes the call once a
    draft exists; anything not clearly small here keeps full-depth review.
    """
    words = len(task.split())
    numbered = len(re.findall(r"(?m)^\s*(?:\d+[.)])\s+\S", task))
    return "small" if words <= 120 and numbered <= 8 else "medium"


def seal_clarity(state: RunState, report: dict, *, open_questions=()) -> str | None:
    """Record per-turn clarity and brief_size, refreshing vague -> clear once answers resolve it (#3651, #4414)."""
    workflow = state.get("workflow")
    if not isinstance(workflow, dict):
        return None
    workflow.setdefault("brief_size", brief_size(state.get("task") or ""))
    if not adaptive.enabled(state):
        return None
    has_questions = bool(list(open_questions or ()))
    existing = workflow.get("clarity")
    judged = "vague" if has_questions else report.get("clarity")
    if existing in adaptive.CLARITY:
        workflow.setdefault("initial_clarity", existing)
        if existing == "vague" and not has_questions and judged == "clear":
            workflow["clarity"] = "clear"
            return "clear"
        return str(existing)
    if judged in adaptive.CLARITY:
        workflow["clarity"] = judged
        workflow.setdefault("initial_clarity", judged)
        return str(judged)
    return None


def _start(state: RunState, value: dict, record: dict) -> None:
    """Save the job's kind and start the build pipeline's entry (``then``), or the Design Reviewer
    for a build of an approved design document."""
    if value.get("workflow") not in WORKFLOWS:
        raise ValueError(f"Unknown workflow {value.get('workflow')!r}; expected one of {WORKFLOWS}")
    previous = state.get("workflow") or {}
    then = previous.get("then") or REQUIREMENTS_STAGE
    state["workflow"] = {
        "kind": value["workflow"],
        "reason": value.get("reason", ""),
        "signals": list(value.get("signals") or []),
        "source": "model",
        "output": record.get("output"),
        "then": then,
    }
    sealed_clarity = previous.get("clarity") if previous.get("clarity") in adaptive.CLARITY else value.get("clarity")
    initial_clarity = (
        previous.get("initial_clarity") if previous.get("initial_clarity") in adaptive.CLARITY else sealed_clarity
    )
    if adaptive.enabled(state) and sealed_clarity in adaptive.CLARITY:
        state["workflow"]["clarity"] = sealed_clarity
        if initial_clarity in adaptive.CLARITY:
            state["workflow"]["initial_clarity"] = initial_clarity
    # A brief-only size signal available before planning (#1564): the plan does not exist yet, so
    # the durable plan_size finalization happens at first review admission. Reuses adaptive's
    # small/medium/large vocabulary, not a second one.
    state["workflow"]["brief_size"] = previous.get("brief_size") or brief_size(state.get("task") or "")
    design = approved_design(state, value)
    if design:
        state["workflow"]["design_document"] = design
    first = then
    if previous.get("requirements_approved"):
        state["workflow"]["requirements_approved"] = True
        if first == REQUIREMENTS_STAGE:
            # A chat run's Requirements spoke and was approved (autocode_requirements_chat).
            first = planner_stage(state)
    state.update({"status": "RUNNING", "next_stage": DESIGN_CHECK_STAGE if design else first})


_DESIGN_NOUN = (
    r"(?:design|designs|rfc|rfcs|adr|adrs|arch|architecture|spec|specs|specification|specifications|proposal|proposals)"
)
_DESIGN_PATH_SEGMENT = re.compile(rf"(?:^|[._-]){_DESIGN_NOUN}(?:$|[._-])", re.IGNORECASE)
_CODE_FILE = (
    r"[`'\"]?[A-Za-z0-9_./-]+\."
    r"(?:py|go|ts|tsx|js|jsx|mjs|cjs|rs|rb|java|kt|c|cc|cpp|h|hpp|cs|php|swift|scala|sh)\b[`'\"]?"
)
_FILE_PATH = r"[`'\"]?(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|[A-Za-z0-9_-]{2,})\.(?:[A-Za-z]{2,8}|c|h)\b[`'\"]?"
_GIT_REF = (
    r"(?:(?-i:HEAD(?:[~^]\d*)*)"
    r"|\b(?:main|master|develop|trunk)\b"
    r"|(?:origin|upstream|refs)/[A-Za-z0-9_./~^-]+"
    r"|[A-Za-z][A-Za-z0-9_.-]*/[A-Za-z0-9_./-]+(?<!\.md)"
    r"|v\d+\.\d+[A-Za-z0-9._-]*"
    r"|(?-i:[0-9a-f]{7,40}))"
)
_REV_TOKEN = r"[A-Za-z0-9_~^/@.-]+"
_COUNT_WORD = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|several|few|all|new|latest|recent|last|top)"
_VCS_EDIT_VERB = (
    r"(?:(?:that|which)\s+)?(?:updates?|updating|modif(?:ies|ying)|changes?|changing|"
    r"adds?|adding|edits?|editing|touches?|touching|deletes?|deleting|removes?|removing|introduces?|introducing)"
)
_VCS_REVIEW_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9_./-])[\w./-]+\.(?:patch|diff)\b"
    r"|https?://[^\s]+/(?:pull|merge_requests)/\d+\b"
    r"|\b(?:pull\s+requests?|merge\s+requests?|(?:pr|mr)(?:\s*#?|[-_])\d+)\b"
    r"|\b(?:this|the|my|our|a|an|that|current|open|draft)\s+(?:pr|mr)\b"
    r"|\bgit\s+(?:diff|show|log|status|patch|format-patch)\b"
    rf"|(?<![A-Za-z0-9_./-])(?:{_GIT_REF}\.\.\.?{_REV_TOKEN}|{_REV_TOKEN}\.\.\.?{_GIT_REF})(?![A-Za-z0-9_./-])"
    r"|\b(?:uncommitted|unstaged|staged|working[- ]tree)\s+"
    r"(?:change|changes|diff|diffs|edits?|modifications?|files?|work|state)\b"
    r"|\b(?:the|this|my|our|a|an|that|full|current|latest|staged|unstaged|uncommitted)\s+"
    r"(?:diff|diffs|changeset|changelist)\b"
    r"|\bdiff\s+(?:in|of|for|to|on|against|between)\b"
    r"|\b(?:the|this|my|our|a|an|that|full|current|latest|staged|unstaged|uncommitted)\s+"
    r"(?-i:[Pp]atch(?:es)?)\b(?!\s+(?:endpoints?|handlers?|routes?|requests?|methods?|verbs?|calls?|operations?|apis?|"
    r"semantics?|retr(?:y|ies)|idempotenc(?:y|e)|versions?|releases?|levels?|numbers?)\b)"
    r"|(?<!HTTP\s)\b(?-i:[Pp]atch(?:es)?)\s+(?:in|of|for|to|on(?!\s+/)|against|between)\b"
    r"|\b(?:(?:this|my|our)\s+(?:(?:current|working|feature|topic|[`'\"]?[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+[`'\"]?)\s+)?|"
    r"(?:current|working|feature|topic)\s+)branch\b"
    r"|\bbranch\s+[`'\"]?[A-Za-z0-9_.-]+(?:[/-][A-Za-z0-9_./-]+)+[`'\"]?"
    r"|\b(?:review|audit|inspect|look\s+(?:over|at))\s+"
    r"(?:(?:the|this|my|our|current|working|feature|topic)\s+)?"
    r"(?:(?:[`'\"]?[A-Za-z0-9_./-]+[`'\"]?\s+)?branch\b|branch\s+[`'\"]?[A-Za-z0-9_./-]+\b[`'\"]?)"
    rf"|\b(?:the|this|my|our|current|working|feature|topic|[`'\"]?[A-Za-z0-9_.-]+[-/][A-Za-z0-9_./-]+[`'\"]?)\s+branch\s+{_VCS_EDIT_VERB}\b"
    r"|\bbranch(?:'s|’s)?\s+(?:changes?|diffs?|commits?|edits?|updates?|modifications?)\b"
    r"|\bagainst\s+(?:(?:origin|upstream)/)?(?:main|master|develop|trunk|HEAD)\b"
    r"|\bcommits?\s+[`'\"]?(?-i:[0-9a-f]{7,40})\b[`'\"]?"
    rf"|\b(?:review|audit|inspect|look\s+(?:over|at))\s+(?:(?:the|this|these|my|our|a|an|{_COUNT_WORD})\s+){{0,3}}commits?\b"
    rf"|\b(?:(?:the|this|these|my|our|{_COUNT_WORD})\s+){{1,3}}commits?\s+"
    rf"(?:{_VCS_EDIT_VERB}|to\s+{_FILE_PATH}|on\s+(?:(?:this|the|my|our)\s+)?(?:[A-Za-z0-9_./-]+\s+)?branch\b|since\s+{_GIT_REF})"
    r"|\bcommitted\s+(?:changes?|edits?|diffs?|files?)\b"
    r"|\bbefore\s+(?:I\s+|we\s+)?merg(?:e|ing)\b"
    r"|\b(?:safe|ready)\s+to\s+merge\b"
    r"|\bmerge\s+(?:it\b|(?:this|the|my|our)\s+(?:pr|pull\s+request|mr|merge\s+request|branch|patch|diff|changes?|commits?|work)\b)"
    r"|\b(?:what|everything\s+that)\s+changed\b"
    r")",
    re.IGNORECASE,
)
_PRIMARY_CODE_REVIEW_RE = re.compile(
    r"\b(?:review|critique|audit|look\s+over)\s+"
    r"(?:(?:the|this|these|my|our)\s+)?(?:(?:recent|latest|current|new|existing|updated|proposed)\s+)?"
    r"(?:"
    r"(?:changes?|edits?|modifications?|updates?|implementation|code|codebase)\b"
    rf"|{_CODE_FILE}"
    rf"|(?:(?!(?:{_DESIGN_NOUN}|if|whether|that|against|for|with|from|to|in|on|of|by|and|or|but|how|why|when|where|what|which)\b)"
    rf"[`'\"]?[A-Za-z0-9_'’-]+[`'\"]?\s+){{1,5}}in\s+{_CODE_FILE}"
    r")",
    re.IGNORECASE,
)
_DESIGN_CRITIQUE_RE = re.compile(
    r"(?:"
    r"\b(?:review|critique|challenge|evaluate|assess|audit|look\s+over|feedback\s+on|comment\s+on)\s+"
    r"(?:(?:the|this|that|our|my|a|an)\s+)?"
    r"(?:(?!(?:the|this|that|our|my|a|an|if|whether|against|for|with|from|to|in|on|of|by|and|or|but|how|why|when|where|what|which|"
    r"changes?|edits?|modifications?|updates?|implementation|code|codebase|matches?|implements?|satisfies?|conforms?|follows?)\b)"
    r"[A-Za-z0-9][A-Za-z0-9_-]*\s+){0,6}"
    r"(?:design(?:\s+(?:doc|document|spec|specification|proposal|plan|draft))?"
    r"|architecture(?:\s+(?:doc|document|proposal|spec|specification|design))?"
    r"|rfc|adr|technical\s+(?:spec|specification|design|proposal))\b"
    r"|\b(?:design|architecture|rfc|adr)\s+(?:review|critique|audit|evaluation|assessment)\b"
    r")",
    re.IGNORECASE,
)
_DESIGN_CONTEXT_RE = re.compile(r"\b(?:design|architecture|rfc|adr|proposal)\b", re.IGNORECASE)
_DESIGN_REF_PHRASE = rf"(?:(?:{_DESIGN_NOUN}|technical)\s+){{1,2}}(?:doc(?:ument)?\s+)?"
_REFERENCE_PREFIX_RE = re.compile(
    r"(?:"
    r"\b(?:against|per|implementing|implements|matching|matches|satisfying|satisfies|"
    r"(?<!the\s)following|follows|conforms?\s+to|conforming\s+to|conformance\s+(?:to|with)|"
    r"adheres?\s+to|adhering\s+to|compared\s+(?:to|with)|according\s+to|"
    r"described\s+in|defined\s+in|documented\s+in|specified\s+in|implementation\s+of)\s+"
    rf"(?:(?:the|this|that|our|my|a|an)\s+)?(?:{_DESIGN_REF_PHRASE}(?:(?:in|at)\s+)?|(?:doc(?:ument)?\s+)?(?:(?:in|at)\s+)?)?"
    rf"|\b(?:the|this|that|our|my)\s+{_DESIGN_REF_PHRASE}(?:is|lives)\s+(?:in|at)\s+"
    r")[`'\"]?(?:\./)?$",
    re.IGNORECASE,
)
_ISSUE_REVIEW_RE = re.compile(
    r"(?:"
    r"https?://[^\s]+/issues/\d+\b"
    r"|\bissues?\s*#?\d+\b"
    r"|\b(?:review|critique|audit|check|inspect|look\s+(?:over|at))\s+#\d+\b"
    r")",
    re.IGNORECASE,
)
_DIRECT_PATH_REVIEW_RE = re.compile(
    r"\b(?:review|critique|audit|inspect|look\s+(?:over|at))\s+"
    r"(?:(?:the|this|that|our|my)\s+)?"
    rf"(?:[A-Za-z0-9_'’-]+\s+){{0,4}}(?:in\s+)?{_FILE_PATH}",
    re.IGNORECASE,
)


def _unpinned_design_critique(state: RunState) -> bool:
    """True when an unpinned request critiques a design document/architecture rather than a PR/branch/diff (#4629)."""
    if (state.get("settings") or {}).get("review_only"):
        return False
    if (state.get("workflow") or {}).get("kind") in WORKFLOWS:
        return False
    turns = state.get("turns") or []
    feedback = [row for row in state.get("brief_feedback") or [] if isinstance(row, dict)]
    answers = [row for row in (state.get("answers") or {}).values() if isinstance(row, dict)]
    previous: dict = {}
    if turns and isinstance(turns[-1], dict):
        turn = turns[-1]
        raw_previous = turn.get("previous")
        previous = raw_previous if isinstance(raw_previous, dict) else {}
        texts = [str(turn.get("say") or "")]
        event_id = turn.get("event_id")
        start_fb = next((i + 1 for i, row in enumerate(feedback) if row.get("id") == event_id), len(feedback))
        feedback = feedback[start_fb:]
        events = state.get("user_events") or []
        start_ev = next(
            (i + 1 for i, row in enumerate(events) if isinstance(row, dict) and row.get("id") == event_id),
            len(events),
        )
        turn_events = events[start_ev:]
        answers = [row for row in answers if row in turn_events]
    else:
        texts = [str(state.get("task") or "")]
    texts.extend(str(row.get("text") or "") for row in feedback)
    texts.extend(str(row.get("text") or "") for row in answers if row.get("kind") != "delegated")
    text = "\n".join(part.strip() for part in texts if part.strip())
    if not text or _VCS_REVIEW_RE.search(text) or _PRIMARY_CODE_REVIEW_RE.search(text):
        return False
    if _DESIGN_CRITIQUE_RE.search(text):
        return True
    paths = [path for path in linked_designs.extract_paths(text) if PurePosixPath(path).name.lower() != "readme.md"]
    has_context = bool(_DESIGN_CONTEXT_RE.search(text))
    saw_reference_path = False
    for path in paths:
        positions = [match.start() for match in re.finditer(re.escape(path), text, re.IGNORECASE)]
        if positions and all(_REFERENCE_PREFIX_RE.search(text[max(0, pos - 120) : pos]) for pos in positions):
            saw_reference_path = True
            continue
        parts = PurePosixPath(path).parts
        if has_context or any(_DESIGN_PATH_SEGMENT.search(part) for part in (*parts[:-1], PurePosixPath(path).stem)):
            return True
    if previous.get("workflow") == "design":
        return not (saw_reference_path or _ISSUE_REVIEW_RE.search(text) or _DIRECT_PATH_REVIEW_RE.search(text))
    return False


def named_by_requirements(report: dict, state: RunState | None = None) -> str | None:
    """The job a Requirements report names (#1846), or None when it names none yet.

    Requirements reads the request before the job is known, so its report says which of the five
    jobs it understood; that replaces a second model call to recognize it. An unpinned design
    critique that Requirements labels ``review`` routes to ``design`` instead (#4629), while
    explicitly pinned ``--workflow`` / ``--review-only`` runs and PR/branch/diff/patch reviews
    keep ``review``."""
    named = (report or {}).get("job")
    if named not in WORKFLOWS:
        return None
    if named == "review" and state is not None and _unpinned_design_critique(state):
        return "design"
    return named


def from_requirements(state: RunState, report: dict, record: dict | None = None) -> None:
    """Start the job Requirements named: the build pipeline's entry, every kind alike (#3010).

    The record keeps ``source: "model"``: a model decided the kind, here the Requirements stage. A
    report that names no job is planned as a build (#1860). A build's design document counts only
    when it exists in the workspace (approved_design). In an adaptive run, Requirements judges the
    request's clarity (adaptive.requirements_judge_clarity), which a small task's Tester and
    Completion Reviewer levels read (autocode_review_effort.small_clear)."""
    named = named_by_requirements(report, state)
    outcome = str(report.get("intended_outcome") or "").strip().rstrip(".")
    value = {
        "workflow": named or "build",
        "reason": "Requirements understood: " + (outcome or "no outcome stated")
        if named
        else "Requirements named no job; planned as a build",
        "signals": [],
        "design_document": str(report.get("design_document") or ""),
        **({"clarity": report["clarity"]} if report.get("clarity") in adaptive.CLARITY else {}),
    }
    _start(state, value, record or {})
    state["workflow"]["named_by"] = REQUIREMENTS_STAGE


def pin(state: RunState, kind: str) -> None:
    """The user named the kind of job (``--workflow``) before the run's first stage ran.

    The kind only labels the run: it takes the same path as every other (#3010). On a run that
    begins at Requirements (begin_requirements), the run still gathers its requirements first."""
    if kind not in WORKFLOWS:
        raise ValueError(f"Unknown workflow {kind!r}; expected one of {WORKFLOWS}")
    current = state.get("workflow") or {}
    unnamed = not current.get("kind") or current.get("source") == "default"
    if "then" not in current or not unnamed or _turn_stages(state):
        why = f"This run already runs as {current['kind']!r}" if current.get("kind") else "This run predates job naming"
        raise ValueError(
            f"{why}; --workflow applies before the job is named. Start a new run with --workflow {kind} instead"
        )
    state["workflow"] = {
        "kind": kind,
        "reason": "Named by the user with --workflow",
        "signals": [],
        "source": "user",
        "output": None,
        "then": current["then"],
        **({"brief_size": current["brief_size"]} if "brief_size" in current else {}),
    }
    state["status"] = "RUNNING"


def _turn_stages(state: RunState) -> list:
    """The stage records of the current turn: since the newest follow-up was said, else the whole run."""
    turns = state.get("turns") or []
    start = turns[-1].get("stage_index") if turns else 0
    return list((state.get("stages") or [])[start if isinstance(start, int) else 0 :])


def ran_this_turn(state: RunState, stage: str) -> bool:
    """Whether ``stage`` already ran in the current turn (an earlier turn's run belongs to its own job)."""
    return any(isinstance(row, dict) and row.get("stage") == stage for row in _turn_stages(state))


def approval_note(state: RunState) -> str:
    """The job kind for the plan the user is asked to approve: what it is, why, and how to correct it ('' before it is named).

    The kind is stated where the user approves, with the way out (a run's kind is fixed once it is
    named, so a wrong one is corrected by a new run)."""
    found = state.get("workflow") or {}
    if not found.get("kind"):
        return ""
    reason = (found.get("reason") or "").strip().rstrip(".") or "no reason given"
    if found.get("source") == "user":
        why = "named by you with --workflow"
    elif found.get("source") == "default":
        why = "every task without a Requirements stage is planned as a build"
    elif found.get("named_by") == "requirements_gather":
        why = reason  # already "Requirements understood: …" (#1846)
    else:
        why = "recognized: " + reason  # a run an earlier runtime's job recognizer named
    return (
        f"Job kind: {found['kind']} ({why}). Not what you meant? Do not approve; start a new run with "
        f"--workflow {'|'.join(WORKFLOWS)}."
    )


def approved_design(state: RunState, value: dict) -> str:
    """The approved design a build asks to implement, if Requirements named one that exists.

    In a follow-up, only a design the previous turn produced, or one its design review approved
    (``buildable``), counts: anything else Requirements names is dropped, and the build gathers
    requirements as usual."""
    design = str(value.get("design_document") or "").strip()
    if value.get("workflow") != "build" or not design:
        return ""
    turns = state.get("turns") or []
    if turns and design not in buildable((turns[-1].get("previous") or {}).get("design")):
        return ""
    return design if workspace_file(state.get("workspace") or ".", design) else ""


def buildable(design: dict | None) -> list[str]:
    """The documents a follow-up may build as approved: the ones a design turn produced, or the
    design a design review approved (a review that requested changes approved nothing)."""
    design = design or {}
    if design.get("mode") == "propose":
        return [str(path) for path in design.get("documents") or []]
    if design.get("mode") == "review" and design.get("verdict") == "approve" and design.get("design_under_review"):
        return [str(design["design_under_review"])]
    return []


def workspace_file(workspace, path) -> bool:
    """A regular file at the relative ``path`` inside ``workspace``. A symbolic link is refused even
    when it resolves inside: its target can change, and one outside would be read as the design."""
    relative = Path(str(path or ""))
    if not str(path or "").strip() or relative.is_absolute() or ".." in relative.parts:
        return False
    root, target = Path(workspace or "."), Path(workspace or ".") / relative
    try:
        return target.is_file() and not target.is_symlink() and target.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def planner_stage(state: RunState) -> str:
    """Where a workflow hands over to planning: the Planner's first stage in the saved flow."""
    return "plan" if roles.planning_flow(state) == "v2" else "draft_plan"


def kind(state: RunState) -> str | None:
    """The run's kind of job, or None before it is named (and for runs that predate naming it)."""
    return (state.get("workflow") or {}).get("kind")
