# AutoCode Simplification Architecture Plan

**Status: owner-aligned plan, 2026-12-09 (pinned to `master` `2b8e465c61d9f8acd8f5a78568971e8f1a7e59e4`; Track A complete on `feat/track-a1-planning-cap-failover`: A1 `a23aa0e31e`, A3 `64aae60afa`, A2 `179c91eafd`; `tools/` frozen for Track B extraction).**
Reconciles [`clean-core-v2.md`](clean-core-v2.md) (`#4549`, pinned to `72a89e6f78`), [`single-agent-use.md`](single-agent-use.md), and [`10k-developers.md`](10k-developers.md) (`#4548`) against December 1–9 empirical evidence.

---

## Executive Summary

AutoCode's core value is simple: **think a task through before coding with a second-vendor check, then verify the finished change with deterministic clean-base proof and a second-vendor review.** Yet running real tasks keeps surfacing brand-new failures because that simple core is buried inside **363,615 LOC across 1,116 Python files** (`363,694` LOC after Track A1), `260` `RunState` keys, `126` `PAUSED_*` literals, and hundreds of interacting defensive rules policing LLM prose across 7–9 stage handoffs.

Patching individual bugs inside `tools/` cannot reverse combinatorial complexity—and spending weeks untangling legacy modules inside `tools/` before rewriting them is throwaway double work. Instead, this plan adopts a **2-Track Clean-Core Strangler**:

* **Track A — Freeze `tools/` (3 small surgical wins, zero in-place archival):** Immediately stop the worst recurring loops (hard 2-call planning cap with zero `stuck-investigation` reset, strict cross-vendor quota failover, interactive `agent-step plan` + `autocode verify --plan RUN`, and advisory `affected_paths` on test edits).
* **Track B — Extract clean `src/autocode/` (~31–38k LOC, ~90% reduction) in parallel:** Build one tiny core serving **both** interactive outer-agent workflows and unattended background runs around **4 roles** (`Architect`, `Plan Reviewer`, zero-JSON `Builder`, **strictly read-only** `Verifier/QA`), **4 public states**, unified effective-baseline proof (supporting both fail-to-pass behavioral proof and pass-to-pass refactor guards), and file-type-aware verification. Archive `tools/` wholesale once `src/autocode/` clears a pragmatic 3-tier empirical cutover gate.

### Owner Decisions Locked (2026-12-09)

| Area | Decision |
| --- | --- |
| **Product scope & order** | Both interactive and unattended workflows share one tiny core; ship interactive `plan + verify --plan` first, then the clean 4-role unattended engine. |
| **Migration strategy** | Freeze `tools/` to minimal surgical PRs (no in-place archival surgery of legacy surfaces); extract `src/autocode/` in parallel and archive `tools/` wholesale at cutover. |
| **Planning roles** | Merge `Requirements` + `Planner` into 1 `Architect` role (one repo scan; ambiguity check via `NEEDS_INPUT` first; optional `--requirements-file` skips redundant questions while keeping a gap check). |
| **Plan review termination** | Hard cap at **2 review calls** (`draft -> review -> revise -> diff-locked check`); zero `stuck-investigation` or cap renewal in planning; surface remaining open concerns to the human (`NEEDS_INPUT`) at the cap. |
| **Verification / QA role** | **Strictly read-only** second-vendor Verifier/QA (fed plan, diff, proof receipts, and Surviving Mutant / Uncovered Hunk Map); Builder remains the sole code/test writer. |
| **Edit scope (`affected_paths`)** | Advisory plan guidance (matching outer-agent Arm E); never hard-revert files mid-build. Rely on worktree isolation, deterministic original-test preservation + `supersedes`, and Verifier review. |
| **Cross-vendor quota failover** | Never silently fall back to the same vendor; try another signed-in *different* vendor first, otherwise transition honestly to `STOPPED`. |
| **Baseline & `.zip` retirement** | Retire `.zip` bundles (`autocode_protected_store.py`) in `src/autocode/proof/`; use Git `base_commit` + SHA-256-pinned `base_patch` overlays. Unattended runs start in clean worktrees; interactive `verify --plan` treats uncommitted/untracked edits as candidate changes. |
| **Retired legacy surfaces** | Do not port `autocode chat` TUI, Visual/Figma UI, `coordinate`/`changeset`/`components`, `providers/direct.py`, `write_acceptance_tests`, `AutoResolver`, or `stuck-investigation` to `src/autocode/` (record `AGENTS.md` updates at cutover). Preserve `run`, `board`, `verify`, `pr`, `setup`, `doctor`, `clean`, `agent-step`, `mcp`, saved-v1 read continuity, and all 6 approved providers. |
| **Cutover gate** | Pragmatic 3-tier gate: Tier 1 zero-spend replays/faults split by component availability (Tier 1A at B1, Tier 1B at B2, Tier 1C at B3); Tier 2 62-repo setup/base/coverage parity + bounded sampled executed mutants (2–3/repo) across all 37 targeted/mutation-eligible repos + negative controls; Tier 3 paired live catalog + Arena + Docutils + multi-milestone with `0` false completions, `0` machinery pauses, fixed oracle, full multi-vendor cost logging, and `N=3` reruns on flipped tasks. |

