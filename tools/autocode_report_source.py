"""Read and describe saved report-repair inputs without changing evidence."""

from __future__ import annotations

try:
    from . import autocode_prompts as prompts
except ImportError:
    import autocode_prompts as prompts


import contextlib
import copy
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_changed_code_review as changed_code_review
    from . import autocode_cmd_only_report as cmd_only
    from . import autocode_first_reply_budget as first_reply_budget
    from . import autocode_leaked_markup_report as leaked_markup
    from . import autocode_names as names
    from . import autocode_opencode as opencode
    from . import autocode_plan_revision_reference as revision_reference
    from . import autocode_report_edits as report_edits
    from . import autocode_report_syntax as report_syntax
    from . import autocode_requirements_report as requirements_report
    from . import autocode_requirements_triage as requirements_triage
    from . import autocode_roles as roles
    from . import autocode_support as support
    from .autocode_report_bounds import MAX_REPORT_BYTES
    from .autocode_util import read as read_json
    from .providers import agy as agy_provider
    from .providers import claude as claude_provider
    from .providers import gemini as gemini_provider
except ImportError:
    import autocode_changed_code_review as changed_code_review
    import autocode_cmd_only_report as cmd_only
    import autocode_first_reply_budget as first_reply_budget
    import autocode_leaked_markup_report as leaked_markup
    import autocode_names as names
    import autocode_opencode as opencode
    import autocode_plan_revision_reference as revision_reference
    import autocode_report_edits as report_edits
    import autocode_report_syntax as report_syntax
    import autocode_requirements_report as requirements_report
    import autocode_requirements_triage as requirements_triage
    import autocode_roles as roles
    import autocode_support as support
    from autocode_report_bounds import MAX_REPORT_BYTES
    from autocode_util import read as read_json
    from providers import agy as agy_provider
    from providers import claude as claude_provider
    from providers import gemini as gemini_provider

# Complete reports can contain hundreds of required per-line decisions. Keep
# the existing hard artifact ceiling for both exact text and parsed content.
REPAIR_REPORT_BYTES = MAX_REPORT_BYTES
REPAIR_ARTIFACT_BYTES = MAX_REPORT_BYTES
TRUNCATED_REVIEW_STAGES = ("tester", "review_completion", "review_checkpoint", "review_plan", "finalize_plan")
# Saved repair inputs never shrink, so a repair refused for them cannot launch on a later resume;
# an explicit resume archives it and starts a fresh attempt of the stage (autocode_stage_recovery).
REPAIR_INPUT_ROUTE = (
    " Resume with autocode resume to archive this repair (evidence retained) and start a fresh attempt of the stage."
)
# Bounded syntax corrections, each named in the receipt's ``kind``, tried in order.
SYNTAX_CORRECTIONS = (
    ("trailing_commas", report_syntax.trailing_commas),
    ("stray_object_separators", report_syntax.stray_object_separators),
)


def _event_facade(record):
    """The facade whose event log holds this stage's report; None when its saved output is the report (#717)."""
    if record.get("engine") != "opencode":
        return None
    mode = record.get("output_mode", "opencode_events")  # records older than output_mode were OpenCode
    if mode == "opencode_events":
        return opencode
    if mode == "codex_events" and record.get("provider") == "claude":
        return claude_provider
    if mode == "codex_events" and record.get("provider") == "gemini":
        return gemini_provider
    if mode == "codex_events" and record.get("provider") == "agy":
        return agy_provider
    return None


def completed_provider_report(record, *, opencode_report, read_object, persist):
    """Extract provider output using the caller's original report and persistence callbacks."""
    try:
        return _completed_provider_report(
            record, opencode_report=opencode_report, read_object=read_object, persist=persist
        )
    except RuntimeError as error:
        value = syntax_report(record, error, persist=persist)
        if value is None:
            raise
        return value


