"""A stage's copy of the approved acceptance criteria, read with the approved wording when it only re-escapes it.

Review decisions and task plans repeat every approved criterion (its id and wording, with their own status and
evidence). The wording belongs to the approved contract, and a report that changes it is refused
(``PAUSED_CRITERIA_CHANGE``). A model that copies a criterion through one string-escaping level more or less
(the two characters ``\\n`` written as a newline, ``\\"`` as ``"``) has not changed it, but its report used to
be refused all the same: a GLM-5.3 combined review spent a 1055-second attempt on one such copy of an
expected-output criterion (2026-12-01, stage ablation). Such a copy is read with the approved wording, and the
ids it was read for are recorded with the stage. Any other difference is still a change and is still refused.
"""

from __future__ import annotations

import re
from typing import Any

# The escapes a JSON or Python string literal adds to text: one level of them is not a change of wording.
_ESCAPES = {"\\n": "\n", "\\t": "\t", "\\r": "\r", '\\"': '"', "\\'": "'", "\\\\": "\\"}
_ESCAPE = re.compile(r"\\[ntr\"'\\]")

# The stages whose report repeats the approved criteria and is refused when it changes them.
STAGES = frozenset({"plan_task", "review_completion", "review_checkpoint"})


def _unescaped(text: str) -> str:
    return _ESCAPE.sub(lambda match: _ESCAPES[match.group(0)], text)


def same(copied: str, approved: str) -> bool:
    """Whether ``copied`` is ``approved``, or differs from it only by one level of string escapes."""
    return copied == approved or _unescaped(copied) == _unescaped(approved)


def _approved(criteria: Any) -> dict[str, str]:
    return {
        row["id"]: row["criterion"]
        for row in criteria or []
        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("criterion"), str)
    }


def _applies(stage: str, value: Any) -> bool:
    return str(stage or "").removesuffix("_report_repair") in STAGES and isinstance(value, dict)


def _reworded(rows: Any, approved: dict[str, str]) -> tuple[Any, list[str]]:
    if not isinstance(rows, list):
        return rows, []
    kept, out = [], []
    for row in rows:
        wording = approved.get(str(row.get("id"))) if isinstance(row, dict) else None
        copied = row.get("criterion") if isinstance(row, dict) else None
        if isinstance(wording, str) and isinstance(copied, str) and copied != wording and same(copied, wording):
            row = {**row, "criterion": wording}
            kept.append(str(row["id"]))
        out.append(row)
    return out, kept


def admit(stage: str, value: Any, approved_criteria: Any) -> tuple[Any, list[str]]:
    """``value`` with each repeated criterion's wording read as approved, and the ids that needed it.

    A combined review repeats the criteria in its ``decision``. Nothing changes for another stage, when no
    criteria are approved yet, or for a criterion whose wording really differs.
    """
    approved = _approved(approved_criteria) if _applies(stage, value) else {}
    if not approved:
        return value, []
    rows, kept = _reworded(value.get("acceptance_criteria"), approved)
    if kept:
        value = {**value, "acceptance_criteria": rows}
    decision = value.get("decision")
    if isinstance(decision, dict):
        rows, nested = _reworded(decision.get("acceptance_criteria"), approved)
        if nested:
            value = {**value, "decision": {**decision, "acceptance_criteria": rows}}
            kept += nested
    return value, kept


def changes(stage: str, value: Any, approved_criteria: Any) -> list[str]:
    """What the report-check refuses before the stage finishes: an approved criterion repeated with other wording.

    The runner refuses the same report (``PAUSED_CRITERIA_CHANGE``); this names the criterion so the stage can
    copy it again instead of losing the attempt.
    """
    approved = _approved(approved_criteria) if _applies(stage, value) else {}
    decision = value.get("decision") if approved else None
    rows = (decision if isinstance(decision, dict) else value).get("acceptance_criteria") if approved else None
    if not isinstance(rows, list):
        return []
    return [
        f"{row['id']}'s criterion differs from its approved wording; copy each criterion's id and wording "
        "exactly as given and change only its status and evidence"
        for row in rows
        if isinstance(row, dict)
        and row.get("id") in approved
        and isinstance(row.get("criterion"), str)
        and not same(row["criterion"], approved[row["id"]])
    ]
