"""The one ordered recovery chain every dispatch path shares.

The live loop, serial unit dispatch and explicit resume each hand-wrote their own
``try each recoverer in turn`` list, and the copies drifted (#1071): serial dispatch had no
capacity recovery, resume had no startup or truncated-review recovery. The order below is
the live loop's, exactly, and every site routes through it; the row name a site gets back
keys its own follow-up (the capacity notice, the stage-timeout budget top-up).

Imports only lower-level modules; the runner is passed in, so this stays below the
controller and out of the import cycles. Recoverers are resolved at call time so tests
can patch the module they live in.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_job_failure as job_failure
    from . import autocode_network_retry as network_retry
    from . import autocode_operational_block as operational_block
    from . import autocode_output_cap_recovery as output_cap_recovery
    from . import autocode_provider_recovery as provider_recovery
    from . import autocode_rate_limit_recovery as rate_limit_recovery
    from . import autocode_read_only_drift as read_only_drift
    from . import autocode_resolver_recovery as resolver_recovery
    from . import autocode_resumed_context_recovery as resumed_context_recovery
    from . import autocode_route_recovery as route_recovery
    from . import autocode_setup_check_retry as setup_check_retry
    from . import autocode_verification_failure_recovery as verification_failure_recovery
except ImportError:
    import autocode_job_failure as job_failure
    import autocode_network_retry as network_retry
    import autocode_operational_block as operational_block
    import autocode_output_cap_recovery as output_cap_recovery
    import autocode_provider_recovery as provider_recovery
    import autocode_rate_limit_recovery as rate_limit_recovery
    import autocode_read_only_drift as read_only_drift
    import autocode_resolver_recovery as resolver_recovery
    import autocode_resumed_context_recovery as resumed_context_recovery
    import autocode_route_recovery as route_recovery
    import autocode_setup_check_retry as setup_check_retry
    import autocode_verification_failure_recovery as verification_failure_recovery


def _runtime_first(module, name):
    def invoke(runtime, state: RunState, run_dir, workspace, error):
        return getattr(module, name)(runtime, state, run_dir, workspace, error)

    return invoke


def _on_runtime(name):
    # The stage recoverers live in autocode_stage_recovery, which imports the planning
    # cycle; reaching them through the runner keeps this module below it.
    def invoke(runtime, state: RunState, run_dir, workspace, error):
        return getattr(runtime, name)(state, run_dir, workspace, error)

    return invoke


# (row name, recoverer) in the live loop's order. The names are the contract call sites key
# their follow-up effects on; a row's recoverer owns its own bound and counter.
RECOVERY_CHAIN = (
    ("verification_preparation", _runtime_first(verification_failure_recovery, "recover")),
    ("job_failure", _runtime_first(job_failure, "recover")),
    ("network", _runtime_first(network_retry, "recover")),
    # Transient HTTP 429 rate limits retry with bounded backoff on the same route before pausing resumably (#4391).
    ("rate_limit", _runtime_first(rate_limit_recovery, "recover")),
    # A launch whose model-free setup check only ran out of time on a slow host waits and runs again,
    # a bounded number of times, before its pause asks anyone to resume (live VS Code test, 2026-11-18).
    ("setup_check_timeout", _runtime_first(setup_check_retry, "recover")),
    ("startup", _runtime_first(provider_recovery, "recover_startup")),
    ("truncated_review", _on_runtime("automatically_recover_truncated_review")),
    # An attempt that spent its whole output limit on reasoning runs again one level lower on the same
    # model before switching models (live run, 2026-11-11).
    ("reasoning_exhaustion", _runtime_first(output_cap_recovery, "recover")),
    # A resumed session that ran out of context runs again in a fresh session on the same model: the
    # history that did not fit was AutoCode's own, not the person's task (#4279).
    ("resumed_context", _runtime_first(resumed_context_recovery, "recover")),
    # A model stop not settled on the same model moves to another eligible model on its own; only when
    # none remains does the pause ask the person (#184).
    ("route", _runtime_first(route_recovery, "recover")),
    ("capacity", _on_runtime("automatically_recover_capacity_stage")),
    ("timeout", _on_runtime("automatically_recover_timed_out_stage")),
    ("external_directory_denial", _on_runtime("automatically_recover_external_directory_denial")),
    # A planning stage whose folder changed while it read it (a coding agent's edit) runs again on the
    # current source, a bounded number of times, instead of asking the person to set it aside (#4300).
    ("read_only_drift", _runtime_first(read_only_drift, "recover")),
    # A repeated incident's no-progress hold takes AutoCode's own one scoped retry, then ends the
    # run with its outcome recorded (#2485).
    ("no_progress", _runtime_first(resolver_recovery, "recover_no_progress")),
)


def recover(runtime, state: RunState, run_dir, workspace, error) -> str | None:
    """Run the chain in order; the first recoverer that fires wins.

    Returns its row name, or None when nothing recovered and the pause stands.
    """
    if operational_block.error(error) is not None:
        return None
    for name, invoke in RECOVERY_CHAIN:
        if invoke(runtime, state, run_dir, workspace, error):
            return name
    return None


def settle_prelaunch(runtime, state: RunState, run_dir, workspace, error):
    """The typed preparation outcome also applies where native retries are forbidden."""
    if operational_block.record(state, error, run_dir=run_dir, workspace=workspace):
        runtime.write_json(run_dir / "state.json", state)
        return True
    return verification_failure_recovery.recover(runtime, state, run_dir, workspace, error)


def dispatch_orchestrator(runtime, unit, state: RunState, workspace, run_dir, skip):
    """Dispatch the parallel Builder orchestrator and settle any member pause through the chain."""
    paused_cls = getattr(getattr(runtime, "support", None), "Paused", Exception)
    try:
        return unit.dispatch(state, workspace, run_dir)
    except paused_cls as error:
        if getattr(runtime, "native_calls", None) is None and recover(runtime, state, run_dir, workspace, error):
            return skip
        raise
