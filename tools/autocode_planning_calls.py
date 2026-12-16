"""The cap on planning's model calls (owner decision 2026-11-12): how many planning has made, against the cap.

Planning is Requirements, the Planner and the Plan Reviewer, with their report repairs and the
Investigator's calls about a planning stage. Every attempt counts, one that timed out or whose answer
was rejected too, and a planning restart keeps the count. Only the person's own new input (an answer,
plan feedback, a message) starts the count again. A new run's cap is 20 calls; at the cap the run pauses
for the person before the next planning call, as the cost cap does, and they raise it
(`--max-planning-calls N`) or remove it (`0`). AutoCode never raises it itself. A run saved before the
cap existed has none.

Pure over the run's saved records: it reads, never writes.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_attempt_ledger as attempts
    from . import autocode_names as names
    from . import autocode_requirements_review as requirements_review
    from . import autocode_roles as roles
except ImportError:
    import autocode_attempt_ledger as attempts
    import autocode_names as names
    import autocode_requirements_review as requirements_review
    import autocode_roles as roles

STATUS = "PAUSED_PLANNING_CALL_LIMIT"
KEY = "planning_calls"  # settings.limits
FLAG = "--max-planning-calls"
DEST = "max_planning_calls"
DEFAULT = 20  # Planning calls of approved November 2026 runs: median 9, p95 19, max 25.
# The person's own new input (including an explicit question delegation, never unattended --skip-requirements).
# Approvals, resumes, limit changes and the runner's own records are not.
RENEWING_KINDS = frozenset(
    {"answer", "delegated", "factual_answer", "brief_feedback", "plan_message", "gate_message", "run_message"}
)
ANSWER_KINDS = frozenset({"answer", "delegated", "factual_answer"})
PEOPLE = frozenset({"user_cli", "user_intervention"})
UNATTENDED_SOURCES = frozenset({"skip_requirements"})
INVESTIGATOR = "investigate_stuck"
RESOLVE_REPAIR = "resolve_repair"
REPAIR_SUFFIX = "_report_repair"


def _time(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed.timestamp() if parsed.utcoffset() is not None else None


_WORD_OR_DIGIT = re.compile(r"[a-z0-9]+")


def _norm(value) -> str:
    return " ".join(_WORD_OR_DIGIT.findall(str(value or "").casefold()))


def planning_stage(stage) -> bool:
    """Whether ``stage`` (a current or a saved legacy name, or its report repair) is a planning stage."""
    if not isinstance(stage, str) or not stage:
        return False
    return names.stage(stage.removesuffix(REPAIR_SUFFIX)) in roles.ALL_PLANNING_STAGES


def cap(state: RunState) -> int | None:
    """The saved cap, or None when the run has none (0, or a run saved before the cap existed)."""
    limits = (state.get("settings") or {}).get("limits")
    saved = limits.get(KEY) if isinstance(limits, dict) else None
    return saved if type(saved) is int and saved > 0 else None


def _records(state: RunState, key: str) -> list:
    """A saved list of records, or none when the saved value is not a list (a damaged state stays readable)."""
    value = state.get(key)
    return value if isinstance(value, list) else []


def _call_moments(state: RunState) -> list[tuple[float | None, ...]]:
    """All timestamps (preserving None for unreadable rows) for every countable planning model call."""
    moments: list[tuple[float | None, ...]] = []
    for group in attempts.groups(state):
        planning_rows = [
            row
            for row in group
            if not row.get("runner_owned")
            and not row.get("dry_run")
            and planning_stage(row.get("original_stage") or row.get("stage"))
        ]
        if not planning_rows:
            continue
        moments.append(tuple(_time(row.get("started_at")) for row in planning_rows))
    for entry in _records(state, "stuck_investigations"):
        if not isinstance(entry, dict) or not entry.get("model") or not planning_stage(entry.get("stage")):
            continue
        moments.append((_time(entry.get("requested_at")),))
    for entry in _records(state, "resolve_repair_history"):
        if (
            not isinstance(entry, dict)
            or not entry.get("model")
            or entry.get("counted_in_stages")
            or not planning_stage(entry.get("stage"))
        ):
            continue
        moments.append((_time(entry.get("requested_at")),))
    return moments


def _counts(moment, since) -> bool:
    # A record without a readable time counts: an unknown is never a call the cap forgets.
    return since is None or moment is None or moment >= since


def _calls_between(moments: list[tuple[float | None, ...]], start: float | None, end: float | None) -> int:
    if end is None:
        return sum(1 for group in moments if any(_counts(m, start) for m in group))
    return sum(
        1 for group in moments if any(m is not None and (start is None or m >= start) and m < end for m in group)
    )


def accounting(state: RunState) -> dict:
    """Pure planning-call budget accounting distinguishing legitimate new cycles from repetition (#4626).

    Walks all countable planning model calls and answer/input events in chronological order. Each event
    in ``RENEWING_KINDS`` receives an explicit ``effect`` (``renewed``, ``same_cycle``, or ``not_renewed``),
    a ``reason`` (``new_user_input``, ``same_pause_batch``, ``confirmation_only``, ``repeated_answer``,
    ``unattended_source``, ``non_human_actor``), the planning calls elapsed before it in the cycle, and the
    cycle number. Hard planning-call limits and exact-plan approvals stay intact.
    """
    moments = _call_moments(state)
    events = [
        (idx, event, _time(event.get("at")))
        for idx, event in enumerate(_records(state, "user_events"))
        if isinstance(event, dict) and event.get("kind") in RENEWING_KINDS
    ]
    events.sort(key=lambda item: (item[2] is None, item[2] if item[2] is not None else 0.0, item[0]))

    seen_qids: set[str] = set()
    seen_questions: set[str] = set()
    seen_review_corrections: set[str] = set()
    seen_messages: set[str] = set()
    cycle = 1
    cycle_start: float | None = None
    renewed_text: str | None = None
    effects: list[dict] = []

    for _, event, moment in events:
        kind = str(event.get("kind") or "")
        actor = event.get("actor")
        source = event.get("source")
        qid = str(event.get("question_id") or event.get("id") or "")
        question_obj = event.get("question")
        question_text = question_obj.get("question") if isinstance(question_obj, dict) else ""
        text = str(event.get("text") or "")
        norm_q = _norm(question_text)
        norm_t = _norm(text)
        calls_before = _calls_between(moments, cycle_start, moment)

        effect = "not_renewed"
        reason = "non_human_actor"
        if actor not in PEOPLE:
            reason = "non_human_actor"
        elif source in UNATTENDED_SOURCES:
            reason = "unattended_source"
        elif (
            kind in ANSWER_KINDS
            and qid.startswith(requirements_review.PREFIX)
            and requirements_review.plain_approval(text)
        ):
            reason = "confirmation_only"
        else:
            if kind in ANSWER_KINDS:
                repeated = bool(
                    (qid and qid in seen_qids)
                    or (qid.startswith(requirements_review.PREFIX) and norm_t and norm_t in seen_review_corrections)
                    or (not qid.startswith(requirements_review.PREFIX) and norm_q and norm_q in seen_questions)
                )
            else:
                repeated = bool(norm_t and norm_t in seen_messages)

            if repeated:
                reason = "repeated_answer"
            else:
                if kind in ANSWER_KINDS:
                    if qid:
                        seen_qids.add(qid)
                    if qid.startswith(requirements_review.PREFIX) and norm_t:
                        seen_review_corrections.add(norm_t)
                    elif not qid.startswith(requirements_review.PREFIX) and norm_q:
                        seen_questions.add(norm_q)
                elif norm_t:
                    seen_messages.add(norm_t)

                if cycle_start is not None and calls_before == 0:
                    effect = "same_cycle"
                    reason = "same_pause_batch"
                elif calls_before == 0:
                    effect = "same_cycle"
                    reason = "no_prior_planning_calls"
                else:
                    effect = "renewed"
                    reason = "new_user_input"
                    cycle += 1
                if moment is not None and (cycle_start is None or moment >= cycle_start):
                    cycle_start = moment
                    renewed_text = event["at"]

        entry = {
            "at": event.get("at"),
            "kind": kind,
            "id": qid or None,
            "actor": actor,
            "effect": effect,
            "reason": reason,
            "calls_before": calls_before,
            "cycle": cycle,
        }
        if source is not None:
            entry["source"] = source
        effects.append(entry)

    used_now = sum(1 for group in moments if any(_counts(m, cycle_start) for m in group))
    return {
        "used": used_now,
        "total_used": len(moments),
        "cap": cap(state),
        "renewed_at": renewed_text,
        "cycles": cycle,
        "answer_effects": effects,
    }


def non_renewing_answer_ids(state: RunState) -> set[str]:
    """Answer IDs whose saved events never renewed or joined a planning-call cycle."""
    effects = accounting(state)["answer_effects"]
    admitted = {
        str(entry["id"]) for entry in effects if entry.get("id") and entry.get("effect") in ("renewed", "same_cycle")
    }
    return {
        str(entry["id"])
        for entry in effects
        if entry.get("id") and entry.get("effect") == "not_renewed" and str(entry["id"]) not in admitted
    }


def renewed_at(state: RunState) -> str | None:
    """When the person last gave new input, which starts the count again; None before any."""
    return accounting(state)["renewed_at"]


def used(state: RunState) -> int:
    """The planning model calls since the person's last new input."""
    return accounting(state)["used"]


def launching(state: RunState) -> bool:
    """Whether the next launch is a planning call: a planning stage, or the Investigator about one."""
    stage = state.get("next_stage")
    if stage == INVESTIGATOR:
        return planning_stage((state.get("stuck_investigation") or {}).get("stage"))
    if stage == RESOLVE_REPAIR:
        return planning_stage((state.get("resolve_repair_request") or {}).get("stage"))
    return planning_stage(stage)


def reached(state: RunState) -> tuple[int, int] | None:
    """(used, cap) when the cap stops the next planning call, else None."""
    limit = cap(state)
    if limit is None or not launching(state):
        return None
    count = used(state)
    return (count, limit) if count >= limit else None


def stop_reason(count: int, limit: int) -> str:
    return (
        f"Planning made {count} model calls since your last answer or feedback, reaching the cap of {limit}; "
        f"raise it with {FLAG} N, or 0 for no cap, to continue"
    )


def view(state: RunState) -> dict:
    """The status view's `planning_calls`: calls counted, cap, renewal time, and answer budget effects when present."""
    acct = accounting(state)
    result = {"used": acct["used"], "cap": acct["cap"], "renewed_at": acct["renewed_at"]}
    if acct["answer_effects"]:
        result["total_used"] = acct["total_used"]
        result["cycles"] = acct["cycles"]
        result["answer_effects"] = acct["answer_effects"]
    return result
