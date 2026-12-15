# PR #4611 Design Notes and Invariants

This document captures the architectural reasoning, key behavioral changes, guard-staging
invariants, and tracked pre-default follow-ups introduced by PR #4611 on branch
`feat/track-a1-planning-cap-failover`. It complements `docs/plans/simplification-architecture-plan.md`
so future engineers and agents understand *why* specific boundaries exist and do not accidentally
reintroduce subtle regressions.

## 1. Two-Track Structure

PR #4611 delivers two coordinated tracks:

- **Track A (`tools/` — default live engine):** Surgical reliability and verification fixes that
  apply to ordinary `autocode` runs without changing the default CLI entrypoint.
- **Track B (`src/autocode/` — opt-in clean-core engine):** A standalone 4-role (`Architect`,
  `Plan Reviewer`, `Builder`, `Verifier/QA`), 4-state (`RUNNING`, `NEEDS_INPUT`, `STOPPED`, `DONE`)
  engine gated behind `AUTOCODE_CLEAN_CORE=1`. The default launcher (`scripts/autocode`) continues
  to dispatch to `tools/`.

## 2. Track A Changes (Default Engine)

1. **Hard-capped Plan Reviewer & cap-exit behavior (`tools/autocode_planning_cycle.py`,
   `tools/autocode_goal_lifecycle.py`, `tools/autocode_budget_recovery.py`, `tools/autocode_run_records.py`):**
   - Review charges persist across internal restarts, `renew_for_revision` is retired, and automatic
     unapproved `accepted_revised_plan` 2→4 default budget recovery is removed so both Track A and
     clean-core `src/autocode/` enforce a strict non-extendable default 2-call cap in initial planning
     (explicit user `--planning-review-call-limit` caps and post-approval user corrective `--feedback`
     recovery remain preserved).
   - At the review cap, the runner assembles an approvable draft, runs tool-admission checks on
     the assembled plan, and surfaces any unresolved `cap_plan_defects` beside the plan at
     `AWAITING_GOAL_APPROVAL` (or pauses `PAUSED_PLANNING_STALLED` when no approvable plan can be
     assembled) rather than looping through `stuck-investigation`.
   - When the checkout moves (`SOURCE_MOVED`) after the review cap is exhausted, planning pauses
     cleanly as `PAUSED_APPROVAL_DEFERRED` without resetting review charges, approving a stale plan,
     or emitting internal `--planning-review-call-limit` flag instructions.
2. **Strict cross-vendor quota failover (`tools/autocode_quota_fallback.py`):**
   - Checking roles filter both built-in and subscription failover candidates against the paired
     producer's vendor family; if no other signed-in vendor is available, the run stops honestly
     rather than degrading independence.
3. **Advisory Builder test edits (`tools/autocode_assignment.py`, `tools/autocode_dispatch.py`):**
   - Out-of-scope test edits by the Builder are treated as advisory consistently at both gates
     (passing `roots=roots` at both sites) instead of triggering hard reverts.
4. **Requirements handoff (`tools/autocode_requirements_file.py`, `tools/autocode_configure.py`):**
   - `--requirements-file` passes pre-gathered requirements into planning and is refused on resume.
5. **Hardened `autocode verify --plan` (`tools/autocode_verify_plan.py`,
   `tools/autocode_change_check.py`, `tools/autocode_agent_step.py`, `tools/autocode_mcp.py`):**
   - **Approval authenticity & baseline binding:** Exported Markdown or arbitrary JSON files are
     refused because their approval fields are self-signed. Only a saved AutoCode run directory (or
     its `state.json` on the CLI) from the same existing Git repository is accepted; missing or
     non-Git saved workspaces, symlinked plan paths, symlinked `state.json`, symlinked immediate
     parent run directories, and explicit `--base` revisions that differ from the approved plan's
     `base_commit` are all refused (while permitting macOS OS root symlinks such as `/var` ->
     `/private/var`).
   - **Thin-client boundary:** `tools/autocode_agent_step.py` and `tools/autocode_mcp.py` never
     reference `state.json` directly (enforced by `tests/test_agent_step.py`).
   - **Docs-only test execution:** Docs-only diffs still run the project's test suite so broken
     doctests and README code blocks are caught; only the "no test shows the change" gap is waived.
   - **Clean checkout contract:** When `effective_changes` is empty (`nothing_to_check: true`),
     `report["change"]` omits `snapshot_kind` to preserve `tests/test_change_check.py`.
   - **Working-tree vs. staged-index guard fidelity & approved base:** Candidate guard worktrees
     detach at the approved `base_commit` (never `HEAD`) so `git diff --exit-code HEAD -- <path>`
     rejects committed as well as uncommitted edits relative to the approved base. Every approved
     named `guard:` criterion (including Node/Vitest/RSpec free-text titles and Rust native selectors)
     is retained and enforced via runner-aware `autocode_test_cases` binding, refusing credit for
     unmatched guards. Both `run_guard_commands()` call sites in `tools/autocode_change_check.py`
     (no-suite and detected-suite) pass `stage_working_tree=bool(changes)` and
     `materialize_staged_index=not bool(changes)` so `working_tree` diffs stage sanitized disk bytes
     with `git hash-object -w --no-filters --stdin`, while `staged_index` diffs materialize the
     filtered live index into a scratch worktree for suite replay, command guards, and read-only review.

