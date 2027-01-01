"""Local settings, checkpoint, evidence and context helpers for the existing loop."""

from __future__ import annotations

try:
    from . import autocode_captured_process as captured  # noqa: F401 - existing test seam
    from . import autocode_prompts as prompts
    from .autocode_codex_settings import local_settings  # noqa: F401 - compatibility API
except ImportError:
    import autocode_captured_process as captured  # noqa: F401 - existing test seam
    import autocode_prompts as prompts
    from autocode_codex_settings import local_settings  # noqa: F401 - compatibility API


import copy
import json
import re
import shlex
import subprocess  # noqa: F401 - existing legacy-process inspection seam
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_names as names
    from . import autocode_receipt_auth as receipt_auth
    from . import autocode_sandbox_rejections as sandbox_rejections
    from .autocode_evidence_events import events
    from .autocode_receipt_auth import CaptureExecutionRequired
    from .autocode_receipt_auth import authenticate as _authenticate_check_receipt
except ImportError:
    import autocode_names as names
    import autocode_receipt_auth as receipt_auth
    import autocode_sandbox_rejections as sandbox_rejections
    from autocode_evidence_events import events
    from autocode_receipt_auth import CaptureExecutionRequired
    from autocode_receipt_auth import authenticate as _authenticate_check_receipt

# Re-export shared helpers for existing callers and test patches; retain the compact facade imports.
# isort: off
# fmt: off
try:
    from .autocode_baseline import BASELINE_POLICY  # noqa: F401 - compatibility API
    from .autocode_legacy_process import assert_no_legacy_process, cli_refusal_text, duplicate_runner_command  # noqa: F401
    from .autocode_report_schema import review_generation_schema, review_validation_schema, hydrate_review_report, normalize_absent_authority, normalize_loaded_report  # noqa: F401 - compatibility API
    from . import autocode_output_filter as output_filter, autocode_request_usage as request_usage  # noqa: F401 - compatibility API
    from . import autocode_evidence_snapshot as evidence_snapshot  # noqa: F401 - compatibility API
    from .autocode_util import (Paused, atomic_json, changed_paths, criteria_definition, digest, file_hash,  # noqa: F401 - compatibility API
                                model_output_schema, now, read, run_lock, snapshot, validate_schema, workspace_lock)  # noqa: F401 - compatibility API
    from . import autocode_receipts as receipts, autocode_receipt_repair_context as receipt_repair, autocode_usage as token_usage, autocode_provider_error_lines as provider_error_lines  # noqa: F401 - compatibility API
    from . import autocode_event_matching as event_matching, autocode_event_metrics as event_summary, autocode_provider_refusal as provider_refusal, autocode_output_cap as output_cap, autocode_provider_auth as provider_auth  # noqa: F401 - compatibility API
    from . import autocode_context_window as context_window  # noqa: F401 - compatibility API
    from . import autocode_provider_funds as provider_funds
    from . import autocode_compound_exit as compound_exit
    from . import autocode_model_unavailable as model_unavailable
    from .autocode_event_matching import same_command  # noqa: F401 - compatibility API
except ImportError:
    from autocode_baseline import BASELINE_POLICY  # noqa: F401 - compatibility API
    from autocode_legacy_process import assert_no_legacy_process, cli_refusal_text, duplicate_runner_command  # noqa: F401
    from autocode_report_schema import review_generation_schema, review_validation_schema, hydrate_review_report, normalize_absent_authority, normalize_loaded_report  # noqa: F401 - compatibility API
    import autocode_output_filter as output_filter
    import autocode_request_usage as request_usage  # noqa: F401 - compatibility API
    import autocode_evidence_snapshot as evidence_snapshot  # noqa: F401 - compatibility API
    from autocode_util import (Paused, atomic_json, changed_paths, criteria_definition, digest, file_hash,  # noqa: F401 - compatibility API
                               model_output_schema, now, read, run_lock, snapshot, validate_schema, workspace_lock)  # noqa: F401 - compatibility API
    import autocode_receipts as receipts
    import autocode_receipt_repair_context as receipt_repair
    import autocode_usage as token_usage
    import autocode_provider_error_lines as provider_error_lines  # noqa: F401 - compatibility API
    import autocode_event_matching as event_matching
    import autocode_compound_exit as compound_exit
    import autocode_event_metrics as event_summary
    import autocode_provider_refusal as provider_refusal  # noqa: F401 - compatibility API
    import autocode_output_cap as output_cap
    import autocode_provider_auth as provider_auth
    import autocode_context_window as context_window
    import autocode_provider_funds as provider_funds
    import autocode_model_unavailable as model_unavailable
    from autocode_event_matching import same_command  # noqa: F401 - compatibility API
