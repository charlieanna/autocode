"""Authenticate and retain bounded original-brief observations in the goal body.

Only reviewed_body writes body.brief_acceptance. Draft/approval/replay/completion
read it; the manifest and reviewer provenance share the existing contract hash.
There is no new run-state key or controller. The compiler only receives genuine
human sources, never delegated defaults or model-authored criteria.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_brief_acceptance as acceptance
    from . import autocode_source_log as source_log
    from . import autocode_source_trace as source_trace
    from . import autocode_util as util
except ImportError:
    import autocode_brief_acceptance as acceptance
    import autocode_source_log as source_log
    import autocode_source_trace as source_trace
    import autocode_util as util

PROPOSALS_SCHEMA = acceptance.PROPOSALS_SCHEMA
REVIEW_STAGES = frozenset({"review_plan", "finalize_plan", "plan_finalize"})
KEY = "brief_acceptance"


def handoff_task(task, records):
    """Task field for a citation-stage handoff when source_inventory already carries the brief.

    Keeps the full user request only in source_inventory so a program child's brief is not
    embedded a second time beside the same text under task (#1337). Conversation turns whose
    request is not byte-identical to any inventory row keep the full task string.
    """
    if not task:
        return task
    for row in records or []:
        if isinstance(row, dict) and row.get("text") == task and row.get("id"):
            return f"see source_inventory id {row['id']}"
    if (framed := source_log.split_framed_task(task)) is not None:
        ids = [
            next(
                (
                    row["id"]
                    for row in (records or [])
                    if isinstance(row, dict) and row.get("text") == text and row.get("id")
                ),
                None,
            )
            for _, text in framed
        ]
        if ids and all(ids):
            return f"see source_inventory ids {', '.join(ids)}"
    return task


def sources(state: RunState):
    logged = source_log.sources(state)
    if logged is not None:
        return logged
    task = state.get("task") or ""
    records = [
        {"id": f"task:{i}", "kind": kind, "text": text} for i, (kind, text) in enumerate(source_log.task_pairs(task))
    ]
    # Preserve the actual human-event order. A replacement cannot point back to
    # an older answer or revive an earlier declaration through a cycle.
    feedback = state.get("brief_feedback") or []
    answers = state.get("answers") or {}
    for event in state.get("user_events") or []:
        if not isinstance(event, dict):
            continue
        if (
            event in feedback
            and event.get("kind") == "brief_feedback"
            and event.get("actor") in ("user_cli", "user_intervention")
            and event.get("id")
            and event.get("text")
        ):
            records.append(
                {
                    "id": "feedback:" + event["id"],
                    "kind": "user_intervention" if event["actor"] == "user_intervention" else "user_feedback",
                    "text": event["text"],
                }
            )
        elif (
            event.get("kind") == "answer"
            and event.get("actor") == "user_cli"
            and event.get("question_id")
            and answers.get(event["question_id"]) == event
            and event.get("text")
        ):
            records.append({"id": "answer:" + event["question_id"], "kind": "user_answer", "text": event["text"]})
    return records


def _version(state: RunState):
    """A sealed manifest pins this run's compiler, including subsequent reviews."""
    wrapper = _wrapper((state.get("goal_contract") or {}).get("body"))
    return wrapper["manifest"]["version"] if wrapper else acceptance.VERSION


def _inventory(state: RunState, records=None):
    return acceptance.inventory(sources(state) if records is None else records, version=_version(state))


def inventory(state: RunState):
    return [{**row, "declaration_hash": acceptance.digest(row)} for row in _inventory(state)]


def _wrapper(body):
    return (body or {}).get(KEY)


def _past_observations(state: RunState):
    rows = {}
    for contract in [*(state.get("contract_history") or []), state.get("goal_contract") or {}]:
        wrapper = _wrapper(contract.get("body")) or {}
        for row in (wrapper.get("manifest") or {}).get("observations", []):
            rows[row["hash"]] = row
    return rows


def _amendments(state: RunState, changes):
    """Derive inactive declarations from exact, genuine source amendments."""
    declarations = {row["id"]: row for row in _inventory(state)}
    human_sources = sources(state)
    records = {row["id"]: row for row in human_sources}
    order = {row["id"]: index for index, row in enumerate(human_sources)}
    past = _past_observations(state)
    inactive, normalized, old_to_new = [], [], []
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"previous_hash", "declaration_id", "source_event_id"}:
            raise ValueError("Brief observation changes need the exact previous hash, declaration and human source")
        previous = past.get(change["previous_hash"])
        old = (
            previous["declaration"]
            if previous
            else next((row for row in declarations.values() if acceptance.digest(row) == change["previous_hash"]), None)
        )
        new = declarations.get(change["declaration_id"])
        source = records.get(change["source_event_id"])
        if (
            not old
            or not new
            or not source
            or source["kind"] == "task"
            or new["source_id"] != source["id"]
            or old["id"] in seen
            or old["id"] == new["id"]
            or old["program"] != new["program"]
            or old["observe_argv"] != new["observe_argv"]
            or order.get(old["source_id"], -1) >= order[source["id"]]
        ):
            raise ValueError("A brief observation replacement needs an actual human amendment to that exact CLI")
        text = source["text"]
        invocation = old["program"] + " " + " ".join(old["observe_argv"])
        if not re.search(r"\b(?:replace|instead|change|revise)\b", text, re.I) or not (
            old["literal"] in text or invocation in text
        ):
            raise ValueError("The saved human source does not explicitly replace this original output obligation")
        seen.add(old["id"])
        inactive.append(old["id"])
        normalized.append(copy.deepcopy(change))
        old_to_new.append((previous or {"declaration": old, "hash": change["previous_hash"]}, new))
    return inactive, normalized, old_to_new


