# A repeated regression proof re-ran in full on an unchanged candidate

Issue #4381 ("Reduce repeated work and measure time and model cost per verified
delivery"), scenario 4: a retried Tester (or review_checkpoint) attempt, or a
repair-handoff re-verification, ran the whole regression proof again (base and
candidate suites plus the changed-line mutation check) on the same candidate
source revision with the same execution context.

## Measured repeats

In the 2026-11-30 claude-tiers runs of the catalog (28 runs), 4 PASS proofs were
exact repeats of the proof just before them: same `source_revision` and same
`proof_context` digest in `state.regression_proofs`.

| Catalog task | Repeated proof's duration |
| --- | --- |
| bugfix-outbox-query-limit | 9 s |
| feature-timesheet-by-project | 16 s |
| port-policy-go | 12 s |
| ladder-04-json-config-merge | 86 s |

Reproduced locally: after the fake `feature-timesheet-by-project` scenario
completes, calling `regression.prove(state, workspace, run_dir)` again on the
unchanged workspace appends a second proof.

## Cause

`_prove_once` (tools/autocode_regression.py) reused a saved PASS only when
`execution_context["identity"]["reuse_supported"]` was true, and
`autocode_verify.execution_identity` sets that only for a Python command on an
isolated virtualenv. A global interpreter, Go, cargo and the like therefore never
reused, although `autocode_verify.baseline_identity` already decides that those
runtimes have a complete enough binding (interpreter identity, environment hash,
the project's dependency directories) to reuse the base-suite result, and keeps
direct Node tests fresh. The same gate also stopped
`autocode_changed_code_continuation` from reusing the mutation evidence of a
saved proof.

## What changed

- The completeness rule the base-suite cache uses is factored into one function,
  `verify.runtime_binding` (tools/autocode_verify.py): the dependency tree
  identities for `node_modules`, `vendor`, `.venv` and `venv`, the
  bytecode-cache-aware environment hash, the direct-Node refusal, the
  unbound-editable and relative-PYTHONPATH refusals, the
  dependencies-hashed-or-none-present requirement and the JUnit fresh exception.
  `verify.baseline_identity` is a thin wrapper over it, and the three call sites
  that hand-rolled the JUnit override (`autocode_regression._baseline`, the
  project-suite-health binding in `autocode_regression`, and
  `autocode_early_baseline.compute_binding`) pass the framework instead. There is
  no second copy of the rule and none per language.
- The proof's `execution_context` gains a `runtime_binding` field computed by
  that one function from the proof's own command, dependency source and launch
  ignored inputs, so the whole-context equality comparison invalidates reuse when
  a dependency tree or the environment changes. The proof-reuse gate in
  `autocode_regression._prove_once` reads the shared rule's answer instead of the
  identity's isolated-virtualenv answer; every other reuse condition is
  unchanged: verdict PASS only, no unverified ignored inputs, the artifact's
  receipt hash, intact receipts, complete results and intact changed-code
  evidence. A FAIL is still never reused and is still proved twice before
  rework (`_review_needs_proof`).
- `autocode_changed_code_continuation`'s admission (`continue_proof`,
  `defer_review`) and the retention bar `_retention_family` read one helper that
  admits a saved proof whose identity is reusable (isolated virtualenv) or whose
  runtime binding is complete by the shared rule, a global interpreter included.
  A record whose identity both declares its own binding complete and marks the
  runtime fresh-execution-only — a shape `execution_identity` never returns — is
  still refused, keeping the #3951 bar for such records.
- Each reuse is recorded as a runner `reuse` observation in
  `efficiency_observations` (`autocode_efficiency.record_observation`, category
  `functional_proof`), naming the stage, the operation (regression proof) and the
  proof it reused, so the saved work is visible in the status view's efficiency
  summary.

## Why the cause does not reach clean replay or the other execution_identity users

`autocode_check_replay` (clean replay) and the other users of
`autocode_verify.execution_identity` are unchanged: `execution_identity` itself
is not edited, so clean replay keeps its stricter isolated-virtualenv admission
by design. Clean replay re-executes recorded receipts and re-derives identities
in fresh directories; nothing it does consults the proof-reuse gate or the
runtime binding, and a proof saved before this change simply has an
`execution_context` that no longer compares equal, so it re-runs once and the
fresh proof then carries the binding. `autocode_launch_inputs`, the task
preflight and the receipt identity keep reading `execution_identity` exactly as
before. Nothing remains open for them.

## Tests

`tests/test_regression_proof_reuse.py` drives the public `regression.prove` /
`regression.before_review` entry points on a committed greeter fixture pinned to
a non-virtualenv interpreter: the unchanged second proof is reused and recorded,
and a planted product defect, a changed test file, test command, environment
variable, dependency-directory file, contract, timeout or report still runs a
fresh proof; a direct Node command, a relative PYTHONPATH, an unbound editable
install, a FAIL proof and a tampered saved proof all keep running fresh.
`tests/test_mutation_continuation.py` gains the continuation admission test. The
base-suite cache, Node and early-baseline guards stay green.
