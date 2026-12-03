"""Bind independently reviewed changed-line reasons to the exact offered proof.

Call bind only after ordinary source, report identity and executed-check admission.
verified_refs maps model references to references already authenticated and pinned
by the caller. This module never treats model prose or a file name as evidence.
"""

from __future__ import annotations

import copy
import json

try:
    from . import autocode_changed_code_evidence as line_evidence
except ImportError:
    import autocode_changed_code_evidence as line_evidence

FIELD = "changed_code_exceptions"
CURRENT_PROOF_REF = "proof:current"
KINDS = ("defensive_unreachable", "instrumentation_unavailable", "equivalent_mutant")
REJECT_KINDS = ("missing_test",)
DECISION_KINDS = (*KINDS, *REJECT_KINDS)


def proof_reference(proof, source_revision):
    """An exact citation choice for the core's current proof, never a model-derived path."""
    if (
        isinstance(proof, dict)
        and isinstance(source_revision, str)
        and source_revision
        and proof.get("source_revision") == source_revision
        and isinstance(proof.get("path"), str)
        and proof["path"]
    ):
        return {
            "proof_reference": proof["path"],
            "current_proof_reference": CURRENT_PROOF_REF,
            "source_revision": source_revision,
        }
    return {}


def proof_path(proof, source_revision) -> str | None:
    """The current proof's file path when ``proof`` matches ``source_revision``; None otherwise."""
    return proof_reference(proof, source_revision).get("proof_reference")


def _compact_gap_field(field: dict) -> dict:
    """Offer short handles alone in the prompt copy when every full id has a paired handle."""
    items = field.get("items") if isinstance(field, dict) else None
    props = items.get("properties") if isinstance(items, dict) else None
    gap_prop = props.get("gap_id") if isinstance(props, dict) else None
    if not (isinstance(items, dict) and isinstance(props, dict) and isinstance(gap_prop, dict)):
        return field
    offered = gap_prop.get("enum")
    if not isinstance(offered, list):
        return field
    handles = [entry for entry in offered if isinstance(entry, str) and not entry.startswith("changed-code:")]
    full_ids = [entry for entry in offered if isinstance(entry, str) and entry.startswith("changed-code:")]
    if not (handles and full_ids and len(handles) + len(full_ids) == len(offered) and len(handles) == len(full_ids)):
        return field
    return {
        **field,
        "items": {
            **items,
            "properties": {**props, "gap_id": {**gap_prop, "enum": handles}},
        },
    }


def _compact_object_schema(node: dict) -> dict:
    if not isinstance(node, dict):
        return node
    cleaned = {key: value for key, value in node.items() if not (isinstance(key, str) and key.startswith("x-"))}
    properties = cleaned.get("properties")
    if not isinstance(properties, dict):
        return cleaned
    updated = dict(properties)
    changed = cleaned is not node and len(cleaned) != len(node)
    if isinstance(updated.get(FIELD), dict):
        compacted = _compact_gap_field(updated[FIELD])
        changed = changed or compacted is not updated[FIELD] or list(updated)[-1] != FIELD
        updated = {key: value for key, value in updated.items() if key != FIELD}
        updated[FIELD] = compacted
    for nested_key in ("validation", "set"):
        nested = updated.get(nested_key)
        if isinstance(nested, dict):
            compacted_nested = _compact_object_schema(nested)
            if compacted_nested is not nested:
                updated[nested_key] = compacted_nested
                changed = True
    repair_report = updated.get("repair_report")
    if isinstance(repair_report, dict) and isinstance(repair_report.get("anyOf"), list):
        branches = [_compact_object_schema(branch) for branch in repair_report["anyOf"]]
        if any(new is not old for new, old in zip(branches, repair_report["anyOf"], strict=False)):
            updated["repair_report"] = {**repair_report, "anyOf": branches}
            changed = True
    return {**cleaned, "properties": updated} if changed else cleaned


def prompt_order(schema: dict) -> dict:
    """The prompt copy with runner-only metadata stripped, handles compacted, and attempt fields last.

    A schema read back from a state file is alphabetized by the JSON writer, so the
    attempt-specific property with its per-attempt enum sorts to the front of the
    prefix and pushes every static property deeper (A3, #2113). Repair schemas also
    carry ``x-autocode-report-edits`` and paired 64-hex ``changed-code:`` ids on disk
    for runner validation; stripping ``x-*`` and keeping paired ``L<N>`` handles in
    the prompt copy keeps inline provider prompts compact without changing the saved
    or bound validation schema.
    """
    return _compact_object_schema(schema) if isinstance(schema, dict) else schema