def _verify_review(review, manifest):
    if not isinstance(review, dict) or set(review) != {
        "stage",
        "events",
        "events_sha256",
        "output",
        "output_sha256",
        "proposals_sha256",
    }:
        raise ValueError("Original-brief observations need retained independent Plan Reviewer provenance")
    path = Path(review["events"])
    output = Path(review["output"])
    proposals = [row["proposal"] for row in manifest["observations"]]
    proposal_hash = acceptance.digest(sorted(proposals, key=lambda row: row["declaration_id"]))
    if (
        review["stage"] not in REVIEW_STAGES
        or path.is_symlink()
        or not path.is_file()
        or util.file_hash(path) != review["events_sha256"]
        or output.is_symlink()
        or not output.is_file()
        or util.file_hash(output) != review["output_sha256"]
        or proposal_hash != review["proposals_sha256"]
    ):
        raise ValueError("Original-brief Plan Reviewer provenance is missing or changed")
    declarations = {row["declaration"]["id"]: row["declaration"] for row in manifest["observations"]}
    raw = util.read_object(output).get("brief_observations") or []
    try:
        sealed = [acceptance.normalized_proposal(declarations[row["declaration_id"]], row)[0] for row in raw]
    except (ValueError, TypeError, KeyError) as error:
        raise ValueError("Original-brief Plan Reviewer provenance is missing or changed") from error
    if acceptance.digest(sorted(sealed, key=lambda row: row["declaration_id"])) != proposal_hash:
        raise ValueError("Original-brief Plan Reviewer provenance is missing or changed")


def validate_body(state: RunState, body, *, ready=False):
    human = sources(state)

    def trace_checks():
        source_trace.check_citations(body, human)
        source_trace.verify(state, body, human, ready=ready)

    wrapper = _wrapper(body)
    declared = _inventory(state)
    if wrapper is None:
        if ready and declared:
            raise ValueError("The original brief needs independent Plan Reviewer output observations before approval")
        trace_checks()
        return
    if not isinstance(wrapper, dict) or set(wrapper) != {"manifest", "review", "amendments"}:
        raise ValueError("Invalid protected original-brief observation record")
    inactive, _, _ = _amendments(state, wrapper["amendments"])
    human_sources = human
    manifest = wrapper["manifest"]
    previous = _wrapper((state.get("goal_contract") or {}).get("body"))
    if (
        not ready
        and wrapper == previous
        and manifest.get("inventory_hash") != acceptance.digest(_inventory(state, human_sources))
    ):
        # A new genuine human event can add obligations while the Planner drafts
        # a revision. Retain and authenticate the old binding; only the final
        # Reviewer may replace it, and approval always requires the full inventory.
        retained = next(
            (
                human_sources[:length]
                for length in range(1, len(human_sources))
                if acceptance.digest(_inventory(state, human_sources[:length])) == manifest["inventory_hash"]
            ),
            None,
        )
        if retained is None:
            raise ValueError("The retained original-brief source inventory changed")
        manifest = acceptance.verify(retained, manifest, inactive=inactive)
    else:
        manifest = acceptance.verify(human_sources, manifest, inactive=inactive)
    ids = {row["id"] for row in body.get("acceptance_criteria", [])}
    if any(not set(row["proposal"]["criterion_ids"]) <= ids for row in manifest["observations"]):
        raise ValueError("A brief observation refers to an unknown acceptance criterion")
    _verify_review(wrapper["review"], manifest)
    trace_checks()


