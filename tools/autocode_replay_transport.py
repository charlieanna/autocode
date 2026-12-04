"""Owned event emitter for saved recordings and black-box scripted fixtures.

Recorded data never chooses a program or plugin. The only launched program is
this module under the current interpreter; normal runner supervision still owns
its stdin, immutable event sink, deadline, collected exit and process cleanup.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import copy
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path

try:
    from . import autocode_replay_bindings as identity_bindings
    from . import autocode_replay_recording as recording
    from . import autocode_requirements_triage as requirements_triage
    from . import autocode_stage_guard as stage_guard
    from . import autocode_util as util
    from .providers import opencode as native
except ImportError:
    import autocode_replay_bindings as identity_bindings
    import autocode_replay_recording as recording
    import autocode_requirements_triage as requirements_triage
    import autocode_stage_guard as stage_guard
    import autocode_util as util
    from providers import opencode as native


CONTEXT_KEYS = ("stage", "iteration", "turn", "milestone_id", "report_only", "original_stage")


def selected(settings):
    value = (settings or {}).get("replay_recording")
    if (
        not isinstance(value, dict)
        or set(value) != {"path", "sha256", "checks", "dispatch_ids"}
        or value["checks"] not in ("fresh", "recorded")
    ):
        raise recording.RecordingError("Replay recording authority is missing or malformed")
    return recording.load(value["path"], value["sha256"])


def _apply_legacy_triage_settings(tape, settings: dict) -> None:
    """Restore retired requirements_triage policy for recordings exported before #3652."""
    dispatches = tape.document.get("dispatches") or []
    if not dispatches or dispatches[0].get("stage") != requirements_triage.STAGE or dispatches[0].get("report_only"):
        return
    route = (settings.get("roles") or {}).get(dispatches[0].get("route_role") or "requirements") or {}
    configured = route.get("reasoning_effort")
    recorded_effort = dispatches[0].get("reasoning_effort")
    scale = requirements_triage.route_fit.SCALE
    lowered_on_scale = (
        isinstance(route.get("model"), str)
        and recorded_effort in scale
        and configured in scale
        and scale.index(recorded_effort) < scale.index(configured)
    )
    synthesized = (
        {"declared_variants": {route["model"]: [recorded_effort, configured]}}
        if lowered_on_scale and "declared_variants" not in settings
        else {}
    )
    probe = cast("RunState", {"settings": {**settings, requirements_triage.SETTING: True, **synthesized}})
    if not requirements_triage.due(probe):
        return
    if requirements_triage.SETTING not in settings:
        inferred = False
        if configured != recorded_effort:
            decision = requirements_triage.effort_decision(probe, requirements_triage.STAGE, configured)
            if decision and decision.get("level") == recorded_effort:
                inferred = True
        if not inferred:
            for row in dispatches:
                if (
                    row.get("stage") != requirements_triage.STAGE
                    and row.get("original_stage") != requirements_triage.STAGE
                ):
                    break
                if row.get("report"):
                    report = recording._json(tape.artifact(row["report"]))
                    if isinstance(report, dict) and requirements_triage.is_answer(report):
                        inferred = True
                        break
                if not row.get("report_only") and row is not dispatches[0]:
                    break
        if inferred:
            settings[requirements_triage.SETTING] = True
    if settings.get(requirements_triage.SETTING) and synthesized:
        settings.update(synthesized)


def configure(args, state: RunState):
    saved = (state.get("settings") or {}).get("replay_recording")
    path = getattr(args, "replay_recording", None)
    if not path and not saved:
        return None
    tape = recording.load(path or cast(dict, saved)["path"], saved["sha256"] if saved else None)
    checks = saved["checks"] if saved else getattr(args, "replay_checks", "fresh")
    if saved and path and str(tape.manifest_path) != saved["path"]:
        raise recording.RecordingError("A saved replay cannot change its recording")
    if state.get("task") != tape.document["launch"]["task"]:
        raise recording.RecordingError("Replay brief differs from its recording")
    settings = copy.deepcopy(tape.document["launch"]["settings"])
    settings.update(
        replay_recording={
            "path": str(tape.manifest_path),
            "sha256": tape.sha256,
            "checks": checks,
            "dispatch_ids": [row["id"] for row in tape.document["dispatches"]],
        },
        evidence_provenance={
            "kind": "fake",
            "basis": "recorded_observations",
            "declaration": "Saved-run replay; no live inference",
        },
        transport_identity={"engine": "replay", "manifest_sha256": tape.sha256},
    )
    _apply_legacy_triage_settings(tape, settings)
    if state.get("settings"):
        if state["settings"].get("replay_recording") != settings["replay_recording"]:
            raise recording.RecordingError("A saved replay cannot change its check policy")
        return state["settings"]
    return settings