SCHEMA: dict = {
    "type": ["array", "null"],
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["gap_id", "source_line", "decision", "reason_kind", "reason", "evidence_refs"],
        "properties": {
            "gap_id": {"type": "string"},
            # The text of the exact line gap_id binds, copied from its obligation's source_line (#2977).
            "source_line": {"type": "string"},
            "decision": {"type": "string", "enum": ["accept", "reject"]},
            "reason_kind": {"type": "string", "enum": list(DECISION_KINDS)},
            "reason": {"type": "string"},
            "evidence_refs": {"type": "array", "items": {"type": "string"}},
        },
    },
}


# A report generated before decisions quoted their line (#2977) was offered these fields alone.
LEGACY_FIELDS = frozenset(SCHEMA["items"]["properties"]) - {"source_line"}


def decision_problem(row) -> str | None:
    """Why one ``changed_code_exceptions`` row is not an explicit judgment, reason and evidence; None when it is.

    The one rule ``bind`` applies, as a pure function of the row, so ``autocode report-check`` names the same
    defect before a Tester finishes (#4318): a Tester spent six minutes on a report the runner then refused
    for this alone, and a report repair to fix it.
    """
    if not isinstance(row, dict):
        return "a changed_code_exceptions entry must be an object"
    gap = row.get("gap_id")
    where = (
        f"changed_code_exceptions entry {gap}" if isinstance(gap, str) and gap else "a changed_code_exceptions entry"
    )
    decision, kind = row.get("decision"), row.get("reason_kind")
    if decision not in ("accept", "reject"):
        return f"{where}: decision must be accept or reject"
    if decision == "accept" and kind not in KINDS:
        return (
            f"{where}: an accepted reason_kind must be one of {', '.join(KINDS)}; "
            f"{kind!r} is a rejection, so its decision is reject"
        )
    if kind not in DECISION_KINDS:
        return f"{where}: reason_kind must be one of {', '.join(DECISION_KINDS)}"
    reason, refs = row.get("reason"), row.get("evidence_refs")
    if not isinstance(reason, str) or not reason.strip():
        return f"{where}: reason must say why, in words"
    if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
        return f"{where}: evidence_refs must cite at least one receipt (a check:<n> or the current proof)"
    return None


def decision_problems(rows) -> list[str]:
    """``decision_problem`` for each row of a report's ``changed_code_exceptions``; [] when it has none."""
    return [problem for row in rows or () if (problem := decision_problem(row))]


def _stage(record):
    return str(record.get("original_stage") or record.get("stage", "")).removesuffix("_report_repair")


def _fields(schema, stage):
    fields = schema.get("properties", {})
    return fields.get("validation", {}).get("properties", {}) if stage == "review_checkpoint" else fields


def _gaps(assessment):
    if not isinstance(assessment, dict) or not isinstance(assessment.get("obligations"), list):
        return {}
    result = {}
    for row in assessment["obligations"]:
        if not isinstance(row, dict) or row.get("status") != "reason_required":
            continue
        identity = row.get("gap_id")
        if not isinstance(identity, str) or not identity or identity in result:
            return {}
        result[identity] = row
    return result


def _obligations(assessment):
    """Every current obligation whatever its status, under _gaps' integrity rule."""
    if not isinstance(assessment, dict) or not isinstance(assessment.get("obligations"), list):
        return {}
    result = {}
    for row in assessment["obligations"]:
        if not isinstance(row, dict):
            return {}
        identity = row.get("gap_id")
        if not isinstance(identity, str) or not identity or identity in result:
            return {}
        result[identity] = row
    return result


def _names(gaps):
    """Each current gap's accepted names: its short handle (when it has one) and its full id."""
    result = {}
    for identity, row in gaps.items():
        result[identity] = identity
        handle = row.get("handle")
        if isinstance(handle, str) and handle and handle not in gaps and handle not in result:
            result[handle] = identity
    return result


def resolve(assessment, name):
    """The exact gap id a supplied handle or id names, or the name unchanged when it names none."""
    return _names(_gaps(assessment)).get(name, name) if isinstance(name, str) else name