# fmt: on
# isort: on
def event_metrics(path):
    rows = events(path)
    return event_summary.summarize(rows, request_usage.read(path), token_usage.reported_cost(rows))


def terminal_failure_reason(path):
    """Expose recognized transport failures without interpreting model prose."""
    for row in events(path):
        error = row.get("error") if row.get("type") == "turn.failed" else None
        if isinstance(error, dict) and error.get("code") in ("output_token_limit", "incomplete_turn"):
            return error.get("message")
    return None


def failure_status(path, *, record=None):
    # Inspect actual provider errors, not arbitrary tool logs mentioning errors.
    rows = events(path)
    failures = [e for e in rows if e.get("type") in ("turn.failed", "error")]
    # The built-in claude provider stopped a stage that would have billed an API key (#717).
    if any(isinstance(e.get("error"), dict) and e["error"].get("code") == "billing_route" for e in failures):
        return "PAUSED_BILLING_ROUTE"
    if provider_auth.authentication_reason(failures):
        # A standalone access probe can refuse the rejected login. A launched
        # stage may already have partial work; retain its reconciliation/no-replay
        # authority while exit_message and job classification name the cause.
        return "PAUSED_AUTH" if record is None else "PAUSED_PROVIDER_UNCERTAIN"
    # A failed turn's accounting (its token counts, cost, cost state and request receipts) is never
    # its error: they can contain 429 (a total, a clock, a session or message id).
    said = [
        {
            key: value
            for key, value in e.items()
            if key not in ("usage", "first_request_usage", "cost_usd", "cost_state", "provider_requests")
        }
        for e in failures
    ]
    # A command-line tool can end with the failed request as plain text instead (#562).
    text = "\n".join([json.dumps(said), *provider_error_lines.trailing(path)]).lower()
    # Structured length authority precedes prose/numeric matching: token counts can contain 429.
    if output_cap.exhausted(rows):
        if record is not None and record.get("supervision"):
            try:
                from . import autocode_supervision as supervision
                from . import autocode_supervision_recovery as supervision_recovery
            except ImportError:
                import autocode_supervision as supervision
                import autocode_supervision_recovery as supervision_recovery
            if supervision_recovery.hold(record, supervision.receipt(record["supervision"]), attempt="saved"):
                return "PAUSED_PROVIDER_UNCERTAIN"
        if output_cap.terminal_transport(Path(path).read_text(errors="replace")) and (
            record is None or output_cap.authenticated(record, rows)
        ):
            return output_cap.STATUS
        return "PAUSED_PROVIDER_UNCERTAIN"
    # The request no longer fit the model's context window, or the provider compacted the conversation: the
    # response was never whole, and a person may name a model with a larger window (#1942).
    if context_window.found(rows):
        return context_window.STATUS
    # A content-filter refusal is about this model, not the work: the same model is likely to refuse again.
    if provider_refusal.refusal(failures):
        return provider_refusal.STATUS
    # Model capacity is transient, unlike account rate limits and quota; the runner may retry it under a small budget.
    if re.search(r"model is at capacity|model capacity exceeded|model_overloaded|resource_exhausted", text):
        return "PAUSED_PROVIDER_CAPACITY"
    # The account has nothing left to pay with (autocode_provider_funds): a quota stop, never an uncertain one.
    if provider_funds.exhausted(said, text):
        return "PAUSED_BUDGET"
    # A whole 429, not one inside a number ("prompt is too long: 214290 tokens").
    if any(x in text for x in ("rate_limit", "rate limit")) or re.search(r"\b429\b", text):
        return "PAUSED_RATE_LIMIT"
    if record is None and model_unavailable.unavailable(failures):
        return "PAUSED_BILLING_ROUTE"
    return "PAUSED_PROVIDER_UNCERTAIN"


