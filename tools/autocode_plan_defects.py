"""Keep a plan's own defects out of the person's questions (#3818).

A planning stage sometimes asks the person whether the plan will be corrected: two of its parts
contradict each other, or a criterion cannot be carried out as written (an HTTP/2 PING test with a
nine-byte payload). Such a question has one answer a person could give, "correct it", and it costs a
round trip or, unattended, the whole run. The plan is the Planner's to correct.

A stage asks such a question with ``kind="plan_defect"`` and names, in its question or why, the ids of
the acceptance criteria or milestones it is about. The label alone settles nothing: the runner checks
that at least one named id is a criterion or milestone of the plan the stage returned. What AutoCode
records is a correction request it writes itself, never one of the question's options: the Planner
revises those parts so they agree and can be carried out, keeping every requested outcome, and ordinary
plan review and the person's plan approval follow. The decision is a ``technical_decision`` event
(``settled_as: plan_defect``), the receipt the Planner, the Plan Reviewer and the revision guard already
read for AutoCode's own defaults (autocode_technical_questions).

A ``plan_defect`` question AutoCode does not settle reaches the person as an ordinary decision, with the
reason in its why: one that names no part of the plan, one about a rejected-assumption obligation, or a
second plan defect after AutoCode settled one since the person last answered, so a Planner that cannot
correct its plan never loops.
"""

from __future__ import annotations

import copy
import re
import sys
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_requirement_cues as requirement_cues
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_suite_flakes as suite_flakes
    from . import autocode_util as util
except ImportError:
    import autocode_requirement_cues as requirement_cues
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_suite_flakes as suite_flakes
    import autocode_util as util

KIND = "plan_defect"
SCOPE_REPLAN_KIND = "plan_scope_replan"
GRANT_KIND = "plan_defect_grant"
STALLED_STATUS = "PAUSED_PLANNING_STALLED"
MAX_DEFECT_ROUNDS = 1
# Runner-synthesized pre-approval checks (#4015, #4627) get one pass per question without spending reviewer defect rounds.
SINGLE_ROUND_IDS = frozenset({"plan-tool-boundary", "plan-guard-base", "plan-worktree-git-inventory"})
# The person's input that starts a new round. Approving the corrected plan is one: a defect found after
# it (the tool boundary refusing an approved plan's command) is a new correction, not the same loop.
USER_INPUT = ("answer", "brief_feedback", "goal_edit", "goal_approval")


def active_scope_replan(state: RunState, previous_contract: dict | None = None) -> bool:
    """Whether an Investigator ``plan_scope_replan`` or runner ``assignment_scope_correction`` is active.

    Cleared as soon as a newer ``goal_approval`` event follows it, so later user-initiated revisions keep
    the ordinary contract-revision rules.
    """
    if (
        isinstance(previous_contract, dict)
        and previous_contract.get("origin") == "assignment_scope_correction"
        and previous_contract.get("approval_status") == "draft"
    ):
        return True
    prefix = (
        f"r{previous_contract.get('revision')}:"
        if isinstance(previous_contract, dict) and previous_contract.get("revision") is not None
        else None
    )
    for event in reversed(state.get("user_events") or []):
        if not isinstance(event, dict):
            continue
        if event.get("actor") == "user_cli" and event.get("kind") == "goal_approval":
            return False
        if event.get("kind") == "technical_decision" and event.get("actor") == "autocode":
            if event.get("settled_as") != SCOPE_REPLAN_KIND:
                continue
            if prefix is None or str(event.get("contract_token") or "").startswith(prefix):
                return True
    return False


def _criterion_ids(body) -> set[str]:
    return {
        row["id"]
        for row in (body or {}).get("acceptance_criteria") or []
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
    }


def plan_ids(body) -> set[str]:
    """The ids of the plan's acceptance criteria, milestones, and initial_task milestone."""
    ids = {
        row["id"]
        for key in ("acceptance_criteria", "milestones")
        for row in (body or {}).get(key) or []
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
    }
    first = (body or {}).get("initial_task")
    if isinstance(first, dict) and isinstance(first.get("milestone_id"), str) and first["milestone_id"].strip():
        ids.add(first["milestone_id"].strip())
    return ids