## 3. Track B Architecture & Cross-Engine Isolation (`src/autocode/`)

- **Zero-legacy-coupling invariants:** `src/autocode/` contains zero `tools/` imports, zero
  `# type: ignore`, and zero `zipfile` imports, and is type-checked by `mypy src/autocode`.
- **Config isolation:** Clean-core `setup` writes only `clean_stages.toml` and
  `clean_defaults.json` (`src/autocode/cli/commands.py`), never touching legacy `stages.toml`.
- **Worktree isolation:** Clean-core `clean` (`src/autocode/worktree/manager.py`) validates
  positive clean-core ownership (`autocode-managed` marker or recorded v2 `known_run_workspaces`)
  and never deletes legacy `.autocode/worktrees/` directories.
- **Secrets & stop handling:** Proxy URLs with embedded credentials are stripped by `scrub_env()`,
  `redact_secrets()` scrubs persisted state, events, `stop-requested.json`, and immediate Builder
  repair prompts (`src/autocode/providers/env.py`, `src/autocode/loop/state.py`,
  `src/autocode/loop/lease.py`, `src/autocode/loop/controller.py`). Cooperative `stop()` writes
  `stop-requested.json` cleanly when a live worker holds the lease.
- **Unified proof & delivery:** `run_unified_proof()` (`src/autocode/loop/controller.py`) serves
  both unattended runs (`allow_staged_only=False`) and clean-core `verify --plan` (which writes
  `verify-plan-receipt.json` when `pr-receipt.json` already exists so a finished run's PR receipt
  is never overwritten).