def consumed(state: RunState):
    return len([row for row in state.get("stages", []) if isinstance(row.get("replay"), dict)])


def progress(state: RunState):
    authority = (state.get("settings") or {}).get("replay_recording")
    if not authority:
        return None
    tape = selected(state["settings"])
    count = consumed(state)
    return {
        "manifest_sha256": tape.sha256,
        "checks": authority["checks"],
        "consumed": count,
        "next_dispatch": tape.document["dispatches"][count]["id"]
        if count < len(tape.document["dispatches"])
        else "end",
    }


class Facade:
    CONFIGURED = True
    DEFAULT_MODELS = native.DEFAULT_MODELS
    DEFAULT_REASONING_EFFORTS = native.DEFAULT_REASONING_EFFORTS

    def __init__(self, settings, index=0):
        self.recording = selected(settings)
        rows = self.recording.document["dispatches"]
        row = rows[index] if index < len(rows) else {}
        self.OUTPUT = row.get("output_mode", "opencode_events")
        self.SUPPORTS_SESSIONS = row.get("supports_sessions", True)

    def check_models(self, roles, workspace=None, *, env=None, inventory=None):
        """Authenticate recorded routes without querying a live provider roster."""
        saved = self.recording.verified().document["launch"]["settings"].get("roles", {})
        if not isinstance(roles, dict) or any(
            role not in saved or config != saved[role] for role, config in roles.items()
        ):
            raise recording.RecordingError("Replay model routes differ from their recording")

    @staticmethod
    def prompt_for_schema(prompt, schema, events, *, sandbox=None):
        return native.prompt_for_schema(prompt, schema, events, sandbox=sandbox)

    def final_report(self, path, **kwargs):
        if self.OUTPUT == "report_file":
            # Report-file routes have no native final-message contract.
            return util.read(Path(path).with_suffix(".json"))
        return native.final_report(path, **kwargs)


def facade(args, state: RunState):
    settings = state.get("settings") or {}
    if not settings.get("replay_recording") and getattr(args, "replay_recording", None):
        tape = recording.load(args.replay_recording)
        settings = {
            "replay_recording": {
                "path": str(tape.manifest_path),
                "sha256": tape.sha256,
                "checks": getattr(args, "replay_checks", "fresh"),
                "dispatch_ids": [row["id"] for row in tape.document["dispatches"]],
            }
        }
    return Facade(settings, consumed(state))


def retained_contract_symbol(schema_file, contract_hash):
    """Re-derive a saved plan reference from the runner's current constrained schema."""
    tokens = set()

    def collect(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in ("retain_from", "revise_contract") and isinstance(child, dict):
                    values = child.get("enum")
                    if isinstance(values, list) and len(values) == 1 and isinstance(values[0], str):
                        tokens.add(values[0])
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    try:
        collect(json.loads(Path(schema_file).read_text())["properties"]["contract"])
    except (OSError, ValueError, KeyError, TypeError):
        raise recording.RecordingError("Replay has no current retained plan reference") from None
    if len(tokens) != 1:
        raise recording.RecordingError("Replay retained plan reference is missing or ambiguous")
    token = next(iter(tokens))
    match = re.fullmatch(r"r[1-9][0-9]*:([0-9a-f]{64})", token)
    if not match or match[1] != contract_hash:
        raise recording.RecordingError("Replay retained plan reference differs from the current contract")
    return token


def gate_symbols(schema_file):
    """Read runner-bound enum identities; launch preparation precedes prompt persistence."""
    try:
        properties = json.loads(Path(schema_file).read_text())["properties"]
        symbols = {}
        for field, symbol in (("message_id", "gate_message_id"), ("gate_token", "gate_token")):
            values = properties[field]["enum"]
            if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str) or not values[0]:
                raise ValueError("Unbound gate identity")
            symbols[symbol] = values[0]
    except (OSError, ValueError, KeyError, TypeError):
        raise recording.RecordingError("Replay gate conversation has no current runner identity") from None
    return symbols