---

## 1. Code-Grounded Diagnosis: Why Every Run Surfaces a New Issue

### 1.1 Measured Scale and Growth
* **`master` `72a89e6f78` (2026-12-05, [`clean-core-v2.md:20-27`](clean-core-v2.md)):** `1,111` recursive `.py` files in `tools/` totaling `360,047` LOC (`1,079` flat `tools/*.py`, `539` under `200` LOC), `833` files carrying `try: from . import ... except ImportError:` dual-import boilerplate (for which `pyproject.toml:110-114` disables mypy `no-redef`; `TANGLED` in `tests/test_architecture.py` is empty per `AGENTS.md:486-487`, so `833` measures flat-vs-package import boilerplate rather than import cycles), `49` subcommands (`319` filtered public long-flag spellings in `clean-core-v2.md:26`; `382` unique `add_argument('--...')` AST literals / `700` occurrences), `259` `RunState` keys in `tools/autocode_run_state.py:KEYS` (`AGENTS.md:500` summarizes "about 247"), `126` distinct `PAUSED_*` literals, and `1,353` `tests/test_*.py` files.
* **`master` `2b8e465c61` (2026-12-08, 31 commits later):** `1,116` recursive `.py` files totaling `363,615` LOC (`1,084` flat `tools/*.py`, `839` dual-import files), `260` `RunState` keys, `382` unique `add_argument('--...')` AST literals (`704` occurrences), and `1,357` `tests/test_*.py` files—`+3,568` LOC in three days (`tools/autocode_regression.py` at `3,052` LOC; `tools/autocode_verify.py` at `2,627` LOC; `tools/autocode_verify_judgment.py` at `981` LOC). Track A1 (`a23aa0e31e`) adds `+79` LOC (`363,694` LOC) and 1 test file (`1,358`).

### 1.2 Five Structural Root Causes

