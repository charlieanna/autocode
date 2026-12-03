"""Requirements' audit of what the brief left unsaid (board #11 P1.2), checked by the runner.

A requirements report states, for each of six dimensions of a change, where its behavior comes
from: the person's own words (``specified_in_source``), a convention in code the stage read
(``repo_convention``), nothing to decide (``not_applicable``), or a question to the person in this
report (``open_question``). The runner holds each answer to its evidence, from one place:

- ``specified_in_source`` cites a requirement id of this report, a ``source_inventory`` or pinned
  ``catalog/...`` id, ``task``, or a saved answer or user event id;
- ``repo_convention`` cites ``path[:line]`` the stage actually read (``code_citations``);
- ``open_question`` names questions of this report, and every question the person decides
  (``kind=decision``, any category but technical) is named by some dimension, so the audit and
  the questions cannot disagree.

A ``specified_in_source`` dimension whose refs are all code the stage read is a mechanical
ref-kind mislabel: ``relabel``/``correct`` change its status to ``repo_convention`` before the gate,
so it costs no repair or person pause (#3975), and the receipt is kept as evidence. Every other
disagreement is still rejected. A report without the field (saved before it existed, or the triage
pass) is not checked. Domain layer: pure over the run state and the report.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_assumption_ledger as assumption_ledger
    from . import autocode_brief_obligations as brief_obligations
    from . import autocode_catalog_context as source_catalog
    from . import autocode_code_citations as code_citations
except ImportError:
    import autocode_assumption_ledger as assumption_ledger
    import autocode_brief_obligations as brief_obligations
    import autocode_catalog_context as source_catalog
    import autocode_code_citations as code_citations

FIELD = "ambiguity_audit"
STAGE = "requirements_gather"
DIMENSIONS = (
    "outcome_scope",
    "inputs_and_edge_cases",
    "error_and_failure_behavior",
    "compatibility_and_callers",
    "ux_and_output_contract",
    "state_and_side_effects",
)
STATUSES = ("specified_in_source", "repo_convention", "not_applicable", "open_question")
ENTRY = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES)},
        "refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "refs"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {dimension: ENTRY for dimension in DIMENSIONS},
    "required": list(DIMENSIONS),
    "additionalProperties": False,
}


def source_ids(state: RunState, report: dict) -> set[str]:
    """What a ``specified_in_source`` dimension may cite: the person's words, pinned sources or a requirement."""
    ids = {"task", *(state.get("answers") or {})}
    ids.update(row["id"] for row in brief_obligations.sources(state) or [] if isinstance(row, dict) and row.get("id"))
    ids.update(event["id"] for event in state.get("user_events") or [] if isinstance(event, dict) and event.get("id"))
    ids.update(row["id"] for row in report.get("requirements") or [] if isinstance(row, dict) and row.get("id"))
    return {value for value in ids if isinstance(value, str) and value}


def _text(value) -> bool:
    return isinstance(value, str) and bool(value)


def _code_hint(cite, refs: list[str]) -> str:
    """Name refs that are code this stage read, so a repair changes the status rather than the evidence.

    The status and its refs disagree, not the evidence: a live Requirements report (2026-11-16) marked
    file citations ``specified_in_source``, and both repairs deleted entries instead of relabeling them."""
    if cite is None:
        return ""
    code = [ref for ref in refs if cite(ref, "citation") is None]
    if not code:
        return ""
    return (
        f" ({', '.join(code)} {'is code' if len(code) == 1 else 'are code'} this stage read, which a "
        "repo_convention dimension cites; specified_in_source means the person's words or a pinned source)"
    )


def context_assumption_ids(report: dict, agent_context_text: str | None) -> set[str]:
    """Ids of ``proposed_assumptions`` grounded in ``agent_context_text`` (#4481)."""
    if not isinstance(agent_context_text, str) or not agent_context_text.strip():
        return set()
    found: set[str] = set()
    for raw in report.get("proposed_assumptions") or []:
        if not isinstance(raw, dict):
            continue
        row = assumption_ledger.normalize(raw)
        if _text(row.get("id")) and assumption_ledger.grounds_in_agent_context(row, agent_context_text):
            found.add(str(row["id"]))
    return found