def _names_id(text: str, ident: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(ident) + r"(?![A-Za-z0-9_])", text))


def named_parts(question, body) -> list[str]:
    """The plan's criterion and milestone ids the question names as whole words in its question or why."""
    text = " ".join(str(question.get(key) or "") for key in ("question", "why"))
    return sorted(ident for ident in plan_ids(body) if _names_id(text, ident))


_CONTRACT_RECONCILIATION_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:"
    r"supersedes|affected_paths|permission_boundaries|validation_plan|scope_exclusions|initial_task"
    r")(?![A-Za-z0-9_])"
    r"|[A-Za-z0-9_./-]+::[A-Za-z0-9_.:-]+"
    r"|\bsupersed(?:e|ed|es|ing)\b[^.\n]{0,80}\btests?\b"
    r"|\btests?\b[^.\n]{0,80}\bsupersed(?:e|ed|es|ing)\b",
    re.IGNORECASE,
)

_DECIMAL_BEHAVIOR_RE = re.compile(
    r"\b(?:int(?:eger)?s?|numbers?|format(?:s|ted|ting)?|pars(?:e[sd]?|ing)|convert(?:s|ed|ing)?|conversion)\b"
)
_DIGIT_COUNT_RE = re.compile(r"\b(\d[\d,_]*|[a-z]+)([-\s]+thousand)?\+?[-\s]+(?:decimal[-\s]+)?digits?\b")
_DIGIT_WORDS = {
    word: n
    for n, word in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"])
}
_DECIMAL_LIMIT_LABEL = "decimal/integer string conversion limit"

# Named interpreter/runtime safety limits that must stay out of blocking questions unless explicitly
# anchored in the brief, saved user answers, or feedback (#4626).
_RUNTIME_LIMIT_FAMILIES: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        _DECIMAL_LIMIT_LABEL,
        re.compile(
            r"int_max_str_digits\b"
            r"|\b4,?300[- ]digits?\b"
            r"|\bdecimal(?:\s+(?:int|integer|str|string))?(?:\s+to[- ]string)?\s+(?:conversion\s+)?limit\b"
            r"|\bstr(?:ing)?\s+conversion\s+(?:digit\s+)?limit\b"
            r"|\bdigit\s+(?:conversion\s+)?limit\b"
            r"|\binterpreter['’]?s\s+(?:decimal|int|integer)\s+(?:(?:str|string)\s+)?(?:conversion\s+)?limit\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"int_max_str_digits\b"
            r"|\b10\*\*(?:4[3-9]\d{2}|[5-9]\d{3}|[1-9]\d{4,})\b"
            r"|\b(?:digit|decimal(?:\s+(?:str|string))?)(?:\s+conversion)?\s+limit\b"
            r"|\b(?:int(?:eger)?|str(?:ing)?)\s+conversion\s+limit\b"
            r"|\bexceed(?:ing|s)?\s+(?:the\s+|python['’]?s\s+)?(?:interpreter|decimal|digit|(?:sys\.)?(?:get_|set_)?int_max_str_digits)",
            re.IGNORECASE,
        ),
    ),
    (
        "recursion limit",
        re.compile(
            r"\brecursion\s+limit\b|(?:get|set)recursionlimit\b|\bmaximum\s+recursion\s+depth\b"
            r"|\bstack\s+(?:overflow|depth)\s+limit\b"
            r"|\bbeyond\s+(?:the\s+|python['’]?s\s+)?(?:recursion|stack)\s+limit\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\brecursion\s+limit\b|(?:get|set)recursionlimit\b|\bmaximum\s+recursion\s+depth\b"
            r"|\bRecursionError\b|\bstack\s+(?:overflow|limit|depth)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "interpreter or runtime safety limit",
        re.compile(
            r"\bbeyond\s+(?:the\s+|python['’]?s\s+)?(?:interpreter|runtime)\s+(?:safety\s+)?limit\b", re.IGNORECASE
        ),
        re.compile(r"\b(?:interpreter|runtime)\s+(?:safety\s+)?limit\b", re.IGNORECASE),
    ),
)