1. **Combinatorial prose and schema policing across 7–9 stage handoffs (the #1 churn driver):**
   * Almost every recent commit (`#4555`, `#4564`, `#4565`, `#4566`, `#4599`, `#4601`, `#4604`, `#4607`, `#4609`) patches deterministic regexes or contract rules that misread LLM prose, Tester notes, test names, or report payloads across narrow stage boundaries.
   * In the Dec 1 hard real-repo sweep ([`2026-12-01-real-repo-sweep-hard.md:16-39, 69-72`](../bugs/2026-12-01-real-repo-sweep-hard.md); `1/10` passed, `0` false completions, `$20.48` reported across 8 completed runs and `~$33` including stage logs of 2 timed-out runs), rejected launches piled up in **SymPy run 1 (9 rejected launches)** and **Django run 2 (5 rejected launches)** across a mix of unread-file citations, out-of-scope edits, unrun-command citations, missing `requirement_trace` (TypeScript run 1), non-JSON Builder messages (SymPy run 2), and plain-English Investigator formatting rejections (Go runs 1–2).
   * Dogfood runs saw an 81-minute task where the Builder took 62 seconds and an 8-hour run that never reached Builder ([`single-agent-use.md:37-41`](single-agent-use.md)).

2. **Planning cost, self-resetting loops, and silent same-vendor fallback:**
   * In the 28-task ablation ([`stage-ablation-paired-runs.md:191-192, 312`](../bugs/stage-ablation-paired-runs.md)), planning consumed **79.6% of Arm E's reported Claude cost** (`$19.62` of `$24.65`, 57% of wall time) and **83.2% of Arm Eh's** (`$21.23` of `$25.53`).
   * On `P4` ([`2026-12-03-planning-loop-models.md:10-42`](../bugs/2026-12-03-planning-loop-models.md)), cold Round-2 reviews (`gpt-6.2-sol`, `gpt-6.2-astra`) invented edge cases on untouched criteria and bounced `finalize_plan` back to `draft_plan` until hitting the 900 s timeout.
   * Even after Dec 3's 2-review cap, the live `--plan-only` simplification run on 2026-12-09 (`20261209-075836-agent-62f5a1`) ran **68 minutes across 7 revisions**: (a) rev 2 left `required_behaviors` stale and contradicted it inside `technical_approach`; (b) `plan-finalize-02` rejected rev 4 solely because the prose cited the "2-review cap" on the 3rd review call; (c) that triggered `stuck-investigation-01`, which restarted `discovery-03` and **reset `planning.plan_review_calls` back to `1`**; and (d) when Codex hit its usage limit during `plan-challenge-02`, quota fallback silently switched `plan-challenge-03` to `agy / gemini-4-neon`—**the same vendor (`agy`/Google)** as the `agy / gemini-4-carbon` Planner.

3. **Split proof policy wrappers and missing `autocode verify --plan`:**
   * `tools/autocode_regression.py` (`3,052` LOC) already delegates clean-copy replay to `tools/autocode_verify.py` (`2,627` LOC) and pure verdict logic lives in `tools/autocode_verify_judgment.py` (`981` LOC), yet original-test retention (`tools/autocode_protected_oracles.py`, `1,056` LOC), `supersedes` (`tools/autocode_superseded_tests.py`, `331` LOC), and pre-build `.zip` archives (`tools/autocode_protected_store.py`, `200` LOC) sit outside standalone `autocode verify` (`tools/autocode_change_check.py`, `783` LOC).
   * In the 28-task ablation ([`stage-ablation-paired-runs.md:77-78, 222-226, 279-280, 333, 379-382`](../bugs/stage-ablation-paired-runs.md)), `bugfix-superseded-test` stopped in Arms D, E, and Eh because standalone `autocode verify` accepts no plan and therefore cannot honor approved `supersedes` entries (meanwhile Arm A failed the scenario oracle only because `verdict.evaluate` ran without the run record, and Arm Dh passed only by keeping the old misleading test name for the new assertion).

4. **Speculative pre-build `affected_paths` hard-reverts:**
   * In both Go `go-http2-hung-reset-health` runs ([`2026-12-01-real-repo-sweep-hard.md:32, 41-60`](../bugs/2026-12-01-real-repo-sweep-hard.md)), the required `PING` frame meant an existing test in `http2/transport_test.go` needed a `PingFrame` matcher (matching the upstream fix). Because the Planner hadn't listed `http2/transport_test.go` in `affected_paths`, the runner reverted the Builder's valid edit and paused at `PAUSED_INVALID_OUTPUT` asking a human to widen AutoCode's own scope.

5. **Redundant inner build/test/review stages (ablation hypothesis with exact confounds):**
   * On the 28-task catalog ([`stage-ablation-paired-runs.md:179-190, 300-311`](../bugs/stage-ablation-paired-runs.md)):
     * **Arm A (full pipeline, Haiku Builder):** `22/28` correct, `3` false completions, `$51.06` Claude cost, `3.69 h`.
     * **Arm Eh (plan + single Haiku build + `autocode verify`):** `24/28` correct, `1` false completion, `$25.53` Claude cost, `3.18 h`.
     * **Arm E (plan + single Opus build + `autocode verify`):** `27/28` correct, `0` false completions, `$24.65` Claude cost, `3.16 h`.
   * *Confounds to control in Tier 3:* Arm E used Opus vs. Arm A's Haiku (controlled by Arm Eh), each arm ran `N=1` per task across differing commits/hosts (`p > 0.05` across pairs), and `autocode verify` did not report external `gemini-4-neon` review cost. Even with those caveats, AutoCode's internal Builder/Tester/Completion-Reviewer stages added ~2x reported Claude cost without improving accuracy or eliminating false completions over `plan + single build + verify`.

---

## 2. Architectural Options Comparison

| Criterion | Option 1: In-Place Cleanup on `tools/` | Option 2: Big-Bang `clean-core-v2` (Test-Writing QA) | Option 3: 4-Stage Hybrid w/ Stage-2 `tools/` Archival | **Option 4 (Adopted): Freeze `tools/` + 2-Track Clean-Core Strangler** |
| --- | --- | --- | --- | --- |
| **Time to daily reliability win** | Fast (weeks) | Slow (months behind full controller rewrite) | Medium, but bogged down in Stage-2 `tools/` surgery | **Fastest:** Track A ships hard planning cap, safe failover, and `plan + verify --plan` immediately |
| **Double-migration waste** | None, but keeps 363k LOC forever | None | **High:** untangles 37 cross-imported modules in `tools/` only to archive `tools/` in Stages 3–4 | **None:** `tools/` frozen to 3 tiny PRs; `src/autocode/` built clean once and `tools/` archived wholesale |
| **Planning cost & loop elimination** | Leaves 5-stage planning spine intact | Merges Requirements+Planner into 1 Architect | Keeps 5-stage spine in unattended runs | **Full:** Track A hard-caps planning immediately; Track B merges into 1 `Architect` |
| **Verification seam risk** | Low (read-only) | **High:** test-writing QA (`T_qa`) creates a 2nd test-authoring & re-proof loop | Low (read-only QA) | **Lowest:** strictly read-only second-vendor QA fed Surviving Mutant Map; Builder is sole writer |
| **Final codebase & typing** | 363k LOC, 839 dual-import shims, no `no-redef` | ~31–38k LOC `src/autocode/`, strict `mypy` | ~31–38k LOC eventually, after heavy Stage-2 churn | **~31–38k LOC `src/autocode/`, 0 dual-import shims, strict `mypy` (`no-redef`)** |
| **Outer-agent + unattended parity** | No lean outer-agent flow | Unattended only (omits `single-agent-use.md`) | Both, built twice (first in `tools/`, then `src/`) | **Both sharing one tiny core** (interactive ships first in Track A, unified in Track B) |

### Why Option 3's Stage-2 In-Place Archival Is a Trap (AST Coupling Evidence)
Direct AST import scanning of `tools/` at `2b8e465c61` proves that legacy UI and coordination surfaces are deeply entangled with core runtime modules:
* **`*chat*.py` (`37` files, `12,832` LOC):** **9 modules** are imported by core non-chat files—not just `autocode_chat_polling.py` (`autocode_board.py:36`), but also `autocode_chat_view` (`autocode_run_view.py`, `autocode_runs_command.py`), `autocode_chat_activity` / `autocode_chat_log` / `autocode_chat_progress` (`autocode_status_command.py`), `autocode_chat_history` (`autocode_follow_up.py`), `autocode_gate_chat` (`units/autoplanner.py`), `autocode_plan_chat` (4 callers), and `autocode_requirements_chat` (6 callers).
* **`*visual*` / `*figma*` / `*design*.py` (`32` files, `17,442` LOC):** **20 of 32 modules** are imported into core files including `autopilot.py`, `autocode.py`, `autocode_run_view.py`, `autocode_completion.py`, `autocode_milestones.py`, `autocode_stage_context.py`, `autocode_kilo_isolation.py`, and `autocode_native_*.py`. `autocode_visual_profile` alone has 12 callers; `autocode_visual_protection.py` (`3,511` LOC) has 4 external callers.
* **`*coordinate*` / `*changeset*` / `*component*` / `*lane*.py` (`16` files, `~6.6k` LOC):** Beyond active lane helpers (`autocode_auto_lane.py`, `autocode_fast_lane.py`), `autocode_changeset_store` (7 callers, incl. `autocode_build_worktree.py`, `autocode_run_view.py`), `autocode_changeset_barrier` (6 callers), `autocode_component_plan` (5 callers, incl. `autocode_regression.py`), and `autocode_component_runtime` (3 callers) are wired into the core loop and the append-only `autocode_run_view.view` contract (`AGENTS.md:517`).

Untangling 37 cross-imported modules and updating hundreds of legacy tests inside `tools/` removes `<10%` of `363,615` LOC and yields zero value once `tools/` is archived wholesale after `src/autocode/` cutover. Freezing `tools/` avoids that trap completely.

### Why Read-Only Second-Vendor QA Beats Test-Writing Adversarial QA
`clean-core-v2.md:100-108` proposed letting second-vendor Adversarial QA directly write new tests (`T_qa`), requiring a mandatory second round of full deterministic proof and another read-only gap sign-off. Whenever QA writes a brittle or flaky test, the controller enters a second test-authoring repair seam. Keeping second-vendor Verifier/QA **strictly read-only**—while feeding it the exact **Surviving Mutant & Uncovered Hunk Map** computed by deterministic proof—gives it the same edge-case hunting power while keeping **Builder (or the outer agent) as the sole writer**, so every check runs through one unified proof loop.

---

## 3. Target Architecture (`src/autocode/`, ~31–38k LOC)

### 3.1 One Core Serving Both Interactive and Unattended Modes

```text
PHASE 1 — PLAN ONCE, CHECK ONCE (Shared by Interactive & Unattended)
  1. Architect             ──▶ One repo scan. If --requirements-file is provided by an outer
                               agent, skips re-asking settled questions and runs a gap check;
                               otherwise asks scenario questions (NEEDS_INPUT) only on genuine
                               ambiguity. Produces one canonical plan (no split required_behaviors).
  2. Plan Reviewer         ──▶ (Different Vendor) Hard cap: max 2 calls (review -> Architect revise
                               -> diff-locked final check). Zero stuck-investigation, zero cap
                               renewal. If concerns remain after call 2, immediately surfaces
                               plan + open concerns to the human (NEEDS_INPUT) to accept/steer/stop.
     ── Exact-token human plan approval ──

PHASE 2 — BUILD & UNIFIED VERIFICATION
  [Interactive Mode]       ──▶ Outer agent (Claude Code / Codex / Cursor / Antigravity) builds
                               to the accepted plan, then runs `autocode verify --plan RUN`.
  [Unattended Mode]        ──▶ 3. Builder (M1..Mn sequential in isolated task worktree):
                                  Pure Git edits, zero Builder JSON self-reports, advisory
                                  affected_paths (never hard-reverted mid-build). Mechanical
                                  tests run after each milestone.

  [Unified Deterministic Proof + Surviving Mutant Map] (Identical for `run` and `verify --plan`)
                           ──▶ File-type-aware over git diff:
                               • Behavior-changing code diffs: _effective_base (base_commit + pinned
                                 base_patch) fail-to-pass replay, original-test preservation +
                                 supersedes, diff coverage, changed-line mutation -> Surviving Mutant Map.
                               • Behavior-preserving refactors (`guard:` criteria): pass-to-pass proof
                                 on existing + guard tests across _effective_base and candidate
                                 (AGENTS.md:199-205, autocode_command_guards.py) — no fabricated
                                 failing-on-base tests.
                               • Doc/RFC files: factual check / docs linter only (no fake
                                 python -c keyword greps).
                               • Mixed diffs: both automatically, by changed file type.

  4. Verifier / QA         ──▶ (Strictly Read-Only, Different Vendor) Reads approved plan,
                               git diff, proof receipts, and Surviving Mutant Map. Returns
                               concrete failing-input findings + source-bound gap_id
                               ((file, blob_sha256, line)) waiver decisions.
                               • PASS (proof green, zero unresolved gaps) ──▶ DONE (Verified)
                               • REWORK ──▶ concrete findings to Builder (bounded 2-3 rounds;
                                            no AutoResolver; every repair re-runs proof)
                               • Cap / quota / auth / user stop ──▶ STOPPED (structured reason)
```

### 3.2 Core Invariants & Key Subsystem Designs

1. **4 Public Run States (`RUNNING`, `NEEDS_INPUT`, `DONE`, `STOPPED`):**
   * `RUNNING`: Executing with worker lease fencing, PID/process custody, uncertain external-launch reconciliation, and crash/restart recovery (`docs/task-run.md`).
   * `NEEDS_INPUT`: Genuine human decisions **only**—product ambiguity questions or exact-token plan approvals (including unresolved Plan Reviewer notes at the 2-call cap). Stale tokens are always refused. **Zero human pauses on AutoCode machinery.**
   * `DONE`: Verified on the exact delivered `source_tree` SHA (or Plan accepted in `--plan-only`).
   * `STOPPED`: Hard budget, quota, auth, user stop, or exhausted repair cap with structured `stop_reason`, saved usage/limits, and exact recovery commands.

2. **Unified Effective-Baseline Proof Engine (`src/autocode/proof/`):**
   * Consolidates `tools/autocode_verify.py` (`_effective_base` `:1062`, `_base_suite_definition` `:1114`, `_run_suite_base_definition` `:1774`), `tools/autocode_verify_judgment.py`, `supersedes`, `test_support`, feature import-seam credit, diff coverage, and changed-line mutation into **one pure judgment engine** called identically by `autocode run` and `autocode verify --plan RUN`.
   * **Effective baseline without `.zip` bundles:** Retires `tools/autocode_protected_store.py` (200 LOC). Unattended runs execute in clean worktrees branched from committed `base_commit` (plus any explicit SHA-256-pinned `base_patch` overlay for operator instrumentation or prior reviewed-change overlays); interactive `autocode verify --plan RUN` diffs committed + staged + unstaged + untracked working-tree changes against `base_commit` (users commit first if pre-existing edits belong in the baseline).
   * **Effective-baseline overlay walkthrough:** When a SHA-256-pinned approved `base_patch` adds or updates `tests/test_shipping.py::test_fifty_dollar_order_fee`, `_effective_base` materializes `git read-tree base_commit` + `git apply --cached base_patch` in a scratch Git index; `_base_suite_definition` marks that test as a protected effective original test; original-test replay overlays candidate product edits onto `base_commit + base_patch` while holding test/suite-definition files at effective-baseline bytes. Unapproved deletion, rename, skip, or weakening fails `lost_tests` identically in both `run` and `verify --plan`; listing `{file, test}` in the exact token-approved plan's `supersedes` allows only that listed replacement while holding all unlisted effective original tests immutable.

3. **Strict Cross-Vendor Quota Failover (`src/autocode/providers/`):**
   * Preserves all 6 owner-approved backends (`claude`, `codex`, `opencode`, `kilocode`, `gemini`, `agy`) and saved route/effort choices (`tools/autocode_stage_choices.py`).
   * If the configured second vendor hits quota or auth failure during `Plan Reviewer` or `Verifier/QA`, failover searches **only signed-in providers from a different vendor** than the Planner/Builder. If no different vendor is available, the run transitions honestly to `STOPPED` (`quota_exhausted`) with exact resume instructions—never silently letting the same vendor approve its own work.

4. **File-Type-Aware Verification (No Task Classifier Needed):**
   * Eliminates brittle up-front task classification (`#3010`) and avoids cramming architecture prose into JSON contracts or faking `python -c` keyword-grep checks for Markdown files.
   * Verification inspects `git diff` directly: behavior-changing code diffs (bugfixes/features) require deterministic fail-to-pass replay + original-test preservation + coverage/mutation + Verifier; behavior-preserving refactors (`guard:` criteria per `AGENTS.md:199-205`, `docs/named-test-proof.md`, and `tools/autocode_command_guards.py`) are proven pass-to-pass on existing and guard tests across `_effective_base` and candidate without fabricating a failing-on-base test; Markdown/doc files require Verifier factual review + human review; mixed RFC+code diffs automatically receive both.

### 3.3 Surface Retirement & Required `AGENTS.md` Updates at Cutover

| Disposition | Surfaces | Notes / `AGENTS.md` Impact |
| --- | --- | --- |
| **Retired (not ported to `src/autocode/`; moved to `archive/` with `tools/`)** | `autocode chat` TUI (`12.8k` LOC), Visual/Figma UI (`17.4k` LOC), `coordinate`/`changeset`/`components` (`~6.1k` LOC), `tools/providers/direct.py` (`134` LOC), `write_acceptance_tests` + `.zip` `autocode_protected_store.py`, `AutoResolver`, `stuck-investigation`, duplicate `PLANNING_STAGES`/`PLANNING_V2_STAGES`, and `auto`/`fast`/`full` lane splits | Record owner updates superseding `AGENTS.md:404-406` (frozen chat), `:438-472` (changesets/coordinate), `:285-293` (`direct.py`), and `#1860` (`Requirements` always first) before cutover. |
| **Kept (ported/preserved in `src/autocode/`)** | Public CLI (`run`, `board` [decoupled from retired `autocode_chat_polling`], `verify`, `pr`, `setup`, `doctor`, `clean`, `mcp`), programmatic `agent-step` / `TaskRun` / `SKILL.md`, all 6 approved backends, token-bound approvals, source-pinned PR receipts, and read-only continuity for saved v1 runs | Preserves all user-facing and outer-agent integrations with zero false completions and strict second-vendor independence. |

### 3.4 Target vs. Delivered `src/autocode/` Package Layout (Delivered: `17,978` LOC across `39` `.py` files + `2` `.cjs` reporters)

Standard Python package with zero `tools/` imports, zero `except ImportError:` dual-import shims, zero `# type: ignore`, zero `.zip` bundles, and strict `mypy` (`no-redef`, `disallow-untyped-defs`, `check-untyped-defs` — `0` errors across all `39` files):

| Package | Target Budget | Delivered | Responsibilities & Lifted Proven Assets |
| --- | --- | ---: | --- |
| `src/autocode/providers/` | ~`13–16k` LOC | `4,660` LOC (`8` files) | All 6 approved CLI adapters (`claude`, `codex`, `opencode`, `kilocode`, `gemini`, `agy`; `direct` retired), `second_vendor`, stage choices, strict cross-vendor quota/auth failover, env membrane & process-group custody |
| `src/autocode/proof/` | ~`10–13k` LOC | `4,963` LOC (`10` files + `2` `.cjs`) | Unified `verify` + `judgment`, `_effective_base` + AST-exact `supersedes`, `guard:` pass-to-pass refactors, 8 framework parsers (including `unittest` docstrings/subTests/completeness), `diff_coverage`, AST/text mutants, `.cjs` reporters, and file-type-aware rules |
| `src/autocode/worktree/` | ~`1.8k` LOC | `1,365` LOC (`4` files) | Clean detached Git worktrees with git-dir ownership markers & `info/exclude`, `--no-filters` & gitlink-preserving CAS branch delivery, source-tree SHA pinning, and scannable verified PR receipts (`verified_workspace` pinned) |
| `src/autocode/loop/` | ~`2.5–3.5k` LOC | `3,901` LOC (`6` files) | 4-role (`Architect`, 2-call `Plan Reviewer`, zero-JSON sequential `Builder`, strictly read-only diff-locked `Verifier/QA`), 4-state durable controller with `flock` + `LeaseKeeper` epoch fencing, hard 2-call planning cap, `max_cost_usd`, and shared `verify_plan_workspace` |
| `src/autocode/board/` | ~`0.9k` LOC | `830` LOC (`4` files) | Standalone `autocode board` (zero `*chat*` deps), per-lifetime `BoundedStatusPoller`, and read-only saved-v1 continuity loader |
| `src/autocode/cli/` + root | ~`3.0k` LOC | `2,259` LOC (`7` files) | Full 16-subcommand `python -m autocode` CLI, hardened JSON-RPC 2.0 / MCP `2025-06-18` stdio server with root boundary & schema enforcement, `agent-step`, `plan --export`, `setup` (`clean_stages.toml` + `clean_defaults.json`), `doctor`, `clean` |

---

## 4. Two-Track Execution Roadmap

### Track A — Freeze `tools/` (3 Surgical PRs for Immediate Relief; Zero In-Place Archival)
No large refactors or legacy module archival in `tools/`. Ship only the three surgical fixes that stop recurring daily pain right now:
- [x] **A1 — Hard Planning Cap & Strict Cross-Vendor Failover** (`feat/track-a1-planning-cap-failover`, `a23aa0e31e`): Enforce a hard 2-review-call ceiling in planning (disable `stuck-investigation` and allowance renewal during planning; surface remaining `plan_defect` concerns at `AWAITING_GOAL_APPROVAL` / `NEEDS_INPUT` at the cap) and enforce strict different-vendor-only quota failover (skip same-vendor routes, stopping honestly when no different signed-in vendor is available). Single canonical plan unification (`required_behaviors` consolidation) lands cleanly in Track B (`Architect`) rather than adding schema churn to `tools/`.
- [x] **A2 — Interactive Lean Flow (`agent-step plan` + `autocode verify --plan RUN`)** (`179c91eafd`): Shipped `--requirements-file PATH` (`tools/autocode_requirements_file.py` with explicit `outer_agent` provenance skipping AutoCode's Requirements stage), `agent-step plan` (start plan-only run & `--export PATH`) + MCP `requirements_file`/`plan` support, and `autocode verify --plan RUN` (`tools/autocode_verify_plan.py`) honoring accepted `supersedes` through `autocode_verify_judgment.py`, preserving `guard:` pass-to-pass refactors, and applying file-type-aware doc/mixed verification (no fake code-test demands on Markdown-only diffs).
- [x] **A3 — Advisory `affected_paths` on Test/Helper Edits** (`64aae60afa`): Stopped hard-reverting Builder test/helper additions and edits outside `affected_paths` (`tools/autocode_assignment.py` & `tools/autocode_dispatch.py`, fixing Go `http2/transport_test.go` immediately while keeping spec-first protected tests, out-of-scope deletions, original-test preservation, and `supersedes` intact).

### Track B — Clean-Core Strangler in `src/autocode/` (Parallel)
- [x] **B1 — Extract `src/autocode/providers/` & Unified `src/autocode/proof/`** (`61d713facd`..`c1263a19d1`): Severed all `tools/` imports, re-enabled strict `mypy` (`no-redef`), shipped all 6 CLI adapters + unified proof engine + `setup_sweep --candidate-package` isolation/negative controls/sampled-mutant parity, cleared **Gate 1 (Tier 1A + Tier 2)**, and resolved all `10/10` cross-vendor Codex audit findings (`3a2392c05e`, `6f71661114`, `c1263a19d1`) plus live-caught wire-protocol & `unittest` docstring/subTest/completeness fixes (`be1f9cb818`, `531deebc8d`).
- [x] **B2 — Build `src/autocode/loop/` & `src/autocode/worktree/`** (`78f0520740`..`f6cb26a903`, `4a1b3e93e`): Shipped 4-role, 4-state durable `LoopController` + `verify_plan_workspace` + CAS branch delivery + verified PR receipts, cleared **Tier 1B** fault/replay suite, verified live end-to-end 4-role unattended `DONE` (`agy/gemini-4-carbon` + `codex/gpt-6.2-sol`), resolved all `30/30` cross-vendor Codex audit findings (`B2-01`..`B2-30` across `c8aed98eaf`, `4a1118928b`, `f6cb26a903`), and fixed live-caught false-quota, primary-repo `info/exclude`, product-only mutation, and diff-locked repair Verifier issues (`34fff87be3`, `21568fb80a`, `43d6909e92`, `4a1b3e93e`).
- [x] **B3 — Wire `src/autocode/cli/`, `board/`, `mcp/`, `agent-step`, & Saved-v1 Read Continuity** (`03246a4043`..`7bab9262be`, `5dc166f696`): Shipped standalone `src/autocode/board/` (zero `*chat*` deps), 16-subcommand `python -m autocode` CLI, hardened JSON-RPC 2.0 / MCP `2025-06-18` stdio server, `--candidate-entrypoint` launch canaries in `tools/autocode_arena.py` & `scenarios/harness/build_check.py`, cleared **Tier 1C** + live 11/11 CLI/MCP end-to-end proof (`agy/gemini-4-carbon` + `codex/gpt-6.2-sol`), and resolved all `21/21` cross-vendor Codex audit findings (`B3-01`..`B3-21`, `7bab9262be`).
- [ ] **B4 — Cutover, Wheel Verification & Wholesale Archive** (*reversible packaging & wheel smoke complete in `6733ddfedc`; wholesale `tools/` archival deferred for owner sign-off & full Tier 3 cohort*): `pyproject.toml` packages both `src/autocode` (with `.cjs` reporters) and legacy `autocode_cli`, `scripts/autocode` supports reversible `AUTOCODE_CLEAN_CORE=1`, and isolated venv `python -I` wheel smoke passed (`0` legacy leaks). Remaining before wholesale `tools/` archival: full 47-task paired Tier 3 live cohort and owner sign-off on `AGENTS.md` retirement updates.

---

## 5. Pragmatic 3-Tier Cutover Protocol & Scheduled Harness Prerequisites

Every harness prerequisite lands **before** the gate that consumes it, ensuring no gate can silently test legacy `tools/` or pass a degenerate candidate.

### Tier 1 — Zero-Spend CI Replays & Fault Regressions (Split by Component Availability Across B1–B3)
Using `tools/autocode_replay_cli.py` (`autocode replay`) and `tools/fake_codex.py` (adding `--candidate-entrypoint` targeting ahead of B2/B3), verify all failure classes deterministically without ever substituting legacy `tools/` for an unbuilt package (Track A runs the applicable replays against `tools/` as A1–A3 land):

* **Tier 1A (Gates B1 / Gate 1 — `src/autocode/providers/` + `src/autocode/proof/` only):**
  1. Provider-level strict cross-vendor quota failover (selects a *different* signed-in vendor or reports exhausted; never falls back to the same vendor).
  2. Core proof engine `_effective_base` + `supersedes`: `bugfix-superseded-test` approved replacement **and** unapproved removal of an `_effective_base`-overlaid test.
  3. File-type-aware & pass-to-pass proof rules: behavior-changing code diff (fail-to-pass + coverage/mutation), behavior-preserving refactor (`guard:` pass-to-pass across effective base and candidate without failing-on-base fabrication), and mixed RFC/Markdown + code diff (no fake `python -c` greps for docs).
* **Tier 1B (Gates B2 — `src/autocode/loop/` + `src/autocode/worktree/`):**
  4. Cold Round-2 `finalize_plan` bounce & hard 2-call cap (no cap renewal, no `stuck-investigation`, clean `NEEDS_INPUT` with open concerns) and end-to-end loop transition to `STOPPED` when no different vendor remains on quota exhaustion.
  5. Go `http2/transport_test.go` test-file edit outside `affected_paths` succeeding with `0` machinery pauses.
  6. Report-free Builder crash recovery, worker lease fencing, uncertain-launch custody, stale-token refusal, and read-only Verifier routing on mixed RFC+code diffs.
* **Tier 1C (Gates B3, Ahead of Gate 2 — `src/autocode/cli/` + `--candidate-entrypoint`):**
  7. End-to-end CLI parity: `autocode run` and `autocode verify --plan RUN` produce identical verdicts on `bugfix-superseded-test` (approved replacement and unapproved removal), plus read-only loading of saved v1 runs.

### Tier 2 — Candidate-Bound 62-Repository Parity (Gate 1, Before B2)
* **Scheduled prerequisite (before Gate 1):** Refactor `tools/setup_sweep.py:251` to:
  1. Accept `--candidate-package src/autocode`, stripping `tools/` from worker `PYTHONPATH` (so legacy fallback imports fail) and recording the candidate Git tree SHA in `results.json`.
  2. Verify setup, clean base replay, and suite/targeted coverage parity across **all 62 pinned repositories (10 languages)** in `tools/setup_sweep_repos.json`, and replace the `seen["mutation"] = framework.name in mutation_check.FRAMEWORKS and seen["targeted"]` readiness boolean (`tools/setup_sweep.py:251`) with **bounded sampled executed mutants (2–3 deterministic mutants per repository)** recording generated, killed, and surviving counts across **all targeted/mutation-eligible repositories** (`37/62` currently have `expect.targeted == true` and `expect.mutation == true`; the remaining `25/62` use runners such as `make`, `npm`, `prove`, or non-narrowable suites where `expect.targeted == false`), gating on **non-regression of both eligible and executed-mutant repository counts** versus legacy `tools/`.
  3. Run mandatory **negative-control pre-checks** against an import-broken candidate and a zero-kill/no-op mutator fixture, proving both exit nonzero and fail Gate 1 before evaluating the 62-repo suite.

### Tier 3 — Candidate-Bound Paired Live Evaluation (Gate 2, Before B4 Cutover)
* **Scheduled prerequisites (before Gate 2):**
  1. Refactor `tools/autocode_arena.py:820` (currently hardcoding `tools/autocode.py`) and `scenarios/harness/build_check.py` to accept `--candidate-entrypoint` pointing to `src/autocode`, with a **negative-control launch canary** proving `tools/autocode.py` is never spawned.
  2. Persist **full multi-vendor token and cost logs** (primary + second-vendor Plan Reviewer and Verifier/QA) even when runs hit invocation timeouts.
  3. Fix known benchmark/oracle confounds: give `verdict.evaluate` plan-record/`supersedes` awareness (resolving `bugfix-superseded-test` oracle scoring and known oracle blind spots such as `chi-walk`), provision offline TypeScript gulp/mocha dev dependencies, and supply scripted/default answers for `pytest-stop-fixture-teardown`.
* **Evaluation cohort (matched commits, host, model/effort routes, and caps):**
  * `P4` planning-loop probe,
  * The 28-task ablation catalog (comparing interactive `plan + build + verify --plan` and clean 4-role unattended vs. legacy `tools/`),
  * `arena/catalog.json`: `starter` (3) + `kinds` (10) + `hard` (5, using `typescript-dependent-destructuring-baselines-v2`),
  * `bugfix-realrepo-docutils-number-lines` (`191,357` LOC), and
  * Dedicated **10+ file multi-milestone tasks** exercising sequential milestones and read-only Verifier/QA rework.
* **Joint non-degenerate cutover criteria** (preventing an "always `STOPPED`" candidate from passing):
  1. **`0` false completions** (`DONE` failing the hidden/reference oracle),
  2. **`0` human pauses on AutoCode machinery**,
  3. **Non-inferior verified completion rate** (`DONE` + passing oracle) and total oracle-passing deliveries vs. paired legacy `tools/`—with **`N=3` paired reruns on any flipped or borderline tasks** to separate real regressions from single-run model variance—plus positive resolution on `bugfix-superseded-test` and Go `http2/transport_test.go`, and
  4. **Non-inferior median wall time and total multi-vendor cost** on completed tasks.