def compact_output(text, *, enabled=True, command=None, exit_code=None):
    return output_filter.compact_output(text, enabled=enabled, command=command, exit_code=exit_code)


def summarize_events(path, destination):
    commands = []
    for e in events(path):
        item = e.get("item", {})
        if e.get("type") == "item.completed" and item.get("type") == "command_execution":
            commands.append(
                {
                    "command": item.get("command"),
                    "exit_code": item.get("exit_code"),
                    "event_id": item.get("id"),
                    "full_log": str(path),
                    "output": compact_output(item.get("aggregated_output", "")),
                }
            )
    payload: dict[str, Any] = {"commands": commands, "full_log": str(path)}
    rejections = sandbox_rejections.extract(path)
    if rejections:
        payload["sandbox_write_rejections"] = rejections
    atomic_json(destination, payload)


def implementation_evidence_paths(refs, events_path):
    """Resolve actual executed-event references to their preserved event log.

    File references retain containment checks; events identify one completed command. A bare
    ``event:`` binds to the stage's latest completed command with a known exit code, as a Validator
    check's does (#2253): a Claude Code stage never sees the ``item_N`` IDs the runner assigns, so
    it cannot name one without guessing. An ID no recorded command has is still rejected.
    """
    resolved = []
    completed = None
    for ref in refs:
        if ref.startswith("event:"):
            if completed is None:
                completed = [
                    e["item"]
                    for e in events(events_path)
                    if e.get("type") == "item.completed" and e.get("item", {}).get("type") == "command_execution"
                ]
            wanted = ref[len("event:") :]
            if wanted:
                matches = [item for item in completed if item.get("id") == wanted]
            else:
                exited = [item for item in completed if type(item.get("exit_code")) is int]
                matches = exited[-1:]
            if len(matches) != 1 or type(matches[0].get("exit_code")) is not int:
                raise ValueError(f"Implementation evidence references a missing executed event: {ref}")
            resolved.append(str(events_path))
        else:
            resolved.append(ref)
    return list(dict.fromkeys(resolved))


def evidence_hashes(refs, workspace, run_dir):
    found = {}
    for ref in refs:
        path = Path(ref.split("#", 1)[0].strip())
        path = path if path.is_absolute() else Path(workspace) / path
        path = path.resolve()
        if not path.is_relative_to(Path(workspace).resolve()):
            raise ValueError(f"Evidence outside project: {ref}")
        if not path.is_file():
            raise ValueError(f"Missing evidence: {ref} (cite a project file path, not a description of what you read)")
        path = evidence_snapshot.stable_path(path, run_dir)
        found[str(path)] = file_hash(path)
    if not found:
        raise ValueError("Evidence references are empty")
    return found