def syntax_report(record, error, *, persist):
    """Normalize only an initial, completed parser failure, preserving its exact source and receipt."""
    cause = error.__cause__
    if (
        not isinstance(cause, json.JSONDecodeError)
        or record.get("exit_code") != 0
        or any(record.get(key) for key in ("report_only", "truncated_output", "timed_out", "interrupted", "abandoned"))
    ):
        return None
    kind = corrected = None
    inserted: list[dict] | None = None
    for name, correct in SYNTAX_CORRECTIONS:
        corrected = correct(cause.doc)
        if corrected is not None:
            kind = name
            break
    if corrected is None:
        schema = None
        if record.get("schema"):
            with contextlib.suppress(OSError, ValueError):
                loaded = read_json(Path(record["schema"]))
                if isinstance(loaded, dict):
                    schema = report_edits.validation_schema(loaded)
        unclosed = report_syntax.unclosed_delimiter(cause.doc, schema=schema)
        if unclosed is not None:
            kind = "unclosed_delimiter"
            value, inserted = unclosed
            corrected = (value, [])
    if corrected is None:
        return None
    output = Path(record["output"])
    source = Path(record.get("response_text") or output)
    response = output.with_suffix(".response.txt")
    try:
        raw = source.read_bytes()
        if raw.decode("utf-8") != cause.doc or response.exists() and response.read_bytes() != raw:
            return None
    except (OSError, UnicodeError):
        return None
    value, offsets = corrected
    response.write_bytes(raw)
    record["response_text"] = str(response)
    record["syntax_corrections"] = {
        "kind": kind,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "removed_offsets": offsets,
        **({"inserted_offsets": inserted} if inserted is not None else {}),
    }
    persist(output, value)
    return value


def _completed_provider_report(record, *, opencode_report, read_object, persist):
    """Provider extraction before the narrowly scoped syntax fallback."""
    if record.get("engine") == "opencode":
        # Raw provider events are authoritative, including during recovery.
        if record.get("output_mode") != "report_file":
            record["response_text"] = str(Path(record["output"]).with_suffix(".response.txt"))
        value = opencode_report(
            record["events"],
            recover_wrapped=bool(record.get("report_only")),
            response_path=None if record.get("output_mode") == "report_file" else record["response_text"],
        )
        # Persist rejected reports too, so archival never leaves a missing repair input.
        if record.get("output_mode") != "report_file":
            persist(Path(record["output"]), value)
    else:
        value = read_object(Path(record["output"]))
    return value


def original_report_for_repair(original):
    """Expose terminal output directly, including reports rejected before saving.

    OpenCode's schema-invalid JSON may exist only in a long raw event line.
    Read tools cannot reliably recover those lines. Extract the same terminal
    report as admission does, without validating, accepting or altering it.
    A configured tool's saved report file, or the claude provider's event log, is read the same way.
    """
    try:
        facade = _event_facade(original)
        if facade is not None:
            value = facade.final_report(original["events"])
        else:
            value = read_json(Path(original["output"]))
        return {"report": value, "extraction_error": None}
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        return {"report": None, "extraction_error": str(error)}


def _write_json(path, value):
    support.atomic_json(Path(path), value)


