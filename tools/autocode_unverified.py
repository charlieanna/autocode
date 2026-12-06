"""Normalized unverified criterion IDs and caveat notes on a validation record (#4557).

Gaps on approved criteria belong in ``criterion_results`` (``NOT_VERIFIED`` / ``UNVERIFIED``) and as exact
approved IDs in ``unverified_criteria``; tool caveats that affect no criterion belong in ``notes``. Arriving
reports are checked for contradictions so an unverified criterion cannot disappear behind a ``PASS``, and older
mixed entries are normalized once using full criterion-ID boundaries (``[A-Za-z0-9_.-]``) for milestones,
completion, refusal messages, and ``autocode_human_review_flow`` alike.
"""

from __future__ import annotations

import re
from typing import Any


def _matches_id(text: str, cid: str) -> bool:
    return bool(cid) and bool(
        re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(cid)}(?![A-Za-z0-9_]|[.-]+[A-Za-z0-9_])", text)
    )


def _unknown_family_ids(texts: list[str], criterion_ids: list[str], known: set[str]) -> list[str]:
    prefixes = sorted(
        {m.group(0) for cid in criterion_ids if (m := re.match(r"[A-Za-z_]+", str(cid)))},
        key=len,
        reverse=True,
    )
    if not prefixes:
        return []
    pattern = re.compile(
        r"(?<![A-Za-z0-9_.-])(?:"
        + "|".join(map(re.escape, prefixes))
        + r")\d+(?:[._-][A-Za-z0-9_]+)*(?![A-Za-z0-9_]|[.-]+[A-Za-z0-9_])"
    )
    found: list[str] = []
    for text in texts:
        for token in pattern.findall(text):
            if token not in known and token not in found:
                found.append(token)
    return found


def named(entries: Any, criterion_ids: Any) -> list[str]:
    """The IDs in ``criterion_ids``, in that order, that any entry names as a complete criterion ID."""
    texts = [str(entry) for entry in entries or []]
    return [cid for cid in criterion_ids if isinstance(cid, str) and any(_matches_id(text, cid) for text in texts)]


def _structured(validation: dict[str, Any]) -> bool:
    # Older retained records may already contain notes synthesized from the mixed field.
    return isinstance(validation.get("notes"), list) and "unverified_source" not in validation


def normalize(validation: dict[str, Any], criterion_ids: Any) -> dict[str, Any]:
    """Record criterion status and retain caveats for both current and saved reports."""
    ordered = [str(cid) for cid in criterion_ids or [] if isinstance(cid, str) and cid]
    known = set(ordered)
    if _structured(validation):
        pending = ids(validation, ordered)
        return {**validation, "unverified_criteria": pending, "unverified_ids": pending}
    entries = [str(entry) for entry in validation.get("unverified_criteria") or []]
    matched = named(entries, ordered)
    unknown = _unknown_family_ids(entries, ordered, known)
    unidentified = list(
        dict.fromkeys(
            entry
            for entry in entries
            if entry.strip()
            and not any(_matches_id(entry, cid) for cid in ordered)
            and not _unknown_family_ids([entry], ordered, known)
        )
    )
    passing = validation.get("verdict") == "PASS"
    return {
        **validation,
        "unverified_ids": [*matched, *unknown, *([] if passing else unidentified)],
        "unverified_scope": ordered,
        "unverified_source": entries,
        "unverified_verdict": validation.get("verdict"),
        "unverified_notes": unidentified if passing else [],
    }