def _receipt_mismatch_error(check, receipt, path, workspace, tool_outputs, *, receipt_only, capture_context):
    """Reject exactly as before; attach bounded data only when independently authenticated.

    Optional context failure cannot replace the original mismatch/error class.
    Reading evidence here never normalizes or writes the rejected report/receipt.
    """
    error = ValueError(receipts.mismatch(check, receipt))
    value = receipt_repair.diagnostic(check, receipt, omitted="receipt_not_authenticated")
    try:
        with path.open("rb") as handle:
            receipt_bytes = handle.read(receipt_repair.MAX_RECEIPT_BYTES + 1)
        if len(receipt_bytes) > receipt_repair.MAX_RECEIPT_BYTES:
            value = receipt_repair.diagnostic(check, receipt, omitted="receipt_context_size_limit")
        elif (
            isinstance(receipt.get("command"), list)
            and all(isinstance(part, str) for part in receipt["command"])
            and type(receipt.get("exit_code")) is int
        ):
            parsed_receipt, receipt_hash = receipt_repair.receipt_snapshot(receipt_bytes)
            if parsed_receipt != receipt:
                raise ValueError("Receipt changed before repair context authentication")
            authority, _ = _authenticate_check_receipt(
                receipt, path, workspace, tool_outputs, receipt_only=receipt_only, capture_context=capture_context
            )
            with path.open("rb") as handle:
                after_bytes = handle.read(receipt_repair.MAX_RECEIPT_BYTES + 1)
            after_receipt, after_hash = receipt_repair.receipt_snapshot(after_bytes)
            if after_bytes != receipt_bytes or after_hash != receipt_hash or after_receipt != receipt:
                raise ValueError("Receipt changed during repair context authentication")
            raw = Path(receipt["full_output"])
            value = receipt_repair.authenticated(
                check,
                receipt,
                authority=authority,
                receipt_path=str(path.resolve()),
                receipt_sha256=receipt_hash,
                output_path=str(raw.resolve()),
                output_bytes=raw.stat().st_size,
            )
    except (KeyError, OSError, TypeError, ValueError):
        pass
    return receipt_repair.attach(error, value)