def _bindings(state: RunState):
    """The sources, read-aware citation check, catalog verifier and outer-agent context admission binds."""

    def cite(ref, field):
        return code_citations.verify_citation(state, STAGE, ref, field=field)

    def catalog_ok(ref):
        return bool(source_catalog.evidence(state, ref))

    return (
        source_ids(state, {}),
        None if code_citations.greenfield(state) else cite,
        catalog_ok,
        assumption_ledger.agent_context_for(state),
    )


def validate(state: RunState, report: dict) -> None:
    """Raise ValueError naming every dimension whose status its refs do not support."""
    sources, cite, catalog_ok, agent_context_text = _bindings(state)
    found = problems(report, sources=sources, cite=cite, catalog_ok=catalog_ok, agent_context_text=agent_context_text)
    if found:
        raise ValueError("; ".join(found))


def relabel(
    report: dict,
    *,
    sources,
    cite,
    catalog_ok,
    agent_context_text: str | None = None,
) -> tuple[dict, list[dict]]:
    """Deterministically normalize mechanical ref-kind mismatches (#3975, #4393):

    - a ``specified_in_source`` dimension whose refs are all verified read code becomes ``repo_convention``;
    - a ``specified_in_source`` dimension mixing valid source refs with verified read code drops the
      redundant code refs and keeps the valid source refs;
    - a ``repo_convention`` dimension whose refs are all valid source refs becomes ``specified_in_source``.

    Any ref that is neither a valid source id nor verified read code (an unread or nonexistent file,
    an unknown requirement id) is left untouched so ``problems`` still rejects it. Pure: never mutates
    the input; ``cite`` None (greenfield) relabels nothing."""
    audit = report.get(FIELD)
    if cite is None or not isinstance(audit, dict) or set(audit) != set(DIMENSIONS):
        return report, []
    sources = (
        set(sources)
        | {row["id"] for row in report.get("requirements") or [] if isinstance(row, dict) and _text(row.get("id"))}
        | context_assumption_ids(report, agent_context_text)
    )

    def valid_source(ref: str) -> bool:
        return ref in sources or (ref.startswith("catalog/") and bool(catalog_ok(ref)))

    corrections: list[dict] = []
    relabeled = dict(audit)
    for dimension in DIMENSIONS:
        entry = audit[dimension] if isinstance(audit[dimension], dict) else {}
        status = entry.get("status")
        refs = [ref for ref in entry.get("refs") or [] if isinstance(ref, str) and ref.strip()]
        if not refs:
            continue
        label = f"{FIELD}.{dimension}"
        if status == "specified_in_source":
            valid_sources = [ref for ref in refs if valid_source(ref)]
            non_sources = [ref for ref in refs if not valid_source(ref)]
            if not non_sources:
                continue
            if not valid_sources and all(cite(ref, label) is None for ref in refs):
                relabeled[dimension] = {**entry, "status": "repo_convention"}
                corrections.append({"dimension": dimension, "from": status, "to": "repo_convention", "refs": refs})
            elif valid_sources and all(cite(ref, label) is None for ref in non_sources):
                relabeled[dimension] = {**entry, "refs": valid_sources}
                corrections.append(
                    {
                        "dimension": dimension,
                        "from": status,
                        "to": status,
                        "refs": valid_sources,
                        "dropped_code_refs": non_sources,
                    }
                )
        elif status == "repo_convention" and all(valid_source(ref) for ref in refs):
            relabeled[dimension] = {**entry, "status": "specified_in_source"}
            corrections.append({"dimension": dimension, "from": status, "to": "specified_in_source", "refs": refs})
    if not corrections:
        return report, []
    return {**report, FIELD: relabeled}, corrections


