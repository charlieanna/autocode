# Working on AutoCode

Rules for anyone changing this repository, human or agent. They exist because
the code grew faster than its structure: much of `tools/` sat in import
cycles, and several naming schemes described the same roles. The goal right
now is to make the existing workflow dependable and the code easier to change,
not to add surface area. See `RELIABILITY.md` for product priorities.

Read [project context](CONTEXT.md) and applicable `SYSTEM.md` agreements before work. Preserve existing
rules. Update affected docs with the code and cite the confirmed decision or approved plan. Report gaps
during read-only reviews.

## Agent autonomy for authorized work

**Owner decision, 2026-10-29:** agents working on requested repository fixes and
their verification may confirm Requirements and approve implementation plans on
the owner's behalf. Do not stop to request the owner's personal approval at each
of these gates. Read the actual Requirements and exact plan, check that they fit
the requested task, correct problems, then take the public confirmation or
approval action. Bind approval to the exact plan token reviewed, and record it as
an agent review under this delegation, not as a claim that the owner personally
read or approved that revision. This delegation also applies when an existing
gate describes the decision as user-only or person-only.

Handle routine corrective feedback, retries and recovery decisions after
classifying the failure. Keep attempts, usage and failure evidence. For these
requested fixes and live verification, the operating agent may make bounded
active-time extensions within any applicable spending cap and use the public CLI
when the view lacks the corresponding operator control. Record the reason and
the exact change; report the missing view action separately. This is operator
authority, not permission to add private-state access or hidden actions to clients.

Keep explicit spending caps and selected model routes unless the owner changes
or delegates those choices. Ask only when required information or a material
decision falls outside the authorized task; do not repeatedly ask about ordinary
implementation and verification decisions already delegated here. Exact-plan
binding, independent verification, evidence checks and the thin-client interface
remain required.

**Owner decision, 2026-11-13:** operating agents carrying out requested repository
work may merge its verified pull requests to `master` without asking for a separate
approval for each pull request. This includes fixes and necessary follow-up
corrections within that work. Review the exact diff, complete task-focused
verification, require green CI for the current head, and resolve review concerns
and merge conflicts before merging. Record the merge and its verification evidence.
Material scope decisions outside the requested work remain the owner's.

This delegates repository merge authority to the operating agent. It does not
authorize automatic merging by the AutoCode product or its clients, change selected
model routes or spending caps, or grant other publishing authority.

## Own verification through the outcome

**Owner decision, 2026-11-13:** agents must notice and investigate failures
themselves. Do not wait for the owner to point out an error, a paused run, a
failed check or an unfinished step, or to repeat the instruction to fix it.

- Follow each verification run through its stage transitions to a confirmed
  outcome. Starting a command, seeing a Builder finish or reading an earlier
  healthy status is not verification of the eventual result.
- Inspect unexpected pauses, errors, failed CI checks and their underlying
  evidence promptly. Classify the cause, preserve the failed attempt, fix the
  cause within the authorized scope, and verify the correction. Do not blindly
  resume, repeat a paid attempt, weaken a gate or dismiss an error as a fixture
  problem without evidence.
- A pause asking the person to handle AutoCode's own machinery is also a defect,
  even when the immediate failure is environmental. Investigate the recovery
  behavior and what the client shows, as well as the underlying failure.
- Make permanent fixes with regression tests that fail without the fix. When agent integration verification
  is requested, exercise the affected behavior through the skill command or MCP
  and inspect its resulting state.
- Keep working on discovered blockers without another reminder. Report what is
  verified, what failed and what remains unfinished; never claim completion
  while a required check is failing, paused or unobserved. Existing limits,
  model choices, public interfaces and approval boundaries still apply.

## Fix the shared cause, not each case

