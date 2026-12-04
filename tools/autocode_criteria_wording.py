"""A stage's copy of the approved acceptance criteria, read with the approved wording when it only re-escapes it.

Review decisions and task plans repeat every approved criterion (its id and wording, with their own status and
evidence). The wording belongs to the approved contract, and a report that changes it is refused
(``PAUSED_CRITERIA_CHANGE``). A model that copies a criterion through one string-escaping level more or less
(the two characters ``\\n`` written as a newline, ``\\"`` as ``"``) has not changed it, but its report used to
be refused all the same: a GLM-5.3 combined review spent a 1055-second attempt on one such copy of an
expected-output criterion (2026-12-01, stage ablation). Such a copy is read with the approved wording, and the
ids it was read for are recorded with the stage. Any other difference is still a change and is still refused.

A task lists the criteria it owns by id. One listed by its approved wording instead names that criterion
(``name_tasks``, ``name_initial_task``); any other entry is refused with the ids to list (``refusal``), by the
runner and by report-check alike.
"""

from __future__ import annotations

import re
from typing import Any

# The escapes a JSON or Python string literal adds to text: one level of them is not a change of wording.
_ESCAPES = {"\\n": "\n", "\\t": "\t", "\\r": "\r", '\\"': '"', "\\'": "'", "\\\\": "\\"}
_ESCAPE = re.compile(r"\\[ntr\"'\\]")
_BARE_REQUIREMENT_ID = re.compile(r"^\s*(?:requirement\s*:?\s*)?\[?((?:R|REQ|FB)[-_]?\d+)\]?\s*:?\s*$", re.I)
_REQUIREMENT_TOKEN = re.compile(r"^\s*(?:requirement\s*:?\s*)?\[?([A-Za-z0-9_.-]+)\]?\s*:?\s*$", re.I)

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


def _named(task: Any, approved: dict[str, str]) -> tuple[Any, list[str]]:
    """``task`` with each criterion it lists by its approved wording listed by its id instead, and those ids."""
    entries = task.get("acceptance_criteria") if isinstance(task, dict) else None
    if not isinstance(entries, list):
        return task, []
    named, out = [], []
    for entry in entries:
        if isinstance(entry, str) and entry not in approved:
            ids = [cid for cid, wording in approved.items() if same(entry.strip(), wording.strip())]
            if len(ids) == 1:
                entry = ids[0]
                named.append(entry)
        out.append(entry)
    return ({**task, "acceptance_criteria": out} if named else task), named


def name_tasks(stage: str, value: Any, approved_criteria: Any) -> tuple[Any, list[str]]:
    """``value`` with its next task's criteria listed by id where it lists them by their approved wording.

    A task lists the criteria it owns by id. A GLM-5.3 combined review listed one by its full wording in
    ``next_task.acceptance_criteria`` in both report repairs, and the runner refused each ("Task criteria must
    reference the approved brief") until the run paused (2026-12-01, stage ablation, ladder-06). Wording that
    is exactly one approved criterion's (``same``) names that criterion; anything else is left for the refusal.
    """
    approved = _approved(approved_criteria) if _applies(stage, value) else {}
    if not approved:
        return value, []
    task, named = _named(value.get("next_task"), approved)
    if named:
        value = {**value, "next_task": task}
    decision = value.get("decision")
    if isinstance(decision, dict):
        task, nested = _named(decision.get("next_task"), approved)
        if nested:
            value = {**value, "decision": {**decision, "next_task": task}}
            named += nested
    return value, named


def name_initial_task(body: Any) -> tuple[Any, list[str]]:
    """A draft plan with its initial task's criteria listed by id where it lists them by the plan's own wording."""
    if not isinstance(body, dict):
        return body, []
    task, named = _named(body.get("initial_task"), _approved(body.get("acceptance_criteria")))
    return ({**body, "initial_task": task} if named else body), named


def unknown(entries: Any, criteria: Any) -> list[str]:
    """The entries of a task's criteria list that name no approved criterion, after ``_named``."""
    approved = _approved(criteria)
    task, _ = _named({"acceptance_criteria": entries}, approved)
    listed = task.get("acceptance_criteria") if isinstance(task, dict) else None
    return [str(entry) for entry in listed or [] if entry not in approved]


def refusal(where: str, entries: Any, criteria: Any) -> str:
    """The refusal of a task whose criteria list names no approved criterion, with what to list instead."""
    found = unknown(entries, criteria)
    shown = ", ".join(repr(entry if len(entry) <= 80 else entry[:77] + "...") for entry in found)
    ids = ", ".join(_approved(criteria))
    return (
        f"Task criteria must reference the approved brief: {where} lists {shown}, which "
        f"{'is not an approved criterion id' if len(found) == 1 else 'are not approved criterion ids'}; list "
        f"each criterion by its id ({ids})"
    )