def correct(state: RunState, report: dict) -> list[dict]:
    """Apply the mechanical ref-kind relabel in place before validation (#3975), with the read-aware
    citation evidence admission holds, and return one receipt per relabel for the stage's evidence.
    A genuine semantic fault is untouched, so ``validate`` still rejects it."""
    sources, cite, catalog_ok, agent_context_text = _bindings(state)
    corrected, corrections = relabel(
        report, sources=sources, cite=cite, catalog_ok=catalog_ok, agent_context_text=agent_context_text
    )
    if corrections:
        report[FIELD] = corrected[FIELD]
    return corrections


def problems(
    report: dict,
    *,
    sources,
    cite,
    catalog_ok,
    agent_context_text: str | None = None,
) -> list[str]:
    """Every dimension whose status its refs do not support; the one answer admission and report-check give.

    ``sources`` are the ids a ``specified_in_source`` dimension may cite (the report's requirement ids and
    context-grounded assumption ids are added here); ``cite(ref, field)`` is why a ``repo_convention`` ref is
    not a valid citation, or None, and is None itself when the workspace has nothing to read; ``catalog_ok(ref)``
    says whether a pinned ``catalog/...`` ref is verified. Pure: the callers bind those to what they can decide (#3865)."""
    audit = report.get(FIELD)
    if audit is None:
        return []
    if not isinstance(audit, dict) or set(audit) != set(DIMENSIONS):
        return [f"{FIELD} must state exactly these dimensions: {', '.join(DIMENSIONS)}"]
    questions = {
        row["id"]: row for row in report.get("open_questions") or [] if isinstance(row, dict) and row.get("id")
    }
    sources = (
        set(sources)
        | {row["id"] for row in report.get("requirements") or [] if isinstance(row, dict) and _text(row.get("id"))}
        | context_assumption_ids(report, agent_context_text)
    )

    def valid_source(ref: str) -> bool:
        return ref in sources or (ref.startswith("catalog/") and bool(catalog_ok(ref)))

    found: list[str] = []
    named: set[str] = set()
    for dimension in DIMENSIONS:
        entry = audit[dimension] if isinstance(audit[dimension], dict) else {}
        status = entry.get("status")
        refs = [ref for ref in entry.get("refs") or [] if isinstance(ref, str) and ref.strip()]
        label = f"{FIELD}.{dimension}"
        if status not in STATUSES:
            found.append(f"{label} has no status from {', '.join(STATUSES)}")
        elif status == "not_applicable":
            continue
        elif not refs:
            found.append(f"{label} is {status} but cites nothing")
        elif status == "open_question":
            missing = [ref for ref in refs if ref not in questions]
            named.update(ref for ref in refs if ref in questions)
            if missing:
                found.append(f"{label} names {', '.join(missing)}, which are not open_questions ids in this report")
        elif status == "specified_in_source":
            missing = [ref for ref in refs if not valid_source(ref)]
            if missing:
                ctx_hint = (
                    " (outer_agent_context is advisory; record the settled choice in proposed_assumptions "
                    "citing outer_agent_context and cite that assumption's id here)"
                    if assumption_ledger.OUTER_CONTEXT_REF in missing and agent_context_text
                    else ""
                )
                found.append(
                    f"{label} cites {', '.join(missing)}: cite a requirement id of this report, a context-grounded "
                    "assumption id, a source_inventory or pinned catalog/... id, task, or a saved answer or user "
                    "event id" + _code_hint(cite, missing) + ctx_hint
                )
        elif cite is not None:
            reasons = [reason for ref in refs if (reason := cite(ref, label)) is not None]
            sourced = [ref for ref in refs if valid_source(ref)]
            if reasons and sourced:
                reasons[-1] += (
                    f" ({', '.join(sourced)} {'is a source id' if len(sourced) == 1 else 'are source ids'}, "
                    "which a specified_in_source dimension cites; repo_convention cites only path[:line] of code "
                    "this stage read)"
                )
            found.extend(reasons)
    unnamed = [
        question_id
        for question_id, row in questions.items()
        if row.get("kind") == "decision" and row.get("category") != "technical" and question_id not in named
    ]
    if unnamed:
        found.append(
            f"open_questions {', '.join(unnamed)} ask the person to decide, but no {FIELD} dimension is "
            "open_question naming them"
        )
    return found
