"""Read-only original execution witnesses for accepted planning reports."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import hashlib
import json
from pathlib import Path

try:
    from . import autocode_report_edits as report_edits
    from . import autocode_util as util
except ImportError:
    import autocode_report_edits as report_edits
    import autocode_util as util


def record_sources(record) -> tuple[str, ...]:
    """Saved report and response-text paths a bounded-edit offer for ``record`` may pin."""
    if not isinstance(record, dict):
        return ()
    paths = [record.get("output"), record.get("response_text")]
    if isinstance(record.get("output"), str) and record["output"]:
        paths.append(str(Path(record["output"]).with_suffix("")) + ".response.txt")
    return tuple(dict.fromkeys(p for p in paths if isinstance(p, str) and p))


def rejected_repair_sources(state: RunState, original, *, pending=None) -> list[str]:
    """Saved report and response-text paths of ``original``'s earlier rejected repairs."""
    stage = (original or {}).get("stage")
    rows = [
        row
        for row in state.get("stages", [])
        if row.get("report_only") and row.get("rejected") and row.get("original_stage") == stage
    ]
    if isinstance(pending, dict) and isinstance(pending.get("latest_rejected"), dict):
        rows.append(pending["latest_rejected"])
    return list(dict.fromkeys(path for row in rows for path in record_sources(row)))


def same_schema(original, repair, *, reports=()):
    """Whether report-only ``repair`` answered under ``original``'s output schema.

    Either the same schema, or the bounded-edits offer (autocode_report_edits) made from it and
    pinned to the rejected report or raw text response it edits: the original's or one of ``reports``,
    the later rejected repairs' artifacts. The offer is a different file by design, so comparing the
    two files alone judged every timed-out edit repair as changed bindings and held the run for a
    person (a Requirements repair, 2026-11-16). The timeout recovery, the report retry and the
    accepted-report provenance check read this one answer.
    """
    try:
        if Path(repair["schema"]).is_file() and util.file_hash(repair["schema"]) == util.file_hash(original["schema"]):
            return True
    except (KeyError, TypeError, OSError):
        return False
    return any(
        _matching_schema(original, repair, original.get("stage"), report=report)
        for report in (*record_sources(original), *reports)
        if report
    )


def _matching_schema(original, accepted, stage, *, report=None):
    if original.get("schema") == accepted.get("schema"):
        return True  # Preserve the original full-report transport.
    if not accepted.get("report_only") or stage not in report_edits.STAGES:
        return False
    try:
        source = Path(report or original["output"])
        schema_path, original_path = Path(accepted["schema"]), Path(original["schema"])
        if schema_path != source.with_name(source.stem + ".repair-edits.schema.json") or any(
            path.is_symlink() or not path.is_file() for path in (source, schema_path, original_path)
        ):
            return False
        schema = json.loads(schema_path.read_text())
        metadata = schema.get(report_edits.META) or {}
        fmt = metadata.get("format")
        edit_field = "text_edits" if fmt == "text" else "edits" if fmt == "json" else None
        validation = report_edits.validation_schema(json.loads(original_path.read_text()))
        branches = schema["properties"][report_edits.KEY]["anyOf"]
        patch_props = branches[0]["properties"]
        return bool(
            edit_field is not None
            and metadata.get("source_path") == str(source)
            and metadata.get("sha256") == util.file_hash(source)
            and metadata.get("stage") == stage
            and metadata.get("original_schema") == validation
            and report_edits.validation_schema(schema) == validation
            and len(branches) == 2
            and branches[1] == util.model_output_schema(validation)
            and set(patch_props) == {"sha256", edit_field}
            and patch_props["sha256"] == {"type": "string", "const": metadata["sha256"]}
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return False


def verify_accepted_repair(state: RunState, accepted):
    """Read the repaired-output hash saved by accept_repaired_report, never repin it."""
    receipt = next(
        (
            row
            for row in state.get("report_repair_history", [])
            if row.get("result") == "accepted" and row.get("repair") == accepted
        ),
        None,
    )
    try:
        if (
            not receipt
            or type(receipt.get("output_hash")) is not str
            or hashlib.sha256(Path(accepted["output"]).read_bytes()).hexdigest() != receipt["output_hash"]
        ):
            raise ValueError("accepted repair output hash is missing or changed")
    except (OSError, KeyError, TypeError) as error:
        raise ValueError("accepted repair output hash cannot be verified") from error
    return receipt


def witness(state: RunState, stage, output):
    accepted = next(
        (
            row
            for row in reversed(state.get("stages", []))
            if row.get("output") == output and (row.get("original_stage") or row.get("stage")) == stage
        ),
        None,
    )
    if (
        not accepted
        or type(accepted.get("exit_code")) is not int
        or accepted["exit_code"] != 0
        or accepted.get("rejected")
        or accepted.get("abandoned")
        or accepted.get("changed_files")
    ):
        raise ValueError("planning report lacks an accepted read-only witness")
    original = accepted
    if accepted.get("report_only"):
        if accepted.get("stage") != stage + "_report_repair" or accepted.get("original_stage") != stage:
            raise ValueError("planning repair does not identify its original stage")
        receipt = verify_accepted_repair(state, accepted)
        original = next(
            (
                row
                for row in state.get("stages", [])
                if receipt
                and row.get("output") == receipt.get("original_output")
                and row.get("events") == accepted.get("applied_original_events")
            ),
            None,
        )
    if (
        not original
        or original.get("stage") != stage
        or original.get("report_only")
        or type(original.get("exit_code")) is not int
        or original["exit_code"] != 0
        or original.get("abandoned")
        or original.get("changed_files")
        or not original.get("role")
        or not original.get("source_revision")
        or any(
            original.get(key) != accepted.get(key)
            for key in ("role", "source_revision", "iteration", "contract_hash", "criteria_revision")
        )
        or not (
            any(
                _matching_schema(original, accepted, stage, report=report)
                for report in (*record_sources(original), *rejected_repair_sources(state, original))
                if report
            )
            if accepted.get("report_only")
            else _matching_schema(original, accepted, stage)
        )
    ):
        raise ValueError("planning report lacks matching original provenance")
    try:
        if not Path(output).is_file() or not (
            any(Path(p).is_file() for p in record_sources(original))
            if accepted.get("report_only")
            else Path(original["output"]).is_file()
        ):
            raise ValueError("planning report artifact is missing")
        saved = original.get("thread_id")
        if saved or accepted.get("report_only"):
            observed = set()
            for line in Path(original["events"]).read_text().splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                identity = (
                    event.get("thread_id")
                    if event.get("type") == "thread.started"
                    else event.get("sessionID")
                    if event.get("type") in ("step_start", "step_finish", "tool_use", "text", "error")
                    else None
                )
                if identity is not None:
                    if type(identity) is not str or not identity:
                        raise ValueError("original planning session identity is malformed")
                    observed.add(identity)
            if (
                saved
                and (
                    type(saved) is not str
                    or observed != {saved}
                    or original.get("expected_session") not in (None, saved)
                )
            ) or (not saved and (original.get("supports_sessions") is not False or observed)):
                raise ValueError("planning report lacks authenticated original session evidence")
        elif original.get("supports_sessions") is True:
            raise ValueError("planning report is missing its original session")
    except (OSError, KeyError, TypeError) as error:
        raise ValueError("planning original evidence is missing or unreadable") from error
    return original, saved or output
