# Simpler, Stronger AutoCode: Clean Core Architecture (`v2`)

**Status: revised owner-aligned proposal, 2026-12-05 (pinned to `master` `72a89e6f78d763cf4e64fbd2af14854d6d49520b`).**
Tracking issue: `#4549`. Companion roadmap: [`10k-developers.md`](10k-developers.md) (`#4548`).

This document diagnoses how AutoCode works at `72a89e6f78`, defines a **proposed** ~25–30k-LOC modular core
(`src/autocode/`) designed for **big, tough multi-milestone tasks** (10–30 files, subtle invariants), and sets
**candidate-bound empirical cutover gates** that must pass before any cutover or archiving of `tools/`.
Performance, latency, cost, and size figures for `src/autocode/` below are **design targets to be proven by the
cutover gates**, not measured results.

---

## 1. Diagnosis at `master` `72a89e6f78`

All source counts below were measured directly on `72a89e6f78d763cf4e64fbd2af14854d6d49520b` using in-tree Python
file scans (excluding `__pycache__`):

### 1.1 Codebase scale & surface inventory
- **Python modules in `tools/`:** `1,111` recursive `.py` files totaling `360,047` LOC (`1,079` flat `tools/*.py`
  files totaling `346,321` LOC, of which `539` are `<200` LOC and `245` are `<100` LOC).
- **Dual-import shims:** `833` `.py` files in `tools/` carry `try: from . import ... except ImportError:`
  boilerplate (`pyproject.toml:110-114` disables mypy `no-redef` for this pattern; a fresh mypy baseline is not
  claimed here because mypy is not installed in the default `.venv`).
- **CLI & state surface:** `49` registry subcommands (`55` documented command words excluding `--version`),
  `319` unique public long-flag spellings (`883` occurrences across parser scopes), and `126` distinct
  `PAUSED_*` literals across `tools/**/*.py`.
- **Tests:** `1,353` `tests/test_*.py` files. Roughly `571` mention mechanism strings slated for retirement;
  **this does not classify all of them as obsolete**—behavioral invariants (worker lease fencing, source-pinned
  completion, OS containment, superseded-test preservation) must be retained or ported, while mechanism-only
  tests (retired JSON self-report schemas, legacy handoff formats) are retired only with those mechanisms.

### 1.2 Pipeline complexity & shared proof machinery
- **Jobs and roles (`tools/autocode_roles.py`):** The standard pipeline defines **6 primary jobs** (`Requirements`,
  `Planner`, `Plan Reviewer`, `Builder`, `Tester`, `Completion Reviewer`) plus optional/specialized jobs
  (`write_acceptance_tests`, `write_wrong_implementations`, `resolve`, `investigate_stuck`, `check_design`).
  `orchestrator` itself is **deterministic no-model milestone scheduling** (`AGENTS.md:560`), while `plan_task` /
  `task_planner` is a model slot.
- **Duplicate planning flows & lane splits:** `tools/autocode_roles.py:25-27` maintains both `PLANNING_STAGES`
  (legacy) and `PLANNING_V2_STAGES` (`v2`), alongside three lane modes (`auto`, `full`, `fast`). `Requirements`
  and `Planner` run as separate sessions reading the repository independently.
- **Pre-build acceptance tests & protected storage (`*protected*.py`, `*acceptance_*.py`: 21 files, `6,230` LOC):**
  `write_acceptance_tests` authors locked tests before any product code exists (`tools/autocode_protected_store.py`
  retains original-test bundles). On large new features/refactors where new modules or signatures do not yet
  exist, pre-build test authoring must anticipate future signatures; original-test immutability, however, is a
  separate invariant that must be preserved.
- **Shared proof core vs. full-run policy wrapper:** `tools/autocode_regression.py` (`2,997` LOC) **already
  delegates core replay to `tools/autocode_verify.py` (`2,608` LOC)** via `verify.verify()`, `verify.baseline()`,
  `run_suite()`, and `make_tree()` (`autocode_regression.py:2098`). The two files are **not** wholly independent
  replay engines; the simplification goal is consolidating full-run policy, superseded-test handling, and receipt
  derivation around that shared `verify` core so full runs and standalone `autocode verify` never diverge.
- **Report policing & middleman repair:** `*report_*.py` spans `21` files (`4,973` LOC), and `*resolver*.py` /
  `*stuck*.py` spans `11` files (`8,892` LOC).
