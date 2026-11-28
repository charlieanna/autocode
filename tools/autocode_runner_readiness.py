"""Prove the isolated test runner works once, before the first Builder spends anything (#4238).

The regression proof, the check replay and the early baseline all execute in a scratch copy of the
workspace. When that runner cannot copy the source or start a nested process (a sandbox that forbids
it), the run only learns so after a paid Builder round. This check runs one trivial nested
command through ``verify.scratch_run`` before the first Builder of a run and records the result.

It runs once per run and runner: the result is kept in ``runner_readiness`` and reused for every later
Builder round, a parallel Builder and a resumed run, while the runner it was observed on (the AutoCode
runtime, its interpreter, the host) is unchanged. A failed result is never reused,
so a resume after the environment is repaired checks again. It records readiness only: no test credit,
no regression evidence, nothing about a provider's own sandbox, and it launches no model.
"""

from __future__ import annotations

import platform
import shlex
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_launch_inputs as launch_inputs
    from . import autocode_runner_check as runner_check
    from . import autocode_source_scope as source_scope
    from . import autocode_util as util
    from . import autocode_verify as verify
except ImportError:
    import autocode_launch_inputs as launch_inputs
    import autocode_runner_check as runner_check
    import autocode_source_scope as source_scope
    import autocode_util as util
    import autocode_verify as verify

STAGES = frozenset({"builder", "orchestrator"})
TIMEOUT_SECONDS = 120


def identity() -> dict:
    """The runner a readiness result was observed on; a change to any of it checks again."""
    return {
        "runtime_root": str(Path(__file__).resolve().parent),
        "controller_python": sys.executable,
        "host": platform.node(),
    }


def reusable(state: RunState, current: dict) -> bool:
    previous = state.get("runner_readiness") or {}
    if previous.get("status") != "READY" or previous.get("identity") != current:
        return False
    receipt = Path(str(previous.get("receipt") or ""))
    try:
        return receipt.is_file() and util.file_hash(receipt) == previous.get("receipt_sha256")
    except OSError:
        return False


def check(state: RunState, workspace, run_dir, stage, persist) -> dict | None:
    """Before ``stage`` is dispatched: None when no check is due, else the readiness record.

    Raises ``PAUSED_TASK_PREFLIGHT`` when the runner did not complete its nested command, after saving
    the receipt, so no Builder is launched on a runner that cannot verify its work.
    """
    if stage not in STAGES:
        return None
    current = identity()
    if reusable(state, current):
        return None
    if (Path(run_dir) / "pause-requested").exists():
        raise util.Paused("PAUSED_REQUESTED", "Pause requested before the test runner check")
    directory = Path(run_dir) / "runner-readiness" / uuid.uuid4().hex
    # AutoCode's own interpreter: this proves the runner's copy, nested processes and cleanup, not the
    # project's toolchain, which the proof's own suite run reports on.
    python = sys.executable
    marker = "AUTOCODE_RUNNER_READY_" + uuid.uuid4().hex
    nested = f"print({marker!r})"
    command = shlex.join(
        [python, "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {nested!r}], check=True)"]
    )
    source = source_scope.snapshot(workspace, state)["revision"]
    ignored = launch_inputs.supply(state, workspace, run_dir)
    if ignored and ignored.unverified:
        raise util.Paused(
            "PAUSED_TASK_PREFLIGHT", "Runner inputs unavailable before Builder: " + "; ".join(ignored.unverified)
        )
    limit = ((state.get("settings") or {}).get("limits") or {}).get("tool_timeout_seconds") or TIMEOUT_SECONDS
    with runner_check.track(
        state, run_dir, "runner_readiness", "Checking the isolated test runner before the Builder", persist
    ) as update:
        update("Running one nested command in a source copy", command=command)
        result = verify.scratch_run(
            workspace,
            directory,
            command=command,
            check_kind="compile",
            python=python,
            timeout=min(limit, TIMEOUT_SECONDS),
            ignored_inputs=ignored,
            dependencies_from=state.get("project_workspace") or workspace,
            # The same source scope the proof and check replay copy (a --package run copies its package).
            source_paths=source_scope.paths(state) or (),
        )
    errors = []
    if result.get("timed_out"):
        errors.append(f"The isolated test runner's nested command timed out after {min(limit, TIMEOUT_SECONDS)}s")
    elif result.get("exit_code") != 0 or marker not in str(result.get("tail") or "").splitlines():
        errors.append(
            f"The isolated test runner could not run a nested command (exit {result.get('exit_code')}); "
            "the regression proof and check replay run there"
        )
    record = {
        "status": "BLOCKED" if errors else "READY",
        "stage": stage,
        "checked_at": util.now(),
        "identity": current,
        "source_revision": source,
        "errors": errors,
        "check": result,
        "provider_sandbox_attested": False,
    }
    path = directory / "receipt.json"
    util.atomic_json(path, record)
    state["runner_readiness"] = {
        **{key: record[key] for key in ("status", "stage", "checked_at", "identity", "errors")},
        "receipt": str(path),
        "receipt_sha256": util.file_hash(path),
    }
    persist(Path(run_dir) / "state.json", state)
    if errors:
        raise util.Paused("PAUSED_TASK_PREFLIGHT", "; ".join(errors) + f". Receipt: {path}")
    return state["runner_readiness"]