def verify_checks(checks, workspace, event_path, *, receipt_only=False, capture_context=None, hidden_exit=None):
    """Verify checks against executed events or attempt-bound, output-hashed receipts.
    Fill omitted commands and exit codes only from unique authenticated evidence. A check run inside a longer
    line takes the exit code the line shows; ``hidden_exit`` lists those it hides (autocode_compound_exit)."""
    rows = [] if receipt_only else events(event_path)
    tool_outputs = receipt_auth.capture_outputs(rows)
    ambiguous_ids = (
        event_matching.ambiguous_native_command_ids(Path(event_path).read_text(errors="replace"))
        if not receipt_only
        and any(isinstance(check, dict) and check.get("command") is None for check in checks)
        and Path(event_path).exists()
        else set()
    )
    normalized = copy.deepcopy(checks)
    for idx, check in enumerate(normalized, 1):
        if (
            not isinstance(check, dict)
            or not isinstance(check.get("evidence_ref"), str)
            or not isinstance(check.get("command"), str)
            and check.get("command") is not None
        ):
            raise ValueError("Check needs a command and evidence reference")
        missing_exit = check.get("exit_code") is None
        if not missing_exit and type(check["exit_code"]) is not int:
            raise ValueError("Check exit code must be an integer")
        if check["evidence_ref"].startswith("event:"):
            if receipt_only:
                raise ValueError("Report-file providers require capture receipts, not event references")
            event_id = check["evidence_ref"].split(":", 1)[1]
            missing_command = check.get("command") is None
            if missing_command and not event_id:
                raise ValueError("Check needs a command and evidence reference")
            matches = [
                e["item"]
                for e in rows
                if e.get("type") == "item.completed"
                and e.get("item", {}).get("id") == event_id
                and e["item"].get("type") == "command_execution"
            ]
            if len(matches) == 1 and isinstance(matches[0].get("command"), str):
                executed = matches[0]["command"]
                if receipts.is_truncated_event_command(executed):
                    raise ValueError(
                        "Check is not supported by an exact executed Validator event" + receipts.TRUNCATION_HINT
                    )
                if missing_command and event_id in ambiguous_ids:
                    raise ValueError("Check is not supported by an exact executed Validator event")
                same = missing_command or same_command(executed, check["command"])
                if not same and event_matching.workspace_wrapped_command(executed, check["command"], workspace):
                    same = True
                    check["command"] = executed
                if (
                    same
                    and type(matches[0].get("exit_code")) is int
                    and (missing_exit or matches[0]["exit_code"] == check["exit_code"])
                ):
                    if missing_command:
                        check["command"] = executed
                    check["exit_code"] = matches[0]["exit_code"]
                    if not _bind_capture_receipt(check, workspace):
                        continue
                if not same and compound_exit.bind(check, matches[0], workspace, missing_exit, hidden_exit):
                    continue
            # A model sees no event IDs or exit codes, so a check may cite a bare "event:": it binds to the LATEST
            # run of its exact command, exit-less runs included, whose exit must be known and match (EVD-06).
            if not matches and not missing_command:
                alternates = [
                    e["item"]
                    for e in rows
                    if e.get("type") == "item.completed"
                    and e.get("item", {}).get("type") in ("command_execution", "tool_output")
                    and isinstance(e["item"].get("command"), str)
                    and (
                        same_command(e["item"]["command"], check["command"])
                        or event_matching.workspace_wrapped_command(e["item"]["command"], check["command"], workspace)
                    )
                ]
                latest = alternates[-1] if alternates else {}
                if (
                    type(latest.get("exit_code")) is int
                    and isinstance(latest.get("id"), str)
                    and latest["id"]
                    and not receipts.is_truncated_event_command(latest.get("command"))
                    and (missing_exit or latest["exit_code"] == check["exit_code"])
                ):
                    check["evidence_ref"] = "event:" + latest["id"]
                    check["exit_code"] = latest["exit_code"]
                    check["command"] = latest["command"]
                    if not _bind_capture_receipt(check, workspace):
                        continue
                # Ran only inside a longer line after its latest run alone: the latest such line decides (#4165).
                after = tool_outputs[tool_outputs.index(latest) + 1 :] if latest else tool_outputs
                line = next(
                    (
                        item
                        for item in reversed(after)
                        if check["evidence_ref"].startswith("event:")
                        and item.get("type") == "command_execution"
                        and compound_exit.part(item.get("command"), check["command"], item.get("exit_code"), workspace)
                    ),
                    None,
                )
                if line and compound_exit.bind(check, line, workspace, missing_exit, hidden_exit):
                    continue
            if check["evidence_ref"].startswith("event:"):
                hint = receipts.compound_hint(check.get("command"), [item.get("command") for item in tool_outputs])
                error_type = CaptureExecutionRequired if hint else ValueError
                raise error_type("Check is not supported by an exact executed Validator event" + hint)
        path = Path(check["evidence_ref"])
        path = path if path.is_absolute() else Path(workspace) / path
        if not path.resolve().is_relative_to(Path(workspace).resolve() / ".autocode"):
            raise ValueError("Executed check receipt must be captured under project .autocode")
        receipt = receipt_auth.read_check_receipt(
            path, idx, check["evidence_ref"], read_json=read, tool_outputs=tool_outputs, receipt_only=receipt_only
        )
        cited_input = ""
        if isinstance(receipt.get("command"), list):
            argv = shlex.join(str(part) for part in receipt["command"])
            if check["command"] is None:
                check["command"] = argv
            elif check["command"].startswith(argv + " <<"):
                # A verified check retains its input. Require the same event on revalidation.
                cited_input = check["command"][len(argv) :]
                check["command"] = argv
        captured = event_matching.capture_invocation(check["command"])
        if captured and _same_file(captured[0], path, workspace):
            # The check quotes the capture that wrote this receipt; the check is the command it captured.
            check["command"] = shlex.join(captured[1])
        if (
            not isinstance(receipt.get("command"), list)
            or not all(isinstance(part, str) for part in receipt["command"])
            or type(receipt.get("exit_code")) is not int
            or not receipts.adopt_command(check, receipt["command"])
            or (not missing_exit and receipt["exit_code"] != check["exit_code"])
        ):
            raise _receipt_mismatch_error(
                check,
                receipt,
                path,
                workspace,
                tool_outputs,
                receipt_only=receipt_only,
                capture_context=capture_context,
            )
        _, stdin = _authenticate_check_receipt(
            receipt, path, workspace, tool_outputs, receipt_only=receipt_only, capture_context=capture_context
        )
        if cited_input and cited_input != stdin:
            raise ValueError("Check input differs from the authenticated capture")
        check["command"] += stdin
        check["exit_code"] = receipt["exit_code"]
    # Failed or ambiguous normalization must not partly repair the caller's report.
    for original, derived in zip(checks, normalized, strict=False):
        original.update(derived)