_TEST_EDIT_VERB_RE = re.compile(
    r"\b(?:replace|modify|edit|change|increase|lengthen|relax|remove|rewrite|adjust|update)\b",
    re.IGNORECASE,
)
_FLAKY_MENTION_RE = re.compile(r"\b(?:flak(?:y|iness)|intermittent(?:ly)?|timing\s+(?:race|flake))\b", re.IGNORECASE)
_EXPLICIT_FLAKY_BRIEF_RE = re.compile(
    r"\b(?:flak(?:y|iness)|timing\s+(?:wait|test|race|flake)|pre[- ]existing\s+flak)\b",
    re.IGNORECASE,
)
# Matches proposals to alter a wait/sleep inside a test (not product timeouts or retry delays).
_TEST_WAIT_EDIT_RE = re.compile(
    r"\b(?:replace|modify|edit|increase|lengthen|relax|remove|rewrite|adjust|update)\b"
    r"[^.\n]{0,80}\b(?:\d+\s*(?:ms|s|sec|seconds?)\s+)?(?:wait|sleep)\b"
    r"[^.\n]{0,60}\b(?:in|of|for)\s+(?:the\s+|an?\s+)?(?:existing\s+|suite\s+|flaky\s+)?tests?\b"
    r"|\b(?:replace|modify|edit|increase|lengthen|relax|remove|rewrite|adjust|update)\b"
    r"[^.\n]{0,60}\b(?:the\s+|an?\s+)?(?:flaky|existing|suite)\s+tests?\b"
    r"[^.\n]{0,60}\b(?:wait|sleep|timing)\b",
    re.IGNORECASE,
)
_FLAKY_TEST_EDIT_RE = re.compile(
    r"\b(?:replace|modify|edit|change|increase|lengthen|relax|remove|rewrite|adjust|update)\b"
    r"[^.\n]{0,120}\b(?:flak(?:y|iness)|timing\s+(?:wait|test|race)|wait|sleep)\b"
    r"|\b(?:flak(?:y|iness)|timing\s+(?:wait|test|race))\b"
    r"[^.\n]{0,120}\b(?:replace|modify|edit|change|increase|lengthen|relax|remove|rewrite|adjust|update)\b",
    re.IGNORECASE,
)


def _question_text(question: dict) -> str:
    parts = [str(question.get("question") or ""), str(question.get("why") or "")]
    parts.extend(str(opt) for opt in (question.get("options") or []) if str(opt).strip())
    return "\n".join(part for part in parts if part.strip())


def unanchored_runtime_limit_refusal(question: dict, source_texts) -> str | None:
    """Refuse a blocking question about an interpreter/runtime safety limit absent from human sources (#4626)."""
    if source_texts is None:
        return None
    qtext = _question_text(question)
    if not qtext:
        return None
    joined = "\n".join(str(text) for text in source_texts if text)
    qid = str(question.get("id") or "?")
    for label, question_re, anchor_re in _RUNTIME_LIMIT_FAMILIES:
        if not question_re.search(qtext):
            continue
        anchored = bool(anchor_re.search(joined))
        if not anchored and label == _DECIMAL_LIMIT_LABEL:
            # A size is evidence only for the numeric operation it qualifies, never another sentence or answer.
            anchored = any(
                (Decimal(count.replace(",", "")) if count[0].isdigit() else _DIGIT_WORDS.get(count, 0))
                * (1000 if thousands else 1)
                >= sys.int_info.default_max_str_digits
                for clause in re.split(r"[.!?;\n]", joined.lower())
                if _DECIMAL_BEHAVIOR_RE.search(clause)
                for count, thousands in _DIGIT_COUNT_RE.findall(clause)
            )
        if not anchored:
            return (
                f"Question {qid} asks about behavior beyond an interpreter or runtime safety limit ({label}) "
                "not requested in the brief or saved answers; stay within standard interpreter limits and drop "
                "the unrequested hypothetical instead of asking the person"
            )
    return None