- **Lease, process, budget, pilot, and MCP hardening (Runs #24–#25, Astra 6.3, and pilot validation):**
  `is_lease_owner_alive()` treats `psutil.AccessDenied` as uninspectable-alive (governed by
  `stale_ttl_seconds`) rather than dead; `run_command()` reaps its active proof child process group
  on `SIGTERM`; Plan Reviewer failover counts against `MAX_PLAN_REVIEW_CALLS`; malformed Architect
  JSON retries once on the same model; `revise_plan` allows iterative plan feedback; independent
  Python test discovery, module attribution, first-Go-module replay, and approved acceptance checks
  run independently of candidate test edits; `LoopConfig.validate()` rejects non-finite (`NaN`/`inf`)
  `max_cost_usd` and timeouts; `verify_plan_workspace()` re-checks cumulative spend after Verifier
  completion; disk-backed guard worktrees check out the exact `stage_verified_snapshot_tree()` onto
  disk; interactive staged-only `verify --plan` materializes the staged index across proof, Verifier,
  and PR receipt pinning; clean-core MCP validates `--show-toplevel`, `--git-dir`, and
  `--git-common-dir` against `allowed_roots`; candidate Git guard worktrees detach at the approved
  effective base (not `HEAD`); dual-field `GuardSpec` (`test_name` + `command`) is rejected before
  approval and checked on both fields in `judge_proof()`; staged-only `PRReceipt` records the real
  `verified_workspace` and `snapshot_kind="staged_index"` so `autocode pr` validates the live staged
  index and fails closed on drift; docs-only diffs run existing detected test suites to catch doc
  contract regressions while separating `check: run ...` acceptance checks from refactor guards;
  test-support-only fixture repairs and unloadable-base product repairs pass deterministically with
  strict anti-weakening controls; Plan Reviewer timeout retries durably consume `MAX_PLAN_REVIEW_CALLS`
  slots; `repair_cap_reached` recommends `autocode agent-step changes` and refuses no-op `resume` on unchanged
  worktrees while preserving `max_repair_rounds`; and `verify --plan` retains the approved run's
  independent routes when defaults reverse while honoring explicit authorized overrides and MCP
  `enforce_route_policy`.

## 4. Guard-Index vs. Delivery Parity Invariant (Why It Is Built This Way)

Five consecutive high-reasoning cross-vendor review rounds (Runs #19–#23) exposed subtle ways a
Git-aware command guard (for example `git show :README.md`) can certify different bytes from what
`deliver_to_branch()` actually publishes:

| Round | Edge Case Found | Root Fix Enforced |
| --- | --- | --- |
| Run #19 | Candidate guard mirrored stale staged index while delivery published disk bytes | Pass `stage_working_tree=has_disk_changes` so disk-backed runs stage working-tree state |
| Run #20 | `git add -A` applied `core.autocrlf=true` clean filters and dropped tracked `.gitignore` files after `read-tree --empty` | Never use `git add -A` for guard staging; hash raw bytes with `--no-filters` |
| Run #21 | Manual `hash-object` diverged from `deliver_to_branch()` on LFS pointer reuse, `160000` gitlinks, and tracked `venv/` files; legacy `verify --plan` also mirrored stale staged bytes | Reuse `stage_verified_snapshot_tree()` in clean-core; add `stage_working_tree=bool(changes)` in legacy `verify --plan` |
| Run #22 | Legacy detected-suite call site omitted `stage_working_tree`; unremapped absolute internal symlinks in replay/index could reach the live workspace | Pass `stage_working_tree=bool(changes)` at both legacy call sites; remap absolute internal symlinks in `build_replay_trees()` (`src/autocode/proof/baseline.py`) |
| Run #23 | Snapshotting `cand_root` omitted newly `git add -f` ignored files while delivery still published raw absolute symlinks | Refuse absolute symlinks (`WorktreeError`) inside `stage_verified_snapshot_tree()` (`src/autocode/worktree/tree_sha.py`) and stage `ws_root` in both guard replay and `deliver_to_branch()` |

**Invariant to preserve:** Do not replace `stage_verified_snapshot_tree()` in
`src/autocode/loop/controller.py` with `git add -A` or ad-hoc `hash-object` loops. Both
disk-backed guard replay and `deliver_to_branch()` must share `stage_verified_snapshot_tree()`
with `preserve_gitlinks_from=base_commit` and `preserve_ignored_tracked=True`, and absolute
symlinks must be refused before crediting proof or updating the branch ref.

### Recovery and proof limits

- The saved clean-core spending cap remains binding across resume and verification. Once
  measured spend reaches the cap, even on the final Verifier call, the run stops without
  delivery. Raising a command-line limit cannot reopen that run. Inspect its changes with
  `autocode agent-step changes --run-dir RUN`. A new run requires its own budget decision.
- When a code change cannot be verified because the runner is unsupported or cannot report
  the individual results needed by named guards, the loop reports the environment problem
  before spending another Builder repair. A passing candidate check alone cannot prove a fix.
- Cargo identifies tests by crate target, including tests in separate source modules. When
  a build repair introduces inline tests, the clean core requires an independent integration
  test to establish that an original test now runs. Changing or removing existing inline
  test bodies disqualifies this form of proof. Because an outer Rust attribute can generate
  tests, the proof conservatively protects all attributed items. An edit to an attributed
  product function can therefore require separate regression evidence.

## 5. Tracked Pre-Default Items (Before `AUTOCODE_CLEAN_CORE=1` Becomes Default)

These three clean-core hardening items are intentionally deferred from PR #4611 while
`AUTOCODE_CLEAN_CORE=1` remains opt-in, and must be completed before making clean-core the
default engine:

1. **Atomic `O_CREAT | O_EXCL` lease creation (`src/autocode/loop/lease.py`):** Add an
   `O_CREAT | O_EXCL` / hard-link fallback alongside `fcntl.flock` for filesystems without POSIX
   `flock` semantics.
2. **Continuous lock span in `autocode clean` (`src/autocode/worktree/manager.py`,
   `src/autocode/cli/commands.py`):** Hold `run_dir_lock` continuously from
   `validate_clean_worktree_target()` through archiving and `remove_task_worktree()`.
3. **`src/`-layout `PYTHONPATH` isolation (`src/autocode/proof/verify.py`):** Stop appending
   `str(root)` alongside `root / "src"` in `_clean_env()` so top-level directories cannot mask
   packaging import errors in `src/`-layout repositories.