def _unique_target(gaps, bound, quoted_text):
    """The one other offered gap whose source_line is ``quoted_text`` in the same file bytes, or None.

    The quote is the authentication (#4218): when it names exactly one other offered line of the same
    file (sha256), the handle was a mechanical slip and the decision belongs to that line. Zero or
    several matches are ambiguous, so no re-bind is made and the mismatch is refused.
    """
    if not isinstance(bound, dict) or not isinstance(quoted_text, str):
        return None
    matches = [
        row
        for identity, row in gaps.items()
        if identity != bound.get("gap_id")
        and row.get("sha256") == bound.get("sha256")
        and isinstance(row.get("source_line"), str)
        and row["source_line"] == quoted_text
    ]
    return matches[0] if len(matches) == 1 else None


def misquoted(assessment, decisions):
    """Each decision whose source_line is not the text of the exact line its gap_id binds (#2977).

    A handle names one authenticated path, file hash and line; a reason under it must justify that
    line. A decision that quotes another line describes another line, whatever its handle says, so
    it is returned to the Tester rather than accepted. Only a gap whose text was read from its
    measured bytes is compared. Matching text proves only that the reason names its own line; the
    reason's adequacy stays the independent reviewers' judgment.

    A quote that names exactly one other offered line in the same file bytes is re-bound at admission
    (``rebind_misquoted``, #4218), not refused, so it is not a mismatch here; only an ambiguous or
    unmatched quote is returned.
    """
    gaps = _gaps(assessment)
    names = _names(gaps)
    result = []
    for row in decisions if isinstance(decisions, list) else []:
        if not isinstance(row, dict) or "source_line" not in row:
            continue
        gap = gaps.get(names.get(row.get("gap_id"))) if isinstance(row.get("gap_id"), str) else None
        expected = gap.get("source_line") if gap else None
        if (
            isinstance(expected, str)
            and line_evidence.quoted(row["source_line"]) != expected
            and _unique_target(gaps, gap, line_evidence.quoted(row["source_line"])) is None
        ):
            result.append((row, gap))
    return result


def rebind_misquoted(assessment, decisions):
    """Correct each uniquely-matching misquote's gap_id in place; return the receipts (#4218).

    This is the architecture-rule-8 zero-model-call correction: the quoted line authenticates the
    decision, so a handle that names a different line of the same bytes is re-bound to the line the
    quote describes instead of refusing the whole report. An ambiguous or unmatched quote is left
    untouched for ``misquoted`` to refuse. Each receipt records the handle supplied and the gap it
    now binds, with the exact file, bytes and line.
    """
    gaps = _gaps(assessment)
    names = _names(gaps)
    receipts = []
    for row in decisions if isinstance(decisions, list) else []:
        if not isinstance(row, dict) or "source_line" not in row:
            continue
        supplied = row.get("gap_id")
        gap = gaps.get(names.get(supplied)) if isinstance(supplied, str) else None
        expected = gap.get("source_line") if gap else None
        if not isinstance(expected, str) or line_evidence.quoted(row["source_line"]) == expected:
            continue
        target = _unique_target(gaps, gap, line_evidence.quoted(row["source_line"]))
        if target is None:
            continue
        row["gap_id"] = target["gap_id"]
        receipts.append(
            {
                "from": supplied,
                "to": target["gap_id"],
                "path": target["path"],
                "sha256": target["sha256"],
                "line": target["line"],
                "source_line": target["source_line"],
            }
        )
    return receipts


def misquote_message(mismatches):
    """The report-repair error naming each decision's quoted line and the line its handle binds."""
    listed = "; ".join(
        f"{row.get('gap_id')} quotes {json.dumps(line_evidence.quoted(row.get('source_line')) or '')} but binds "
        f"{gap['path']}:{gap['line']}, which is {json.dumps(gap['source_line'])}"
        for row, gap in mismatches
    )
    return (
        f"A changed_code_exceptions decision describes a different line than the one its handle binds: {listed}. "
        "Each decision's source_line must be the source_line of its own gap, and its reason must justify "
        "that exact line. Re-read each named line and decide it on its own, or give the decision under "
        "the handle of the line you described."
    )