def match_dispatch(
    tape,
    context,
    *,
    role,
    route_role,
    engine,
    model,
    effort,
    provider,
    workspace,
    session,
    allow_write,
):
    """Match the next recorded dispatch before an emitter is prepared."""
    index = context.get("consumed")
    if type(index) is not int or not 0 <= index < len(tape.document["dispatches"]):
        raise recording.RecordingError("Replay diverged: a new stage has no recorded dispatch")
    row = tape.document["dispatches"][index]
    for key in CONTEXT_KEYS:
        if row[key] != context.get(key):
            raise recording.RecordingError("Replay diverged at dispatch " + row["id"] + ": " + key + " differs")
    for key, actual in (
        ("role", role),
        ("route_role", route_role),
        ("engine", engine),
        ("model", model),
        ("reasoning_effort", effort),
        ("provider", provider),
    ):
        if row[key] != actual:
            raise recording.RecordingError("Replay diverged at dispatch " + row["id"] + ": " + key + " differs")
    lineage = row["session"]
    if not isinstance(lineage, dict) or set(lineage) != {"kind", "id"} or lineage["kind"] not in ("fresh", "resume"):
        raise recording.RecordingError("Recording session lineage is malformed")
    if (lineage["kind"] == "resume") != (session is not None):
        raise recording.RecordingError("Replay diverged: session continuation differs")
    current = recording.verify_source(tape, row["before"], workspace)
    if tape.document["snapshots"][row["before"]] != tape.document["snapshots"][row["after"]] and not allow_write:
        raise recording.RecordingError("Recording has source writes in a read-only dispatch")
    return row, current