def task_problems(stage: str, value: Any, approved_criteria: Any) -> list[str]:
    """What report-check refuses before the stage finishes: a next task listing a criterion the brief lacks."""
    if not (_applies(stage, value) and _approved(approved_criteria)):
        return []
    found = []
    for where, holder in (
        ("next_task.acceptance_criteria", value),
        ("decision.next_task.acceptance_criteria", value.get("decision")),
    ):
        task = holder.get("next_task") if isinstance(holder, dict) else None
        entries = task.get("acceptance_criteria") if isinstance(task, dict) else None
        if isinstance(entries, list) and unknown(entries, approved_criteria):
            found.append(refusal(where, entries, approved_criteria))
    return found


def _requirement_texts(requirements: Any) -> dict[str, str]:
    return {
        row["id"].strip(): row["text"].strip()
        for row in requirements or []
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row["id"].strip()
        and isinstance(row.get("text"), str)
        and row["text"].strip()
    }


def _expanded_requirements(task: Any, known: dict[str, str]) -> tuple[Any, list[str]]:
    entries = task.get("requirements") if isinstance(task, dict) else None
    if not isinstance(entries, list) or not known:
        return task, []
    expanded, out = [], []
    for entry in entries:
        if isinstance(entry, str) and (match := _REQUIREMENT_TOKEN.fullmatch(entry)) and match.group(1) in known:
            rid = match.group(1)
            entry = known[rid]
            expanded.append(rid)
        if not isinstance(entry, str) or entry not in out:
            out.append(entry)
    return ({**task, "requirements": out} if expanded else task), expanded


def expand_initial_task_requirements(body: Any, requirements: Any) -> tuple[Any, list[str]]:
    """A draft plan with bare requirement ids in ``initial_task.requirements`` expanded to their text (#4507)."""
    if not isinstance(body, dict):
        return body, []
    task, expanded = _expanded_requirements(body.get("initial_task"), _requirement_texts(requirements))
    return ({**body, "initial_task": task} if expanded else body), expanded


def expand_task_requirements(stage: str, value: Any, requirements: Any) -> tuple[Any, list[str]]:
    """``value`` with bare requirement ids in ``next_task.requirements`` expanded to their text (#4507)."""
    known = _requirement_texts(requirements) if _applies(stage, value) else {}
    if not known:
        return value, []
    task, expanded = _expanded_requirements(value.get("next_task"), known)
    if expanded:
        value = {**value, "next_task": task}
    decision = value.get("decision")
    if isinstance(decision, dict):
        task, nested = _expanded_requirements(decision.get("next_task"), known)
        if nested:
            value = {**value, "decision": {**decision, "next_task": task}}
            expanded += nested
    return value, expanded


def bare_requirement_ids(entries: Any, requirements: Any) -> list[str]:
    """Unresolvable bare requirement ids left in a task's ``requirements`` list after deterministic expansion."""
    known = _requirement_texts(requirements)
    if not known or not isinstance(entries, list):
        return []
    task, _ = _expanded_requirements({"requirements": entries}, known)
    listed = task.get("requirements") if isinstance(task, dict) else None
    return [
        str(entry).strip() for entry in listed or [] if isinstance(entry, str) and _BARE_REQUIREMENT_ID.fullmatch(entry)
    ]


def requirement_refusal(where: str, entries: Any, requirements: Any) -> str:
    """The refusal of a task whose ``requirements`` lists an unknown bare requirement id (#4507)."""
    found = bare_requirement_ids(entries, requirements)
    shown = ", ".join(repr(entry) for entry in found)
    ids = ", ".join(_requirement_texts(requirements))
    return (
        f"Task requirements must state what the Builder does, not bare requirement ids: {where} lists {shown}, which "
        f"{'is not a requirement id' if len(found) == 1 else 'are not requirement ids'} of this run ({ids}); "
        "write the requirement sentence or cite one of the run's requirement ids"
    )


def task_requirement_problems(stage: str, value: Any, requirements: Any) -> list[str]:
    """What report-check refuses before the stage finishes: an unknown bare requirement id in ``next_task``."""
    if not (_applies(stage, value) and _requirement_texts(requirements)):
        return []
    found = []
    for where, holder in (
        ("next_task.requirements", value),
        ("decision.next_task.requirements", value.get("decision")),
    ):
        task = holder.get("next_task") if isinstance(holder, dict) else None
        entries = task.get("requirements") if isinstance(task, dict) else None
        if isinstance(entries, list) and bare_requirement_ids(entries, requirements):
            found.append(requirement_refusal(where, entries, requirements))
    return found


def admit_report(stage: str, value: Any, approved_criteria: Any, record: dict, *, requirements: Any = None) -> Any:
    """``value`` after ``admit``, ``name_tasks`` and ``expand_task_requirements``, noting the ids on ``record``."""
    value, reworded = admit(stage, value, approved_criteria)
    value, named = name_tasks(stage, value, approved_criteria)
    value, expanded = expand_task_requirements(stage, value, requirements)
    for key, ids in (
        ("approved_wording_kept", reworded),
        ("task_criteria_named", named),
        ("task_requirements_expanded", expanded),
    ):
        if ids:
            record[key] = sorted(set(record.get(key, [])) | set(ids))
    return value
