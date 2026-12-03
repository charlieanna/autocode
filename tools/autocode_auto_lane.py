"""Auto lane: the fast lane for a small, clear plan and the slow lane otherwise (owner decision 2026-11-29).

The person picks the slow lane or the fast lane (autocode_fast_lane) when they know the task. ``--auto-lane``
(the "Auto" run mode, the mode a client offers first) leaves that choice to AutoCode, which makes it once, from
the Planner's first complete draft, with facts read from the run and never asked of a model:

- Requirements judged the request clear (``workflow.clarity``);
- the job is a build or a bug fix (``workflow.kind``), the kinds the paired runs measured;
- the draft is small: one milestone at most and four files at most (autocode_adaptive_planning.plan_size);
- it touches no file the run's ``sensitive-paths`` names (autocode_plan_difficulty.sensitive);
- no explicit milestone budget asks for the checkpoints the combined review cannot use.

When all hold, the run takes the fast lane: the combined review policy (autocode_review_routing) is written into
the plan the person approves, and the draft goes to approval without a Plan Reviewer call unless the fast lane
itself needs one (autocode_fast_lane.decide). Otherwise the run keeps the slow lane: the Plan Reviewer, then a
Tester and a Completion Reviewer. A first draft that still asks a question decides nothing; a plan approved before
any draft decided keeps the slow lane. The decision and its reasons are the run's evidence (``settings.auto_lane``).
A later planning cycle (a follow-up) keeps the lane, and its draft skips the Plan Reviewer only when it qualifies too.

The proof the owner asked for before AutoCode may choose (#4251): paired live runs of the same catalog tasks on the
slow and the fast lane, scored by the hidden tests (docs/bugs/auto-lane-paired-runs.md).

Pure over the run state; imports lower-level policy modules only.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_plan_difficulty as plan_difficulty
    from . import autocode_review_routing as review_routing
    from . import autocode_util as util
except ImportError:
    import autocode_adaptive_planning as adaptive
    import autocode_plan_difficulty as plan_difficulty
    import autocode_review_routing as review_routing
    import autocode_util as util

FLAG = "--auto-lane"
SETTING = "auto_lane"
FAST, SLOW = "fast", "slow"
FIRST_DRAFTS = ("planner_draft", "draft_plan")  # the Planner's first draft of a cycle (v3 joint, legacy)
SKIP_TEXT = "auto lane: the plan is small and clear, so it went to you without a Plan Reviewer call"
MEASURED_KINDS = ("build", "bugfix")  # the job kinds the paired runs measured (docs/bugs/auto-lane-paired-runs.md)
REASONS = {
    "not_clear": "Requirements did not judge the request clear",
    "not_measured_kind": "the job is not a build or a bug fix, the kinds the fast lane was measured on",
    "not_small": "the plan is not small (one milestone and at most four files)",
    "sensitive_paths": "the plan touches files the run's sensitive-paths names",
    "milestone_budget": "a milestone time budget was set, which needs the separate checkpoint reviews",
    "not_decided": "the plan was approved before a complete first draft decided the lane",
}


def add_argument(parser) -> None:
    parser.add_argument(
        FLAG,
        action=argparse.BooleanOptionalAction,
        default=None,
        help="New runs, the default: AutoCode picks the lane. A small, clear first plan takes the fast lane (no Plan "
        "Reviewer call, one combined review); any other plan takes the slow lane. The choice and its reasons are "
        "recorded and disclosed in the plan you approve. A run that names --fast-lane, --review-routing, "
        "--milestone-checkpoints, --plan-only or --review-only keeps that choice; --no-auto-lane keeps the slow lane",
    )


def configured(
    settings: dict,
    requested,
    *,
    started: bool,
    fast_requested=None,
    review_requested=None,
    checkpoints=False,
    other_mode=False,
) -> bool:
    """Whether the run lets AutoCode pick the lane. A saved run keeps its choice; a new run takes the flag.

    Auto is a new run's default (owner decision 2026-11-29): a run that names no lane lets AutoCode pick it.
    The person's own lane, review routing, milestone checkpoints or another mode (``other_mode``: Plan only,
    Review only) stays exact, so the default leaves such a run on its choice, and the flag refuses
    ``--fast-lane``, ``--review-routing`` and explicit milestone checkpoints beside it. ``--no-auto-lane`` keeps
    the slow lane.
    """
    saved = bool(settings.get(SETTING))
    if started:
        if requested is not None and bool(requested) != saved:
            raise ValueError(f"{FLAG} is a new-run choice; a saved run keeps its lane")
        return saved
    if requested is None:
        return fast_requested is None and review_requested is None and not checkpoints and not other_mode
    if not requested:
        return False
    if fast_requested is not None:
        raise ValueError(f"{FLAG} picks the lane itself; it cannot run with --fast-lane or --no-fast-lane")
    if review_requested is not None:
        raise ValueError(f"{FLAG} picks the review routing with the lane; it cannot run with --review-routing")
    if checkpoints:
        raise ValueError(f"{FLAG} cannot run with explicit --milestone-checkpoints, which the fast lane cannot use")
    return True


def new_run_settings(settings: dict, requested, **refusals) -> dict:
    """The settings a new run saves: an undecided auto lane, or nothing."""
    if not configured(settings, requested, started=False, **refusals):
        return {}
    return {SETTING: {"enabled": True, "lane": None}}


def _record(state: RunState) -> dict:
    value = (state.get("settings") or {}).get(SETTING)
    return value if isinstance(value, dict) and value.get("enabled") else {}


def enabled(state: RunState) -> bool:
    return bool(_record(state))


def lane(state: RunState) -> str | None:
    """The lane AutoCode chose for this run, or None before it chose (or on a run without the auto lane)."""
    return _record(state).get("lane")


def reasons(state: RunState, body: dict) -> list[str]:
    """Why ``body`` does not qualify for the fast lane; empty when it does."""
    found = []
    workflow = state.get("workflow") or {}
    if workflow.get("clarity") != "clear":
        found.append("not_clear")
    if workflow.get("kind") not in MEASURED_KINDS:
        found.append("not_measured_kind")
    if adaptive.plan_size(body)["size"] != "small":
        found.append("not_small")
    if plan_difficulty.sensitive(state, body):
        found.append("sensitive_paths")
    if ((state.get("settings") or {}).get("budget_origins") or {}).get("milestone_max_seconds") == "user_explicit":
        found.append("milestone_budget")
    return found


def choose(state: RunState, body: dict, origin: str) -> dict | None:
    """The lane decision this draft makes, or None when it makes none. Changes nothing (``commit`` does).

    Only the Planner's first complete draft decides, once per run: a draft that asks a question, a revision and
    every other origin leave the lane as it is.
    """
    if not enabled(state) or lane(state) or origin not in FIRST_DRAFTS or not adaptive.approvable(body):
        return None
    found = reasons(state, body)
    size = adaptive.plan_size(body)
    return {
        "lane": SLOW if found else FAST,
        "skip_plan_review": not found,
        "reasons": found,
        "text": "; ".join(REASONS[reason] for reason in found) or SKIP_TEXT,
        "size": size["size"],
        "signals": size["signals"],
        "clarity": (state.get("workflow") or {}).get("clarity"),
        "origin": origin,
        "at": util.now(),
    }


def combined(decision: dict | None) -> bool:
    """Whether a draft being installed takes the combined review: true only for a fast-lane decision."""
    return decision is not None and decision.get("lane") == FAST


def commit(state: RunState, decision: dict | None) -> None:
    """Record the decision, and switch a fast-lane run to the combined review before anything is approved."""
    if not decision:
        return
    settings = state["settings"]
    settings[SETTING] = {"enabled": True, **decision}
    if decision["lane"] == FAST:
        settings[review_routing.SETTING] = "combined"
        # Combined review cannot use enforced checkpoints (autocode_review_routing.configured).
        settings.setdefault("milestone_checkpoints", {})["enabled"] = False


def settle_at_approval(state: RunState) -> None:
    """A plan approved while the lane is undecided keeps the slow lane, recorded with its reason."""
    if enabled(state) and not lane(state):
        commit(
            state,
            {
                "lane": SLOW,
                "skip_plan_review": False,
                "reasons": ["not_decided"],
                "text": REASONS["not_decided"],
                "origin": "approval",
                "at": util.now(),
            },
        )


def skips_plan_review(state: RunState, body: dict) -> bool:
    """Whether this cycle's first draft may go to approval without a Plan Reviewer, as on the fast lane."""
    return lane(state) == FAST and not reasons(state, body)