def ids(validation: dict[str, Any] | None, criterion_ids: Any, *, include_unknown: bool = False) -> list[str]:
    """Normalized unverified criterion IDs for ``criterion_ids``."""
    if not isinstance(validation, dict):
        return []
    ordered = [str(cid) for cid in criterion_ids or [] if isinstance(cid, str) and cid]
    if _structured(validation):
        pending = {
            row["id"]
            for row in validation.get("criterion_results") or []
            if row.get("status") in ("NOT_VERIFIED", "UNVERIFIED")
        }
        approved = [cid for cid in ordered if cid in pending]
        if not include_unknown:
            return approved
        known = set(ordered)
        extra = list(
            dict.fromkeys(
                str(entry)
                for entry in validation.get("unverified_criteria") or []
                if str(entry).strip() and str(entry) not in known
            )
        )
        return [*approved, *extra]
    known = set(ordered)
    entries = [str(entry) for entry in validation.get("unverified_criteria") or []]
    saved_ids = validation.get("unverified_ids")
    saved_scope = validation.get("unverified_scope")
    if (
        isinstance(saved_ids, list)
        and isinstance(saved_scope, list)
        and validation.get("unverified_source") == entries
        and validation.get("unverified_verdict") == validation.get("verdict")
        and known <= set(saved_scope)
    ):
        pool = [str(cid) for cid in saved_ids]
        scope_set = set(saved_scope)
    else:
        pool = normalize(validation, ordered)["unverified_ids"]
        scope_set = known
    approved = [cid for cid in ordered if cid in set(pool)]
    if not include_unknown:
        return approved
    return [*approved, *(cid for cid in pool if cid not in scope_set)]


def notes(validation: dict[str, Any] | None, criterion_ids: Any = ()) -> list[str]:
    """Normalized caveat notes from ``validation`` that name no criterion ID."""
    if not isinstance(validation, dict):
        return []
    if _structured(validation):
        return [item for item in validation["notes"] if isinstance(item, str) and item.strip()]
    entries = [str(entry) for entry in validation.get("unverified_criteria") or []]
    if (
        isinstance(validation.get("unverified_notes"), list)
        and validation.get("unverified_source") == entries
        and validation.get("unverified_verdict") == validation.get("verdict")
    ):
        return validation["unverified_notes"]
    return normalize(validation, criterion_ids)["unverified_notes"]


def conflicts(
    validation: dict[str, Any],
    criterion_ids: Any,
    human_ids: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Contradictions in an arriving report where a PASS criterion is also listed as unverified."""
    ordered = [str(cid) for cid in criterion_ids or [] if isinstance(cid, str) and cid]
    results = {
        str(row["id"]): row.get("status")
        for row in validation.get("criterion_results") or []
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    if _structured(validation):
        listed = validation.get("unverified_criteria") or []
        pending = set(ids(validation, ordered))
        invalid = [cid for cid in listed if cid not in pending]
        if invalid:
            return [
                "unverified_criteria must list only exact IDs marked NOT_VERIFIED in criterion_results: "
                + ", ".join(invalid)
                + ". Put explanations and tool caveats in notes."
            ]
        return []
    listed = named(validation.get("unverified_criteria"), ordered)
    masked = [cid for cid in listed if cid not in human_ids and results.get(cid) == "PASS"]
    if not masked:
        return []
    return [
        f"Validation marks {', '.join(masked)} PASS in criterion_results while listing them in "
        "unverified_criteria; report unverified criteria as NOT_VERIFIED in criterion_results and put tool "
        "caveats that affect no criterion in notes"
    ]


def admit(
    state: Any,
    validation: dict[str, Any],
    pins: dict[str, Any] | None = None,
    record: dict[str, Any] | None = None,
    stage: str | None = None,
) -> dict[str, Any]:
    """Validate arriving ``validation`` against ``state``'s criteria and normalize it once."""
    ordered = [c["id"] for c in state.get("acceptance_criteria") or []]
    criteria = ((state.get("goal_contract") or {}).get("body") or {}).get("acceptance_criteria") or []
    human = {c["id"] for c in criteria if isinstance(c, dict) and c.get("human_review")}
    if found := conflicts(validation, ordered, human):
        raise ValueError("; ".join(found))
    if record is not None:
        validation = {
            **validation,
            "evidence_hashes": pins or {},
            "criteria_revision": state["criteria_revision"],
            "source_revision": record["source_revision"],
            "output": record["output"],
            "reviewer_role": record.get("role", stage),
        }
    return normalize(validation, ordered)