def generation_schema(schema, assessment, stage):
    """Offer only current gaps to an independent Tester; never mutate a shared schema."""
    result = copy.deepcopy(schema)
    if stage == "builder":
        # The Builder's final-only self-assessment borrows the Tester shape but
        # cannot independently approve its own reasons.
        own = result.get("properties", {}).get("continuation", {}).get("properties", {}).get("self_assessment", {})
        own.get("properties", {}).pop(FIELD, None)
        if "required" in own:
            own["required"] = [key for key in own["required"] if key != FIELD]
        return result
    if stage not in ("tester", "review_checkpoint"):
        return result
    field = _fields(result, stage).get(FIELD)
    if not isinstance(field, dict):
        return result
    gaps = _gaps(assessment)
    field["maxItems"] = len(gaps)
    if gaps:
        # Handles first: a model copies "L12" reliably where it mistypes one of thirty 64-hex ids.
        # The full ids stay accepted, so saved reports and scripted Testers bind as before.
        names = [name for name in _names(gaps) if name not in gaps] + list(gaps)
        props = field["items"]["properties"]
        props["gap_id"] = {**props["gap_id"], "enum": names}
    return result


def validation_schema(schema, assessment, stage):
    """Widen the offered gap_id enum to the obligations current at validation.

    The generation enum is a launch-time snapshot of the reason_required gaps, and proofs
    re-run between that moment and validation, so the proof document a Tester read can name
    obligations the saved enum never offered (#3286). A decision naming a current obligation
    is decided work whatever its status: an accepted exception on an already-tested line
    never applies, because autocode_changed_code_evidence applies exceptions only to lines
    with no mutation outcome, and a name resolving to no current obligation keeps the
    enum's refusal. maxItems covers every obligation, since a report may decide them all.
    """
    result = copy.deepcopy(schema)
    if stage not in ("tester", "review_checkpoint"):
        return result
    field = _fields(result, stage).get(FIELD)
    if not isinstance(field, dict):
        return result
    obligations = _obligations(assessment)
    field["maxItems"] = len(obligations)
    if obligations:
        names = [name for name in _names(obligations) if name not in obligations] + list(obligations)
        props = field["items"]["properties"]
        props["gap_id"] = {**props["gap_id"], "enum": names}
    return result


def normalize_absent(value, schema, record):
    """Legacy omissions mean no decision; supplied decisions remain untouched."""
    stage = _stage(record)
    if stage not in ("tester", "review_checkpoint"):
        return value
    field = _fields(schema, stage).get(FIELD, {})
    kind = field.get("type")
    if not isinstance(kind, list) or "array" not in kind or "null" not in kind:
        return value
    result = copy.deepcopy(value)
    target = result.get("validation") if stage == "review_checkpoint" else result
    if isinstance(target, dict):
        target.setdefault(FIELD, None)
    return result


def undecided_gaps(assessment, decisions, offered_schema, stage):
    """Current offered obligations no supplied decision settles, in proof order."""
    field = _fields(offered_schema if isinstance(offered_schema, dict) else {}, stage).get(FIELD)
    if not isinstance(field, dict):
        return []
    offered = field.get("items", {}).get("properties", {}).get("gap_id", {}).get("enum")
    if not isinstance(offered, list):
        return []
    gaps = _gaps(assessment)
    names = _names(gaps)
    decided = {names.get(row.get("gap_id"), row.get("gap_id")) for row in decisions or [] if isinstance(row, dict)}
    return [row for identity, row in gaps.items() if identity in offered and identity not in decided]


def tester_only(row) -> bool:
    """True for an open line no Builder test can mark tested: no mutation starts there.

    Whether its runner made no mutants at all or the line has no mutation site, nothing a test adds
    gives it line-specific behavioral evidence; only an independently checked reason settles it. An
    overlapping parent mutation is retained separately and never gives positive child credit. The Tester's
    report repair (tester_only_gaps) and the changed-line repair route (autocode_changed_code_rework)
    read this one answer (#3817).
    """
    return not row.get("mutation_outcomes")


def open_gaps(assessment):
    """Every current reason_required obligation, in proof order."""
    return list(_gaps(assessment).values())


def tester_only_gaps(assessment, decisions, offered_schema, stage):
    """Offered gaps with no mutation site, which another Builder test cannot close."""
    return [row for row in undecided_gaps(assessment, decisions, offered_schema, stage) if tester_only(row)]