def unrelated_flaky_test_refusal(question: dict, source_texts, flaky_tests=()) -> str | None:
    """Refuse a question proposing to modify or relax an unrelated pre-existing flaky test (#4626)."""
    if source_texts is None:
        return None
    qtext = _question_text(question)
    if not qtext:
        return None
    joined = "\n".join(str(text) for text in source_texts if text)
    if _EXPLICIT_FLAKY_BRIEF_RE.search(joined):
        return None
    qid = str(question.get("id") or "?")
    # Check observed baseline-flaky tests first (authoritative runner observation), supporting Python and Go test IDs.
    for test_name in flaky_tests or ():
        if not isinstance(test_name, str) or not test_name.strip():
            continue
        leaf = re.split(r"[./]|::", test_name.strip())[-1]
        mentions_test = test_name in qtext or (len(leaf) >= 4 and re.search(rf"\b{re.escape(leaf)}\b", qtext))
        requested = test_name in joined or (len(leaf) >= 4 and re.search(rf"\b{re.escape(leaf)}\b", joined))
        if mentions_test and not requested and (_TEST_EDIT_VERB_RE.search(qtext) or _FLAKY_TEST_EDIT_RE.search(qtext)):
            return (
                f"Question {qid} proposes editing unrelated pre-existing flaky test {test_name}; "
                "retain the baseline flake evidence without modifying unrelated suite tests or asking the person"
            )
    # Refuse unanchored proposals to edit a flaky test or replace a timing wait/sleep inside a test (not product timeouts).
    is_flaky_edit = bool(
        _FLAKY_MENTION_RE.search(qtext)
        and _FLAKY_TEST_EDIT_RE.search(qtext)
        and re.search(r"\b(?:tests?|suite)\b", qtext, re.I)
    )
    is_test_wait_edit = bool(_TEST_WAIT_EDIT_RE.search(qtext))
    if (is_flaky_edit or is_test_wait_edit) and not re.search(r"\b(?:\d+\s*ms\b|sleep|timing\s+wait)\b", joined, re.I):
        return (
            f"Question {qid} proposes editing an unrelated pre-existing flaky test; "
            "retain the baseline flake evidence without modifying unrelated suite tests or asking the person"
        )
    return None


def scope_question_refusal(question: dict, source_texts, flaky_tests=()) -> str | None:
    """Shared scope gate refusing unanchored runtime-limit hypotheticals and unrelated flaky-test edits (#4626)."""
    return unanchored_runtime_limit_refusal(question, source_texts) or unrelated_flaky_test_refusal(
        question, source_texts, flaky_tests
    )


def is_contract_reconciliation(question: dict) -> bool:
    """Whether ``question`` asks the person how to reconcile contract fields or existing tests (#4498)."""
    parts = [str(question.get("question") or "")]
    parts.extend(str(opt) for opt in (question.get("options") or []) if str(opt).strip())
    return bool(_CONTRACT_RECONCILIATION_RE.search("\n".join(parts)))


def is_human_decision_capable(question: dict, *, source_texts=None, flaky_tests=()) -> bool:
    """Whether ``question`` frames a genuine non-technical choice with >= 2 options and a default (#4468, #4498, #4626)."""
    if (
        question.get("category") == "technical"
        or is_contract_reconciliation(question)
        or scope_question_refusal(question, source_texts, flaky_tests) is not None
    ):
        return False
    options = [str(opt).strip() for opt in (question.get("options") or []) if str(opt).strip()]
    return len(options) >= 2 and bool(str(question.get("proposed_default") or "").strip())


