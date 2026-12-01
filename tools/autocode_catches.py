"""What AutoCode's own checks caught, counted from what runs already record (`autocode usage stats`).

A run's checks find problems before it reports done: a Tester or Completion Reviewer finding the Builder then
fixed, a plan the Plan Reviewer sent back, a regression proof that failed and sent the Builder back, an answer
refused because it cited a check that never ran. This module counts them, so a person can see what the checks
did across their runs, the way a token-saving tool shows tokens saved.

  record(state, routes)  the ``catches`` field of one run's ``usage.jsonl`` row: counts only, never a
                         finding's text, a prompt or an output. Saved with the rest of the row at every
                         checkpoint (``autocode_usage_outcomes.ledger_fields``).
  build(rows)            the scorecard over ledger rows, read from the ledger alone, never from ``state.json``.
  format_text(card)      the scorecard as text.

What counts, and what does not:

- Only live runs count (``evidence_provenance`` ``live``); fake and fixture runs are counted apart, by number only.
- **Found and fixed** is a finding in the run's findings ledger (``autocode_findings``) that its reviewer later
  closed as ``resolved`` with evidence. A finding the reviewer ``retracted`` was a false alarm and is shown as
  one. A finding still open is shown as open, whatever the run's state.
- **Plan sent back** is the scoreboard's own rule (``autocode_route_scoreboard.sent_back``): another Planner
  attempt before any Builder, read from the order of a run's attempts, so rows saved before this field count too.
- **Builder sent back** is a task the runner assigned to fix a finding (its ``assigned_history``): each is one
  more Builder round. A row saved before this field falls back to the scoreboard's same-task rule.
- **Unproven change refused** is a source revision whose regression proof failed; a proof run again on the same
  source counts once.
- **Answer citing checks that never ran** is a rejected answer of class ``evidence_not_authenticated``.
- **Reviewed on another model** is a run where a Plan Reviewer, Tester or Completion Reviewer answer the runner
  took came from a model (or backend) no Builder answer in that run came from.

Nothing here estimates time or money saved: those would be guesses, and the scorecard shows counts only.
Pure functions; imports only the scoreboard's attempt helpers and the name tables.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

try:
    from . import autocode_names as names
    from . import autocode_route_scoreboard as scoreboard
except ImportError:
    import autocode_names as names
    import autocode_route_scoreboard as scoreboard

SCHEMA = 1
LIVE = "live"
# Who raised a finding (autocode_findings.SOURCES), as the scorecard names them.
SOURCES = {"tester": "Tester", "task_planner": "Completion Reviewer", "runner": "Runner checks"}
REVIEW_JOBS = frozenset({"Plan Reviewer", "Tester", "Completion Reviewer"})
BUILDER = "Builder"
CLAIM_CLASS = "evidence_not_authenticated"
STATUSES = {"resolved": "fixed", "retracted": "retracted"}
EMPTY = "No live runs in usage.jsonl yet, so nothing is counted."


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _findings() -> dict[str, dict[str, int]]:
    return {label: {"raised": 0, "fixed": 0, "retracted": 0, "open": 0} for label in SOURCES.values()}


def record(state: Mapping[str, Any], routes: Iterable[tuple[str, Mapping[str, Any]]] = ()) -> dict[str, Any]:
    """The run's catches: findings by who raised them and how they ended, regression proofs, independent review.

    ``routes`` holds ``(job, route)`` for each model answer the runner took, where a route has ``provider`` and
    ``model``; the ledger already builds these for its prompt rows."""
    findings = _findings()
    rework: set[str] = set()
    for row in state.get("findings_ledger") or ():
        if not isinstance(row, dict):
            continue
        label = SOURCES.get(str(row.get("source") or ""))
        if label is None:
            continue
        findings[label]["raised"] += 1
        findings[label][STATUSES.get(str(row.get("status") or ""), "open")] += 1
        rework.update(
            str(item["task_id"])
            for item in row.get("assigned_history") or ()
            if isinstance(item, dict) and item.get("task_id")
        )
    # A proof that ran again on the same source (a resume, a recheck) refused the same change once.
    failed = {
        str(_dict(proof).get("source_revision") or index)
        for index, proof in enumerate(state.get("regression_proofs") or ())
        if _dict(proof).get("verdict") == "FAIL"
    }
    passed = sum(_dict(proof).get("verdict") == "PASS" for proof in state.get("regression_proofs") or ())
    builders: dict[str, set[str]] = {"model": set(), "provider": set()}
    reviews: dict[str, set[str]] = {"model": set(), "provider": set()}
    for job, route in routes:
        side = builders if job == BUILDER else reviews if job in REVIEW_JOBS else None
        if side is None:
            continue
        for key in side:
            value = _dict(route).get(key)
            if isinstance(value, str) and value:
                side[key].add(value)
    return {
        "schema": SCHEMA,
        "findings": findings,
        "rework_tasks": len(rework),
        "proofs": {"failed": len(failed), "passed": passed},
        "review": {
            key: bool(builders[key] and reviews[key] - builders[key]) if builders[key] and reviews[key] else None
            for key in ("model", "provider")
        },
    }


def _sent_back(row: Mapping[str, Any]) -> dict[str, int]:
    attempts = scoreboard.model_attempts(dict(row))
    counts = {"plans": 0, "builder": 0}
    for attempt, mark in zip(attempts, scoreboard.sent_back(attempts), strict=True):
        if mark:
            job = attempt.get("job") or names.stage(str(attempt.get("original_stage") or attempt.get("stage") or ""))
            counts["builder" if job == BUILDER else "plans"] += 1
    return counts


def _blank() -> dict[str, Any]:
    return {
        "runs": 0,
        "completed": 0,
        "recorded": 0,
        "findings": _findings(),
        "plans_sent_back": 0,
        "builder_sent_back": 0,
        "proofs_failed": 0,
        "claims_refused": 0,
        "other_model": 0,
        "other_backend": 0,
        "review_known": 0,
    }


def build(rows: list[dict[str, Any]], *, scope: str = "workspace", since: str | None = None) -> dict[str, Any]:
    """The scorecard over ``rows``: live runs counted, others counted apart."""
    totals = _blank()
    left_out: dict[str, int] = {}
    for row in rows:
        provenance = str(row.get("evidence_provenance") or "unknown")
        if provenance != LIVE:
            left_out[provenance] = left_out.get(provenance, 0) + 1
            continue
        totals["runs"] += 1
        totals["completed"] += _dict(row.get("outcome")).get("state") == "completed"
        back = _sent_back(row)
        totals["plans_sent_back"] += back["plans"]
        totals["claims_refused"] += sum(
            1 for item in row.get("rejections") or () if _dict(item).get("class") == CLAIM_CLASS
        )
        catches = _dict(row.get("catches"))
        if catches.get("schema") != SCHEMA:
            totals["builder_sent_back"] += back["builder"]
            continue
        totals["recorded"] += 1
        rework = catches.get("rework_tasks")
        totals["builder_sent_back"] += rework if type(rework) is int and rework >= 0 else 0
        for label, counts in _dict(catches.get("findings")).items():
            target = totals["findings"].get(label)
            if target is None:
                continue
            for key in target:
                value = _dict(counts).get(key)
                target[key] += value if type(value) is int and value >= 0 else 0
        failed = _dict(catches.get("proofs")).get("failed")
        totals["proofs_failed"] += failed if type(failed) is int and failed >= 0 else 0
        review = _dict(catches.get("review"))
        if review.get("model") is not None:
            totals["review_known"] += 1
            totals["other_model"] += review.get("model") is True
            totals["other_backend"] += review.get("provider") is True
    fixed = sum(counts["fixed"] for counts in totals["findings"].values())
    return {
        "schema": SCHEMA,
        "scope": scope,
        "since": since,
        **totals,
        "fixed": fixed,
        "left_out": left_out,
        "basis": (
            "Live runs only. Found and fixed: findings a reviewer closed as resolved with evidence. Sent back: a "
            "later attempt at the same plan or task. Unproven: regression proofs with verdict FAIL. Counts only; "
            "no time or money saved is estimated."
        ),
    }


def format_text(card: Mapping[str, Any]) -> str:
    """The scorecard as lines for a terminal."""
    runs = card.get("runs") or 0
    left = ", ".join(f"{count} {kind}" for kind, count in sorted(_dict(card.get("left_out")).items()))
    if not runs:
        return EMPTY + (f" Left out: {left}." if left else "")
    findings = _dict(card.get("findings"))
    lines = [
        f"What AutoCode's checks caught in {runs} live run{'s' if runs != 1 else ''} "
        f"({card.get('completed') or 0} completed){', since ' + str(card['since']) if card.get('since') else ''}",
        "",
    ]

    def line(label: str, value: Any, indent: int = 2) -> None:
        lines.append(f"{' ' * indent}{label:<{52 - indent}}{value:>6}")

    line("Problems found and fixed before done", card.get("fixed") or 0)
    for label in SOURCES.values():
        line(
            f"by the {label}" if label != "Runner checks" else "by the runner's own checks", findings[label]["fixed"], 4
        )
    line("Plans sent back before any code", card.get("plans_sent_back") or 0)
    line("Builder sent back to fix a finding", card.get("builder_sent_back") or 0)
    line("Unproven changes refused (failed proofs)", card.get("proofs_failed") or 0)
    line("Answers citing checks that never ran", card.get("claims_refused") or 0)
    line("Findings later withdrawn (false alarms)", sum(f["retracted"] for f in findings.values()))
    line("Findings still open (run stopped, or not blocking)", sum(f["open"] for f in findings.values()))
    known = card.get("review_known") or 0
    if known:
        lines += [
            "",
            f"  A review ran on a model other than the Builder's in {card.get('other_model') or 0} of {known} runs, "
            f"on another backend in {card.get('other_backend') or 0}.",
        ]
    recorded = card.get("recorded") or 0
    if recorded < runs:
        lines.append(
            f"  {runs - recorded} run{'s' if runs - recorded != 1 else ''} saved before findings and proofs were "
            "recorded: only the sent-back and refused-answer lines count them."
        )
    if left:
        lines.append(f"  Left out (not live): {left}.")
    lines.append("  Counts from each run's own records; no time or money saved is estimated.")
    return "\n".join(lines)