def repair_report_source(record, *, allow_empty=False):
    """Return a bounded report artifact or an explicitly incomplete transcript."""
    output = Path(record["output"])
    response = Path(record.get("response_text") or output.with_suffix(".response.txt"))
    if record.get("first_reply_budget"):
        event_path = Path(record["events"])
        return {
            "path": str(event_path),
            "sha256": support.file_hash(event_path),
            "format": "first_reply_budget_partial",
            "bytes": event_path.stat().st_size,
            "truncated": True,
            "content": first_reply_budget.extract_partial_evidence(event_path, record),
        }
    if record.get("truncated_output"):
        event_path = Path(record["events"])
        facade = _event_facade(record)
        partial = facade.incomplete_response(event_path) if facade is not None else None
        return {
            "path": str(event_path),
            "sha256": support.file_hash(event_path),
            "format": "truncated_provider_response",
            "bytes": event_path.stat().st_size,
            "truncated": True,
            "content": {
                "complete_report": False,
                "diagnostic": support.terminal_failure_reason(event_path),
                "partial_text": partial,
            },
        }
    facade = _event_facade(record)
    if not output.is_file() and facade is not None:
        # Persisted pre-fix checkpoints may have no report file. Their pinned
        # events can be extracted locally without asking a model to search JSONL.
        try:
            value = facade.final_report(
                record["events"], recover_wrapped=bool(record.get("report_only")), response_path=response
            )
        except RuntimeError:
            if not response.is_file():
                raise support.Paused(
                    "PAUSED_REPORT_REPAIR_INPUT",
                    "No completed response is available for report repair." + REPAIR_INPUT_ROUTE,
                ) from None
        else:
            _write_json(output, value)
        record["response_text"] = str(response)
    path = output if output.is_file() else response
    if not path.is_file() or path.stat().st_size > REPAIR_ARTIFACT_BYTES:
        raise support.Paused(
            "PAUSED_REPORT_REPAIR_INPUT",
            f"Repair report is missing or exceeds the {REPAIR_ARTIFACT_BYTES}-byte artifact bound: {path}; "
            "inspect the saved artifact instead of truncating or reconstructing it." + REPAIR_INPUT_ROUTE,
        )
    text = path.read_text()
    empty = not text.strip()
    if empty and not (allow_empty and record.get("report_only")):
        raise support.Paused("PAUSED_REPORT_REPAIR_INPUT", f"Repair report is empty: {path}." + REPAIR_INPUT_ROUTE)
    parse_error = None
    try:
        content, format_ = json.loads(text), "json"
    except json.JSONDecodeError as error:
        content, format_ = text, "text"
        # Keep the decoder's location beside the exact pinned text. The generic
        # provider failure remains unchanged; these are diagnostics, not a repair
        # or authority to accept/drop any part of the rejected report (#2359).
        parse_error = {
            "message": error.msg,
            "position": error.pos,
            "line": error.lineno,
            "column": error.colno,
        }
    except ValueError:
        content, format_ = text, "text"
    size = len(text.encode("utf-8"))
    if size > REPAIR_REPORT_BYTES:
        raise support.Paused(
            "PAUSED_REPORT_REPAIR_INPUT",
            f"Repair report content exceeds {REPAIR_REPORT_BYTES} bytes: {path}; "
            "inspect the saved artifact instead of truncating or reconstructing it." + REPAIR_INPUT_ROUTE,
        )
    return {
        "path": str(path),
        "sha256": support.file_hash(path),
        "format": format_,
        **({"empty_response": True} if empty else {}),
        **({"parse_error": parse_error} if parse_error is not None else {}),
        "bytes": size,
        "truncated": False,
        "content": content,
        **(
            {"repair_response": True}
            if format_ == "text" and record.get("report_only") and report_edits.starts_with_envelope(text)
            else {}
        ),
    }


def has_repairable_empty_latest(pending):
    """A saved planning hold still has its original input; this grants no attempt."""
    latest = (pending or {}).get("latest_rejected")
    if (
        not latest
        or not latest.get("report_only")
        or latest.get("exit_code") != 0
        or latest.get("timed_out")
        or latest.get("interrupted")
    ):
        return False
    try:
        original = repair_report_source(pending["original"])
        current = repair_report_source(latest, allow_empty=True)
    except (OSError, ValueError, RuntimeError, support.Paused):
        return False
    return bool(current.get("empty_response") and not original.get("truncated"))


def valid_truncated_report_attempt(record, stage_completed):
    """Accept only a failed, length-limited transcript with no completion event."""
    stage = record.get("stage")
    if record.get("report_only"):
        owner = record.get("original_stage")
        if stage != str(owner) + "_report_repair":
            return False
        stage = owner
    elif record.get("original_stage") not in (None, stage):
        return False
    events = support.events(record.get("events", ""))
    return bool(
        stage in TRUNCATED_REVIEW_STAGES
        and record.get("truncated_output")
        and any(
            event.get("type") == "turn.failed"
            and isinstance(event.get("error"), dict)
            and event["error"].get("code") == "output_token_limit"
            for event in events
        )
        and not any(event.get("type") == "turn.completed" for event in events)
        and not stage_completed
    )


def is_report_check_command(command: str) -> bool:
    """Whether ``command`` is AutoCode's pre-submit stdin JSON checker rather than a project check."""
    return "report-check" in command and "--spec" in command and ("autocode" in command or "report-check/" in command)