def _same_file(cited, path, workspace):
    cited = Path(cited)
    cited = cited if cited.is_absolute() else Path(workspace) / cited
    return cited.resolve() == Path(path).resolve()


def _bind_capture_receipt(check, workspace):
    """Cite the receipt a check's event wrote, when that event was one run of the capture CLI.

    A Tester that captured a noisy check and cited its event (or left the command for the runner
    to fill from it) used to keep the capture invocation as the check's command. The clean-copy
    replay then ran the invocation again, which refuses an existing receipt ("existing evidence is
    immutable") and rejected a passing report. The check is the captured command, proved by the
    receipt the event wrote; the receipt is then authenticated exactly as a cited one. An event
    whose receipt is missing, or names another command or exit code, keeps its event citation.
    """
    captured = event_matching.capture_invocation(check["command"])
    if not captured:
        return False
    output, argv = captured
    path = Path(output)
    path = path if path.is_absolute() else Path(workspace) / path
    try:
        receipt = read(path)
    except (OSError, ValueError):
        return False
    if (
        not isinstance(receipt, dict)
        or receipt.get("command") != argv
        or receipt.get("exit_code") != check["exit_code"]
    ):
        return False
    check["command"] = shlex.join(argv)
    check["evidence_ref"] = output
    return True


def derived_check_fields(checks, reported_checks, events_path):
    """Which omitted command/exit fields the runner filled from authenticated evidence."""
    derived = []
    for index, check in enumerate(checks):
        reported = reported_checks[index] if index < len(reported_checks) else {}
        derived += [
            {
                "check_index": index,
                "field": field,
                "value": check[field],
                "evidence_ref": check["evidence_ref"],
                "events": events_path,
            }
            for field in ("exit_code", "command")
            if reported.get(field) is None
        ]
    return derived


def transport_drift(current, checkpoint, roles):
    """True only when local-setting drift can affect this run's launches.
    Auth, provider and base-url drift always matters. Top-level model/effort
    defaults matter only for roles that launch without explicit overrides
    (e.g. a desktop app flipping its saved default must not pause such runs)."""
    for key in (
        "auth_mode",
        "environment_auth_present",
        "environment_base_url_present",
        "model_provider",
        "openai_base_url",
    ):
        if current.get(key) != checkpoint.get(key):
            return True
    if any(not role.get("model") for role in roles.values()) and current.get("model") != checkpoint.get("model"):
        return True
    return bool(
        any(not role.get("reasoning_effort") for role in roles.values())
        and current.get("model_reasoning_effort") != checkpoint.get("model_reasoning_effort")
    )


def transport_arguments(settings):
    adapter = settings.get("headroom", {})
    if not adapter.get("enabled", False):
        return []
    # Installed-version launch flags and this custom ChatGPT/local upstream path
    # have not passed a transport smoke test. Fail closed; never reroute or bill
    # against an API key merely because the flag was toggled.
    raise Paused(
        "PAUSED_TRANSPORT_UNVERIFIED",
        "Headroom disabled: installed-version/auth/stream/tool/schema smoke verification is absent",
    )


