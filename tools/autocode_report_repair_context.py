"""Ground report repairs in saved context without rewriting execution history."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_changed_code_review as changed_code_review
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_changed_code_review as changed_code_review
    import autocode_prompts as prompts


import copy
import difflib
import json
import re

try:
    from . import autocode_changeset_context as changeset_context
    from . import autocode_code_citations as code_citations
    from . import autocode_contract_revision as contract_revision
    from . import autocode_coordination_context as coordination_context
    from . import autocode_draft_failure_correction as failure_correction
    from . import autocode_goals as goals
    from . import autocode_plan_retention as retention
    from . import autocode_regression_reference as regression_reference
    from . import autocode_report_edits as report_edits
    from . import autocode_requirement_retention as requirement_retention
    from . import autocode_roles as roles
    from . import autocode_source_log as source_log
    from . import autocode_source_trace as source_trace
except ImportError:
    import autocode_changeset_context as changeset_context
    import autocode_code_citations as code_citations
    import autocode_contract_revision as contract_revision
    import autocode_coordination_context as coordination_context
    import autocode_draft_failure_correction as failure_correction
    import autocode_goals as goals
    import autocode_plan_retention as retention
    import autocode_regression_reference as regression_reference
    import autocode_report_edits as report_edits
    import autocode_requirement_retention as requirement_retention
    import autocode_roles as roles
    import autocode_source_log as source_log
    import autocode_source_trace as source_trace

PLANNING_STAGES = frozenset(roles.ALL_PLANNING_STAGES)
DECISION_STAGES = frozenset({"plan_task", "review_completion", "review_checkpoint", "resolve"})


def requirements_sources(state: RunState, stage: str) -> dict:
    """Give a Requirements repair the saved IDs needed to cite a user correction or linked origin issue."""
    if stage != "requirements_gather":
        return {"previous_requirements": None}
    previous = ((state.get("requirements_handoff") or {}).get("report") or {}).get("requirements", [])
    result = {
        "previous_requirements": copy.deepcopy(previous),
        "read_paths": sorted(code_citations.read_paths(state, stage)),
        "review_only": bool((state.get("settings") or {}).get("review_only")),
        "requirements_correction_sources": requirement_retention.correction_sources(state, previous),
    }
    source_log.add_linked_context(state, result, stage)
    return result


def baseline_instruction(stage: str) -> str:
    """Distinguish planning and proposed tasks from immutable execution history."""
    if stage == "requirements_gather":
        return prompts.get("fragments/report-repair-context/baseline-instruction-02.md") + prompts.get(
            "fragments/report-repair-context/requirements-corrections.md"
        )
    if stage in PLANNING_STAGES:
        instruction = prompts.get("fragments/report-repair-context/baseline-instruction-02.md") + prompts.get(
            "fragments/autoplanner/proof-reference-rule.md"
        )
        if stage in source_trace.REVIEW_STAGES:
            instruction += prompts.get("fragments/autoplanner/source-citation-rule.md")
        return instruction
    if stage in DECISION_STAGES:
        return prompts.get("fragments/report-repair-context/baseline-instruction-03.md")
    return prompts.get("fragments/report-repair-context/baseline-instruction.md")


def clarification_context(state: RunState, stage: str) -> dict:
    """Return the human and investigation context needed to repair a planning report."""
    if stage not in PLANNING_STAGES:
        return {}

    handoff = copy.deepcopy(state.get("requirements_handoff"))
    questions = ((handoff or {}).get("report") or {}).get("open_questions", [])
    investigation = state.get("investigation_request")
    if not isinstance(investigation, dict) or investigation.get("stage") != stage:
        investigation = None
    question_ids = {row.get("id") for row in questions if isinstance(row, dict)}
    if investigation:
        question_ids.update(investigation.get("all_question_ids") or investigation.get("question_ids") or [])
        question_ids.update(row.get("id") for row in investigation.get("questions", []) if isinstance(row, dict))
    answers = state.get("answers") or {}
    feedback = state.get("brief_feedback") or []
    reports = (state.get("planning") or {}).get("reports") or {}
    predecessors = (
        ("draft_plan", "review_plan", "revise_plan")
        if stage == "finalize_plan"
        else ("draft_plan", "review_plan")
        if stage == "revise_plan"
        else ()
    )
    return {
        **({"coordinated_member": member} if (member := coordination_context.context(state)) else {}),
        **({"changeset_member": linked} if not member and (linked := changeset_context.context(state)) else {}),
        **(
            {"retained_contract": retention.token(state), "retained_criteria": retention.inventory(state)}
            if retention.token(state)
            else {}
        ),
        "protected_contract": goals.protected_contract_snapshot(state) if stage in goals.PLANNER_ORIGINS else None,
        "planning_exchange": planning_exchange(reports, predecessors),
        "requirements_handoff": handoff,
        "investigation_request": copy.deepcopy(investigation),
        "clarification_episode": copy.deepcopy(state.get("clarification_episode")),
        "previous_requirements": ((handoff or {}).get("report") or {}).get("requirements", [])
        if stage == "requirements_gather"
        else None,
        "required_source_quotes": {
            row["id"]: row["source_quote"]
            for row in ((handoff or {}).get("report") or {}).get("requirements", [])
            if isinstance(row, dict) and "id" in row and "source_quote" in row
        },
        "saved_answers": {key: copy.deepcopy(answers[key]) for key in question_ids if key in answers},
        "saved_feedback": [
            {key: event[key] for key in ("id", "actor", "text") if key in event}
            for event in feedback
            if isinstance(event, dict)
        ],
    }


def planning_exchange(reports: dict, predecessors: tuple[str, ...]) -> dict:
    """The predecessor reports a plan-finalize repair sees, with the draft under review included once.

    The newest predecessor contract is the draft the rejected stage reviewed; an earlier one is
    superseded. The stage prompt includes the current contract once (units/autoplanner.context);
    a program child's plan-finalize repair that carried both drafts in full passed the 256 KiB
    repair cap (#1337). A superseded report keeps every other field, and its whole text stays at
    its output path."""
    exchange = {name: copy.deepcopy(reports[name]) for name in predecessors if name in reports}
    drafts = [
        entry["report"]
        for entry in exchange.values()
        if isinstance(entry, dict) and isinstance(entry.get("report"), dict) and "contract" in entry["report"]
    ]
    for report in drafts[:-1]:
        del report["contract"]
    return exchange


def repair_payloads(state: RunState, stage: str) -> tuple[dict, dict | None]:
    """Separate clarification and approved-contract handoffs without copying state twice."""
    clarification = clarification_context(state, stage)
    protected_contract = clarification.pop("protected_contract", None)
    return clarification, protected_contract


def criterion_retention(clarification: dict, stage: str, schema: dict | None = None) -> tuple[str, dict]:
    """Author repairs need exact current references, without repeating earlier plan reports."""
    if stage not in retention.AUTHORS - retention.FINAL or not clarification.get("retained_contract"):
        return "", {}
    if (
        stage == "revise_plan"
        and schema is not None
        and retention.allows_delta(schema)
        and not retention.allows_row_references(schema)
    ):
        return "", {"retained_contract": clarification["retained_contract"]}
    return retention.RULE, {
        "retained_criteria": copy.deepcopy(clarification["retained_criteria"]),
        "retained_contract": clarification["retained_contract"],
    }


def _original_overlay(original, latest) -> dict:
    """Losslessly encode an older JSON value relative to the complete current value."""
    delta: dict = {"remove": [], "replace": []}

    def compare(old, new, path):
        if isinstance(old, dict) and isinstance(new, dict):
            delta["remove"].extend([*path, key] for key in new if key not in old)
            for key, value in old.items():
                if key in new:
                    compare(value, new[key], [*path, key])
                else:
                    delta["replace"].append({"path": [*path, key], "value": copy.deepcopy(value)})
        elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
            for index, (before, after) in enumerate(zip(old, new, strict=True)):
                compare(before, after, [*path, index])
        elif type(old) is not type(new) or old != new:
            delta["replace"].append({"path": path, "value": copy.deepcopy(old)})

    compare(original, latest, [])
    return delta


def historical_author_report(stage: str, original: dict, latest: dict | None) -> tuple[str, dict | None]:
    """Keep every older author/reviewer value inline without duplicating JSON subtrees."""
    if latest is None or latest.get("unchanged_repair"):
        return "", None
    if (
        stage not in (retention.AUTHORS - retention.FINAL) | report_edits.REVIEW_STAGES
        or any(source.get("format") != "json" or source.get("truncated") for source in (original, latest))
        or any(not isinstance(source.get("content"), dict) for source in (original, latest))
    ):
        return "", original
    reference = {key: copy.deepcopy(value) for key, value in original.items() if key != "content"}
    reference["content_base"] = "rejected_report.content"
    reference["content_delta"] = _original_overlay(original["content"], latest["content"])
    if len(json.dumps(reference, indent=2)) >= len(json.dumps(original, indent=2)):
        return "", original
    review = stage in report_edits.REVIEW_STAGES
    return (
        ("HISTORICAL EXECUTION REPORT. " if review else "HISTORICAL PLANNING DRAFT. ")
        + "original_report encodes its complete older JSON inline relative to "
        "rejected_report.content: copy that base, remove each content_delta.remove path, then replace each "
        "content_delta.replace path with its exact supplied value. Path arrays name object keys or list indices; "
        "an empty path replaces the root. No file access is needed. The original artifact path/hash stay pinned. "
        + (
            "The reconstructed original is the immutable execution-history baseline, not an accepted report. "
            "Preserve exact recorded commands, including literal escape sequences; do not normalize Unicode "
            "or quoting. Repair the latest report against both recorded errors without undoing valid corrections, "
            "inventing execution or erasing failures. All ordinary evidence checks still run.\n"
            if review
            else "The complete latest rejected_report and protected_contract remain below; repair the latest draft, "
            "not the superseded one.\n"
        ),
        reference,
    )


def sources(pending: dict, read_source) -> tuple[dict, dict]:
    """Load the original and current pinned report once, in their existing order."""
    original = read_source(pending["original"])
    # An empty report-only answer is input, never a report: the next repair corrects the
    # pinned original instead (#2426). Planning and execution stages share this rule.
    latest = read_source(pending["latest_rejected"], allow_empty=True) if pending.get("latest_rejected") else original
    if (
        pending.get("latest_rejected")
        and not latest.get("empty_response")
        and latest.get("sha256") == original.get("sha256")
    ):
        return original, {**original, "unchanged_repair": True}
    return original, latest


def protected_list_differences(protected, latest) -> list[dict]:
    """Show independent literal differences even when validation stopped earlier.

    This is a read-only inventory, not another validator or a semantic comparison.
    Full contract references retain their fields and must not be treated as drops.
    Partial/malformed artifacts keep the existing error instead of guessing values.
    """
    if not isinstance(protected, dict) or latest.get("format") != "json" or latest.get("truncated"):
        return []
    report = latest.get("content")
    body = report.get("contract") if isinstance(report, dict) else None
    if not isinstance(body, dict) or "retain_contract" in body:
        return []
    differences = []
    for field in contract_revision.PROTECTED_LISTS:
        before, after = protected.get(field), body.get(field)
        if not isinstance(before, list) or not isinstance(after, list):
            continue
        if not all(isinstance(value, str) for value in [*before, *after]):
            continue
        missing = list(dict.fromkeys(value for value in before if value not in after))
        if missing:
            differences.append({"field": field, "missing": missing})
    return differences


def _canon_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _contains_same_as(value: object) -> bool:
    if isinstance(value, dict):
        return set(value) == {"same_as"} or any(_contains_same_as(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_same_as(item) for item in value)
    return False


def _dedup_against(target: Any, base: Any, pointer: str) -> tuple[Any, bool]:
    """Replace repeated subtrees with 1-hop inline `#/...` pointers when byte savings exceed overhead."""
    if _contains_same_as(base):
        if isinstance(target, dict) and isinstance(base, dict):
            changed = False
            out_d: dict = {}
            for key, val in target.items():
                if key == "same_as" or "/" in key or "~" in key or key not in base:
                    out_d[key] = val
                else:
                    out_d[key], sub_changed = _dedup_against(val, base[key], f"{pointer}/{key}")
                    changed = changed or sub_changed
            return out_d, changed
        if isinstance(target, list) and isinstance(base, list) and target and base:
            verbatim_by_canon: dict[str, int] = {}
            for idx, item in enumerate(base):
                if not _contains_same_as(item):
                    verbatim_by_canon.setdefault(_canon_json(item), idx)
            changed = False
            out_l = []
            for item in target:
                if isinstance(item, dict) and set(item) == {"same_as"}:
                    out_l.append(item)
                    continue
                canon = _canon_json(item)
                if canon in verbatim_by_canon:
                    ref = {"same_as": f"{pointer}/{verbatim_by_canon[canon]}"}
                    if len(canon.encode("utf-8")) > len(_canon_json(ref).encode("utf-8")) + 32:
                        out_l.append(ref)
                        changed = True
                        continue
                out_l.append(item)
            return out_l, changed
        return target, False
    if type(target) is type(base) and target == base:
        ref = {"same_as": pointer}
        if len(_canon_json(target).encode("utf-8")) > len(_canon_json(ref).encode("utf-8")) + 32:
            return ref, True
        return target, False
    if isinstance(target, dict) and isinstance(base, dict):
        changed = False
        out_dict: dict = {}
        for key, val in target.items():
            if key == "same_as" or "/" in key or "~" in key:
                out_dict[key] = val
            elif key in base:
                out_dict[key], sub_changed = _dedup_against(val, base[key], f"{pointer}/{key}")
                changed = changed or sub_changed
            else:
                out_dict[key] = val
        return out_dict, changed
    if isinstance(target, list) and isinstance(base, list) and target and base:
        index_by_canon: dict[str, int] = {}
        for idx, item in enumerate(base):
            index_by_canon.setdefault(_canon_json(item), idx)
        changed = False
        out_list: list[Any] = []
        for idx, item in enumerate(target):
            if isinstance(item, dict) and set(item) == {"same_as"}:
                out_list.append(item)
                continue
            canon = _canon_json(item)
            if canon in index_by_canon:
                ref = {"same_as": f"{pointer}/{index_by_canon[canon]}"}
                if len(canon.encode("utf-8")) > len(_canon_json(ref).encode("utf-8")) + 32:
                    out_list.append(ref)
                    changed = True
                    continue
            if idx < len(base) and type(item) is type(base[idx]) and isinstance(item, (dict, list)):
                new_val, sub_changed = _dedup_against(item, base[idx], f"{pointer}/{idx}")
                out_list.append(new_val)
                changed = changed or sub_changed
            else:
                out_list.append(item)
        return out_list, changed
    return target, False


def _split_command_units(command: str, mode: str) -> list[str]:
    return command.splitlines(keepends=True) if mode == "lines" else re.findall(r"\S+|\s+", command)


def _compact_executed_checks(checks: list[dict] | None, latest: dict) -> tuple[list[dict], bool]:
    """Losslessly compact repeated multi-line or long probe commands in large check transcripts."""
    if not checks:
        return [] if checks is not None else [], False
    if len(json.dumps(checks, separators=(",", ":")).encode("utf-8")) <= 32_768:
        return checks, False
    bases: list[tuple[str, str]] = []
    if latest.get("format") == "json" and not latest.get("truncated") and isinstance(latest.get("content"), dict):
        for idx, row in enumerate(latest["content"].get("checks") or []):
            cmd = row.get("command") if isinstance(row, dict) else None
            if isinstance(cmd, str) and len(cmd) >= 512:
                bases.append((f"#/rejected_report/content/checks/{idx}/command", cmd))
    out: list[dict] = []
    changed = False
    for idx, row in enumerate(checks):
        cmd = row.get("command")
        if not isinstance(cmd, str) or len(cmd) < 512:
            out.append(row)
            continue
        raw_bytes = len(json.dumps(row, separators=(",", ":")).encode("utf-8"))
        mode = "lines" if cmd.count("\n") >= 4 else "tokens"
        units = _split_command_units(cmd, mode)
        best: dict | None = None
        best_saved = 256
        for ptr, base_cmd in bases[-8:]:
            if cmd == base_cmd:
                cand = {k: v for k, v in row.items() if k != "command"} | {"command_ref": ptr}
            else:
                base_units = _split_command_units(base_cmd, mode)
                parts = [
                    [i1, i2] if tag == "equal" else "".join(units[j1:j2])
                    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
                        None, base_units, units, autojunk=False
                    ).get_opcodes()
                    if tag == "equal" or j1 < j2
                ]
                cand = {k: v for k, v in row.items() if k != "command"} | {
                    "command_delta": {"base": ptr, "mode": mode, "parts": parts}
                }
            saved = raw_bytes - len(json.dumps(cand, separators=(",", ":")).encode("utf-8"))
            if saved > best_saved:
                best_saved = saved
                best = cand
        if best is not None:
            out.append(best)
            changed = True
        else:
            out.append(row)
            bases.append((f"#/original_executed_checks/{idx}/command", cmd))
    return out, changed


def reconstruct_check_command(row: dict, handoff: dict) -> str:
    """Reconstruct the exact command text of an `original_executed_checks` entry from `handoff`."""
    if "command" in row:
        return str(row["command"])

    def _resolve(pointer: str) -> str:
        cur: object = handoff
        for part in pointer.removeprefix("#/").split("/"):
            cur = cur[int(part)] if isinstance(cur, list) else cur[part]  # type: ignore[index]
        return str(cur)

    if "command_ref" in row:
        return _resolve(row["command_ref"])
    delta = row["command_delta"]
    base_units = _split_command_units(_resolve(delta["base"]), delta["mode"])
    return "".join(
        "".join(base_units[part[0] : part[1]]) if isinstance(part, list) else part for part in delta["parts"]
    )


def prompt_parts(
    state: RunState,
    pending: dict,
    original: dict,
    latest: dict,
    receipt_parts: tuple,
    *,
    schema: dict | None = None,
    executed_checks: list[dict] | None = None,
) -> tuple[str, dict]:
    """Assemble bounded planning context while keeping receipt policy with its caller."""
    stage = pending["original"]["stage"]
    clarification, protected = repair_payloads(state, stage)
    retention_instruction, references = criterion_retention(clarification, stage, schema)
    historical_instruction, historical_source = historical_author_report(
        stage, original, latest if pending.get("latest_rejected") else None
    )
    receipt_instruction, receipt_handoff = receipt_parts
    batch = batch_validation_context(state, stage)
    citation = changed_code_citation_context(state, pending, stage)
    interpretations = goals.feedback_interpretation_context(state) if stage in PLANNING_STAGES else {}
    adjacent = failure_correction.repair_obligations(state) if stage == "revise_plan" else None
    # Revision validation uses the current review, not the execution findings ledger.
    # Carry that report once without restoring superseded predecessor contracts.
    review = (
        {"planning_exchange": {"review_plan": copy.deepcopy(entry)}}
        if stage == "revise_plan" and (entry := clarification["planning_exchange"].get("review_plan"))
        else {}
    )
    differences = protected_list_differences(protected, latest) if stage in retention.AUTHORS else []
    difference_instruction = (
        "PROTECTED LIST DIFFERENCES. protected_list_differences lists exact saved entries absent from the "
        "latest rejected report, including differences independent of the first error. Address them in this "
        "same repair: retain the saved text verbatim; put additional detail in separate entries. If the "
        "existing change rules permit a recorded replacement/removal, keep its required change receipts "
        "instead. This inventory is not a ruling on those receipts and grants no change authority. All "
        "schema, provenance and protected-contract guards still run. Do not undo authorized changes or "
        "invent user approval.\n"
        if differences
        else ""
    )
    syntax_instruction = (
        "JSON SYNTAX DIAGNOSTIC. rejected_report.parse_error describes the first parser failure in the "
        "exact rejected_report.content text: position is a zero-based Unicode character offset; line and "
        "column are one-based. Use it to locate the syntax defect, then return the complete corrected "
        "report or the offered exact-bound text edits. It may expose further errors after correction; "
        "it does not authorize dropping findings, "
        "changing requirements or bypassing schema, evidence or protected-contract validation.\n"
        if latest.get("format") == "text"
        and latest.get("parse_error")
        and not latest.get("truncated")
        and not latest.get("empty_response")
        else ""
    )
    review_instruction = prompts.get("fragments/report-repair-context/revision-review.md") if review else ""
    latest_content = (
        latest["content"]
        if latest.get("format") == "json" and not latest.get("truncated") and isinstance(latest.get("content"), dict)
        else None
    )
    dedup_used = False
    if (
        stage in goals.PLANNER_ORIGINS
        and isinstance(protected, dict)
        and isinstance(latest_content, dict)
        and isinstance(latest_content.get("contract"), dict)
        and len(_canon_json(latest_content).encode("utf-8")) + len(_canon_json(protected).encode("utf-8")) > 140_000
    ):
        for field in list(protected):
            if field in latest_content["contract"]:
                protected[field], sub_changed = _dedup_against(
                    protected[field],
                    latest_content["contract"][field],
                    f"#/rejected_report/content/contract/{field}",
                )
                dedup_used = dedup_used or sub_changed
    if review and isinstance(latest_content, dict):
        rev_report = review["planning_exchange"]["review_plan"].get("report")
        if isinstance(rev_report, dict):
            rev_report, sub_changed = _dedup_against(rev_report, latest_content, "#/rejected_report/content")
            review["planning_exchange"]["review_plan"]["report"] = rev_report
            dedup_used = dedup_used or sub_changed
    finalize_clarification = {}
    if stage == "finalize_plan":
        compact_clarification = copy.deepcopy(clarification)
        req_handoff = compact_clarification.get("requirements_handoff")
        if isinstance(req_handoff, dict) and isinstance(req_handoff.get("report"), dict):
            compact_clarification["requirements_handoff"] = {
                **{key: value for key, value in req_handoff.items() if key != "report"},
                "report": {
                    key: value
                    for key, value in req_handoff["report"].items()
                    if key in ("requirements", "conflicts", "open_questions", "ignored_requirements")
                },
            }
        exchange = compact_clarification.get("planning_exchange")
        if isinstance(exchange, dict):
            for entry in exchange.values():
                report = entry.get("report") if isinstance(entry, dict) else None
                if not isinstance(report, dict):
                    continue
                contract = report.get("contract")
                if isinstance(contract, dict) and isinstance(protected, dict):
                    for field, saved in protected.items():
                        if not _contains_same_as(saved) and field in contract and contract[field] == saved:
                            del contract[field]
                    if (
                        contract
                        and isinstance(latest_content, dict)
                        and isinstance(latest_content.get("contract"), dict)
                    ):
                        contract, sub_changed = _dedup_against(
                            contract, latest_content["contract"], "#/rejected_report/content/contract"
                        )
                        dedup_used = dedup_used or sub_changed
                    if contract:
                        contract, sub_changed = _dedup_against(contract, protected, "#/protected_contract")
                        dedup_used = dedup_used or sub_changed
                    if contract:
                        report["contract"] = contract
                    else:
                        del report["contract"]
                if isinstance(latest_content, dict):
                    report, sub_changed = _dedup_against(report, latest_content, "#/rejected_report/content")
                    dedup_used = dedup_used or sub_changed
                    if isinstance(report.get("contract"), dict) and isinstance(
                        latest_content.get("source_trace"), dict
                    ):
                        report["contract"], sub_changed = _dedup_against(
                            report["contract"],
                            {"source_trace": latest_content["source_trace"]},
                            "#/rejected_report/content",
                        )
                        dedup_used = dedup_used or sub_changed
                    entry["report"] = report
            if "draft_plan" in exchange and "revise_plan" in exchange:
                exchange["draft_plan"], sub_changed = _dedup_against(
                    exchange["draft_plan"],
                    exchange["revise_plan"],
                    "#/clarification_context/planning_exchange/revise_plan",
                )
                dedup_used = dedup_used or sub_changed
        finalize_clarification = {"clarification_context": compact_clarification}
    compacted_checks, checks_dedup_used = _compact_executed_checks(executed_checks, latest)
    dedup_instruction = (
        'DEDUPLICATED GROUNDING REFERENCES. Objects of the form {"same_as": "#/<path>"} stand for the exact '
        "JSON value at that slash-separated path in CURRENT HANDOFF DATA; nothing was omitted.\n"
        if dedup_used
        else ""
    ) + (
        "COMPACTED EXECUTED CHECKS. Each original_executed_checks entry keeps its exact exit_code and "
        "evidence_ref inline; command_ref points to an identical command string in CURRENT HANDOFF DATA and "
        "command_delta reconstructs the exact command from its base string's lines or whitespace-delimited "
        "tokens by concatenating [start, end] slices and literal strings in parts.\n"
        if checks_dedup_used
        else ""
    )
    return (
        receipt_instruction
        + retention_instruction
        + (
            "CHANGED-CODE CITATION REPAIR. changed_code_citation_context names the enclosing runner proof "
            "for this source. Individual mutation logs and raw coverage files are not accepted "
            "changed_code_exceptions evidence_refs; cite current_proof_reference (proof:current) for those "
            "observations. You may also cite check:<n> from the report or exact inventoried product/test "
            "files, subject to ordinary authentication. The reference is a citation choice, not proof of "
            "PASS or permission to change a judgment. Preserve rejects, findings and missing evidence. "
            "When open_lines is present it contains all current undecided line obligations and their "
            "recorded observations, including those beyond the error's forty-line excerpt. Complete the "
            "offered matrix on a missing-test FAIL; preserve uncertainty and never invent a test result. "
            "Repair the supplied JSON directly; do not return a shell command or request a tool call. "
            "Do not invent a new check or claim execution during report-only repair. All original check, "
            "source and citation admission still runs.\n"
            if citation
            else ""
        )
        + (
            "ORIGINAL REJECTION. original_error records why the pinned original attempt was rejected; "
            "error describes the latest failed repair. A format failure in repair does not erase the "
            "original evidence or schema defect. Check both against the supplied drafts and current "
            "context. The earlier rejection is not evidence that a later draft still has that defect; "
            "do not undo valid corrections or restore superseded planning decisions. Preserve failures "
            "and uncertainty; every ordinary admission check still runs.\n"
            if pending.get("original_error") and pending.get("latest_rejected")
            else ""
        )
        + historical_instruction
        + review_instruction
        + difference_instruction
        + (
            "COMBINED VALIDATION SCOPE. batch_validation is the runner's current task scope, not a model "
            "proposal. milestone_results must report exactly the milestone_ids in batch_validation, once "
            "each; do not add an earlier accepted milestone or use an internal batch ID. Preserve failed "
            "or missing evidence: use FAIL or NOT_VERIFIED where appropriate, and never return an overall "
            "PASS unless every batch member has passing evidence. For a proposed validate task, use the "
            "approved primary milestone_id from batch_validation and retain all its acceptance_criteria; "
            "do not split or narrow the batch to repair an identifier. No state-file lookup or new test "
            "execution is needed to identify the required members. All existing evidence gates still apply.\n"
            if batch
            else ""
        )
        + (
            "DRAFT FAILURE ADJACENT OBLIGATIONS. draft_failure_adjacent_obligations supplies the exact saved "
            "assumption and decision rows that must be retained beside a receipted failure-case correction. "
            "Use these rows directly, including their order, basis and answer_id; no private-state lookup is needed. "
            "This context does not make a model-proposed assumption human-approved and grants no change authority. "
            "Any separately permitted change must still satisfy its independent correction rules.\n"
            if adjacent is not None
            else ""
        )
        + syntax_instruction
        + (
            "EMPTY REPAIR RESPONSE. The latest report-only attempt returned no final report. "
            "It supplies no replacement content. original_report contains the complete earlier rejected "
            "report and its parse_error when malformed. Correct that report against the current review, "
            "clarification context and protected contract; do not repeat the empty response. The original "
            "remains rejected until all ordinary validation succeeds. Do not invent evidence or approval.\n"
            if latest.get("empty_response")
            else ""
        )
        + (
            "UNCHANGED REPAIR RESPONSE. The previous repair attempt returned output byte-identical to "
            "rejected_report.content (same sha256) without correcting the recorded defect. Do not repeat "
            "the identical output: apply the needed fix at the reported failure site (using repair_report "
            "bounded edits against rejected_report.sha256 when offered, or returning a corrected report).\n"
            if latest.get("unchanged_repair")
            else ""
        )
        + dedup_instruction
        + report_edits.instruction(stage, latest),
        {
            "header": {
                **receipt_handoff,
                **(
                    {"original_error": pending["original_error"]}
                    if pending.get("original_error") and pending.get("latest_rejected")
                    else {}
                ),
                **({"changed_code_citation_context": citation} if citation else {}),
                **({"batch_validation": batch} if batch else {}),
                **({"protected_list_differences": differences} if differences else {}),
                **({"draft_failure_adjacent_obligations": adjacent} if adjacent is not None else {}),
                **references,
                **review,
                **({"feedback_interpretations": interpretations} if interpretations else {}),
                **({"regression_reference": regression_reference.context(state)} if stage in PLANNING_STAGES else {}),
                **({"approved_milestones": approved_milestones(state)} if stage in DECISION_STAGES else {}),
            },
            "original_report": historical_source,
            "protected_contract": protected,
            "clarification": finalize_clarification,
            "executed_checks": compacted_checks,
        },
    )


def batch_validation_context(state: RunState, stage: str) -> dict:
    """Keep report-only repairs grounded in the exact current combined task."""
    task = state.get("current_task") or {}
    if stage not in DECISION_STAGES | {"tester"} or not task.get("milestone_ids"):
        return {}
    return {
        "task_id": task["id"],
        **copy.deepcopy(
            {key: task[key] for key in ("milestone_id", "milestone_ids", "acceptance_criteria") if key in task}
        ),
    }


def approved_milestones(state: RunState) -> list:
    """The approved contract's milestones, inline: a Kilo report-only repair has no tools to read state_file."""
    contract = state.get("goal_contract") or {}
    if contract.get("approval_status") != "approved":
        return []
    return copy.deepcopy((contract.get("body") or {}).get("milestones") or [])


def instruction(stage: str) -> str:
    """Explain how a planning report repair must use the saved clarification sources."""
    if stage not in PLANNING_STAGES:
        return ""
    if stage == "finalize_plan":
        return prompts.get("fragments/report-repair-context/instruction-02.md")
    return prompts.get("fragments/report-repair-context/instruction.md")


def _compact_open_line(row: dict) -> dict:
    """Drop forbidden raw mutant-log paths and internal hashes while keeping every repair field."""
    omitted = {"evidence", "sha256", "fallback", "reason"}
    if row.get("handle"):
        omitted.add("gap_id")
    return copy.deepcopy({key: value for key, value in row.items() if key not in omitted})


def changed_code_citation_context(state: RunState, pending: dict, stage: str) -> dict:
    """Offer the current enclosing proof as a citation, never new evidence authority."""
    if stage not in {"tester", "review_checkpoint"}:
        return {}
    proof = state.get("regression_proof") or {}
    citation = changed_code_review.proof_reference(proof, pending["original"].get("source_revision"))
    assessment = proof.get("changed_code_evidence") or {}
    if citation and assessment.get("source_revision") == citation["source_revision"]:
        # Report-only repair has no tools. The error lists only the first forty
        # gaps, so give it every current open row, with its measured observations.
        citation["open_lines"] = [
            _compact_open_line(row)
            for row in assessment.get("obligations") or []
            if row.get("status") == "reason_required"
        ]
    return citation