def original_executed_checks(events_path, *, stage=None) -> list[dict]:
    """Completed tool commands from ``events_path`` that a repaired report may legitimately cite."""
    if not isinstance(events_path, (str, Path)) or not str(events_path):
        return []
    canonical = names.stage(str(stage or "").removesuffix("_report_repair"))
    if canonical in set(roles.ALL_PLANNING_STAGES) - {"requirements_gather", "requirements"}:
        return []
    return [
        {
            "command": event["item"]["command"],
            "exit_code": event["item"]["exit_code"],
            "evidence_ref": "event:" + event["item"]["id"],
        }
        for event in support.events(events_path)
        if event.get("type") == "item.completed"
        and isinstance(event.get("item"), dict)
        and event["item"].get("type") == "command_execution"
        and isinstance(event["item"].get("command"), str)
        and not is_report_check_command(event["item"]["command"])
        and isinstance(event["item"].get("id"), str)
        and type(event["item"].get("exit_code")) is int
    ]


def recovered_timeout_attempt(record, stage_completed):
    """A repair the runner archived after a nonterminal timeout: it produced no report to pair an error with."""
    return bool(
        record.get("timed_out") and record.get("abandoned") and record.get("automatic_recovery") and not stage_completed
    )


def repair_report_instruction(pending):
    """State the stricter source-only rule when the original output was cut off, and that a
    shell command returned as the report holds nothing to repair (autocode_cmd_only_report),
    and the same for leaked transport markup (autocode_leaked_markup_report)."""
    if cmd_only.matches(pending.get("error")):
        return cmd_only.REPAIR_INSTRUCTION
    if leaked_markup.matches(pending.get("error")):
        return leaked_markup.REPAIR_INSTRUCTION
    if pending.get("first_reply_budget"):
        return (
            "FIRST-REPLY BUDGET REPORT-ONLY FINISH (#3345). The live requirements_gather pass stopped "
            "at its per-pass reply budget so the user does not wait behind exhaustive reads; no tools "
            "are available here. Immediately emit one schema-valid requirements_gather JSON report "
            "synthesized strictly from rejected_report.content (inspected_paths, inspected_commands, "
            "assistant_notes), original_executed_checks and source_texts. Ask concise open_questions "
            "if genuine product ambiguity remains; otherwise return a complete grounded handoff citing "
            "task and linked_issues for intent. For repository citations in source_refs and ambiguity_audit "
            "use only files in read_paths. inspected_paths includes mere mentions, including directory listings. "
            "In ambiguity_audit, repo_convention cites read files, specified_in_source cites requirement or "
            "source IDs and open_question cites only question IDs in this report. When review_only is true, "
            "leave required_behaviors and acceptance_tests empty. Never invent reads or results.\n"
        )
    truncated = bool(
        (pending.get("original") or {}).get("truncated_output")
        or (pending.get("latest_rejected") or {}).get("truncated_output")
    )
    if truncated:
        return prompts.get("fragments/report-source/repair-report-instruction-02.md")
    return prompts.get("fragments/report-source/repair-report-instruction.md")


