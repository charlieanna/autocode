"""Bind a PR review's requested observations to its approved criteria and its one findings file.

The source inventory sets a floor. The Planner expands it into groups of cases that need
the same measurements. Only independent review can decide whether a measurement is true.
"""

from __future__ import annotations

import copy
import math
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_source_log as source_log
except ImportError:
    import autocode_source_log as source_log


def scope(state: RunState) -> dict:
    if not (state.get("settings") or {}).get("review_only"):
        return {}
    packet: dict = {}
    source_log.add_linked_context(state, packet, "draft_plan")
    return packet.get("review_scope", {})


def required_cases(state: RunState) -> dict:
    return scope(state).get("evidence_cases", {})


def inventory_problems(report) -> list[str]:
    inventory = report.get("review_inventory")
    if not inventory:
        return []
    problems = []
    for key in ("measurements", "examples", "consumers", "deferred"):
        names = [name.strip() for name in inventory[key]]
        if len(set(names)) != len(names) or "" in names:
            problems.append(f"review_inventory.{key} needs distinct, nonblank names.")
    if (inventory["examples"] or "example" in inventory["subjects"].values()) and not inventory["measurements"]:
        problems.append("Name the specific measurements to record for every example in review_inventory.")
    return problems


def body_schema(schema):
    """Extend only the scoped review's contract, including criteria upserted on revision."""
    schema = copy.deepcopy(schema)
    criterion = schema["properties"]["acceptance_criteria"]["items"]
    names = {"type": "array", "items": {"type": "string"}, "minItems": 1}
    criterion["properties"]["review_evidence"] = {
        "type": "array",
        "minItems": 1,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"cases": names, "fields": names},
            "required": ["cases", "fields"],
        },
    }
    return schema


def plan_problems(criteria, required) -> list[str]:
    """No unnamed, ambiguous or uncovered cases, even in a plan with one broad criterion."""
    problems = []
    seen: set[str] = set()
    for row in criteria:
        groups = row.get("review_evidence")
        if not groups:
            problems.append(f"{row.get('id')} needs review_evidence with cases and fields.")
        for group in groups or []:
            fields = group["fields"]
            if len(fields) != len(set(fields)) or any(not key.strip() or key != key.strip() for key in fields):
                problems.append(f"{row.get('id')} needs distinct, nonblank observation fields.")
            for case in group["cases"]:
                if not case.strip() or case != case.strip() or case in seen:
                    problems.append(f"{row.get('id')} needs a unique nonblank review case instead of {case!r}.")
                seen.add(case)
                if missing := [key for key in required.get(case, []) if key not in fields]:
                    problems.append(f"{case} needs fields {', '.join(missing)}.")
    if absent := [case for case in required if case not in seen]:
        problems.append("Missing review_evidence cases from review_scope: " + ", ".join(absent))
    return problems


def expected(state: RunState) -> dict:
    """Use only the contract, never the Builder's own list of checks."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    return {
        case: group["fields"]
        for row in body.get("acceptance_criteria") or []
        for group in row.get("review_evidence") or []
        for case in group["cases"]
    }


def report_problems(report, cases) -> list[str]:
    """A partial review is valid only when its missing measurements are explicit gaps."""
    problems = []
    for section in ("checked", "unverified", "remaining_work", "findings", "tests_run", "parts"):
        if not isinstance(report.get(section), list):
            problems.append(f"Include {section} as a list.")
    if not isinstance(report.get("change_under_review"), str) or not report["change_under_review"].strip():
        problems.append("Identify the change_under_review.")
    observed = report.get("observations")
    if not isinstance(observed, dict):
        return [*problems, "Include observations for the approved review_evidence cases: " + ", ".join(cases)]
    gaps = report.get("unverified") or []
    explained = {i for i, gap in enumerate(gaps, 1) if isinstance(gap, str) and gap.strip()}
    parts = report.get("parts")
    remaining = report.get("remaining_work")
    assigned = {}
    for case, fields in cases.items():
        row = observed.get(case)
        if not isinstance(row, dict):
            problems.append(f"Missing observations for {case}: {', '.join(fields)}.")
            continue
        missing = []
        for field in fields:
            value = row.get(field)
            # A gap must name a real, explained entry. It can never yield approval.
            if isinstance(value, dict) and value.keys() == {"unverified"}:
                index = value["unverified"]
                if type(index) is int and index in explained:
                    continue
            elif not (case.startswith("truncated:") and field == "gap"):
                if isinstance(value, str) and value.strip() and value.strip().casefold() not in {"pass", "unverified"}:
                    continue
                if type(value) is int or isinstance(value, float) and math.isfinite(value):
                    continue
            missing.append(field)
        if missing:
            problems.append(f"{case} needs observations or unverified references for {', '.join(missing)}.")
        if "remaining_work" in fields and case.startswith("deferred:"):
            index = row.get("remaining_work")
            if isinstance(index, dict):
                continue  # Validated above as an explicit gap.
            if not (
                isinstance(remaining, list)
                and type(index) is int
                and 1 <= index <= len(remaining)
                and isinstance(remaining[index - 1], str)
                and remaining[index - 1].strip()
            ):
                problems.append(f"{case} must identify its remaining_work entry.")
        source = re.fullmatch(r"(?:claim|tool|example):(\d+)(?:\.(\d+))?", case)
        if source and "part" in fields and "judgment" in fields:
            index = row.get("part")
            judgment = row.get("judgment")
            if isinstance(index, dict) and judgment == index:
                continue  # both point to the same explained gap, checked above
            if not (
                type(index) is int
                and isinstance(parts, list)
                and 1 <= index <= len(parts)
                and isinstance(part := parts[index - 1], dict)
                and part.get("judgment") == judgment
                and judgment in ("holds", "needs change", "blocks")
                and all(isinstance(part.get(key), str) and part[key].strip() for key in ("part", "why"))
                and isinstance(part.get("findings"), list)
            ):
                problems.append(f"{case} needs its own 1-based part and matching judgment.")
            else:
                assigned[(int(source[1]), int(source[2] or 0))] = index
    if [assigned[key] for key in sorted(assigned)] != sorted(set(assigned.values())):
        problems.append("Use a distinct parts row for each commitment in source order.")
    return problems