def reviewed_body(state: RunState, body, proposals, record, *, changes=(), trace=None):
    result = copy.deepcopy(body)
    previous = _wrapper((state.get("goal_contract") or {}).get("body"))
    if not _inventory(state) and previous is None:
        if result.get(KEY) is not None:
            raise ValueError("A model cannot invent an original-brief observation record")
        # Seal when the reviewer left execution evidence, named a judgment, or
        # criteria already cite sources. Synthetic apply_planning helpers that
        # only name an output path keep the pre-#595 body (no seal); validate_body
        # still accepts contracts whose criteria cite nothing.
        if trace is not None or source_trace.any_citations(result) or source_trace.reviewer_evidence(record):
            return source_trace.reviewed(state, result, trace, record, sources(state))
        return result
    if record.get("stage") not in REVIEW_STAGES:
        raise ValueError("Only the independent Plan Reviewer can originate brief observations")
    events = Path(record.get("events") or "")
    if events.is_symlink() or not events.is_file():
        raise ValueError("Original-brief observations require the actual Plan Reviewer execution evidence")
    output = Path(record.get("output") or "")
    if output.is_symlink() or not output.is_file():
        raise ValueError("Original-brief observations require the actual Plan Reviewer report")
    amendments = [*(previous or {}).get("amendments", []), *changes]
    inactive, amendments, replacements = _amendments(state, amendments)
    manifest = acceptance.bind(sources(state), proposals, inactive=inactive, version=_version(state))
    if previous:
        by_declaration = {row["declaration"]["id"]: row for row in manifest["observations"]}
        successors = {old["declaration"]["id"]: new["id"] for old, new in replacements}
        authorizations = []
        for old in previous["manifest"]["observations"]:
            ident = old["declaration"]["id"]
            if ident not in successors:
                continue
            while ident in successors:
                ident = successors[ident]
            new = by_declaration[ident]
            authorizations.append(
                {
                    "previous_hash": old["hash"],
                    "replacement_hash": new["hash"],
                    "replacement_source_sha256": new["declaration"]["source_sha256"],
                }
            )
        acceptance.preserve(previous["manifest"], manifest, replacements=authorizations)
    review = {
        "stage": record["stage"],
        "events": str(events),
        "events_sha256": util.file_hash(events),
        "output": str(output),
        "output_sha256": util.file_hash(output),
        "proposals_sha256": acceptance.digest(
            sorted([row["proposal"] for row in manifest["observations"]], key=lambda row: row["declaration_id"])
        ),
    }
    result[KEY] = {"manifest": manifest, "review": review, "amendments": amendments}
    result = source_trace.reviewed(state, result, trace, record, sources(state))
    validate_body(state, result)
    return result


def prepare_body(state: RunState, body, origin, record=None):
    result = copy.deepcopy(body)
    if result.get(source_trace.KEY) is None:
        source_trace.strip_framing_citations(result, sources(state))
    result = source_trace.prepare(state, result, origin, record)
    previous = _wrapper((state.get("goal_contract") or {}).get("body"))
    supplied = _wrapper(result)
    if supplied == previous:
        return result
    if supplied is None and previous is not None:
        result[KEY] = copy.deepcopy(previous)
        return result
    if origin in {"finalize_plan", "plan_finalize", "adaptive_review_approval"}:
        validate_body(state, result)
        if supplied is not None and (record or {}).get("stage") != supplied["review"]["stage"]:
            raise ValueError("Original-brief observations do not belong to this Plan Reviewer execution")
        return result
    raise ValueError("A Planner, Builder or edited contract cannot replace independently derived brief observations")


def whole_product_claim(state: RunState, report, *, progressive_context=None):
    """Select full observations only for an evidenced current whole-product claim.

    Task-local PASS and progressive contributions are insufficient. The existing
    controller separately authenticates report identity, source and human-only
    pending proof before calling clean replay.
    """
    criteria = (state.get("goal_contract") or {}).get("body", {}).get("acceptance_criteria") or []
    required = {row["id"] for row in criteria if not row.get("human_review")}
    rows = report.get("criterion_results") or []
    passed = {row["id"] for row in rows if row.get("status") == "PASS" and row.get("evidence_refs")}
    if not required or not required <= passed or len({row["id"] for row in rows}) != len(rows):
        return False
    if progressive_context:
        due = {
            cid
            for check in progressive_context.get("required_checks", [])
            if check.get("relation") == "fully_verify"
            for cid in check.get("criterion_ids", [])
        }
        if progressive_context.get("outstanding_criteria") or not required <= due:
            return False
    return True


def observations(state: RunState, *, progressive_context=None, all_observations=False):
    """Canonical cases due in this task; completion independently requests all."""
    body = (state.get("goal_contract") or {}).get("body") or {}
    validate_body(state, body, ready=True)
    wrapper = _wrapper(body)
    if wrapper is None:
        return []
    rows = wrapper["manifest"]["observations"]
    if all_observations:
        return rows
    if progressive_context:
        selected = {
            cid
            for check in progressive_context.get("required_checks", [])
            if check.get("relation") == "fully_verify"
            for cid in check.get("criterion_ids", [])
        }
    else:
        selected = set((state.get("current_task") or {}).get("acceptance_criteria") or [])
        if not selected:
            return rows
    return [row for row in rows if selected.intersection(row["proposal"]["criterion_ids"])]


def commands(state: RunState, *, python="python3", timeout=15, progressive_context=None, all_observations=False):
    selected = observations(state, progressive_context=progressive_context, all_observations=all_observations)
    wrapper = _wrapper((state.get("goal_contract") or {}).get("body"))
    if wrapper is None:
        return []
    inactive, _, _ = _amendments(state, wrapper["amendments"])
    generated = acceptance.commands(
        sources(state), wrapper["manifest"], inactive=inactive, python=python, timeout=timeout
    )
    wanted = {row["hash"] for row in selected}
    return [
        command
        for row, command in zip(wrapper["manifest"]["observations"], generated, strict=False)
        if row["hash"] in wanted
    ]