- **Ablation motivation (`docs/bugs/stage-ablation-paired-runs.md`):** On the 28-task catalog (one run per task,
  different hosts/revisions, external `gemini-4-neon` review cost unreported):
  - `Arm E` (Opus builder, planning + build + `autocode verify`): `27/28` correct, `0` false completions; planning
    was `57%` of `E`'s wall time and `79.6%` of `E`'s reported Claude cost (`48.3%` of `Arm A`'s reported Claude
    spend).
  - `Arm Eh` (Haiku builder, matched to `Arm A`): `24/28` correct, `1` false completion; planning was `42%` of
    `Eh`'s wall time and `83.2%` of `Eh`'s reported Claude cost (`50.0%` of `Arm A`'s reported Claude spend), vs.
    `Arm A`'s `22/28` correct and `3` false completions.
  - These observations **motivate** testing a leaner pipeline; they do **not** prove the proposed 4-role design
    stronger or cheaper without paired candidate benchmarks.

### 1.3 Candidate surfaces for retirement/archiving (literal glob counts in `tools/`)
- **Visual / Figma UI (`*visual*.py`, `*figma*.py`, `*design*.py`):** `32` files, `17,442` LOC (`autocode_visual_protection.py`
  is the largest single file at `3,511` LOC).
- **Custom Terminal Chat TUI (`*chat*.py`):** `37` files, `12,832` LOC (`AGENTS.md:404-406` currently keeps
  terminal chat working while frozen).
- **Multi-repo / component / lane modules (`*coordinate*.py`, `*changeset*.py`, `*component*.py`, `*lane*.py`):**
  `15` files, `6,631` LOC (note: `*lane*.py` includes active planning-lane helpers that must be separated from
  multi-repo/component surfaces before archiving).

---

## 2. Target Architecture: 4 AI Roles, 4 Public States, Final Post-QA Proof

### 2.1 The 4-role pipeline for big, tough tasks

```text
PHASE 1 — PLAN ONCE, CHECK ONCE
  1. Architect           ──▶ Explores repo once; asks scenario questions (AGENTS.md:170-175) only on
                             genuine ambiguity; drafts ordered Milestones (M1 → M2 → ... → Mn) in one
                             unified planning flow (no legacy/v2 or fast/slow split).
  2. Plan Reviewer       ──▶ (Second Vendor, tools/autocode_second_vendor.py) At most 1 review pass to
                             catch architectural blind spots. Stops on unresolved blockers rather than
                             approving an unsafe plan. Exact-plan human approval remains the default
                             (any future --autopilot is explicit opt-in bound to exact plan revision).

PHASE 2 — SEQUENTIAL MILESTONES + PRE-QA MAP + ADVERSARIAL QA + MANDATORY FINAL PROOF
  3. Builder (M1..Mn)    ──▶ Builds one milestone at a time sequentially in one task worktree (pure Git
                             edits, zero Builder JSON self-report). Fast mechanical test suite runs
                             after EACH milestone to lock in green progress. If a milestone fails tests
                             twice, Architect replans remaining milestones once (requiring fresh
                             exact-plan human approval if approved scope changes).
  [Pre-QA Proof + Mutation on Builder tree T_build]
                         ──▶ Deterministic runner computes fail-to-pass replay, diff coverage, and
                             AST/token mutations on T_build → hands Surviving Mutant & Uncovered Hunk
                             Map to Adversarial QA as guidance.
  4. Adversarial QA      ──▶ (Second Vendor) Reads approved plan + diff + Surviving Mutant Map, writes
                             NEW adversarial edge-case tests against the real code (producing T_qa),
                             and audits completeness + objective bloat rules (AGENTS.md:135-141).
  [MANDATORY Final Deterministic Proof + Mutation on T_qa]
                         ──▶ Whenever Adversarial QA writes or edits tests, the runner ALWAYS re-runs
                             clean base vs. T_qa fail-to-pass replay, existing pass-to-pass
                             preservation (including superseded-test rules from AGENTS.md:216-225),
                             diff coverage, and mutation on the exact final tree T_qa. Any edit by QA
                             or Builder invalidates all prior proof receipts (AGENTS.md:135-136).
  [Read-Only Source-Bound Gap Sign-Off (only if final proof on T_qa has open gaps)]
                         ──▶ If T_qa still has uncovered/unmutated reason_required obligations, a
                             read-only Adversarial QA check (changed_files == []) bound to T_qa's exact
                             source_revision and runner-derived gap_id enum ((file, blob_sha256, line))
                             must explicitly accept a concrete waiver or return REWORK to Builder.
                             • PASS (final proof green, zero unresolved gaps) → DONE (Verified)
                             • REWORK → concrete failing tests/findings straight to Builder (bounded
                               2–3 rounds; no AutoResolver model role; every repair re-runs final proof)
```

### 2.2 Public states, durable custody & zero Builder paperwork
- **Zero Builder JSON self-reports:** `Builder` writes code and tests in Git; the deterministic runner observes
  `git diff` and executes the test suite directly. Model output schemas for `Plan Reviewer` and `Adversarial QA`
  stay compact (`{verdict, summary, findings, gap_decisions}`), while the runner itself owns all source hashes,
  proof receipts, and `gap_id` bindings.
- **4 public run states** (simplifying user presentation without discarding internal durability):
  1. `RUNNING` — executing in a task worktree (retaining worker lease fencing, PID/process custody, uncertain
     external-launch detection, and crash/restart reconciliation per `docs/task-run.md`)
  2. `NEEDS_INPUT` — waiting solely on real human decisions (answers to genuine ambiguity or exact-token plan
     approval; stale tokens refused)
  3. `DONE` — `Verified` (bound to final post-QA proof on the exact delivered `source_tree` SHA). Any separately
     approved future `[Unverified] Draft PR` opt-in must remain explicitly non-verified and never satisfy
     `DONE (Verified)` or `TASK_COMPLETE`
  4. `STOPPED` — hard budget, quota, auth, or user stop, preserving structured internal stop reasons, saved
     usage/limits, and exact named recovery actions
- **Routes, efforts, and limits:** Map saved per-stage model/effort choices (`tools/autocode_stage_choices.py`),
  second-vendor independence, spending caps, and planning-call caps cleanly onto the 4 roles (`architect`,
  `plan_reviewer`, `builder`, `adversarial_qa`).

### 2.3 Unified deterministic Proof + Mutation Engine
- Keep `verify.py`'s clean-copy replay mechanism as the single engine shared by both `autocode run` and
  standalone `autocode verify`, consolidating full-run policy (superseded tests, test-support fixes, feature
  import-seam credit, timeouts, unavailable-evidence handling) into one module so the two paths cannot drift.
- Preserve immutable original-test checking directly from Git `base_commit` (eliminating `.zip` archive storage
  without weakening original-test retention).
- Preserve source-bound, read-only gap waiver authority (`tools/autocode_changed_code_review.py:435-461`
  semantics) bound to the final post-QA proof on `T_qa`, while removing Builder-side exception bookkeeping.

### 2.4 Explicit product decisions, CLI surface & client continuity (`AGENTS.md` updates required)
Adopting this plan explicitly requires recorded owner decisions updating `AGENTS.md` before cutover:
- **Retire to `archive/`:** Visual/Figma UI (`17,442` LOC; record explicit disposition for any retained image
  review needs), frozen terminal `autocode chat` (`12,832` LOC, superseding `AGENTS.md:404-406`), `components` /
  `tasks` / `coordinate` / `changeset` (superseding `AGENTS.md:437-444`, `:510-514` with parallel background runs
  on `board`), and the already-retired `tools/providers/direct.py` (`AGENTS.md:285-293`).
- **Actionable `autocode board`:** Supersedes `AGENTS.md:446-455` (read-only board) by granting `board` thin
  `TaskRun` action bindings (`a`, `1`–`9`, `d`, `p`, `r`) with fresh-view checks and stale-token refusal, plus
  native desktop notifications.
- **Public CLI vs. programmatic client contract:** `autocode --help` highlights **8 primary user commands**
  (`run`, `board`, `verify`, `pr`, `setup`, `doctor`, `clean`, `mcp`), while programmatic `TaskRun` /
  `agent-step` / JSON subcommands consumed by `SKILL.md` and MCP (`stages`, `modes`, `runs`, `worktrees`,
  token-bound `approve`/`answer`/`resume`) remain supported under the hood, with explicit read-only continuity
  for saved v1 runs.

---

## 3. Clean-Core Extraction Strategy & Realistic Budget (`src/autocode/` ~25–30k LOC)

Build `src/autocode/` as a standard Python package (normal imports, zero `except ImportError:` shims, re-enabling
strict `mypy` including `no-redef` once migrated) while severing transitive import closures from `tools/`.
Based on measured source sizes at `72a89e6f78`, the realistic target budget is **~25–30k LOC** (>90% reduction
from `360,047` LOC), including extracted helpers and non-Python packaged assets:

| Package | Measured Base Assets + Extraction Budget | Lifted Proven Assets & Severing Scope |
| --- | --- | --- |
| `src/autocode/providers/` | `13,121` LOC named assets + ~`2.5k` LOC extracted containment/process helpers (severing 621-file / 201k-LOC transitive closure) | `tools/providers/*` (minus `direct.py`), `autocode_second_vendor.py`, `autocode_quota_fallback.py`, `autocode_quota_wait.py`, `autocode_tool_containment.py`, foreground-editor offload |
| `src/autocode/proof/` | `2,696` LOC coverage/mutation + `2,262` LOC 8 framework parsers + ~`2.6k` LOC unified `verify.py` replay/policy core | `autocode_verify.py`, framework parsers, `autocode_diff_coverage.py`, `autocode_mutants.py`, `autocode_text_mutants.py`, `autocode_mutation_check.py`, `.cjs`/`.mjs` reporters |
| `src/autocode/worktree/` | `1,133` LOC named worktree/PR assets + ~`800` LOC Git/GitHub helpers | `autocode_workspaces.py`, `autocode_worktrees.py`, `autocode_pull_request.py` (source-checked PR receipt) |
| `src/autocode/loop/` | ~`2.5–3.5k` LOC target (unverified until implemented) | Fresh 4-role, 4-public-state durable controller preserving lease fencing, uncertain-call custody, saved routes/caps, and final post-QA proof |
| `src/autocode/board/` | `551` LOC `board` + ~`400` LOC action bindings & notifications | `autocode_board.py` + thin `TaskRun` actions + macOS/Linux notifications |
| `src/autocode/cli/` | `2,794` LOC `setup`/`doctor`/`mcp` + ~`500` LOC CLI & skill assets | Streamlined `autocode_setup.py`, `autocode_doctor.py`, `autocode_mcp.py`, `agent-step`, `prompts/*.md`, `configs/*.toml` |

---

## 4. Candidate-Bound Cutover Gates & Verification Sequence

Legacy `tools/` stays runnable behind a reversible runtime switch until `src/autocode/` clears **both
candidate-bound empirical gates** below:

- [ ] **Step 1 — Scaffold `src/autocode/providers/` & Unified `src/autocode/proof/`:**
  - Sever transitive `tools/` imports, re-enable strict `mypy` (`no-redef`), and port containment/process/proof
    invariant tests.
  - **Gate 1 (Candidate-Bound 62-Repo Setup, Coverage & Executed-Mutant Parity):**
    - Refactor `tools/setup_sweep.py` (`lines 48-51, 251`) to accept `--candidate-package src/autocode` (recording
      the candidate Git tree SHA in `results.json` and refusing legacy `tools/` imports) plus a **negative-control
      check** proving a broken candidate fails Gate 1.
    - Run across **all 62 pinned repositories across 10 languages** in `tools/setup_sweep_repos.json`.
    - Execute **actual mutant generation and killing** (not `framework.name in FRAMEWORKS` readiness alone),
      verifying both killed-mutant detection and survivor reporting across supported languages.
- [ ] **Step 2 — Build `src/autocode/loop/` & `src/autocode/worktree/`:**
  - Implement `Architect`, `Plan Reviewer`, sequential milestone `Builder`, pre-QA Surviving Mutant Map,
    `Adversarial QA`, **mandatory post-QA final proof on `T_qa`**, and read-only source-bound gap sign-off.
  - Fault-test with deterministic fake providers: controller crashes, interrupted proofs, host restarts, lease
    fencing, uncertain external launches, concurrent clients, stale-token refusal, and bounded replan/rework.
- [ ] **Step 3 — Wire `cli/`, Actionable `board/`, `mcp`/`agent-step` & Scannable PR Receipts:**
  - Preserve programmatic `TaskRun` actions, exact-token approvals, and source-verified PR publication.
- [ ] **Step 4 — Gate 2 (Candidate-Bound Live Real-Repo & Multi-Milestone Evaluation):**
  - Refactor `tools/autocode_arena.py` (`line 820`) and the scenario driver to accept `--candidate-entrypoint`
    pointing to `src/autocode` (recording candidate tree SHA + negative-control check proving legacy
    `tools/autocode.py` is never launched).
  - Evaluate paired legacy-vs-candidate runs on the same host, pinned commits, matched model/effort routes and
    retry caps, with **complete token/cost accounting across all roles (including second-vendor review/QA)** on:
    1. `arena/catalog.json` `starter` (3) + `hard` (5, using `typescript-dependent-destructuring-baselines-v2`),
    2. `arena/catalog.json` `kinds` (all 10 feature + refactor cases across Python, JS, Go, Rust, Java),
    3. The 191,357-LOC `bugfix-realrepo-docutils-number-lines` scenario (`docs/real-repo-sweep.md`), and
    4. Dedicated **multi-milestone (10+ file)** tasks exercising sequential milestones, replanning, and post-QA
       final proof.
  - Report pass rate, correct-but-stopped runs, machinery pauses, wall-clock/cost medians, and false completions
    separately (**hard requirement: `0` observed false completions** on the evaluation cohort).
- [ ] **Step 5 — Packaging Cutover, Wheel Verification & Archive:**
  - Migrate `pyproject.toml` (`package-dir`, `packages`, `script-files = ["scripts/autocode"]`, and
    `[tool.setuptools.package-data]` for prompts, configs, schemas, `.cjs`/`.mjs` reporters, and vendor assets),
    verify installed-wheel smoke tests and saved-run continuity, keep a reversible rollback switch during
    rollout, and move retired `tools/` + legacy surfaces to `archive/`.