**Owner decision, 2026-11-15:** a fix removes the cause a failure shares with its
neighbours. It does not add a rule for the one case that was reproduced. Four pull
requests in a row (#3569, #3575, #3576, #3578) each taught the regression proof one
more repository layout in which a project's tests run from a directory below the
root. Every next layout failed the same way, and the owner asked for one fix in
their place: "fixes that fix AutoCode on a whole and not just tiny small temp fixes
per small issue".

- **Before writing a fix, ask what else fails for the same reason.** Vary the case
  along the axes that should not matter: the language, the test runner, the
  directory layout, where the manifest is, one project or several. Check a few
  without a model. When they fail too, the defect is the mechanism they share, and
  the fix belongs there.
- **Prefer what AutoCode can observe to what it must guess.** A rule keyed on a file
  name, a language or a layout covers the cases someone listed. Where the answer
  can be found by running something and reading the result (does this test load
  from this directory), find it that way, once, and record it in the run's
  evidence. Keep a rule only where nothing can be observed.
- **One answer, read from one place.** When the proof, a gate and the plan check
  need the same fact, they read one recorded answer. A fix that teaches the same
  case to each of them separately is three fixes that will come to disagree.
- **A second fix of the same kind is the signal to stop.** When a fix resembles the
  one before it (another layout, another runner, another spelling), do not open
  it. Find the common cause, fix that, and remove the special cases it replaces,
  keeping their tests as tests of the general mechanism.
- **A narrow fix is right only when the cause is narrow**: one runner's output
  format, a typo, a contract one tool defines. Say in the pull request why the
  cause reaches no further and what was checked to know it.
- The pull request names the shared cause, the cases checked beyond the reported
  one and what is still open. Gates stay as strict as they were: a mechanism that
  decides where or how a check runs never decides what passes.

This does not widen verification: task-focused checks (Testing, below) still apply
to the fix that results.

## Keep changes small

**Owner decision, 2026-12-03.** Coding agents over-engineer to hedge against strict gates: single-use
helpers, defensive wrappers, speculative fallbacks, extra configuration. These rules hold for every
change to this repository, and AutoCode's stages read them as project instructions:

- Touch the fewest files the change needs.
- Write code inline rather than adding a helper used once.
- Add no backwards-compatibility shim nobody asked for.
- Add no speculative error handling, fallback, wrapper or configuration flag for a case nothing
  requires or the code cannot reach.
- Reuse an existing repository utility rather than writing another.

The same rules decide where AutoCode simplifies the code it writes. Simplification happens before
the tests run, never at the final gate:

- **Planner and Plan Reviewer** plan the smallest change and name in `scope_exclusions` the
  abstractions it must not add (`tools/prompts/fragments/support/simplicity.md`,
  `tools/prompts/fragments/autoplanner/simple-plan-rule.md`). The Plan Reviewer raises a concern for
  a milestone that adds a file, abstraction, flag or fallback no criterion needs.
- **Builder** reads its own diff before handing off, strips dead branches, unused code, forwarding
  wrappers, single-use helpers and unrequested fallbacks, then reruns its checks, so the Tester
  proves the simplified code (`tools/prompts/builder.md`). The runner observes the pass in the
  attempt's own events (a `git diff` after its last edit) and records it; an attempt without one goes
  back to the Builder once per task, its work kept (`tools/autocode_diff_review.py`, #4477).
- **Completion Reviewer** stays read-only and never edits code: an edit after the Tester would
  invalidate the proofs it audits. It sends work back for size only on three objective findings
  (`tools/prompts/fragments/autoreview/bloat-checks.md`): code the change added that nothing uses or
  can reach; a new file, flag or abstraction outside the approved plan or ruled out by its
  exclusions; a new helper that duplicates an existing repository utility. A view that code "could
  be simpler" is never a reason for REWORK: a fresh-context reviewer cannot see why a guard was
  added, and such rework loops until the run hits its rework limit.

Do not give the Completion Reviewer an open-ended simplification trigger or write access.

## What a person is asked

**Owner decision, 2026-10-29:** a person using AutoCode is involved only in
gathering requirements, reviewing and approving the plan, and clarifying genuine
ambiguity in the requirements or the plan. AutoCode never asks a person about its
own machinery: regression proofs and baselines, evidence gaps, retries, recovery,
report repair, routing, stage scheduling, or any pause AutoCode can settle itself.

- When AutoCode can decide, it decides deterministically and records the decision
 and its reason in the run's evidence, where reviewers and the report show it.
- When it cannot decide safely, it fixes or reports the gap in the core, the CLI or
 the view. It does not hand the person a question about machinery, and a client
 never shows a person an internal flag, token or command to type.
- A run that today stops to ask a person about machinery is a defect. Fix it the
 same way, in any issue, not only in new code. Do not add a new person question,
 flag or confirmation for machinery to work around one.

**Propose, then ask, owner decision 2026-11-24.** AutoCode's main job with a vague request is
to help the person see what finished work looks like before a plan exists. Requirements
restates the request, offers the readings it sees as options written as short scenarios
(with the likeliest recommended), sketches how it would build that reading, and asks the
forks it leaves open in the same round; each option shows its outcome on one concrete
input. Only an unreproduced bug still gets one open question asking for a recent example
(`tools/prompts/requirements-gather.md`, QUESTION FRAMING in
`tools/prompts/fragments/autoplanner/question-policy.md`). Before, a vague request got a
blank "what do you want this to do?" and two or three more rounds of abstract questions.

Spending caps, model routes the owner chose and other publishing decisions remain
the owner's. Repository merges by the operating agent follow the delegation above;
automatic merging by the AutoCode product or its clients remains unauthorized.

## AutoCode delivers no untested code

**Owner decision, 2026-10-29:** for the task a person gave it, AutoCode delivers
no untested code. A line merely executed is not tested, so the rule is about
behavior and evidence, not a 100% line count:

- **Every changed behavior has a test that fails without it.** The regression
 proof already requires this for the task: the new tests fail on base and pass on
 the candidate.
- **Every changed product line is executed by a test the proof runs, or carries a
 recorded reason it is not** (for example, a defensive branch unreachable from
 public input). AutoCode decides the reason itself; the Tester checks it.
 Neither is a question for the person.
- **The tests must notice a broken line.** The mutation check on changed lines
 (`autocode_mutation_check`, `autocode_review_mutation`) shows that a test fails
 when the line is broken, so a test that executes code without asserting
 anything does not count.
- **A line with neither a test nor a reason sends the Builder back**, with the
 exact lines as feedback, within a bounded number of rounds. When those run out,
 the Investigator takes it, never the person, and the report says why.
- Where coverage cannot be measured (no coverage tool in the project, an
 unmeasured file), AutoCode chooses the fallback deterministically and records
 it in evidence. It never installs a tool into the project.
- **A change that alters no behavior is proven by the tests the project already
 has** (owner decision, 2026-11-13). Where the runner names its tests, the plan's
 guards name them. Where it reports only an exit code (Minitest files run one by
 one, `make test`, a shell suite), a guard is the command that runs the existing
 tests, which must pass on the original code and with the change
 (`tools/autocode_command_guards.py`). Either way the changed lines still need the
 evidence above, and a bug fix still needs a test that fails without it.
- **A fake provider in a test is a Tester too.** The scripted Testers
 (`tools/fake_codex.py`, `tools/live_fixture_provider.py`,
 `tools/fixtures/multicomponent_fake.py`, the scenario harness fakes) must give
 `changed_code_exceptions` for the lines they themselves write that have no
 mutation site, bound to the exact gap, file bytes and line, and never for a
 file they did not script (`goal_fixtures.FIXTURE_REASONS` is the pattern). A
 fixture-driven test that stops at `PAUSED_BUILDER_CLASSIFICATION` with a
 `reason_required` line is that gap, or a line the mutator cannot reach: fix
 the fixture's reasons or the mutator, never the gate.

**A test the approved plan replaces may be renamed or removed, owner decision 2026-11-13.**
A plan's `test:` criterion lists the existing tests it replaces because they assert the
behavior being changed (`supersedes`); the approval screen shows each as "Replaces existing
test", and approving the plan approves the list. The Builder may give such a test the new
assertion, rename it to say what it now checks, or remove it for the criterion's new test,
and the regression proof does not count it among the tests that disappeared
(`autocode_superseded_tests.replaced`). Before, it had to keep its old name, so a run ended
with `test_empty_list_has_no_pages` asserting one page, after two failed proofs. Every other
existing test must still stay and pass, and the original tests still run against the change,
where only the listed ones may fail. Do not extend this to a test the plan does not list.

**Code that cannot be loaded is repaired when its own tests pass, owner decision 2026-11-14.**
A file with a syntax error or merge conflict markers lets no test run, so no test can "run and
fail" on the original code. When the base suite itself names test modules it could not load, the
change modifies and deletes no test file, the whole suite loads with the change, nothing newly
fails and each of those modules has a passing test the project already had, the tests that could
not run before are the fail-to-pass proof, among them tests in files the change adds
(`autocode_first_suite.loaded`, `reloaded`). Before, such a repair failed its proof for want of a
test that ran and failed, and the person was asked to set a regression command or to accept an
unproven proof. Do not extend this to code that loads, or to a change that edits one of the
project's test files.

**A bug in test support is proven by the tests it feeds, owner decision 2026-11-16.** A bug can be
in what the tests are given (a fixture, a test helper, a test data file) rather than in the code
they test, and its fix edits only test files. When the task is a bug fix, the approved plan changes
test files only, none is deleted, and the runner's own per-test results name no test defined in
any changed file, on the original code and with the change, the tests that ran and failed on the
original code and pass with the change are the proof, and every test that passed there must still
pass (`autocode_test_support`). The proof records those files as its `test_support`, and the
original-test gate reads that one answer rather than restoring the broken fixture. Before, the fix
was refused as "Only test files changed" and the person was asked whether to make an exception. Do
not extend this to a change of a test's own assertions, or to a runner that names no test.

**A feature test that imports what the change adds is proof, owner decision 2026-11-24.** A new
behavior's test that imports the module or name the change adds cannot load on the original code, so it
cannot run and fail there. When the base run's own output names a missing module or name that the
change's source adds and its tests use (`autocode_proof_seam.used`, the observation the bug-fix seam
refusal already reads), the changed tests that could not load there and pass with the change are the
fail-to-pass proof (`autocode_verify_judgment.judge_regression`). Before, such a feature on a project that
already had tests failed its proof with "The base test run could not collect" and the Builder was sent
to rewrite its imports. Any other collection failure (a module the base itself cannot import, a syntax
error, a missing dependency) is still refused, and a bug fix still needs a test that runs and fails.

The changed-code evidence gate (#2474) combines authenticated diff coverage
(`tools/autocode_diff_coverage.py`, #701), behavioral mutation observations and
exact per-line reasons checked by the existing independent Tester. Raw coverage
and old advisory reports alone grant no completion authority. The core records
its deterministic fallback and bounded Builder/Investigator repair history in
the public verification view and final report. See
[named test proof](docs/named-test-proof.md#mutation-check).
The same rule holds for changes to this repository: a fix adds a test for the
behavior it changes (see Testing).

## Layout

| Path | What it is |
| --- | --- |
| `tools/` | The application, installed as the `autocode_cli` package. Flat for now. |
| `tests/test_*.py` | Unit and integration tests (`unittest`). `tests/__init__.py` puts `tools/` on `sys.path`, so tests import runtime modules by their top-level names (`import autopilot`, `from units import autoreview`). |
| `scenarios/` | End-to-end scenario harness and catalog. Black box: it drives the CLI and never imports `tools/`. |
| `test-scenarios/` | Older fault-injection suite (crash/resume, budgets, dirty workspaces) against a fake Codex. |
| `docs/` | User documentation. |

**Editor extension, browser dashboard and macOS app are retired.** The owner retired
the dashboard and macOS app on 2026-11-11 and the VS Code extension on 2026-11-30.
The extension's source is preserved at `archive/vscode-extension-2026-11-30`.
The agent skill and MCP server are the primary interface, with `autocode board`
for cross-project monitoring and the terminal chat kept working. Adding a client
requires the owner's decision.

**Four backends, owner decision 2026-10-30 (#2049).** AutoCode offers exactly four
backends: Claude Code (a Claude subscription) and Codex (a ChatGPT login) as engines,
and OpenCode and Kilo for every other account and API key. A person connects accounts
there. The AutoCode direct API-key
connection (#1493) is retired: nothing offers it to a new user or chooses it automatically,
a configured one keeps working, and it is deleted in the next release. The stages, the advice
for each and their independence checks are the same whichever of the four tools runs them. Do not
add another backend or a new connection path without the owner's decision.

**Gemini CLI is the fifth backend, owner decision 2026-11-25.** The owner asked for Google's Gemini
CLI, on a Google sign-in (a Gemini subscription), mainly as a second vendor that checks a Claude Code
run's work: `--role-transport tester=gemini` puts the Tester on it, and `--provider gemini` runs every
stage on it (`tools/providers/gemini.py`). Setup, doctor and connections detect it, including a Google
Workspace account that needs `GOOGLE_CLOUD_PROJECT`. It takes only Sign in with Google, never an API
key or Vertex. It is taken for a run that names no backend only after the other four. A new run on Claude Code with
Gemini CLI also signed in, or on Gemini CLI with Claude Code signed in, runs its Plan Reviewer, Tester and
Completion Reviewer on the other tool by itself (`tools/autocode_second_vendor.py`), unless the person chose
those stages' models; the decision is the run's evidence, never a question.

**Antigravity CLI (`agy`) is the sixth backend, owner decision 2026-11-29.** The owner approved adding
Google's Antigravity CLI (`agy`, `tools/providers/agy.py`) as a built-in provider on a signed-in
Antigravity account (`--provider agy`, `--role-transport tester=agy`). Setup, doctor, connections and
stage choices detect it via `agy models`, normalizing effort-suffixed slugs into canonical base models
with per-model `--effort` levels (`gemini-4-hydrogen` drafts/builds, `gemini-4-neon` reviews/tests/completes).
It refuses `modelProvider = "gemini"` (`GEMINI_API_KEY`) so built-in providers stay on signed-in accounts.
Auto-selection takes it after the original four backends (ahead of Gemini CLI); second-vendor checks
prefer signed-in `agy` over `gemini` on Claude Code and Codex runs, and an `agy` run takes Claude Code
or Codex as its second vendor when signed in.

**Default stage models, owner decisions 2026-12-02 and 2026-12-03.** The owner set, from models already measured, what
every new run takes when the person chose nothing: Requirements on Opus 5.5 at medium, the Planner, Resolver and per-task
Planner on Opus 5.5 at high, the Builder on Sonnet 5.5 at medium (`tools/providers/claude.py`), and the checks through
Codex on GPT-6.2 Astra for the Plan Reviewer at high and GPT-6.2 Sol for the Tester at medium and Completion Reviewer at
high (`configs/codex.toml`, taken first by `autocode_second_vendor`). When the Plan Reviewer blocks a draft, the Planner
climbs once on `revise_plan` to Fable 5.2 at medium (`autocode_planner_escalation`, `CHALLENGE = 1`), `finalize_plan` is
diff-locked to Round-1 concerns and the revision's changes under a two-call review cap (`LARGE_PLAN_REVIEW_LIMIT = 2`),
and reviewer `plan_defect` restarts cap at one round (`MAX_DEFECT_ROUNDS = 1`, `docs/bugs/2026-12-03-planning-loop-models.md`).
Without a ChatGPT login the checks go to Gemini 4 Neon on a signed-in Antigravity CLI; on Claude Code alone Fable 5.2
reviews the plan, since no model reviews its own, and Opus tests and completes. A signed-in Claude Code, then Codex, runs
a new task ahead of an installed OpenCode (`autocode_connected_engine.SUBSCRIPTIONS_FIRST`). The bundled Codex config
reads Codex's own model catalog (`codex debug models`), so no model list in AutoCode falls behind Codex's. A saved stage
choice still wins.

**Agent integration.** The skill calls `autocode agent-step`, and `autocode mcp`
exposes the same task-run operations. Both use the public
[task-run interface](docs/task-run.md). Decisions bind to the exact question or
plan token the person was shown. Read-only inventory is available through
`autocode runs --all --json` and MCP `autocode_runs`. Clients take only named actions
and do not read private run state or launch models directly.

**Stage choices, owner decision 2026-10-30.** At setup AutoCode asks the person which model
and reasoning level each stage runs, says what each stage does and what kind of model and level
suits it, and keeps the answer per backend (`autocode stages`, `tools/autocode_stage_choices.py`).
The person may change it at any time; every new task reads it before it begins, and a running
task keeps its own. This is a requirements-level choice the person makes once, not a question
about machinery. Clients may read `autocode stages list --json` and take only its named
`set`, `reset`, `chat_set`, `chat_reset` and `probe` (`estimate` and `run`, #3630, 2026-11-15)
argument arrays, or `stage_models.next_command` (`stages list --run-dir RUN --json`) between
stages. Before starting a run, clients (`autocode agent-step`, `autocode mcp`, `autocode chat`)
also read `modes list --json` and `worktrees list --json`, passing the chosen mode's and place's
`start_args` unchanged and showing the status view's `worktree` (2026-11-11, #4267). Choosing models
automatically by measured capability (#2049) is paused until the owner revisits it.

**Review levels under the stage choices, owner decision 2026-11-05.** The person chooses each
stage's model; the level they save for the Tester and the Completion Reviewer
is a ceiling. On a small, clear task (Requirements judged it clear and the plan, or before one is
sized the brief, is small) those reviews run one level below it, when the model offers that
level; a review that runs again for the same task and a climbed route keep
the ceiling (`tools/autocode_review_effort.py`). **The Plan Reviewer always runs at its saved
level with a per-cycle review allowance, owner decision 2026-11-11:** a short request can draft a
large plan, so neither the level nor the small-brief total (#1564) is lowered for it. A run saved
with that total keeps it. AutoCode decides this itself at each launch and
records the decision and its reason as the stage's `effort_choice`; it is never a question for the
person. A level typed as a flag stays exact, and every other stage runs at the saved level.

**Hard plans get more reasoning, on the same model, owner decision 2026-11-09.** When the runner can
show a plan is hard (a large draft, a draft touching `sensitive-paths`, a second block from the
Plan Reviewer, or Requirements judging the request vague), the Planner and the Plan Reviewer run one
level above their saved or default level, only at a level the model offers, never on another model
(`tools/autocode_plan_difficulty.py`). A typed level stays exact. AutoCode decides this itself and
records it as the stage's `effort_choice`; it is never a question for the person.

**Planning has a call cap, owner decision 2026-11-12.** A new run makes at most 20 planning model calls
(Requirements, the Planner and the Plan Reviewer, with their report repairs and the Investigator's calls
about a planning stage) between the person's answers and feedback; timeouts and rejected answers count,
and a planning restart keeps the count (`tools/autocode_planning_calls.py`). At the cap the run pauses
`PAUSED_PLANNING_CALL_LIMIT` for the person, as the cost cap does, and only they raise or remove it
(`--max-planning-calls`). Like the cost cap it is a spending cap: AutoResolver never manages or raises it.

**AutoCode assumes no answer, owner decision 2026-11-19 (#3233).** While a question waits for the
person, no model call runs on an answer they have not given, even the question's own suggested
default: the model waits while the person reads. The terminal chat's background Requirements pass
(#3580) that assumed the defaults was removed for this; a run saved with one still settles it on
resume without adopting its report (`autocode_requirements_overlap.recover`). Do not bring back a
speculative pass on assumed answers, in any client.

**Hard-capped plan review, strict cross-vendor failover, and `verify --plan` (PR #4611, Track A).**
- **Review cap:** Plan Reviewer calls are strictly bounded to the default 2-call cap in initial
  planning (`tools/autocode_planning_cycle.py`, `tools/autocode_goal_lifecycle.py`,
  `tools/autocode_budget_recovery.py`) with both `renew_for_revision` and automatic unapproved
  `accepted_revised_plan` 2→4 budget recovery retired (explicit user `--planning-review-call-limit`
  caps and post-approval user corrective `--feedback` recovery remain preserved). At the cap the
  runner assembles an approvable plan, runs tool-admission checks on the assembled draft, and
  surfaces any remaining `cap_plan_defects` beside the plan at `AWAITING_GOAL_APPROVAL`, or pauses
  `PAUSED_PLANNING_STALLED` when no approvable plan can be assembled. When the checkout moves
  (`SOURCE_MOVED`) after the review cap is exhausted, planning pauses cleanly as
  `PAUSED_APPROVAL_DEFERRED` without resetting charges, approving a stale plan, or instructing the
  person to pass internal `--planning-review-call-limit` flags.
- **Failover and advisory test edits:** Quota/auth failover (`tools/autocode_quota_fallback.py`)
  strictly requires another signed-in vendor family. Out-of-scope Builder test edits are advisory
  at both assignment and dispatch gates (`tools/autocode_assignment.py`, `tools/autocode_dispatch.py`).
- **`verify --plan`:** Accepts only a saved AutoCode run directory (or its `state.json` directly on
  the CLI) from the same existing Git repository; refuses self-signed exported `.md`/arbitrary `.json`
  files, missing or non-Git saved workspaces, symlinked plan paths or immediate parent directories,
  and `--base` revisions that differ from the approved plan's `base_commit`
  (`tools/autocode_verify_plan.py`, `tools/autocode_change_check.py`, `tools/autocode_agent_step.py`).
  Every approved named `guard:` criterion (including Node/Vitest/RSpec free-text titles and Rust
  native selectors) is preserved and enforced via runner-aware binding (`autocode_test_cases`),
  refusing credit for unmatched guards. Candidate Git guard worktrees detach at the approved
  `base_commit` (not `HEAD`) so `git diff --exit-code HEAD -- <path>` catches committed as well as
  uncommitted edits relative to the approved base. Docs-only diffs still run the project's test
  suite (to catch broken doctests) and drop only the "no test shows the change" gap. Both
  `run_guard_commands()` call sites in `tools/autocode_change_check.py` (no-suite and detected-suite)
  pass `stage_working_tree=bool(changes)` and `materialize_staged_index=not bool(changes)` so
  `working_tree` diffs never pass against a stale staged index, while interactive `staged_index`
  diffs materialize staged bytes into a scratch worktree for suite replay, command guards, and
  read-only review.

**Outer-agent PR-review briefs (owner lesson, PR #4611).** When an outer agent invokes AutoCode to
review or re-review a pull request after fixes, always ask for an open, unanchored audit of the full
branch diff (`master..HEAD`) across all subsystems rather than narrowing the brief to *"verify the
latest fix commit"*. Anchoring the brief on only the last patch causes reviewers to spend their
budget on the last 30 lines and miss unrelated defects elsewhere in the PR.

**Opt-in clean-core engine (`src/autocode/`, `AUTOCODE_CLEAN_CORE=1`, PR #4611, Track B).**
- **Package invariants:** `src/autocode/` must contain zero `tools/` imports, zero `# type: ignore`,
  and zero `zipfile` imports, and must pass `mypy src/autocode`.
- **Cross-engine isolation:** Clean-core `setup` writes only `clean_stages.toml` and
  `clean_defaults.json` (never legacy `stages.toml`). Clean-core `clean` touches only worktrees with
  positive clean-core ownership (`autocode-managed` marker or recorded v2 `known_run_workspaces`) and
  never removes legacy `.autocode/worktrees/` directories. Clean-core MCP validates the supplied
  workspace together with its resolved `--show-toplevel`, `--git-dir`, and `--git-common-dir` against
  `allowed_roots`.
- **Guard-index, staged receipt, and delivery parity invariants:** Candidate Git guard worktrees detach
  at the approved effective base (not `HEAD`) so committed regressions still fail `git diff HEAD`
  guards. When disk changes exist (`stage_working_tree=True`), clean-core candidate guard staging
  (`src/autocode/loop/controller.py`) MUST stage via the exact same `stage_verified_snapshot_tree()`
  helper (`src/autocode/worktree/tree_sha.py`) used by `deliver_to_branch()`
  (`preserve_gitlinks_from=base_commit`, `preserve_ignored_tracked=True`) and check that tree out
  onto candidate guard disk so ignored-prefix edits cannot leak past preserved tracked files.
  Unattended runs pass `allow_staged_only=False` so proof never certifies staged-only bytes that
  delivery would not publish; interactive staged-only verification materializes staged bytes across
  unified proof, command guards, and Verifier review, and records `verified_workspace` (real repo
  path) plus `snapshot_kind="staged_index"` on `PRReceipt` so `autocode pr` validates the live staged
  index and fails closed on index drift. `stage_verified_snapshot_tree()` refuses absolute symlinks
  (both live and preserved base entries) with `WorktreeError`, and `build_replay_trees()` remaps
  absolute internal symlinks to relative scratch links (`src/autocode/proof/baseline.py`).
- **Proof parity & guard invariants:** Dual-field guards (`test_name` + `command`) are rejected by
  `CanonicalPlan.validate()` and checked for both fields in `judge_proof()`. Docs-only diffs still
  run any existing detected test suite to catch doc/README contract regressions without demanding new
  prose tests, and candidate acceptance checks (`check: run ...`) are judged separately from refactor
  guards. Clean-core proof supports test-support-only fixture/helper repairs (zero test edits or
  deletions, zero tests defined by support files) and unloadable-base product repairs (requiring
  every previously blocked original test module to load and pass cleanly).
- **Safety, budget, recovery & route invariants:** `is_lease_owner_alive()` (`src/autocode/loop/lease.py`)
  treats `psutil.AccessDenied` as uninspectable-alive (governed by `stale_ttl_seconds`), never dead;
  `run_command()` (`src/autocode/proof/verify.py`) reaps its active proof child process group on
  `SIGTERM`; every Plan Reviewer launch (initial, timeout retry, and failover) durably consumes a
  slot and never exceeds `MAX_PLAN_REVIEW_CALLS`; `repair_cap_reached` recommends actionable
  inspection (`autocode agent-step changes`) and refuses no-op `resume` on unchanged workspaces while preserving
  configured `max_repair_rounds`; `verify --plan` retains the approved run's saved independent routes
  when defaults change while honoring explicit authorized overrides and MCP `enforce_route_policy`;
  and `LoopConfig.validate()` rejects non-finite (`NaN`/`inf`) `max_cost_usd` and timeouts, with
  `verify_plan_workspace()` re-checking cumulative spend after the Verifier finishes.
- **Pre-default deferrals:** Before flipping `AUTOCODE_CLEAN_CORE=1` to the default, close the
  three items documented in `docs/plans/pr-4611-design-notes.md` (atomic `O_CREAT | O_EXCL` lease
  creation, continuous `clean` lock span, and `src/`-layout `PYTHONPATH` isolation).

**Terminal chat, approved 2026-10-19 (#1622), in `tools/autocode_chat_client.py`.**
It follows the shared rules in
`tools/autocode_client_actions.py`: it starts `autocode` as an argument array, reads
only `--status`, `runs --json` and `modes list --json`, and takes only the actions
the status view names. Its full-screen form (`autocode_chat_tui.py`) adds a side
panel, a run log and a `/` command menu (owner decision, 2026-10-19), drawn only
from those status views; `/pause` is the view's own pause offer. Its `/diff` and
`/undo` take a saved code step's named `compare` and `restore` actions
(`view.code_checkpoints`, owner decision 2026-10-19), with `restore` confirmed by the
person against the comparison it shows. Its `/runs`, `/open` and `/new` (owner decision
2026-10-19, #1655) list the chats of this project and of every registered project
(`runs --json` and `runs --all --json`, grouped by project), open one to carry on
there, and start a new one. The
composer's input history is kept in the project's `.autocode`. Its `/mode`, `/engine`
and `/connect` (owner decision 2026-10-19) read `modes list --json` and
`connections list --json` and take only a connection's named `actions[].next_command`;
an interactive `login` or `setup` runs on the terminal while the full-screen chat
steps aside. A choice for new chats is kept in the project's
`.autocode/chat-settings.json`. Its live agent log (`/live`, owner decision 2026-10-21) draws
only from the status view's `chat.log`, which, unlike `chat.activity`, carries the running agents'
reasoning and messages as bounded, redacted display text.

**The terminal chat is frozen, owner decision 2026-11-10.** It stays working as
the terminal entry point and accepts bug fixes and changes required by the core
contract. Improvements to the workflow go through the core status view and
[agent integration](docs/agent-step.md).

**Asynchronous TUI lifecycle direction approved 2026-10-23 (#1879, PR #1985).**
The owner approved opt-in durable execution on supported persistent Linux under
the [task-run lifecycle direction](docs/task-run.md#asynchronous-viewer-direction-1879-implementation-pending).
The core owns launch, ownership and reconciliation; viewers consume its public
capabilities, observations, attention and named actions. In the opt-in mode,
viewer/SSH exit leaves the worker running and Ctrl-C requests only a boundary
pause. This authorizes the dependent implementation within that recorded scope,
including active switching and durable attention, without repeating the same
policy approval. The terminal's F8 or `/attention` consumes only public
status/run-inventory attention and its exact `acknowledge.next_command` array;
acknowledgement records local read state and grants no task authority.
Existing defaults and saved routes, efforts, usage, limits and
approvals remain unchanged. This records direction, not completed runtime/SSH
qualification or authority to administer a host or replay an uncertain call.

**Channel bridge (GitHub first) approved 2026-10-24 (#2035, under roadmap
#2022).** The owner approved a channel-bridge client — flat modules
`tools/autocode_bridge_*.py`, the `autocode bridge run|check|status` subcommand
— that runs on the same persistent Linux host as the core, takes labeled
GitHub issues as requirements, starts `durable_local` runs, relays the human
gates (questions, plan approval, pauses, attention) to the issue, and takes an
allowlisted actor's reply as the exact action the fresh status view names
(`docs/channels.md`). Its rules: control tokens never leave the host; free text
never approves, and an approval binds to the plan token the issue was shown;
person-only stops act only on an explicit allowlisted reply; refusals are
relayed and never auto-retried; it may do nothing the headless conformance
client cannot, and any gap is reported against the CLI or the view. Slack and
Jira adapters follow on the same core, each on the owner's recorded decision.

**Change sets in clients approved 2026-10-25 (#2066, step 7).** The terminal chat and the channel bridge may read `autocode changeset status --run-dir RUN --json` for a run
whose status view lists `scope.linked`, and take only the two argument arrays it names: the set
approval (`approval.next_command`), bound to the `set_token` of the plans the person was shown,
and the joint check (`verification.next_command`)
([change sets in clients](docs/task-run.md#change-sets-in-clients)). They show the linked runs, and
group a change set's chats by the `changeset` of each `runs --json` row. Linking, the check
command, waivers, reopening, the merge order and pull-request text stay the person's commands.

**Runs board, decided 2026-11-25 on the owner's delegation, in `tools/autocode_board.py`.** The owner
asked for one place to watch every running task, chose a dashboard over a smaller fix, and then
delegated the open choices to the operating agent ("can u decide"), which decided: a read-only
terminal screen, `autocode board`, and no revival of the browser dashboard, which stays retired. The
board reads only `runs --all --json` and `--status`, through the terminal client's bounded reader
(`autocode_chat_polling`), and draws them. It takes no action and names none: it shows a run's
`next_command` as text for the person to run, and a plan waiting for approval in full above its
approval command. It is its own command, not a screen of the frozen terminal chat. An action from
the board, or another read, needs the owner's decision. For teams, the proposed single-host team
service (`docs/team-service-contract.md`) is still the owner's to approve; this decision does not approve it.

**Parallel GitHub issues.** The core's queue (`autocode issue queue`,
`tools/autocode_issue_queue.py`) owns concurrency and scheduling. Each issue keeps
its own Requirements, exact-plan approval and pull request.

A further new client, or growth beyond that contract, needs the owner's decision again.

**Automatic multi-repository TUI delivery approved 2026-10-26 (#2155).** The owner
requested implementation from one TUI bug report: discover authorized repositories,
coordinate their fixes, prove the joint regression, and publish linked PRs automatically.
The TUI may read and take the core's `coordinate` status/named actions, show exact
coordinated plans for approval, and register a person-selected local checkout with
`/repos PATH`. Repository selection, task coordination, joint proof and publication
belong to core modules over TaskRun. Model text never authorizes a host path or remote.
Required approvals, genuine ambiguity/access questions and per-run gates remain;
automatic merging is not authorized. This supersedes the manual link/check-command
UX as the intended bug-fix flow, while preserving the #2066 remote-catalog ownership.

Historical audit records (`audits/`), `learn/` and two top-level result reports
were archived at tag `archive/pre-restructure-2026-09-26`
(`git show archive/pre-restructure-2026-09-26:audits/...`).

## Architecture rules

1. **Keep modules focused.** `autocode.py`, `autocode_goals.py`,
   `autocode_support.py` and `autopilot.py` already carry broad responsibilities.
   New behavior goes in a module with one purpose at the appropriate layer.
   Review responsibilities and dependency direction. A new CLI flag's action
   goes in the `autocode_action_*` step for its family (`autocode_run_actions.STEPS`),
   not in `handle()`.
2. **Do not create an import cycle.** No module is in one now (`TANGLED` in
   `tests/test_architecture.py` is empty since #695), and that test fails on a
   new one. `autocode_goals` is the contract; the steps that act on it are in
   `autocode_goal_lifecycle`. `autocode_support` no longer holds the completion
   gate (`autocode_completion`) or the stage prompt (`autocode_stage_context`).
   A new module must depend only on lower-level modules, never on `autocode`,
   `autopilot` or the planning unit. Pass what you need as arguments instead.
   The shared helpers (clock, hashing, JSON files, locks, snapshots, schemas)
   are in `autocode_util`, which imports nothing from AutoCode.
3. **Target layering**, from the bottom: utilities (files, hashing, locking,
   schemas) → domain (contract, findings, milestones, completion gate; pure
   functions over state) → runtime (processes, providers) → controller
   (`autopilot`, owns the loop) → interfaces (CLI). Lower layers never import
   higher ones.
4. **Run state is a dict of about 247 named keys.** `tools/autocode_run_state.py`
   is the typed contract that names every key with who writes and who reads it;
   `tests/test_run_state.py` fails when `tools/` touches a key it does not name.
   Prefer an existing key: read the contract before adding one. If you must add
   one, write it in one place, document what reads it and give it a real type: the
   count of keys still typed `Any` only goes down (`MAX_ANY_TYPED_KEYS`). Replacing
   the dict one module at a time is next (#695).
5. **Anything that works across tasks** (architecture, multi-component builds,
   integration, deployment) goes in a new layer that drives task runs through
   the task-run interface (`docs/task-run.md`): `autocode_taskrun.TaskRun` and
   the status view in `autocode_run_view`. It must not import `autocode.py`
   internals or read `state.json`. Coordination between independent task runs
   is that separate layer. Progressive planning inside one existing run is
   not: it uses that run's existing controller and cycle-free policy helpers,
   with `autocode_progressive_state` owning the progressive record, never a second controller,
   cross-run private-state access, broader controller responsibilities or new import
   cycles.
6. **The status view is a contract.** Add fields to `autocode_run_view.view`;
   never rename or remove one.
7. **An identity that digests where a run happened must say how replay re-derives
   it.** Replay (`docs/replay.md`) runs a saved run's recorded model answers in new
   directories. A field whose value digests the workspace, run directory or
   execution context (a changed-line `gap_id`, a capture nonce, the regression proof's
   freshly named directory) is therefore different in the replay, and a recorded answer that names the old
   value is rightly refused as stale. Such a field is declared in
   `autocode_replay_bindings`: what it stably identifies (for a gap, its exact file,
   bytes and line; for a proof citation, "the run's current proof") is recorded with the
   answer, and `autocode_replay_recording.rebind` re-derives the current value from that
   identity alone. Never widen a gate to accept
   the recorded value, and never derive the new value from model text. A new such
   identity without its binding breaks `tests.test_saved_run_replay_cli` on master.
8. **A check that can reject a completed model answer ships with its rejection
   rate and its mechanical path** (#3346, owner-delegated decision 2026-11-17).
   Most rejected-answer stage waste came from checks that were each right to add
   (363 rejected launches across about 30 reasons before #3344). A pull request
   that adds or tightens a check on a completed model answer must state its
   rejection rate against saved responses (`autocode usage report` or saved
   `.response.txt` / event records), expose any pure-report check in
   `autocode report-check` so shell-capable stages can catch it before finishing,
   and where the defect is mechanical (syntax, wrappers, runner-held quotes or
   ids) ship the deterministic zero-model-call correction path
   (`autocode_report_syntax`, checklist/source id grounding) rather than spending
   a repair launch. Gates stay as strict as they were.

## Names

Stages and routes are named after their jobs (`draft_plan`, `builder`, `tester`); some
code identifiers still carry the old code names until they are renamed. **Screen and doc names
come from one list:** `tools/autocode_roles.py` (`SCREEN` / `STAGE_JOB` / `role_name`). Do not
add a second table. Name the job being done, not the AI that does it: under
reviewer routing (`glm_first_v1`), `review_checkpoint` is **Tester**, because that
stage runs the testing job on the Plan Reviewer. Unit names (AutoPlanner,
AutoCode, AutoReview, AutoResolver) stay behind the scenes.

| In code | Job on screen (`autocode_roles`) | Unit |
| --- | --- | --- |
| `requirements_gather` | Requirements | AutoPlanner |
| `draft_plan`, `revise_plan` | Planner | AutoPlanner |
| `plan_task` | Planner | AutoCode build unit |
| `review_plan`, `finalize_plan` | Plan Reviewer | AutoPlanner |
| `orchestrator` | Orchestrator: parallel milestone scheduling (no model) | AutoCode build unit |
| `builder` | Builder | AutoCode build unit |
| `tester` | Tester | AutoReview |
| `check_design` | Design Reviewer: checks an approved design against the repository (`autocode_design_check_job.py`) | AutoReview |
| `investigate_stuck` | Investigator: why a stage stopped converging (`autocode_stuck_job.py`) | AutoResolver |
| `review_completion`, `review_checkpoint` | Completion Reviewer (`review_checkpoint` is Tester under reviewer routing) | AutoReview |
| `resolve` | Resolver | AutoResolver |

**Every task goes through the same path (#3010; requested 2026-11-10).** Requirements names the
job (build, bug fix, review, design or discuss), and the kind labels the run and its report, but every
kind is then planned, built and checked: Planner, Plan Reviewer, Builder, Tester, Completion Reviewer.
A flow without a Requirements stage is planned as a build (`workflow.source` `default`); `--workflow`
still names the kind. A build that names an existing design document still starts at the Design
Reviewer (`check_design`). The Job recognizer (`recognize_workflow`), Code Reviewer (`review_change`),
bug Investigator (`investigate_bug`), Designer (`review_design`) and Analyst (`answer_question`) are
removed: a run saved at one of those stages is refused with a message to start a new task
(`autocode_workflows.RETIRED_STAGES`); its status and saved reports stay readable, and
`autocode_roles` keeps their screen names only to show such a run. Do not bring them back.

**A fast lane for small, clear tasks, owner request 2026-11-23.** `--fast-lane` is a new-run choice, off by
default, that runs fewer model stages on a small task and keeps every gate: it implies `--review-routing combined`
(one independent testing/completion call), and the Planner's first draft goes to the person's exact-token approval
without a Plan Reviewer call (`tools/autocode_fast_lane.py`, [fast lane](docs/adaptive-planning.md#fast-lane)).
**The person chooses the lane, owner decision 2026-11-26:** the run modes offer a **Slow lane** (`full`, the
default) and a **Fast lane** (`fast`), and AutoCode no longer second-guesses that choice by the plan's size, the
request's clarity or `sensitive-paths` ("avoid this plan qualifies thing"). A draft is still reviewed when it cannot
be approved without one (an open question, a record only the Plan Reviewer may seal, a progressive or design-backed
plan), and every revision is reviewed as before. Do not skip a later gate without the owner's decision.
**Auto picks the lane by default, owner decision 2026-11-29.** The owner asked that a person never have to choose
how a task runs, and that AutoCode choose only on measured proof ("only change something in the stages run when
the proof is concrete"). The **Auto** run mode (`auto`, `--auto-lane`, `tools/autocode_auto_lane.py`) is the
default, for a new command-line run too (owner request 2026-11-29; `--no-auto-lane` keeps the slow lane, and a
run naming its own lane, review routing, checkpoints, Plan only or Review only keeps that): the Planner's first
complete draft decides once, from the run, the fast lane for a small plan of a clear
build or bug fix that touches no `sensitive-paths`, and the slow lane otherwise. The proof is the paired live runs of the
same catalog tasks on both lanes, scored by their hidden tests (`docs/bugs/auto-lane-paired-runs.md`). A lane the
person picks stays exact, and Auto refuses the person's own lane or review flags beside it. Do not widen what
qualifies (a larger plan, an unclear request, a review) without new paired evidence.

**"Create a PR" needs no plan, owner decision 2026-11-28.** A finished run's branch is put up for review by
one step with no model call, `autocode pr` (`tools/autocode_pull_request.py`): push the run's own branch and open
or update its draft pull request with the run's evidence, refused unless the source is what the run's validation
checked. The status view names it (`pull_request`) and the agent integration exposes the named action. A follow-up asking
for it is read by Requirements, which names the job `publish`; the turn ends with no Planner, Builder or review, and
the runner then runs that step (`tools/autocode_publish_turn.py`). The owner chose this over letting Requirements
push itself: no stage may push or open a pull request (`autocode_publish_guard`). Nothing merges automatically.

**"Verify a change" needs no plan, owner decision 2026-11-30.** `autocode verify` (`tools/autocode_change_check.py`)
checks a change the person already made, uncommitted or on a branch, with no Planner, Builder or approval: it runs
the project's tests on the base and on the change in scratch copies and reports what the change breaks, and a review by
another vendor's model follows. It is a check, not a task, like `autocode pr`: it writes nothing in the workspace but its
evidence under `.autocode/verify/`, never pushes, opens a pull request or merges, and asks the person nothing. Fixing what
it finds is an ordinary task through the path above (#3010). The owner chose this over a Review only run, which stops for
a plan approval, so that a first check of existing work takes seconds. Do not grow it into a task that edits code.

**Four run modes, and Review only, owner decision 2026-11-27.** The run modes are the Slow lane, the Fast lane,
Plan only and **Review only** (`--review-only`, `tools/autocode_review_only.py`), which reviews a pull request,
branch, patch or uncommitted change, or a proposal such as an issue or design document (owner request 2026-12-04),
and writes nothing but `review/findings.json`. It is the review job on the
path above, not the retired Code Reviewer: every stage reads its one rule, the runner saves the workspace before
the Builder and puts back any other file a Builder changes, and completion is refused while one stays changed.
The owner chose four modes over a bug-fix-only mode (the bug-fix job and its fail-then-pass proof are already
named by Requirements) and over picking the lane automatically (the person picks it, 2026-11-26): the job is
read from the request, the mode is the person's.

Stages that belong to one workflow rather than to the build pipeline (`check_design`,
`investigate_stuck`, `collect_design`, `write_acceptance_tests`) are listed in `tools/autocode_jobs.py`;
the runner and Autopilot consult that table, so a new one is added there, not in `autocode.py` or
`autopilot.py`.

**Job names replace the code names, owner decision 2026-11-10.** `astra`, `glm`, `terra` and `sol`
are renamed to the jobs they do. `tools/autocode_names.py` is the one table of old and new names:
the routes (`ROUTES`: `planner`, `task_planner`, `builder`, `tester`), the stages (`STAGES`) and the
flags (`--planner-*`, `--task-planner-*`, `--builder-*`, `--tester-*`). New code and docs use the job
names; do not add another naming scheme. The old names are kept only where a person or a saved file
may still write them, and each is read through that table:

- the old flag spellings (`--terra-model`), `--pin-model-role`, `--role-transport`, a provider
  config's `[roles]`, `.autocode/config.toml` and `stages.toml`;
- a run saved before the rename, which is read with the job names and continues
  (`autocode_saved_names`, owner request 2026-11-17: refusing it ended many chats with "This chat
  can't continue"); sealed plans and digest-filed evidence keep their old words and are read through
  `saved_names.rename`;
- schema file stems (`names.file_stem`) and legacy v1 artifacts;
- a fake provider copied out of `tools/` to run, which names the stages itself
  (`fake_codex.TASK_PLANNER_STAGES`, kept equal by `tests.test_names`).

Some identifiers (`astra_calls`, `glm_draft`, `apply_sol`) still carry the old names; the last
step of the rename renames them. The same letters are also parts of real model names
(`gpt-6-sol`, `gpt-5.6-terra`, `glm-5.3`), which never change.

Per-stage artifact file stems under `iterations/` use readable slugs from
`autocode_artifacts.FILE_SLUGS` (`terra-01.jsonl` is written as
`builder-01.jsonl`); a launch still refuses when a legacy code-name stem holds
artifacts.

## Testing

Run checks from the repository root, with the venv interpreter. **Default to
task-focused verification so issue fixes move quickly.** For a localized fix,
run a regression for the reported behavior and the tests for affected public
interfaces or direct consumers. Add the architecture check when changing
imports or module boundaries. A focused CLI regression may also supply the
fake-provider evidence for that path.

Choose a host that supports the check. macOS supports static, pure and mocked
checks, and supervised fake or live task-stage runs under portable supervision.
`--fake` removes model traffic, not the host's supervision requirements. Tests
that assert the Linux kernel session boundary require a supported Linux checkout
or existing Ubuntu CI evidence for the exact revision; macOS portable supervision
does not verify that boundary. A refused, skipped or unrun check stays unverified.
See [test host requirements](docs/testing.md#host-requirements-for-tests) for setup
and the distinction between macOS portable and Linux kernel-boundary evidence.

Do not make the complete changed-test gate, full unit suite or entire fake
catalog prerequisites for a localized fix. Broaden only when a failure or a
demonstrated affected consumer needs it, the change alters a shared contract
across the repository, or the user explicitly requests a repository-wide check.
Explain the concrete reason before starting a broad run. Use existing green CI
from the same runtime revision as evidence rather than duplicating its broad
checks locally.

Run each necessary check once against the final runtime change. Repeat it only
after a relevant behavior change, a failure or a change to its test. Documentation,
formatting and evidence updates do not require rerunning already passing
behavior checks. Once focused checks pass, proceed to the pull-request update;
do not add unrelated verification work or wait for unrelated CI jobs. Report
any pending CI checks accurately.

### Before you push

These are the breaks that keep reaching CI (#2168, #2169). Each check is cheap;
run the ones your change touches.

- **A new public CLI option or subcommand** needs its entry in `docs/cli.md`:
  a main-run option in an option table, a subcommand's options in its row under
  "Subcommand options". Run `tests.test_cli_documentation`.
- **A new status-view field** (anything `autocode_run_view.view` always returns,
  including a new key in a nested object such as `scope`) needs its declaration
  and `required` entry in `docs/schemas/status-view.schema.json` and its name in
  the field inventory in `tests/test_taskrun.py`. Run `tests.test_json_contract`
  and `tests.test_taskrun`, and search `tests/` for exact-dict assertions on the
  object you extended (`grep -rn '"spans_repositories"' tests/` style).
- **Lint and format cost seconds and fail whole CI rounds.** Run
  `.venv/bin/ruff check tools/ tests/ scenarios/` and
  `.venv/bin/ruff format --check tools/ tests/ scenarios/` before pushing. A pull
  request whose only failure is one unwrapped line has spent a full CI round on
  nothing.
- **A terminal-screen test** (`tests/terminal_screen.py`) must `wait_for` a
  predicate covering everything it then asserts. tmux shows blank and
  half-drawn frames between a key or resize and curses' redraw; waiting for one
  string and asserting another is a flake.
- **A test that runs `python3`, `pytest` or another tool by name** cannot rely on
  an activated venv. CI calls `.venv/bin/python` without activating it, so put
  `Path(sys.executable).parent` on the fixture's `PATH` or call `sys.executable`.
- **A module that skips or diverges on macOS is unverified locally.** Several gate
  tests require the Linux kernel session boundary; others resolve `/var` to
  `/private/var` there. Run affected checks on their required host or cite the
  existing Ubuntu CI evidence for the revision. macOS supports portable fake and
  live stage runs, but a skipped check or divergent path does not verify the
  behavior that check was meant to exercise.
- **A failure already on master** is fixed in its own small pull request, not
  folded into a feature branch. Two feature branches fixing the same master
  failure conflict with each other as soon as one merges.
- **A red test in your `--changed` run is not automatically yours.** Run that
  module against `origin/master` before touching it; if it fails there too it is
  pre-existing, and belongs in its own small pull request as above. Checking the
  base first turns a debugging detour into a report.
- **Merge or rebase on current `origin/master` before pushing**, and again when
  another pull request touching the same files merges. A pull request with
  merge conflicts gets no CI run at all. `tools/ci_test_selection.py` is a common
  conflict point: keep both sides' entries.
- When the change touches any of the above, run
  `$PY tools/run_suite.py --changed` once before pushing: it is the selection
  CI runs, and catching a contract break locally costs minutes, not a CI round.

The commands below are available checks, not a checklist to run for every fix.

```sh
PY=.venv/bin/python   # has psutil; the system python3 does not
$PY -m unittest tests.test_architecture                        # seconds
$PY tools/run_suite.py --changed                               # the tests for what you changed, in parallel
$PY scenarios/run.py run --fake                                # supported Linux; full catalog only when justified
$PY tools/run_suite.py --scenario-harness                      # provider-backed cases require supported Linux
$PY tools/run_suite.py --changed origin/master --all-fast      # what the required CI gate runs
$PY tools/run_suite.py                                         # every test, in parallel; what the nightly run takes
```

The fake catalog now includes real Go, `node:test` and Vitest execution and
pinned dependency setup. Allow three hours for the full catalog on a shared
host instead of the old 5.5-minute estimate for 63 scenarios. On a heavily
loaded host, use `--timeout-minutes 45` to expand the harness's per-scenario
wall bound; AutoCode's own budgets and every semantic oracle still apply.
Keep any failed attempts and report the exact commands and measured duration
with the qualification results.

`tools/run_suite.py` discovers `tests/test_*.py` minus the modules listed, with
reasons, in `tests/suite_exclusions.json`. Most of
the full suite's time is spent waiting on subprocesses and timeouts, not
computing, so it runs one test module per CPU at a time (`--jobs 1` for one
process). `--changed` picks the tests for the files changed since
`origin/master`: a changed test, the tests named after a changed `tools/`
module, and the tests that import it directly (the script's docstring has the
rules). It leaves out the slow end-to-end modules in `tests/suite_slow.json`
(over 10 s each in CI, about three quarters of the suite's time) unless the
module itself changed; `--include-slow` runs them too. Before committing a
change to `tools/`, pass the task-focused tests and fake-provider regression
that exercise the changed behavior. Use `--changed` when its broader selection
is justified by the actual impact; do not run every fake scenario by default.

CI runs at two depths (`tools/ci_depth.py`). **The gate**, which `ci-required`
waits on for a pull request, a merge-queue group and every push to master, runs
every fast test module plus the slow ones the change touches
(`--changed BASE --all-fast`, BASE the event's pinned base), split over eight
runners with `--shard`, and the scenarios the change selects. It finishes in
about twenty minutes, so a merge waits for it. **The nightly full run** (and a
manual dispatch) runs every module, slow ones included, and the whole scenario
catalog; a red night opens or updates the "Nightly full CI is red" issue
(`tools/ci_nightly_issue.py`), and a green one closes it. Fix what it reports
in its own small pull request. Merge only on a green `ci-required` for the
current head: a merge while it runs, or over a red one, is how master went red
for days in November 2026.
Explicit resource and CLI-consumer mappings in `tools/ci_test_selection.py`
cover dependencies the import selector cannot see; update those mappings when
adding a dynamically loaded resource or a public CLI consumer. Required mapped
consumers run even when listed as slow. `tools/ci_scope.py` selects relevant
browser, container, platform and packaging jobs, with a stable `ci-required`
check that rejects a failed or unexpectedly skipped selected job. PR checks use
fake providers; strict host admission and cleanup still apply. A break only a
slow module catches can therefore first show up in the nightly run: fix it
forward straight away. `tests/suite_durations.json` balances the shards; refresh
it with `tools/suite_durations.py LOG...` when they drift apart. Making a slow test fast (in-process instead of a CLI
subprocess, a copied Git fixture instead of `git init`, a fake clock instead
of a wait) and taking it off the slow list is progress. Run the full suite yourself only when you change something many
modules share.

Where a new test belongs:

- **Behavior a user would notice** (a run plans, builds, pauses, completes,
  refuses to complete): a scenario in `scenarios/`, or a CLI-level test that
  drives `autocode` through the task-run interface. These survive refactors.
- **Pure logic** (a function from inputs to outputs, such as the status view or
  requirement tracing): a small unit test beside that module's other tests.
- **Not** a test that asserts internal state-dict keys after a sequence of
  private calls. It breaks on every refactor without catching more bugs. When
  touching such a test, prefer rewriting it against the CLI or a public function.
- **Never** a test that re-runs another test, waits in real time, or asserts
  something that cannot fail. Fake the clock or the provider instead of waiting.

Tests live in `tests/`; do not start a second test directory. For new
end-to-end coverage add a catalog entry with an oracle, a reference solution
and a broken variant (see `scenarios/README.md`). Live-model runs are never part of a
routine test run; the test drivers that can launch one (`scenarios/run.py`,
`autocode arena run`, `tools/provider_conformance.py` and the other harnesses) refuse it without
`--i-authorize-live-model-spend`. To run scenarios live on Claude models from a Claude Code cloud session
(setup, batches, restarts, reading results), follow `examples/claude-provider/CLOUD-SESSION.md`.

## Fake-first verification and optional live runs

**Focused deterministic tests are the default PR evidence. A live-model run is
not a blanket requirement for opening a pull request or marking it ready.**
For localized fixes to startup, state transitions, routing, retries, receipts,
crash recovery or budgets, use a fake provider or fault injection through the
public interface. The regression must expose the reported defect and verify
the corrected behavior; a fake returning PASS alone proves nothing.

Use representative saved provider responses when parsing or model-answer
handling matters. Turn real-provider incidents into small deterministic
fixtures so future fixes do not need to spend tokens to reproduce them. Do not
require creating new replay infrastructure for an unrelated fix.

Live runs check real-provider integration and model behavior that fixtures
cannot establish. Run one only when the user explicitly requests it or a
concrete risk needs real-provider evidence, such as changed transport,
authentication, tool invocation or output protocol. Explain that risk and why
focused fakes or existing conformance evidence cannot cover it before starting.
Documentation, CI and test-only changes do not require live runs.

- **Keep it bounded and relevant.** Choose one scenario or task that reaches
  the changed behavior, with explicit time limits. A full catalog,
  repeated model variants or reliability sweep needs its own demonstrated
  reason or explicit user request. Reuse valid evidence from the same runtime
  change; do not repeat a passing run for documentation or formatting updates.
- **Testing runs without cost caps.** Use `--max-cost-usd 0` for direct AutoCode
  test runs and benchmarks, including authorized live verification. Scenario
  runs use their uncapped default. Cost-limit regression fixtures retain the
  limits they exercise. Record observed spend and any accounting gaps.
- **Keep the requested routing.** Preserve the user's provider and model
  choices for each role. A substitution for one role does not change others.
  For a provider-specific risk, exercise that provider rather than switching
  unrelated roles. See `docs/providers.md` and
  `scenarios/harness/profiles.py` for supported configurations.
- **Authorization.** A justified live check within this policy is authorized
  by this file; the agent passes `--i-authorize-live-model-spend` to a test
  driver without asking for approval on every run. The main `autocode` command
  has no such flag and refuses it as unrecognized: it has no live-spend gate of
  its own, so a direct live run needs only `--max-cost-usd 0` (above).
  This does not authorize unrelated paid sweeps.
- **Classify failures before retrying.** Separate introduced defects from
  quota, setup and model variance. Do not automatically launch a paid baseline
  run or try another provider. Use a baseline only when a concrete comparison
  is needed to decide whether the change caused the failure. Preserve failed
  attempts and report what was reached and what remains unverified.
- **Report the evidence.** The PR body names the focused checks and their
  results. If live models were used, include the command, provider, model for
  each reached role, verdict, duration, run-directory name and a stage, event
  or log line showing the changed code ran. Never paste credentials or whole
  logs. If live testing was unnecessary, state what deterministic evidence
  covers the changed behavior.

An unavailable live provider does not by itself force an otherwise verified PR
into draft. If the user specifically requires a live result and it remains
incomplete, report that limitation and keep any required readiness condition
explicit; do not claim fake tests establish real-provider compatibility.

## Taking an issue

Several agents (Claude Code and Codex sessions) work on this repository at once,
all as the same GitHub account, so an assignee cannot show who is working on
what. Two sessions fixing the same issue in parallel has happened repeatedly.
Mark the work instead:

- **Before starting**, check the issue. If it has the `in progress` label, or
  `gh pr list --state all --search <N>` shows a pull request for it, someone
  else has it: pick another issue or ask the user.
- **When you take it**, before your first change, add the `in progress` label
  and post one comment: who is working on it (the agent or session), the branch,
  and the next step.
- **Keep that comment current** when the plan changes: handed off, blocked,
  waiting on a live run, branch renamed.
- **When you stop**, remove the label and say why in a comment. When you open
  the pull request, the pull request tracks the work from then on. When you
  drop the work, it is free for someone else.

## Hygiene

- Do not commit run output, logs, `.patch` files or evidence bundles. Scenario
  results go to `.scenario-runs/` (ignored); AutoCode's own state goes to
  `.autocode/` (ignored).
- Write findings worth keeping as a short Markdown note in `docs/bugs/` or in
  the relevant doc, not as a new top-level report file. Cite a run by its
  `autocode bundle` manifest hash rather than pasting its logs.
- Other AutoCode runs, including self-builds, may be running from this
  checkout. Never edit or delete `.autocode/` contents you did not create.