def load_stage_report(runtime, record, workspace=None, evidence_record=None, state: RunState | None = None):
    """Validate provider output, retaining raw bytes before hydrating review IDs."""
    runtime.readonly_events.assert_unchanged_review(record, workspace=workspace)
    if evidence_record:
        runtime.readonly_events.assert_unchanged_review(evidence_record, workspace=workspace)
    runtime.rework_policy.verify_existing(record)
    value = runtime.completed_provider_report(
        record,
        opencode_report=runtime.role_transport.report_reader(state, record, runtime.opencode, workspace),
        read_object=runtime.util.read_object,
        persist=runtime.write_json,
    )
    reported = copy.deepcopy(runtime.cmd_only.refuse(value, record.get("schema")))  # never a report, never run (#512)
    value = runtime.report_edits.expand(value, record)
    pinned_schema = None
    stage = str(record.get("original_stage") or record.get("stage", "")).removesuffix("_report_repair")
    body = value.get("contract") if isinstance(value, dict) else None
    if stage == "revise_plan" and isinstance(body, dict) and "revise_contract" in body:
        changes = body.get("changes")
        if any(body.get(field, False) is None for field in ("acceptance_criteria", "retain_requirement_trace")) or (
            isinstance(changes, dict)
            and any(changes[field] is None for field in revision_reference.FIELDS & changes.keys())
        ):
            # Normalize against the exact pin before planning metadata expands
            # criteria deltas. Never apply this meaning to old, non-nullable pins.
            pinned_schema = runtime.report_edits.validation_schema(runtime.read_json(Path(record["schema"])))
            value = revision_reference.normalize_nullable_reference(value, pinned_schema)
    value = (
        runtime.planning.fill_trace_id(state, str(record.get("stage", "")).removesuffix("_report_repair"), value)
        if state
        else value
    )
    value = runtime.default_missing_provenance(
        runtime.normalize_plan_challenge_blocking(
            runtime.planning_metadata.normalize_planning_metadata(value, state, record), record
        ),
        record,
    )
    evidence_record = evidence_record or record
    validation = value.get("validation", value)
    checks = validation.get("checks") if isinstance(validation, dict) else None
    if isinstance(checks, list) and (
        (record.get("stage") == "tester" and workspace is not None)
        or any(isinstance(check, dict) and None in (check.get("exit_code"), check.get("command")) for check in checks)
    ):
        if workspace is None:
            raise ValueError("Cannot derive check metadata without the validation workspace")
        # A Tester's check with a hidden exit code is bound here; admission refuses it unless its replay saw exit 0.
        tester = "tester" in (record.get("stage"), evidence_record.get("stage"))
        runtime.support.verify_checks(
            checks,
            workspace,
            evidence_record["events"],
            hidden_exit=[] if tester else None,
            **runtime.check_evidence_options(evidence_record),
        )
    # A Tester's extra citation beside a verified check costs a repair; the raw report stays as .reported.json.
    source_rev = record.get("source_revision") or evidence_record.get("source_revision")
    runtime.check_refs.tidy_tester_citations(
        record,
        validation,
        workspace,
        (state or {}).get("settings"),
        current_proof=bool(changed_code_review.proof_path((state or {}).get("regression_proof"), source_rev)),
    )
    value = runtime.report_identity.adopt(
        value, record, state
    )  # a mistyped echo on a bound launch is no repair (#2135)
    schema = runtime.support.review_validation_schema(
        pinned_schema
        if pinned_schema is not None
        else runtime.report_edits.validation_schema(runtime.read_json(Path(record["schema"]))),
        state,
        record,
        value,
    )
    value = runtime.support.normalize_loaded_report(value, schema, record)
    value = requirements_report.normalize(value, state, schema, record)
    if (
        state is not None
        and requirements_triage.due(state)
        and str(record.get("stage", "")).removesuffix("_report_repair") == requirements_triage.STAGE
    ):
        # The triage dispatch (#2940) answers a small contract; the strict wire schema a transport
        # demands (every property required) must not refuse it here. Only the two summary lines are
        # required, exactly as the request promised; a full report keeps the schema below.
        schema = requirements_triage.answer_schema(schema)
    # finding_dispositions may be present in reports validated against schemas
    # saved before the field was introduced. Strip it before validation rather
    # than rejecting a correct report.
    if "finding_dispositions" not in schema.get("properties", {}) and "finding_dispositions" in value:
        stripped = {k: v for k, v in value.items() if k != "finding_dispositions"}
        runtime.support.validate_schema(stripped, schema)
    else:
        runtime.support.validate_schema(value, schema)
    value = runtime.support.hydrate_review_report(value, state, record)
    if value != reported:
        original = Path(record["output"]).with_suffix(".reported.json")
        if original.exists():
            if runtime.read_json(original) != reported:
                raise ValueError("Preserved raw report differs; reconcile before normalization")
        else:
            runtime.write_json(original, reported)
        record["reported_output"] = str(original)
        reported_checks = reported.get("validation", reported).get("checks") or []
        record["derived_check_metadata"] = runtime.support.derived_check_fields(
            checks or [], reported_checks, evidence_record.get("events")
        )
    if (record.get("engine") == "opencode" and record.get("output_mode") != "report_file") or value != reported:
        runtime.write_json(Path(record["output"]), value)
    return runtime.rework_policy.capture(record, value) if workspace is not None else value