def bind(assessment, decisions, record, *, offered_schema, verified_refs):
    """Return explicit, source-bound review decisions for the domain assessor.

    A nullable/absent field grants nothing. Accepted rows alone can satisfy a gap;
    rejected rows remain available for disclosure. Evidence aliases resolve only
    through the caller's authenticated, pinned reference map. Each decision must name
    a current obligation — one the offered schema offered, or one a later proof made
    current before the report arrived (#3286) — and its identity is re-derived from
    the exact file, bytes and line. Builder self-checks and completion prose never
    create authority.
    """
    if decisions is None or decisions == []:
        return []
    if not isinstance(decisions, list):
        raise ValueError("Changed-code exception decisions must be an array or null")
    stage = _stage(record)
    if (stage, record.get("role")) not in (("tester", "tester"), ("review_checkpoint", "task_planner")):
        raise ValueError("Changed-code reasons require an independent Tester report")
    if not isinstance(assessment, dict) or (
        not assessment.get("source_revision")
        or not assessment.get("proof_context")
        or record.get("source_revision") != assessment["source_revision"]
        or record.get("changed_files") != []
        or not isinstance(record.get("output"), str)
        or not record["output"]
    ):
        raise ValueError("Changed-code reason review does not match a read-only current source")
    field = _fields(offered_schema, stage).get(FIELD, {})
    offered = field.get("items", {}).get("properties", {}).get("gap_id", {}).get("enum")
    obligations = _obligations(assessment)
    current = _names(obligations)
    if (
        not isinstance(offered, list)
        or not offered
        or len(offered) != len(set(offered))
        or not isinstance(field.get("maxItems"), int)
        # The offer is a launch-time snapshot of the gap set: proofs re-run between that moment
        # and this binding, so an offered name need only name a current obligation (#3286).
        # A schema from another run or source still names none.
        or not set(offered) <= set(current)
        or not isinstance(verified_refs, dict)
    ):
        raise ValueError("Changed-code reason review has no exact current offered gap binding")
    fields = set(field.get("items", {}).get("properties") or ())
    if fields not in (set(SCHEMA["items"]["properties"]), LEGACY_FIELDS):
        raise ValueError("Changed-code reason review has no exact current offered gap binding")
    # The quote authenticates the line: re-bind a uniquely-matching misquoted handle before refusing
    # the rest, and keep a receipt of each mechanical correction (#4218).
    receipts = rebind_misquoted(assessment, decisions)
    mismatches = misquoted(assessment, decisions)
    if mismatches:
        raise ValueError(misquote_message(mismatches))
    rebound = {row["to"]: row["from"] for row in receipts}
    result, seen = [], set()
    for row in decisions:
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("Malformed changed-code exception decision")
        supplied = row.get("gap_id")
        # A name the offer predates still binds when it names a current obligation; the digest
        # check below authenticates the binding either way (#3286).
        identity = current.get(supplied) if isinstance(supplied, str) else None
        if not isinstance(identity, str) or identity in seen:
            raise ValueError("Changed-code reason names a duplicate, unknown or stale gap")
        seen.add(identity)
        reason, refs = row.get("reason"), row.get("evidence_refs")
        problem = decision_problem(row)
        if problem:
            raise ValueError("Changed-code reason requires an explicit judgment, reason and evidence: " + problem)
        evidence = []
        for ref in refs:
            actual = verified_refs.get(ref)
            if not isinstance(actual, str) or not actual.strip():
                raise ValueError(f"Changed-code reason cites unauthenticated evidence: {ref!r}")
            if actual not in evidence:
                evidence.append(actual)
        gap = obligations[identity]
        if (
            not isinstance(gap.get("path"), str)
            or not gap["path"]
            or not isinstance(gap.get("sha256"), str)
            or len(gap["sha256"]) != 64
            or type(gap.get("line")) is not int
            or gap["line"] < 1
            or line_evidence.gap_id(
                assessment["source_revision"], assessment["proof_context"], gap["path"], gap["sha256"], gap["line"]
            )
            != identity
        ):
            raise ValueError("Changed-code reason gap lacks its exact file and line binding")
        entry = {
            "gap_id": identity,
            "source_revision": assessment["source_revision"],
            "proof_context": assessment["proof_context"],
            "path": gap["path"],
            "sha256": gap["sha256"],
            "line": gap["line"],
            **({"source_line": gap["source_line"]} if isinstance(gap.get("source_line"), str) else {}),
            "accepted": row["decision"] == "accept",
            "reason_kind": row["reason_kind"],
            "reason": reason.strip(),
            "evidence": evidence,
            "reviewer": {"stage": stage, "role": record["role"], "output": record["output"]},
        }
        if identity in rebound:
            # The handle this decision supplied before its quote re-bound it to the line it describes.
            entry["rebound_from"] = rebound[identity]
        result.append(entry)
    return result