def prepare(
    *,
    settings,
    engine,
    adapter,
    role,
    route_role,
    workspace,
    run_dir,
    session,
    model,
    effort,
    report,
    schema,
    prompt_file,
    allow_write,
    context,
    **unused,
):
    tape = selected(settings)
    index = context.get("consumed")
    row, current = match_dispatch(
        tape,
        context,
        role=role,
        route_role=route_role,
        engine=engine,
        model=model,
        effort=effort,
        provider=unused.get("provider"),
        workspace=workspace,
        session=session,
        allow_write=allow_write,
    )
    changed_code = context.get("changed_code_proof") or {}
    symbols = {
        "workspace": str(Path(workspace)),
        "run_dir": str(Path(run_dir)),
        "output": str(report),
        "events": str(Path(report).with_suffix(".jsonl")),
        "session": session or "replay-" + uuid.uuid4().hex,
        "source_revision": current,
        "task_id": context.get("task_id"),
        "contract_hash": context.get("contract_hash"),
        "capture_nonce": None,
        "changed_code_gap": context.get("changed_code_proof"),
        "regression_proof": context.get("regression_proof_path"),
        "draft_inference_snapshot": context.get("draft_inference_snapshot"),
        "mutation_capture": {
            "citations": changed_code.get("mutation_citations", {}),
            "archive": changed_code.get("mutation_archive"),
        },
    }
    if any(binding.get("symbol") == "retained_contract" for binding in row["bindings"]):
        symbols["retained_contract"] = retained_contract_symbol(schema, context.get("contract_hash"))

    if any(binding.get("symbol") in ("gate_message_id", "gate_token") for binding in row["bindings"]):
        symbols.update(gate_symbols(schema))
    job = {
        "version": 1,
        "manifest": str(tape.manifest_path),
        "sha256": tape.sha256,
        "dispatch": row["id"],
        "workspace": str(Path(workspace)),
        "report": str(report),
        "schema": str(schema),
        "symbols": symbols,
        "context": context,
    }
    data = recording._bytes(job)
    if len(data) > recording.MAX_ARTIFACT_BYTES:
        raise recording.RecordingError("Replay dispatch description exceeds its bound")
    target = recording._root(run_dir) / "replay-transport" / (row["id"] + ".json")
    target.parent.mkdir(exist_ok=True)
    parent = recording._root(target.parent)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        descriptor = os.open(target.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
    except FileExistsError:
        raise recording.RecordingError("Replay dispatch was already prepared") from None
    finally:
        os.close(directory)
    runtime = str(Path(__file__).resolve().parent)
    bootstrap = "import sys;sys.path.insert(0,sys.argv.pop(1));import autocode_replay_transport as r;sys.exit(r.main(sys.argv[1:]))"
    command = [sys.executable, "-I", "-c", bootstrap, runtime, "emit", str(target), hashlib.sha256(data).hexdigest()]
    environment = stage_guard.mark({"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONNOUSERSITE": "1"})
    worker = {
        "engine": engine,
        "provider": row["provider"],
        "configured": True,
        "role": role,
        "planning": False,
        "model": model,
        "command": command,
        "environment": environment,
        "provider_session": session,
        "replay": {
            "manifest_sha256": tape.sha256,
            "dispatch_id": row["id"],
            "ordinal": index,
            **({"archived_prompts_hash": row["prompts_hash"]} if "prompts_hash" in row else {}),
        },
        "output_mode": row["output_mode"],
        "supports_sessions": row["supports_sessions"],
    }
    adapter.OUTPUT, adapter.SUPPORTS_SESSIONS = row["output_mode"], row["supports_sessions"]
    return command, environment, None, worker


def emit_events(events, report, output, *, exit_code=0):
    """One shared emission mechanism: caller owns scripted generation, not transport."""
    if report is not None:
        path = Path(output)
        parent = recording._root(path.parent)
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Exclusive, no-follow creation also rejects dangling symlinks and
            # the former exists/write race. The held parent owns the write.
            descriptor = os.open(
                path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(recording._bytes(report))
        except FileExistsError:
            raise recording.RecordingError("Replay refuses to overwrite a prior report") from None
        finally:
            os.close(directory)
    for event in events:
        print(json.dumps(event, ensure_ascii=False), flush=True)
    if type(exit_code) is not int:
        raise recording.RecordingError("Replay cannot fabricate an unknown collected exit")
    return exit_code


def _events(data):
    return [recording._json(line) for line in data.splitlines() if line.strip()]


def emit(job):
    tape = recording.load(job["manifest"], job["sha256"])
    row = next((row for row in tape.document["dispatches"] if row["id"] == job["dispatch"]), None)
    if row is None:
        raise recording.RecordingError("Replay dispatch is missing")
    if row["stopped"] != "normal" or type(row["exit_code"]) is not int:
        raise recording.RecordingError("Recording stopped before a trustworthy collected exit")
    symbols = dict(job["symbols"])
    capture = os.environ.get("AUTOCODE_CAPTURE_CONTEXT")
    if capture:
        context = recording._json(capture)
        symbols["capture_nonce"] = context["nonce"]
    payload = {
        "events": _events(tape.artifact(row["events"])),
        "report": recording._json(tape.artifact(row["report"])) if row["report"] else None,
        "response": recording._json(tape.artifact(row["response"])) if row["response"] else None,
    }
    original_report = copy.deepcopy(payload["report"])
    payload = recording.rebind(payload, row["bindings"], symbols)
    identity_bindings.final_message(payload["events"], original_report, payload["report"])
    recording.verify_source(tape, row["before"], job["workspace"])
    recording.materialize(tape, row["after"], job["workspace"])
    recording.verify_source(tape, row["after"], job["workspace"])
    return emit_events(payload["events"], payload["report"], job["report"], exit_code=row["exit_code"])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) != 3 or argv[0] != "emit":
            raise recording.RecordingError("Replay emitter requires an owned dispatch description")
        recording._hash(argv[2])
        path = Path(argv[1])
        data = recording._read(path.parent, path.name)[0]
        if hashlib.sha256(data).hexdigest() != argv[2]:
            raise recording.RecordingError("Replay dispatch description changed after admission")
        job = recording._json(data)
        _ = sys.stdin.read()  # Preserve runner stdin/EOF supervision without model execution.
        return emit(job)
    except (recording.RecordingError, OSError, KeyError, TypeError, ValueError):
        print("Replay transport stopped: recording divergence or unavailable evidence", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())


def fixture_stream():
    """Private harness protocol, through the same event/report writer as replay.

    The harness owns the enclosing fixture root. Data cannot select a program,
    provider, configuration, or an output outside a runner iterations directory.
    Unknown event rows remain unknown; EOF never manufactures a completed turn.
    """
    try:
        root = recording._root(os.environ["AUTOCODE_REPLAY_FIXTURE_ROOT"])
        total = 0
        while True:
            line = sys.stdin.buffer.readline(recording.MAX_ARTIFACT_BYTES + 1)
            if not line:
                return 0
            total += len(line)
            if len(line) > recording.MAX_ARTIFACT_BYTES or total > recording.MAX_RECORDING_BYTES:
                raise recording.RecordingError("Fixture stream exceeds its bound")
            value = recording._json(line)
            if not isinstance(value, dict):
                raise recording.RecordingError("Fixture stream is malformed")
            if value.get("kind") == "event" and set(value) == {"kind", "event"} and isinstance(value["event"], dict):
                emit_events([value["event"]], None, None)
            elif (
                value.get("kind") == "report"
                and set(value) == {"kind", "output", "report"}
                and isinstance(value["report"], dict)
            ):
                path = Path(value["output"])
                if not path.is_absolute():
                    raise recording.RecordingError("Fixture report is not runner-owned")
                relative = path.relative_to(root)
                parts = relative.parts
                # Serial and worker task runs share stage_base's suffix.
                # Accept only the existing nested iteration/report layout, never
                # arbitrary JSON below a fixture's runner storage.
                if (
                    len(parts) < 6
                    or parts[-6:-4] != (".autocode", "runs")
                    or parts[-3] != "iterations"
                    or not re.fullmatch(r"[0-9]{3,}", parts[-2])
                    or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*-[0-9]{2,}\.json", parts[-1])
                ):
                    raise recording.RecordingError("Fixture report is not runner-owned")
                recording._root(path.parent)
                emit_events([], value["report"], path)
            else:
                raise recording.RecordingError("Fixture stream is malformed")
    except (OSError, ValueError, KeyError, TypeError):
        print("Fixture emitter stopped: malformed stream or unavailable owned output", file=sys.stderr)
        return 2