def question_refusal(
    body,
    *,
    exempt: set[str] | frozenset[str] = frozenset(),
    greenfield: bool = False,
    source_texts=None,
    flaky_tests=(),
) -> str | None:
    """Refuse non-plan_defect questions that lack options/defaults, ask contract bookkeeping, ask unanchored runtime-limit hypotheticals, propose editing unrelated flaky tests, or expose internal milestones when ``milestones=[]`` (#4468, #4476, #4482, #4498, #4626)."""
    if not isinstance(body, dict):
        return None
    questions = body.get("open_blocking_questions") or []
    first = body.get("initial_task")
    initial_mid = (
        first["milestone_id"].strip()
        if isinstance(first, dict) and isinstance(first.get("milestone_id"), str) and first["milestone_id"].strip()
        else ""
    )
    empty_milestones = body.get("milestones") == []
    criteria_ids = _criterion_ids(body)
    for question in questions:
        if not isinstance(question, dict):
            continue
        kind = question.get("kind") or "decision"
        if kind == KIND:
            continue
        qid = str(question.get("id") or "?")
        if qid not in exempt and kind != "discoverable":
            if refused := scope_question_refusal(question, source_texts, flaky_tests):
                return refused
            options = [str(opt).strip() for opt in (question.get("options") or []) if str(opt).strip()]
            default = str(question.get("proposed_default") or "").strip()
            convention_ref = str(question.get("convention_ref") or "").strip()
            tech_settleable = (
                question.get("category") == "technical" and bool(default) and (bool(convention_ref) or greenfield)
            )
            if not tech_settleable and is_contract_reconciliation(question):
                return (
                    f"Question {qid} asks the person how to reconcile the plan's contract or existing tests; "
                    "settle it from the brief and existing tests (drop unrequested additions that break an existing "
                    "test, or list only requested assertion updates in supersedes) or use kind='plan_defect'"
                )
            if not (tech_settleable or len(options) >= 2):
                if question.get("category") == "technical":
                    return (
                        f"Technical question {qid} cannot be asked without at least two concrete options, "
                        "or a proposed_default with convention_ref; use kind='plan_defect' for a plan defect"
                    )
                return (
                    f"Question {qid} cannot reach the person without at least two concrete options; "
                    "use kind='plan_defect' when the plan itself is incomplete (#4476, #4482)"
                )
        if empty_milestones and initial_mid and initial_mid not in criteria_ids:
            text = " ".join(str(question.get(key) or "") for key in ("question", "why"))
            if _names_id(text, initial_mid):
                return f"Question {qid} names milestone {initial_mid} while milestones=[]; use kind='plan_defect' or describe the behavior without internal milestone IDs"
    return None


def already_settled_id(state: RunState, question_id: str) -> bool:
    """Whether ``question_id`` (or an unkeyed legacy plan defect) was already settled since the person's last input."""
    for event in reversed(state.get("user_events") or []):
        if not isinstance(event, dict):
            continue
        if event.get("actor") == "user_cli" and event.get("kind") in USER_INPUT:
            break
        if (
            event.get("kind") == "technical_decision"
            and event.get("settled_as") == KIND
            and event.get("question_id") in (question_id, None, "")
        ):
            return True
    return False


def settled_rounds(state: RunState) -> int:
    """Number of distinct non-runner plan-defect correction passes since the person's last answer, feedback or approval."""
    tokens: set[str] = set()
    grants = 0
    for index, event in enumerate(reversed(state.get("user_events") or [])):
        if not isinstance(event, dict):
            continue
        if event.get("actor") == "user_cli" and event.get("kind") in USER_INPUT:
            break
        if event.get("kind") != "technical_decision":
            continue
        if event.get("settled_as") == GRANT_KIND:
            grants += 1
        elif event.get("settled_as") == KIND and event.get("question_id") not in SINGLE_ROUND_IDS:
            token = str(event.get("contract_token") or f"event:{index}")
            tokens.add(token)
    return max(0, len(tokens) - grants)


def settled_this_round(state: RunState) -> bool:
    """Whether AutoCode has settled a plan defect since the person's last answer, feedback or approval."""
    return settled_rounds(state) > 0 or any(already_settled_id(state, qid) for qid in SINGLE_ROUND_IDS)