TESTER_PROBES = prompts.get("fragments/stage-context/tester-probes.md")
STABLE = {
    "plan_task": prompts.get("task-plan.md"),
    "review_completion": prompts.get("completion-review.md"),
    "builder": prompts.get("builder.md"),
    "tester": prompts.get("validator.md") + TESTER_PROBES,
}
REVIEW_DECISIONS = prompts.get("fragments/support/astra-decisions.md")
MILESTONE_POLICY = prompts.get("fragments/support/milestone-policy.md")
COMMON = prompts.get("fragments/support/common.md")
# Where simplification happens (owner decision 2026-12-03): the planning stages and the Builder
# make the change small; the completion review only checks three objective kinds of bloat.
SIMPLICITY = prompts.get("fragments/support/simplicity.md")
BLOAT_CHECKS = prompts.get("fragments/autoreview/bloat-checks.md")


def migrate_v1(state: Mapping[str, Any], run_dir, workspace, settings, schemas) -> RunState:
    """Reconcile saved role finals, including a completed role missing from history.

    A partially emitted/failed turn is uncertain; never automatically replay it.
    Legacy validation lacks source revision pins, so it cannot authorize completion.
    """
    migrated: dict[str, Any] = json.loads(json.dumps(state))
    migrated.update(
        version=2,
        settings=settings,
        stages=migrated.get("stages", []),
        next_stage="plan_task",
        acceptance_criteria=[],
        criteria_revision=None,
        unresolved_findings=[],
    )
    role_order = {"astra": 0, "terra": 1, "sol": 2}  # legacy artifact file stems
    paths = (Path(run_dir) / "iterations").glob("*/*.jsonl")
    for path in sorted(paths, key=lambda p: (p.parent.name, role_order.get(p.stem, 3))):
        stem = path.stem
        if stem not in role_order:
            continue
        role = names.renamed_routes({stem: None}, "legacy artifact").popitem()[0]
        iteration = int(path.parent.name)
        rows = events(path)
        final = path.with_suffix(".json")
        complete = any(e.get("type") == "turn.completed" for e in rows)
        # Preserve earlier failed launcher attempts as history, not pending work.
        if not complete or not final.exists():
            if iteration == migrated["iteration"]:
                migrated.update(
                    status="PAUSED_UNCERTAIN_STAGE", stop_reason=f"Reconcile unfinished legacy {role}: {path}"
                )
                migrated["next_stage"] = "review_completion" if role == "task_planner" else role
                migrated["uncertain_artifacts"] = str(path)
            continue
        value = read(final)
        validate_schema(
            value, read(schemas / f"{stem}-{'decision' if role == 'task_planner' else 'report'}.schema.json")
        )
        thread = next((e.get("thread_id") for e in rows if e.get("type") == "thread.started"), None)
        if thread:
            migrated.setdefault("sessions", {})[role] = thread
        stage = (
            "plan_task"
            if role == "task_planner" and not migrated["acceptance_criteria"]
            else "review_completion"
            if role == "task_planner"
            else role
        )
        migrated["stages"].append(
            {
                "stage": stage,
                "iteration": iteration,
                "output": str(final),
                "events": str(path),
                "completed_at": now(),
                "legacy": True,
                "metrics": event_metrics(path),
            }
        )
        migrated.setdefault("evidence_locations", []).append(str(final))
        if role == "task_planner":
            migrated["acceptance_criteria"] = value["acceptance_criteria"]
            migrated["criteria_revision"] = digest(criteria_definition(value["acceptance_criteria"]))
            migrated["next_action"] = value["next_objective"]
            migrated["plan"] = [value["next_objective"]]
            migrated["next_stage"] = "builder" if value["status"] == "CONTINUE" else "tester"
        elif role == "builder":
            migrated["implementation"] = value
            migrated["changed_files"] = value["changed_files"]
            migrated["next_stage"] = "tester"
        else:
            migrated["validation"] = {**value, "source_revision": None, "criteria_revision": None}
            migrated["unresolved_findings"] = value["findings"]
            migrated["next_stage"] = "review_completion"
    migrated["migration"] = {"from": 1, "at": now(), "legacy_validation_requires_freshness_review": True}
    if migrated.get("status") == "TASK_COMPLETE":
        migrated.update(status="PAUSED_LEGACY_COMPLETION_UNVERIFIED", next_stage="tester")
    return cast("RunState", migrated)