def _display_parts(parts: list[str], body) -> list[str]:
    if not isinstance(body, dict) or body.get("milestones"):
        return parts
    first = body.get("initial_task")
    initial_mid = (
        first["milestone_id"].strip()
        if isinstance(first, dict) and isinstance(first.get("milestone_id"), str) and first["milestone_id"].strip()
        else ""
    )
    if not initial_mid:
        return parts
    criteria_ids = _criterion_ids(body)
    return ["initial_task" if part == initial_mid and part not in criteria_ids else part for part in parts]


def correction(question, parts, body=None) -> str:
    shown = _display_parts(parts, body)
    asked = str(question.get("question") or "").strip()
    why = str(question.get("why") or "").strip()
    detail = f"{asked} ({why})" if asked and why else (asked or why)
    return (
        "Correct the plan instead of asking the person: "
        + detail
        + " Revise "
        + ", ".join(shown)
        + " so the plan's parts agree with each other and every acceptance criterion can be "
        "carried out as written, keeping every outcome the person asked for. "
        "Drop any unrequested addition that breaks an existing test rather than superseding that test; "
        "when the brief or saved answers change behavior an existing test asserts, list only that test in "
        "supersedes (updating affected_paths, deliverables and permission_boundaries as needed) and keep its "
        "remaining assertions. If the correction needs a choice only the person can make, ask that choice as a "
        "decision question."
    )


def _asked(question, reason):
    """A plan defect AutoCode did not settle, asked as the ordinary decision it now is."""
    return {**question, "kind": "decision", "why": reason + " " + str(question.get("why", ""))}


def settle(state: RunState, questions, body, contract_token):
    """Record AutoCode's correction for each plan-defect question and return the questions the person answers."""
    obligations = {row["id"] for row in state.get("deferred_obligations", []) if row.get("status") != "resolved"}
    rounds = settled_rounds(state)
    sources = requirement_cues.source_texts(state)
    flaky_tests = suite_flakes.observed_flaky_tests(state)
    human = []
    stalled: list[dict] = []
    for question in questions:
        if question.get("kind") != KIND:
            human.append(question)
            continue
        parts = named_parts(question, body)
        can_ask_human = is_human_decision_capable(question, source_texts=sources, flaky_tests=flaky_tests)
        qid = str(question.get("id") or "")
        within_budget = (
            (not already_settled_id(state, qid)) if qid in SINGLE_ROUND_IDS else (rounds < MAX_DEFECT_ROUNDS)
        )
        if qid not in obligations and within_budget:
            target_parts = parts or ([] if can_ask_human else ["goal_contract"])
            if not target_parts:
                human.append(_asked(question, "It names no acceptance criterion or milestone of the plan."))
                continue
            state.setdefault("user_events", []).append(
                {
                    "kind": "technical_decision",
                    "actor": "autocode",
                    "settled_as": KIND,
                    "at": util.now(),
                    "question_id": question["id"],
                    "question": copy.deepcopy(question),
                    "plan_parts": target_parts,
                    "text": correction(question, target_parts, body),
                    "reason": "The question asks whether the plan will be corrected, and the parts it names are in "
                    "the plan, so the Planner corrects them and the person approves the corrected plan.",
                    "contract_token": contract_token,
                }
            )
            continue
        if can_ask_human:
            reason = (
                "It concerns an assumption the person rejected."
                if question.get("id") in obligations
                else "AutoCode already asked the Planner to correct the plan this round."
            )
            human.append(_asked(question, reason))
        else:
            stalled.append(question)
    if stalled:
        first = stalled[0]
        run_status.pause(
            state,
            STALLED_STATUS,
            f"Planning could not resolve technical plan defect {first.get('id', '?')} within "
            f"{MAX_DEFECT_ROUNDS} correction passes: {str(first.get('question') or '').strip()}",
            next_stage="requirements" if roles.planning_flow(state) == "v2" else "draft_plan",
            pending_questions=[],
        )
    return human
