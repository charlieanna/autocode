# Changelog

All notable changes to AutoCode are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Each release lists the pull requests that changed user-visible behaviour.
PR template asks for an entry here; a change without one is incomplete.

## [Unreleased]

### Fixed

- **The dependency worker refuses a non-finite `--interval`.** Its `interval < 1` check let `nan`
  through (every comparison is false) and accepted `inf`, so `--watch` crashed or slept forever
  instead of rechecking for the producer's delivery; it now reads the shared positive-finite parser
  type, and intervals under one second are still refused.
- **Export redaction masks a multiline PEM private key whole.** The pattern added with the
  credential shapes below stopped at the first line end, so every base64 body line after the
  first left the run directory unmasked; complete and truncated keys (including encrypted
  headers, indented/JSON-escaped bodies, and space-collapsed summaries) now mask whole while
  preserving text and JSON between keys.
- **Negative `--context-soft-tokens` and `--rotate-after-input-tokens` are refused** like every other numeric
  limit, instead of being saved: a negative rotation threshold read as already reached on every check, so
  sessions rotated constantly, and a negative soft budget read as always over budget.
- **PR reviews carry discovered requirements through planning and evidence checks.** Each
  example keeps its measurements, separate claims get separate judgments and deferred work
  stays visible. Literal multiline checks retain their input on replay. The Tester gets
  feedback on unsupported captures while it can still rerun them.
- **The suite gate refuses a negative or non-finite `--module-timeout`** instead of silently
  dropping the per-module bound (`nan`, negative) or setting one no module could reach (`inf`);
  `0` remains the documented no-limit spelling.
- **Export redaction now masks env-style secret assignments and more credential shapes.** Text leaving
  a run directory (pull request bodies, bundles, exported reports) previously kept values such as
  `OPENAI_API_KEY=sk-proj-…`, `aws_secret_access_key = …`, a Basic-auth header, a password embedded
  in a URL, a JWT, and a PEM private key, because the shared redactor only knew a bare keyword
  assignment and a shorter list of token shapes than the provider-output redactor. The shared
  patterns now cover those shapes; ordinary prose and counts such as `input_tokens=12345678` stay
  readable.
- **`autocode verify` and `autocode simplify` refuse a non-positive `--timeout`** instead of accepting it
  and reporting an instant suite timeout. The shared parser type names the invalid input before any check runs.
- **`autocode arena ingest` refuses a non-positive `--oracle-timeout`** (as `arena run` already refused its
  deadlines) instead of reporting an instant oracle timeout and leaving a partial case directory that blocked
  retrying the same case. All three Arena deadlines share one positive parser type, refused before anything runs.
- **`autocode components` refuses a non-positive `--timeout` or `--max-advances`** before any component
  starts, through the same shared positive-integer parser type verify and simplify use.
- **`autocode wait` and `autocode events --follow` refuse a non-finite `--timeout`.** `nan` passed the old
  `<= 0` check and `inf` set a deadline that never arrives, so a bounded wait hung; both now read one shared
  positive-finite parser type, and omitting `--timeout` remains the unbounded spelling.
- **`autocode conversation --timeout` refuses a non-positive or non-finite value** instead of passing it to
  the task-run subprocess, where `inf` crashed with an `OverflowError` traceback and `nan` set no real deadline.
  The usage error names the invalid input before any run is touched, as `visual-capture --timeout` already did.

### Changed

- **9-stage spine with deterministic boundary-persisted skip checks (#4552).** Forward stage transitions now
  advance through one 9-stage spine (`tools/autocode_stage_gate.py`), recording `stage_skips` and queuing
  exact-token goal approval at the Stage 5 -> Stage 6 boundary before `state.json` is persisted so clients
  never observe an intermediate skipped `next_stage`. Preserves guarded combined/final-only routing and
  targeted Tester consultations, keeps direct Q&A and `--plan-only` terminal completion while recording
  remaining spine skips with accurate provenance, preserves joint-approval assignments (including carried
  milestones and validation-first tasks) across restarts, and drains entry skips in `autocode_build_loop`
  before worktree moves, checkout locks, and model route probes.

### Added

- **Human-readable run log.** Each run writes timestamped stage narration and bounded report summaries, verdicts, decisions and findings to `run.log`, without exposing commands or internal stage codes.
- **A combined-review run says which call did the validation (#4552, PR 1).** With `--review-routing combined`, the
  Builder's exit saves a `tester` skip in the run's `stage_skips` record as it hands the work to
  `review_checkpoint`, so `stage_decisions` lists the Tester as skipped after the Builder and before the
  checkpoint, naming `review_checkpoint` and the runner regression proof as what covers its job. The Tester job of
  the `pipeline` strip still reads `ran` once the checkpoint launched, and is never read or drawn skipped while
  the checkpoint is next. A real `tester` launch after a targeted consultation is shown as run over the skip, and
  the recorded skips merge per stage with the ones reconstructed for a run saved by an earlier version. Which stage
  runs next does not change.
- **First-Go and ignored-generated-source verification in `autocode verify` and the proof engine (#4514, #4516, #4519).** First-Go baseline qualification now accepts regular executable (`100755`) tracked files and tracked `vendor/` directories in the base inventory, keeps other-language dependency directories (`node_modules`, `.venv`, `venv`) out of `base_with_tests` when the base has no Go project, detects and measures nested Go modules (`svc/go.mod`, including `go test -coverprofile` under `cd <pkg> && ...` and absent `<pkg>/` directories on base), credits `not_run_on_base` tests only when collected diff coverage executes changed product lines (checking multi-test first-Go packages per test), drops base collection/no-project `[build failed]` placeholders from `already_failing`, and keeps changed tests that fail to load on both copies because of omitted gitignored generated files (`_version.py`) under `unverified` (naming the omitted files) rather than counting them as defects.
- **Stopped workflow jobs with a model route question (`needs.kind` `retry_job` with `needs.route`) are answered through `agent-step answer` and MCP `autocode_respond` (#4523).** When a workflow job such as the spec-first acceptance-test writer, Design Reviewer or stuck-stage Investigator pauses with `needs.route`, the summary now exposes `needs.job_retry_token` as `token` (`token_variable`: `AUTOCODE_JOB_RETRY_TOKEN`), `agent-step answer` accepts `--job-retry-token` (and `-` reads `AUTOCODE_JOB_RETRY_TOKEN`), and answering `route-ROLE` calls `TaskRun.assign_model` and retries the stopped job in the background under the rotated retry token while keeping unrouted `retry_job` stops person-owned.
- A run AutoCode ended itself resumes with `--resume-paused` once the AutoCode code or the project's files
  changed since the end: the stage that could not finish runs again with the plan and evidence kept, and the
  status view names that resume after an upgrade (#4328).
- **Stage re-entry guard refuses starting another AutoCode run or check from inside a stage (#4382).** Every stage process AutoCode launches across all backends (`claude`, `codex`, `opencode`, `kilocode`, `agy`, `gemini`, contained shells, native/Kilo role isolation, replay transport, and `autocode verify`'s model reviewer) carries `AUTOCODE_STAGE=1` in its environment, and starting or advancing a run or starting a new `autocode verify` check through the bare CLI (`autocode`, `resume`, `--run-dir`), `autocode agent-step` (`start`, `verify`) or MCP (`autocode_start`, `autocode_verify`) refuses deterministically with one shared plain message before touching disk or stdin, while read-only commands (`--status`, `status`, `explain`, `--dry-run`, `runs`, `report-check`, `verify --check ID`) and standalone `--migrate-only --run-dir RUN` remain allowed.

- **A started run's stage can move to another signed-in tool (#4445).** `stages list --run-dir` offered only
  the run's own tool's models and `--role-transport` was refused once a run started, so following the new default
  stage models in a Kilo run meant dropping 18 hours of work. On a run on the facade engine the list now offers
  each other installed tool's models as `TOOL:MODEL`, and `--stage-model STAGE TOOL:MODEL EFFORT` saves the binding
  a launch's `--role-transport` would, after the same sign-in, listing, billing and independence checks. A
  Codex-engine run keeps its own tool, and the list says so.
- **An agent sets AutoCode up and chooses its models (#4440, #4465, #4466).** `autocode setup --json` now
  returns `routes`: each stage's tool, model, level and why (`default`, `second_vendor` or `chosen`), read
  without a model call, and the text output lists each stage's model. The agent skill has a "Set up AutoCode
  and its models" section: read `setup --json`, keep the default stage models, give the person only the
  sign-in they need, and answer a stopped stage's `route-` question itself on a signed-in subscription. Setup
  also names the backend the runner takes (a signed-in Claude Code, then Codex, before OpenCode) instead of
  OpenCode first (#4440).
- **The skill says what an agent does with setup's `agents` list.** It reports a coding agent without
  AutoCode in one line and leaves adding it to `autocode setup` in the person's terminal; it never runs the
  listed command, edits an agent's config or imports AutoCode's modules to do what no step offers.
- **Unified `verify` and `simplify` suite: other-vendor routing, facts-only handoff, snapshot identity, test-ratcheted cleanup and structured continuation directives (#4505, #4504, #4522, #4379).**
  `autocode verify` now recognises Codex, Antigravity CLI and Gemini CLI environment markers beside Claude Code
  so another vendor reviews the change, takes `--files`, one-line `--goal` and `--test-cmd` (forwarded by
  `agent-step verify` and MCP `autocode_verify`), reports the working-tree `change` (`base`, `snapshot`,
  `files` with untracked status, `check_id`), separate `test_outcome` and `review_outcome` and `gaps` across
  every entry point, and reprints saved checks via `autocode verify --show CHECK_ID`. Added `autocode simplify`
  for one write-enabled cleanup pass by another vendor's model in a scratch copy under a test, scope, line and
  complexity ratchet (`--apply` writes verified simplifications with a temporary-index `undo` tree). Both
  commands emit `next` (`fix_and_reverify`, `reload_files`, `escalate_to_run` after two failed re-checks on the
  same base and `--files` scope, or `none`).
- **A repeated regression proof is reused (#4381).** A retried Tester on an unchanged candidate reuses the
  saved PASS proof on any runtime the base-suite cache trusts (a global interpreter, Go, npm), not only an
  isolated virtualenv, and on a feature whose new test cannot load on the original code; one rule,
  `verify.runtime_binding`, decides both. A changed test, command, environment or dependency still proves
  again, and each reuse is recorded as an efficiency observation.
- **Time per delivery (#4381).** The status view's `delivery_timing` reports seconds to the first question,
  plan, Builder and verified result, the person's waits (each plan and question shown until their answer,
  overlaps counted once) apart from active time, and stage, wait and runner time that add up to the elapsed
  total. `autocode usage report` groups it per cohort, with elapsed time per verified delivery counting every
  attempt, so a run that stops early never looks like a faster delivery ([delivery timing](docs/task-run.md#delivery-timing)).
- **GLM-5.4 routes and `glm54-agy` scenario profile.** Added `glm-5.4` declared reasoning variants (`low`, `high`, `max` in `autocode_route_fit.KNOWN_DECLARED`), `worker` tier in `model_catalogue.TIERS`, API-equivalent pricing for `zai-coding-plan/glm-5.4`, `zhipuai-coding-plan/glm-5.4`, and `kilo/z-ai/glm-5.4` in `autocode_prices.json`, and the `glm54-agy` cross-vendor scenario profile (`zai-coding-plan/glm-5.4` planning/building checked by Antigravity CLI `gemini-4-neon`).
- **Agent conformance check.** `tools/agent_conformance.py` runs Claude Code, Codex or Cursor headless
  against a scripted AutoCode (the real agent-step command line and MCP server, answering at once) and
  checks that the agent stops for the person's questions and plan, looks up repository facts, starts
  promptly and waits while a run works ([Agent conformance](docs/agent-conformance.md)).
- **Carry a task across agent conversations without losing decisions (#4378).** `autocode agent-step runs [--show active|needs|all]`
  and `autocode runs --json` rows now report each run's worktree `branch` and `approved_plan` (`{revision, approved_at}`),
  task-worktree launch records live under the owning project so reads from either folder see the same working run,
  MCP accepts listed worktree workspaces, re-sending an accepted plan approval returns `already_done` (exit 0, launching
  nothing), stale plan tokens and refusals at agent-taken stops or exhausted recoveries answer in plain words without
  raw CLI commands or tokens, and `tools/agent_conformance.py` adds nine cross-session conformance scenarios across
  five behaviors (`export-csv-decisions`, `revise-then-approve`, `find-earlier-task`, `lost-approval`, `what-is-blocking`)
  ([AutoCode inside your coding agent](docs/agent-step.md), [Agent conformance](docs/agent-conformance.md)).
- **`autocode setup` offers to add AutoCode to Claude Code, Codex and Cursor (#4299).** In a terminal it lists
  the coding agents it finds and asks once before adding AutoCode's skill (`~/.claude/skills/autocode`,
  `~/.agents/skills/autocode`) and MCP server (`claude mcp add --scope user`, `codex mcp add`,
  `~/.cursor/mcp.json`), so you can ask for AutoCode by name in the agent you already use. `--json` reports
  the changes as `agents` and makes none; `autocode doctor` shows an `agents` line
  ([what it adds](docs/agent-step.md#add-autocode-to-your-agents-with-setup)). The README now starts there.
- **Outer-agent investigation context handoff (`--agent-context`, `agent-step --context`, MCP `context`).** When a coding session in Antigravity, Cursor, Claude Code or Codex analyzes a bug or inspects code before handing off to AutoCode, it can pass observed reproductions, stack traces, `path:line` notes and root-cause hypotheses in `context` alongside the person's own request in `brief` ([agent step](docs/agent-step.md)). Planning stages receive the findings as advisory `outer_agent_context` to avoid rediscovery while keeping human requirement obligations uncontaminated by unconfirmed model hypotheses.
- **`autocode usage stats`: what AutoCode's checks caught.** Across your live runs it counts the
  problems the Tester, Completion Reviewer and runner checks found and the Builder fixed, plans and
  Builder work sent back, regression proofs that refused a change, and answers that cited checks
  that never ran ([What the checks caught](docs/cost-reporting.md#what-the-checks-caught)).
- **Arena retained spend, cohort delivery accounting and `autocode arena reconcile` / `paired` (#4381).**
  `autocode arena run` retains the latest public status view's `spend` (`reported_usd`, `estimated_usd`,
  `unlabelled_usd`, `complete`), `run_counts` and `delivery_timing` on the running row and re-reads the
  status view after an error or timeout; `autocode arena reconcile ATTEMPT` idempotently records an
  interrupted attempt's public status beside its `RUNNING` row without double-counting; `arena scorecard`
  counts every attempt, lists stop reasons, splits reported/estimated/unlabelled/unknown spend, and
  computes cost and wall time per verified delivery over all attempts (undefined at zero deliveries,
  labelled a lower bound when any spend is missing or partial, with human wait and active time from
  `delivery_timing`); `autocode arena paired` reports baseline and candidate cohorts side by side with `n`
  per arm and flags configuration mismatches (`Not comparable: ...`); and
  `examples/claude-provider/real_repo_sweep.py` reads retained spend from the Arena row ([Arena](docs/arena.md)).

### Changed

- **Two-round planning cap, Round-2 Fable 5.2 escalation and GPT-6.2 Astra Plan Reviewer (owner decision 2026-12-03).**
  On a Claude Code run checked by a second vendor, a blocked first review now moves `revise_plan` onto Claude Fable 5.2
  at `medium` (`autocode_planner_escalation.CHALLENGE = 1`), `codex.toml` runs the Plan Reviewer on `gpt-6.2-astra` at
  `high` while keeping the Tester and Completion Reviewer on `gpt-6.2-sol`, adaptive planning keeps the two-call review
  cap on large plans (`LARGE_PLAN_REVIEW_LIMIT = 2`), `finalize_plan` is diff-locked against inventing new hypotheticals
  on untouched parts, and reviewer `plan_defect` restarts cap at one round (`MAX_DEFECT_ROUNDS = 1`)
  ([live comparison](docs/bugs/2026-12-03-planning-loop-models.md)).
- **The Builder's cleanup pass runs and is recorded (#4477).** The runner reads each Builder attempt's own
  events: an attempt that edited files and ran no `git diff` after its last edit goes back to the Builder once
  per task, its work kept, with a note asking for the pass. Each pass is recorded under `builder_diff_reviews`.
  New runs only; nothing is refused.
- **Simplification moves upstream of the completion review (owner decision 2026-12-03).** The Planner,
  Plan Reviewer and Builder read one simplicity rule (fewest files, no single-use helpers, no unrequested
  shims, fallbacks, wrappers, flags or speculative error handling); the planning stages name tempting
  abstractions in `scope_exclusions`, and the Builder strips its own diff and reruns its checks before the
  Tester. The Completion Reviewer stays read-only and sends work back for size only on unused or
  unreachable added code, a new file, flag or abstraction outside the plan, or a helper that duplicates an
  existing utility; a view that code could be simpler is never blocking.
- **New default models for each stage (owner decision 2026-12-02).** With nothing chosen, Requirements runs Opus 5.5
  at medium, the Planner, Resolver and per-task Planner Opus 5.5 at high, and the Builder Sonnet 5.5 at medium. The
  Plan Reviewer (high), Tester (medium) and Completion Reviewer (high) run GPT-6.2 Sol on a signed-in Codex, else
  Gemini 4 Neon on a signed-in Antigravity CLI; on Claude Code alone Fable 5.2 reviews the plan and Opus tests and
  completes. A signed-in Claude Code, then Codex, now runs a new task ahead of an installed OpenCode, and the bundled
  Codex config reads Codex's own model catalog instead of a fixed list, so GPT-6.2 Sol is accepted
  ([default models](docs/models.md), [default provider](docs/providers.md#default-provider)).

- **Questions the repository answers.** The skill and the MCP instructions tell the agent to look up a fact
  the repository shows (such as the test command), show it beside AutoCode's question and pass it on only
  when you agree.

- **The discussion before you hand a task to AutoCode reaches Requirements as it happened.** `agent-step start
  --conversation FILE` and the MCP `conversation` field carry your messages about the task word for word, so
  "start AutoCode and finish it" after a long chat loses nothing to the agent's summary; Requirements takes
  what you decided and asks about the rest. This replaces the agent compiling the decisions into the brief.
  Asking the agent to finish settles AutoCode's questions with their recommended answers (it tells you which)
  and stops at the plan: being away, or asking to finish, approves no plan you have not read. The agent also
  does not change a run's worktree or branch by hand. It uses AutoCode, for a run or a check, only when you
  name it, and does not suggest it for a task you did not hand to it.

- **A question asked through a coding agent now comes back with its answer.** When you ask AutoCode a
  question through `autocode agent-step` or `autocode mcp` ("why does this test fail? don't change
  anything"), Requirements answers it and nothing is changed. The evidence report those clients read now
  carries that answer under "Answer" in its Workflow result; before, it said only "Outcome: answered", so
  the agent had nothing to show you. The skill and MCP instructions say to give you the answer in full.

- **Smaller Completion Reviewer prompts.** The runner's bookkeeping for each replayed check (loaded
  modules, the supervising process tree, scheduling detail) and the protected-test file inventories now
  sit in the run's hash-pinned context artifact instead of inline. Every verdict, exit code, test result
  and output stays inline. In paired live runs the Completion Reviewer's first request was 10% smaller and each review cost 13% less.
- **Streamlined Requirements handoff from Cursor, Claude Code, Codex and other coding agents** ([agent step](docs/agent-step.md)): runs started through `autocode agent-step` or `autocode mcp` still run Requirements and keep spec-first protected acceptance tests, stopping at `answer` whenever Requirements finds open questions, unconfirmed assumptions, approach choices or cross-repository scope, and now advance straight into planning (`approve_plan`) without a redundant understanding-confirmation stop when nothing is left open. The skill and MCP instructions also compile decisions and constraints already settled in earlier chat turns into `start`'s brief so Requirements does not re-ask them, let you discuss repository tradeoffs freely at stops before answering, and expand `proposed_default` when you explicitly ask to use recommended defaults. `agent-step evidence` and `autocode_evidence` also accept recorded evidence reports for unified-pipeline review, design and discuss runs (`run.workflow`) on large repositories.

### Fixed

- **A planned check that already fails on the base revision no longer ends the run (#4599).** A plan's check command behind a literal `NAME=value` prefix without `env` (as plans write them, e.g. `AWS_X=1 go test ...`) was not recognized as a test runner by the Go, Python or Node parsers, so the clean replay ran it raw and compared whole outputs, which can never repeat: it reported a pre-existing failure as the change's ("its output differs"), the Builder could not fix it, and the Resolver stopped the run for good. The three parsers now share one literal-prefix rule (`autocode_shell_syntax.literal_prefix`); `npm_test` refuses an env-prefixed script in both forms instead of rewriting its reporter before the runtime. And when both the candidate's and the base's runs name every test outcome, `autocode_base_attribution.judge` compares the failing test names, the answer the regression proof already reads: the same tests failing on the base are the base's however the message is worded, and a test failing only on the change is still the change's, named in the rejection. The check replay now attempts that comparison for a planned runner check, as it already did for plain commands.
- **Go test commands AutoCode derives run tests behind a `//go:build` tag (#4597).** A targeted Go command was `go test <packages>` with only the suite's environment prefix, so a test file starting with `//go:build integration` was never compiled: a live run's guard on an unchanged DynamoDB integration test was reported as not passing on today's code although the Tester's tagged run passed it, and the run paused three times. `Framework.targeted` now keeps the suite command's `-tags` and adds the project tags each given test file's `//go:build` line requires (negated tags, release tags and the platform tags the go command sets itself are left out), so the guard check, the acceptance run and the regression proof all compile the file.
- **Follow-up same-source independent validations retain accepted `changed_code_decisions` (#4589).** When an independent review (`tester` or `review_checkpoint`) accepted `changed_code_exceptions` on a candidate and assigned a follow-up `kind=validate` review on the same `source_revision` and `proof_context`, `route()` marked those lines `"accepted_exception"` so the follow-up review's schema offered `maxItems: 0`, and `accept()` dropped the earlier review's decisions, causing completion's check against the unreviewed disk proof receipt to stop at `PAUSED_COMPLETION_GATE`. `accept()` now carries forward still-pinned, accepted `changed_code_decisions` (and their verified `evidence_hashes`) from earlier applied independent validations of the exact same `source_revision` and `proof_context`.
- **The Python source-resolution observer no longer resolves project modules to its own `.source-runtime` copy (#4587).** Launching `autocode_source_probe.py` by script path from `<evidence_dir>/<label>.source-runtime` prepended that directory at `sys.path[0]` and left `PROBE_FILES` (`autocode_python_tests` and its helpers) in `sys.modules`, causing `importlib.util.find_spec` to attribute project or self-build imports of those module names to `.source-runtime` inside the live workspace. `_python` now drops the probe script's startup `sys.path[0]` entry and probe-loaded `sys.modules` entries before simulating the target runner.
- **Outer `AUTOCODE_CALLER` and controller tokens no longer leak into stage, proof, replay or `capture` subprocesses (#4571).** Starting or advancing a run through `autocode agent-step` or `autocode unattended` sets `AUTOCODE_CALLER` in the controller's environment, and action dispatches pass `AUTOCODE_*_TOKEN` placeholders there; child stages, proof/`check-replay` commands and `autocode capture` inherited `AUTOCODE_CALLER`, causing nested AutoCode CLI tests inside a run to skip the interactive Requirements confirmation stop. `AUTOCODE_CALLER` is now withheld alongside runner-only and controller-token variables in `autocode_agent_env` and stripped through `autocode_control_tokens.without_caller_env` in `autocode capture`, base-example and visual-check subprocesses while remaining readable to the outer controller on startup and to commands that explicitly set `AUTOCODE_CALLER` inline.
- **A plan revised after delivery keeps its committed delivery (#4563).** A live run revised only its verification commands (to run its suite under `TZ=UTC`) after its atomic commit; the saved delivery receipt named the old plan hash, nothing reconciled it, and every resume paused at the completion gate with "The Git delivery plan changed; reconcile the saved receipt". When the revision keeps the delivery spec and HEAD is still exactly the delivered, tested commit, the receipt is now bound to the new plan (`rebound_from` records the old hash) and fresh validation follows; a changed delivery spec or source is still refused.
- **A change set's consumer can be proven against its completed linked producer (#4561).** A consumer whose plan points at its producer's unreleased checkout (a Go `replace`) loads source outside its proof copy, and the source binding held that as an escape: a live two-repository run with passing code waited on a question about runner internals, and the set's joint check never ran. The proof now admits source from a linked peer whose run is `TASK_COMPLETE` and whose checkout still matches the source revision its own checks passed on, and records it in the binding (`autocode_linked_inputs`). Any other outside source, and any test or root there, is still held.
- **A linked run's stages are told about the other runs of its change set (#4561).** Nothing told a linked run's stages about its peers: a live consumer run asked the person which producer version would supply the new code, then whether to wait for it, while the linked producer run was building it. Every stage of a manual change set's run now receives `changeset_member`: what each peer owns, its checkout, and whether it is complete and unchanged since its own checks, with the rule that it plans only its own part and does not ask about a peer's.
- **A brief literal with adjacent capitalized words no longer hangs the runner.** Quoting SQL such as
  `CREATE INDEX IF NOT EXISTS charges_event_id ON charges (event_id)` made its five capitalized words adjacent
  placeholders, and checking that the plan's criteria kept the literal tried every way to split their words among
  them: a design review held the runner at 100% CPU after the Plan Reviewer for over ten minutes. Every placeholder
  but the last in such a run now takes one word, so the same strings match in milliseconds.
- **Bounded text-edit repair offers preserve original schema provenance across report retry, stall recovery, and planning witnesses.** `autocode_repair_provenance` previously accepted only `format: "json"` (`edits`) `.repair-edits.schema.json` offers pinned to `output`, rejecting `format: "text"` (`text_edits`) offers pinned to raw `response_text` or prior rejected repairs and dropping `--retry-report` from `needs` after a failed format correction (#4462 follow-up).
- **The source-resolution observer covers a large project whole (#4560).** `autocode_source_probe` stopped reading a project's sources at 1,000 files or 8 MiB (Go, Node) and gave up on more than 1,000 test files (Node, Python), recording the rest as a blind spot. A proof was not held for it, but the check it skipped is the one that catches a test naming the live workspace: in a Go module past 8 MB such a test was accepted. Every file the command loads is now read, the probe's time limit bounds the cost, and its capture may hold one row per observed file (64 MiB). The file bound had also been hiding a cycle: a Python test that edits `sys.path` and is imported back through itself (a namespace parent, a helper importing it) was observed again with its insert repeated each time, so its context never matched; it is now keyed on the `sys.path` it resolves with, and the Node observer reads its request from standard input rather than one command-line argument.
- **`unittest` per-test parser keeps tests whose stdout prints `===` or `---` banners (#4510).** `autocode_python_tests.unittest_results` cleared the active test header on any line starting with `=====` or `-----`, dropping tests that printed table/scorecard banners under `-v` without `-b` and leaving `complete: False` despite a clean `Ran N tests ... OK` summary. Separator lines now close an open test header only at `unittest`'s own 70-character `FAIL:`/`ERROR:` detail blocks and `Ran N tests` summary footers.
- **Task-worktree scratch mirrors live outside the parent checkout so ancestor-walking tools succeed under containment (#4572).** `autocode_scratch_location.external_root` previously mirrored `<project>/.autocode/worktrees/<name>` to `<project>/.autocode/worktrees.autocode-scratch/<name>`, leaving `<project>/` as an ancestor so ancestor-walking tools (`ruff`, `ripgrep`, `fd`, `eslint`, `prettier`, `pytest`, `go`, `node`) walked into `<project>/` and failed with `Operation not permitted` under Seatbelt/bubblewrap read boundaries or read the parent checkout's configuration when uncontained. Store-kept workspaces now mirror to `<outer.parent>/<outer.name>.autocode-scratch/.autocode/<kind>/<name>` when `<outer.parent>` is writable (falling back to `<store>/<kind>.autocode-scratch/<name>` under non-writable roots such as `/Users` or `/home`), keeping `source_base` and `prune_empty` reversible without touching disk.
- **Outer-session context (`--context-file`, `--agent-context`) now reaches the Builder, Tester and Completion Reviewer (#4433).** Previously `autocode_agent_context.for_stage` delivered `outer_agent_context` only to planning stages, so execution stages could not read quoted review feedback, reproductions or `path:line` notes that an approved plan cited from `--context-file`. Execution stages (`builder`, `plan_task`, `tester`, `review_checkpoint`, `review_completion`, and the Resolver through the Completion Reviewer handoff) now receive `outer_agent_context` with an explicit execution rule that the approved plan, the person's task and saved answers win over it, while `write_acceptance_tests` and `investigate_stuck` stay excluded.
- A plain approval of the Requirements review ("approved", "yes, go ahead") starts planning, as `plan` does;
  before, any other words ran Requirements again and asked the same review (#4301).
- When a coding agent edits the folder while Requirements, the Planner or the Plan Reviewer reads it, the stage
  runs again on the current folder by itself (at most three times per stage) instead of pausing
  `PAUSED_STALE_VALIDATION` for `--abandon-stage` and `--resume-paused` (#4300).
- A plan guard whose existing test skips on this host (a Linux-only test on a Mac) goes back to the Planner
  before approval, instead of failing at the regression proof after the build (#4459).
- **Approved checks can declare baseline and candidate exit expectations (#4559).** Replay runs baseline checks against the original code with the current regression test overlay when available, records the actual exit and pins the receipt. The candidate has its own expectation. An exit on one revision cannot satisfy a check on the other.
- **Bare requirement IDs in `First task` and `next_task` expand to their requirement sentences (#4507).** When the Planner or a task-assigning review writes bare requirement IDs (`R1` ... `R28`) into `initial_task.requirements` or `next_task.requirements`, AutoCode now deterministically expands each known ID to its requirement text from the run's gathered requirements record in zero model calls, while refusing unknown bare IDs in both `autocode report-check` and task validation.
- **Contained stages no longer hang or leak `tmux` daemons on `tools/run_suite.py --changed`, and nested macOS Seatbelt tests skip cleanly (#4573).** `tools/run_suite.py` and `TerminalChatTests` now strip outer stage and caller markers (`AUTOCODE_STAGE`, `AUTOCODE_CALLER`, `AUTOCODE_CAPTURE_CONTEXT`, `AUTOCODE_VERIFICATION_COPY`, `AUTOCODE_TOOL_CONTAINMENT*`, `AUTOCODE_OUTPUT_*`) from test workers and terminate detached child process groups on `--module-timeout` or `SIGTERM`; `tests/terminal_screen.py` probes private `tmux` socket creation under short `/tmp` paths, fails `wait_for` promptly once the foreground program exits instead of waiting 180-300s, and binds `hold.py` to an `flock` owner lease so `SIGTERM` or `SIGKILL` of the test runner tears down `tmux` and its pane child without leaving orphans; and `autocode_tool_containment.sandbox_problem()`, `autocode_agent_sandbox.problem()`, `autocode_read_boundary`, and macOS Seatbelt test suites probe nested `sandbox-exec` availability so tests skip cleanly inside an outer Seatbelt sandbox while continuing to run unskipped outside it.
- **A durable run whose worker was lost can now be reconciled (#4380).** After the worker stopped
  mid-stage, the status view offered `--reconcile-only`, but taken through `worker launch` the action was
  refused ("--reconcile-only requires a saved run and cannot combine with other actions or settings")
  because the durable envelope adds its own `--worker-receipt`, so the run could not continue. Once
  reconciled, the interrupted read-only attempt (a Tester or review) was still not accepted as stopped,
  because the service manager ends the keeper with the rest of the unit before it can record the stop, and
  the chat ended in "AutoCode cannot continue this chat" (#4394). The unit's absence is now that proof,
  as a host restart already was, and the run continues with a fresh attempt.
- **Multi-role model-access quota stops switch covered roles to the next signed-in tool without pausing, and held recovery bindings survive runner route switches and tool updates (#4485).** `autocode_quota_route._preflight_roles` now maps `next_stage` to its launching role (or keeps every routable role the probe covered when none launches next), `autocode_route_recovery._recover_probe` and `autocode_build_loop.check_models` move covered roles (including materialized derived roles moved through their parent's assignment) onto the next independent signed-in tool and re-run preflight, and `autocode_quota_route._undo_transport` and `autocode_resolver_recovery._holds` preserve explicit `provider: null` keys and recorded `#4473` version-only `tool_updates` so automatic runner route switches and tool self-updates no longer pause `PAUSED_STALE_HANDOFF` (`stale_checks: ["settings"]`).

- **A Tester’s tool caveat no longer pauses a passing run (#4557).** New Tester reports record verification status in `criterion_results` and caveats separately in `notes`, which may mention any criterion without changing its status. Completion, milestone and human-review gates share the normalized criterion status. Saved reports retain their original format, and a refusal names the missing evidence, failed check or blocking finding.
- **Protected-test replay excuses superseded and base-failing original tests in one partition (#4509).** When an original-suite replay failed on both plan-approved `supersedes` tests and pre-existing base failures, the two separate all-or-nothing branches both returned `None` and reported `FAIL`. `autocode_protected_oracles` now partitions the original half's failures once across both `replay()` and `ready()`, requiring every original failure to be either an edited superseded test that does not fail in the candidate or an authenticated base-failing test that still fails identically in the candidate, with no extra failures or lost unsuperseded base passes.
- **`agent-step revise` and MCP `revise_plan` work at pauses that offer `--feedback` to revise the plan (#4496).** `autocode_chat_view` now offers `chat.input` (`--feedback`) uniformly across all admitted `PLAN_FEEDBACK_PAUSES` (`PAUSED_ACCEPTANCE_TESTS`, `PAUSED_DESIGN_CONFLICT`, `PAUSED_PLANNING_STALLED`, `PAUSED_PLANNING_BUDGET`, and repairable `PAUSED_COMPONENT_PLAN`), and `autocode_agent_step` reads that one view offer alongside `approve_plan` so `agent-step revise` and `autocode_respond(action="revise_plan")` revise the plan and advance to a new approval instead of forcing raw CLI fallback, while continuing to refuse open-question (`answer`), plain `continue`, and non-feedback operational stops.
- **Multi-revision planning and multi-probe execution report-repair handoffs compact duplicate read-only grounding below the 256 KiB bound (#4574).** `autocode_report_repair_context` now trims `finalize_plan` `requirements_handoff` to its authoritative requirement, conflict, open-question and ignored-requirement fields (matching `compact_final_packet`), deduplicates repeated subtrees across `planning_exchange` (and oversized `protected_contract` copies) via lossless 1-hop `#/...` JSON pointers against `protected_contract` and `rejected_report.content`, and compacts repeated multi-line or long probe commands in large `original_executed_checks` transcripts (> 32 KiB) via `command_ref` and line/token `command_delta` slices while keeping the rejected report, validation error, citations, hashes and `REPAIR_HANDOFF_BYTES` safety ceiling unchanged.
- **Report syntax normalization, Tester rejection triage, `guard:` preservation, and regression baseline bounds (#4462, #4448, #4458, #4457).**
  - **Single unclosed delimiter recovery and capture-receipt diagnostics (#4462):** `report_syntax.unclosed_delimiter` recovers a single unclosed `}` or `]` in zero model calls when object-key ownership under the stage schema leaves one valid placement, `format_correction` includes exact `line`/`column`/`position` and a snippet around `JSONDecodeError`, unwrapped `format_correction` outputs stay eligible for `text_edits`, unchanged repairs re-target the original report without duplicating it, and non-JSON/unreadable `checks[].evidence_ref` paths route zero-command attempts to a tool-capable retry or name the check index clearly.
  - **Rejected Tester reports stay on the Tester/repair path (#4448):** `repair_triage.classify_rejection` sends only verified `PlannedCheckFailure`s to the Builder, routes `ExecutionEvidenceRequired` on `tester`/`review_checkpoint` to a Tester rerun, keeps redundant failed checks alongside passing check evidence in bounded report repair, and brings `autocode report-check` into parity on `"verdict": "PASS"`, hydrated capture receipts, nonzero checks, and `.autocode/` check commands.
  - **Approved `guard:` tests stay untouched (#4458):** `autocode_guard_tests` verifies in both `acceptance_tests` and `protected_oracles.replay` that original unsuperseded `guard:` functions/methods are neither modified nor deleted when adding new focused tests or helpers.
  - **Worktree editable baseline reuse and proportional focused-tier timeouts (#4457):** `verify.execution_identity` recognizes `dependencies_from` editable installs so worktree runs reuse baselines, `early_baseline.get_or_join` shares settled whole-suite timeouts with `proof-01`, and `regression` measures the narrowest focused tier first to cap broader focused-tier timeouts proportionally.
- **Identical regression proofs and baselines reuse across route changes, explain non-reuse in `autocode events`, and count repeats in `efficiency.repeats` (#4512).** `verify.execution_identity` now treats every root in `dependency_roots` (including a Git linked worktree's main checkout) as an owned editable root, focused-suite baseline fallback reuses an intact cached `focus` baseline without re-running `narrowest` over it, refused reuse of a saved proof, mutation study, or cached baseline appends a structured `verification_reuse_refused` event naming the exact gate condition, and repeated identical regression proofs (`same source_revision` and `proof_context`) are counted in `efficiency.repeats` for both new and saved runs.
- **Out-of-scope Builder edits propose a revised plan, missing test prerequisites name unrun checks, and subfolder Maven/Gradle/JUnit modules verify end-to-end (#4377).** Qualifying serial `PAUSED_ASSIGNMENT_SCOPE` refusals now restore the unapproved edit and install an `assignment_scope_correction` draft naming the claimed paths in `affected_paths` for Plan Reviewer and exact-token approval instead of stopping for manual scope repair; `autocode_missing_prerequisite` identifies uninstalled `npx`, Node, shell exit-127, and Python tools/packages while skipping npm debug-log trailers, publishing `view.missing_prerequisites` and naming due checks and criteria that could not run across `acceptance_tests`, `protected_oracles`, `check_replay`, `verify_judgment`, and `command_guards`; and `autocode_project_kinds`, `autocode_named_reporters`, `autocode_plan_test_suite`, `autocode_verify_judgment`, and `autocode_run_view` discover single-subfolder Maven/Gradle modules, accept named `JUNIT_RUNNERS`/`cargo`/`minitest` criteria below the repo root, judge parsed JUnit XML fail-to-pass outcomes (including new-symbol base compile failures), and expose `framework.directory` in `view.evidence.regression_proof`.
- **Backend selection agrees across `setup`, `connections`, `stages`, and new runs (#4440).** `autocode setup`, `autocode connections`, and `autocode stages` now share `autocode_connected_engine.new_runs`, checking `.autocode/config.toml` across all six engines (`claude`, `codex`, `opencode`, `kilocode`, `agy`, `gemini`), `AUTOCODE_PROVIDER` / `default_provider` when connected, and subscription-first ordering (`claude`, `codex`, then `opencode`, `kilocode`, `agy`, `gemini`) from one probed table without probing twice.
- **Automatic second-vendor checking routes record `second_vendor` origin (#4472).** Roles moved automatically by `autocode_second_vendor` now record `route_origins[role] = "second_vendor"` (`second-vendor check`) instead of `"user_explicit"`, populate `declared_variants` for effort fitting on fresh runs, and remain eligible for automatic quota/budget route failover instead of appearing person-pinned.
- **Provider metadata reads retry once on load timeouts, and pre-session startup kills do not exhaust stall budgets (#4430).** Built-in `claude`, `agy`, `gemini`, and `opencode` version, login, and model-roster checks now use `env_prep.preflight_listing` (retrying a `TimeoutExpired` once at twice the bound). Stages and workflow jobs (including the Investigator) stopped at the 90s `FIRST_EVENT_SECONDS` startup limit before emitting any session event or changing files are forgiven once without counting toward `PAUSED_REPEATED_FAILURE` or `no_progress_batches`, and workflow jobs classify that stop as `startup_timeout` so they automatically retry once without the startup limit.
- **Transient stale model catalogs re-read fresh instead of stopping for an hour, and `second_vendor` reflects reroutes (#4469).** When a model roster check (`codex`, `kilocode`, `opencode`, `agy`, `gemini`) omits a configured model, `check_models` re-reads once with `fresh=True` and evicts shrunken listings via `env_prep.forget` instead of keeping them in `.autocode/preflight-reuse` for an hour; confirmed unavailable-model failures on started runs pause as `PAUSED_TRANSPORT_UNVERIFIED` rather than `PAUSED_INVALID_OUTPUT`, and `second_vendor` in the status view omits roles rerouted to another tool.
- **Contradictory run-place flags are refused up front (#4456).** `--in-place` combined with `--build-in-worktree` or `--worktree-branch` is now rejected by the CLI parser instead of silently letting the last flag win, while idempotent duplicates (`--in-place --in-place`) and `agent-step start ... -- --worktree-branch BRANCH` (keeping the default `--build-in-worktree`) work cleanly across `TaskRun`, `agent-step`, and `autocode chat`.
- **Externally killed `agent-step` background runs settle automatically even when the kill lands in a capture helper (#4426).** `autocode_run_view` now checks `agent_background.lost` (across both in-place and moved worktree runs) and external `SIGTERM`/`SIGHUP` `PAUSED_INTERRUPTED` stops so `interrupted_run.settle` and `pause_category` mark the plain `--resume-paused` recovery as AutoCode's `continue` rather than handing a `PAUSED_INVALID_OUTPUT` confirmation prompt to the person.
- **`PAUSED_TIME_LIMIT` classifies as an adjustable limit instead of a terminal step timeout, and `agent-step resume` / MCP `autocode_respond` support token-bound active-time extensions (#4575).** `autocode_operational_disposition` now classifies `PAUSED_TIME_LIMIT` and `PAUSED_ITERATION_LIMIT` alongside `PAUSED_COST_LIMIT` and `PAUSED_MILESTONE_BUDGET` as adjustable `limit` pauses across `runner_default`, `resolver_delegated`, and legacy saved `blocked` receipts without blaming `next_stage` for timing out, `autocode_stop_explanations` and `autocode_run_view` surface the active-time raise action and explanation when published under `WAITING_FOR_USER`, `agent-step status` projects `recovery.token` under `AUTOCODE_EXPECTED_RECOVERY_TOKEN`, and `TaskRun.resume_paused` (`TaskRun.resume`), `autocode agent-step resume`, and MCP `autocode_respond` (`action="resume"`) support `--max-seconds` / `--max-milestone-seconds` with `--expected-recovery-token` as well as resumable `PAUSED_INTERVENTION` and `PAUSED_INVALID_OUTPUT` stops.
- **Regression proofs excuse and record authenticated pre-existing base failures across explicit commands, feature imports, and cross-runner Python test IDs (#4518).** `_pre_existing` and `judge_regression` now reuse pristine `base_suite` failure evidence and target existing base test files on explicit regression commands (matching dotted Python IDs across `pytest` `::` and `unittest` `.`), allow `seam_names` / first-suite feature proofs when candidate failures are solely pre-existing on base, surface `pre_existing_failures` with stage guidance so unrelated base failures are not routed to the Builder on the feature branch, and keep the caller's path spelling across symlinks in `autocode_change_check._toplevel`.
- **Unestablished source proofs clear unattributed failures (#4439).** When `verify()` finds the source revision is not established (`UNVERIFIED`), `verify()` and `autocode_verify_result.assemble()` now persist the cleared failure list on `run.fail` and filter `named_failures` to surviving failures, so an unattributed run never returns earlier test-removal or regression failure rows.
- **Unstarted or aborted regression and suite checks report `UNVERIFIED` instead of false failures (#4436).** `judge_regression` and `judge_suite` now classify incomplete command receipts, runner-not-started exits, timeouts, and mid-run session aborts through `autocode_check_outcome`, recording unproven outcomes under `unverified` while still failing any named test failures captured before an abort.
- **Clean replay and subfolder packages run `autocode_ready_capture_batch.py` inside the active tree (#4454).** Non-native clean check replay rebinds encoded `.autocode/evidence` batch output directories to the scratch checkout via `autocode_capture_batch_plan.rebind_for_tree`, and `autocode_capture_command` accepts the nearest enclosing project `.autocode/evidence` directory from monorepo subfolders while keeping nested-checkout isolation and outside-`.autocode` refusals intact.
- **`proof:current` is accepted across all Tester and checkpoint report evidence fields (#4461).** `autocode_check_refs`, `autopilot`, `autocode_report_source`, `autocode_rework_policy`, `autocode_resolver_recovery`, and `autocode report-check` now resolve and verify `proof:current` against the current source's runner regression proof across `criterion_results`, `milestone_results`, `end_to_end_result`, and `technical_result` (matching `changed_code_exceptions`), hashing the bound `verification.json` and refusing `proof:current` when no current proof exists.
- **Approved `node --test` plans and `node:test` files are not misrouted to `vitest`, and `npx --no-install` resolves locally (#4417).** `autocode_plan_environment` reads the approved plan's runner commands in one place for acceptance proofs, restoration, and regression proving; `toolchain_suite`, `scratch_suites`, and `companion_suites` route `node:test` scripts and `node:test`-importing files to `node --test` ahead of uninstalled or unscripted `vitest`/`jest`/`mocha` dependencies; and `autocode_npm_scripts.resolve_no_install` resolves `npx --no-install` strictly against local `node_modules/.bin` or `PATH` (exiting 127 locally without invoking `npx` or touching the registry, alongside `npm_config_offline=true`).
- **`design`, `review`, and file-writing `discuss` workflows complete atomic Git delivery (#4432).** `autocode_git_delivery_policy.delivery_refusal` allows structured `atomic_commit` delivery on `design`, non-`--review-only` `review`, and file-writing `discuss` runs while refusing `--review-only`, read-only `discuss`, `glm_final_audit_v2`, and unbacked commit prose across `git_delivery.prepare`, `goal_lifecycle.validate_body`, and `autocode report-check`. `requirements_report.normalize` mechanically clears `contract.git_delivery` on read-only runs and aligns user-pinned `job`/`task_kind`, and plan headers display `design`/`review`/`discuss` consistently.
- **Progressive slices with unchanged test files run a fresh mutation study when newly passing tests enter selection (#4483).** When a later slice made another test in an unchanged test file pass without editing non-product inputs, `changed_code_proof.collect` kept the prior slice's study, `collect_selected_tests` aborted with `collected=False` after stamping file digests on empty mutant lists, and `mutation_envelope` passed those empty lists to `assess(..., settle_no_site=True)`, settling untested changed lines as `runner_no_site`. `changed_code_proof.collect` now resets retention when `selected_tests` or `execution_policy` changes, uncollected `mutation_check` records omit file digests, and `mutation_envelope` emits no empty-mutant file without an authenticated passing reference run. Also aligned `test_verify`, `test_claude_provider_cli` and progressive scenario `reviews_used` assertions with #4372, #4429 and #4428.
- **Regression proofs parse per-test results from `python -m unittest` in `pytest`-detected projects (and vice versa) (#4517).** `autocode_verification_commands.regression_framework` and `autocode_verify._prove_regression` now resolve the regression command's own runner framework (matching `check_in_tree`) while keeping whole-suite framework checks strict, and `autocode_test_results.expects_results` checks `verbose_unittest(command)`, so an explicit `python -m unittest` regression command without `-v` in a `pytest`-detected project instruments `-v` and records named `unittest` fail-to-pass outcomes instead of falling back to exit codes.
- **A signed-in tool's own update no longer stops a run (#4473).** The Antigravity CLI updated itself from 1.5.22
  to 1.5.23 while three runs were in flight, and each paused `PAUSED_TRANSPORT_CHANGED` for the person, one with a
  finished Plan Reviewer's answer set aside and two with no recovery that worked. When only a tool's version
  changed, the run now records the update under `settings.tool_updates` and continues; any other identity change
  still pauses, and its explanation now names the recovery the CLI accepts.
- **`autocode pr` compacts oversized evidence reports to fit GitHub's pull-request body limit while keeping `evidence.md` verbatim (#4576).** When a completed run's canonical `evidence.md` plus `## Changes` diffstat exceeds `MAX_BODY` (`60,000` characters), `autocode_pull_request.body` still runs the full uncompacted secret check (`util.redact`) first and then deterministically compacts multi-line `<br>` commands and oversized table cells before eliding verbose supporting sections with a note pointing to `evidence.md` (`autocode --status --inspect-evidence`), preserving intended outcome, approvals, acceptance-criteria verdicts, check log paths and SHA-256 digests, regression proof summary, unverified caveats, `## Changes`, and verbatim `evidence.md` on disk while leaving within-limit bodies byte-for-byte unchanged.
- **A stopped stage recovers instead of asking the person (#4421, #4422, #4465, #4466, #4424).** Resuming a run
  paused at process cleanup no longer crashes the controller when the stopped job's recovery authorized its own
  retry. A stage stopped on a signal after running its whole hard limit is recognized as a deadline stop, so it
  retries with a longer deadline instead of the same hour. A quota stop moves the stopped stage to another signed-in
  tool in the decided second-vendor order (`autocode_quota_fallback`) instead of asking for `TOOL:MODEL`, and a route
  question the run still asks takes the person's answer through `agent-step`. A plan whose command runs a relative
  program the main checkout has and the task worktree lacks (`.venv/bin/python`) goes back to the Planner on every
  engine, and the pause for such a program names the worktree, not the host.
- **Plan Reviewer findings settled by the brief or existing tests return to the Planner, and scope-only revisions surface in efficiency evidence (#4498).** `autocode_plan_defects` now refuses `kind="decision"` questions (across `validate_body` and `autocode report-check`) that ask the person how to reconcile existing tests or contract fields (`supersedes`, `affected_paths`, `permission_boundaries`, `validation_plan`, `scope_exclusions`, `initial_task`), excludes them from human-decision fallback so `plan_defect` findings always route to the Planner or `PAUSED_PLANNING_STALLED`, and preserves `why` alongside explicit brief/test guidance in `plan_defects.correction`. Planning prompts (`simple-plan-rule.md`, `question-policy.md`, `plan-challenge.md`, `plan-finalize.md`, `requirements-revise.md`, `autocode_plan_retention`) forbid demanding unrequested flags, probes, digests or criteria and require cutting unrequested additions that conflict with existing tests rather than superseding them. `autocode_efficiency` records and derives `scope_growth` planning observations and exposes `efficiency.planning_revisions` (`revisions`, `initial_criteria`, `final_criteria`, `scope_only_rounds`, `rows`) for both live and saved runs.
- **Repeated runner and same-source checks do not exhaust the default milestone budget, and progressing `CONTINUE` reviews extend the default bound once (#4503).** Intact saved `FAIL` regression proofs now reuse on identical `(source_revision, case_scope, execution_context)` as `PASS` proofs do (#4381), widening `case_scope` on an unchanged `source_revision` retains the completed `mutation_check` study without re-running killed mutants, and `autocode_milestones` / `autocode_changed_code_continuation` / `autocode_run_records` record runner-owned checks and repeated same-source check stages apart from model-stage milestone and active-time budgets. When a default `milestone_max_seconds` bound is reached after a Completion Review `CONTINUE` with a next task and no repeated open finding, `autocode_budget_recovery` and `autocode_decision_routes` automatically extend the milestone bound once (`5400 -> 10800`), record the extension receipt, and continue without asking the person (preserving unknown usage from earlier abandoned failed attempts).
- **Dogfood reliability & zero-machinery-questions batch (#4488, #4487, #4486, #4484, #4481, #4478, #4491, #4422).**
  - *Project interpreter resolution (#4488):* `autocode_test_environment.resolved_command_programs` and `autocode_plan_interpreter` deterministically rewrite bare `python`/`python3` and worktree-missing `.venv/bin/<prog>` / `venv/bin/<prog>` validation commands at draft install to the resolved project virtualenv binary (exposed as `project_test_interpreter` in Planner and Plan Reviewer context packets), recording a `settled_as="project_interpreter"` receipt instead of asking which interpreter runs tests.
  - *Plan-check phase timing & fast base-guard lookup (#4487):* `autocode_plan_base_guards` replaces sequential `git cat-file` + `git show` calls across every test file with one `git grep -I -l -z -F` lookup at `<base>`, and post-Planner `plan_checks` and `plan_base_examples` record non-overlapping `phase_timing.measure` spans and live `runner_check` status.
  - *Conversation header framing excluded from source citations (#4486):* `autocode_source_log.split_framed_task` separates `agent-step`'s `PERSON_HEADER` framing into `task:0` (`kind="task"`) and `task:1..k` (`kind="conversation_user"`), while `autocode_source_trace` strips redundant framing citations mechanically when another human source citation is present and refuses unsealed framing quotes.
  - *macOS proof sandbox `/bin/ps` execution (#4484):* macOS Seatbelt profiles in `read_boundary`, `agent_sandbox`, and `builder_failure` allow `(allow process-exec (literal "/bin/ps") (with no-sandbox))` so setuid `/bin/ps` runs inside project tests while file-read hiding and `deny file-write*` remain strictly enforced.
  - *Context-settled assumptions (#4481):* `autocode_assumption_ledger`, `autocode_ambiguity_audit`, and `autocode report-check` accept reviewable `proposed_assumptions` grounded in verbatim `outer_agent_context` (`state["agent_context"]`, excluding cost/quota/permission/external-side-effect categories) so Requirements confirms context-settled decisions on the summary screen instead of re-asking them as `open_questions`.
  - *Subscription quota fallback, workflow-job rerouting, sibling propagation & reset wait (#4478, #4491):* Registered `cursor-acp` (`Cursor`, `subscription`) and `GitHub Copilot` across discovery, route records, model identity, and account buckets; extended `autocode_quota_fallback` to connected `subscription` routes on installed OpenCode and Kilo CLIs (never per-token keys or Gateway credits); unified workflow-job cross-tool rerouting (`route_configuration_matches` + `job_route`), proactive sibling-role propagation across exhausted subscription tools until reset, accurate backend reporting on `needs.route.engine` and `stage_finished.provider`, and bounded interruptible `autocode_quota_wait` when all signed-in subscriptions state a reset within the run's time limit.
  - *macOS keeper cleanup bound, fast-path discharge & PID pruning (#4422):* Raised `KEEPER_CLEANUP_WAIT_SECONDS` to 30s without double-waiting in `finally:`, fast-pathed already-reaped `controller_finished` keeper discharge after one empty `settled_sample`, and pruned retired dead non-leader PIDs from active `ProcessTree`/`KeeperTree` probes so long stages stay `O(live + leaders)` with bounded `supervision.json` size.
- **`pause --now` names its `--resume-paused` `next_command` and omits stale `retry_unavailable` (#4528).** `autocode_agent_step` no longer clears `next_command` on `PAUSED_INTERVENTION` / `PAUSED_REQUESTED` stops whose `confirmation_required` is false, so `agent-step pause --now` and `agent-step status` name the same `autocode --run-dir … --workspace … --resume-paused` continuation as a boundary pause while `agent-step resume` continues to work; `autocode_recovery_limits.scoped_retry_unavailable` also skips pauses outside `HOLD_STATUSES` and earlier-stage `repair_plan.novelty_hold` records so person-requested pauses do not attach internal scoped-retry refusals.
- **A plan names a test the way its runner reports it (#4556).** Go subtests and parameterized pytest tests now bind to the runner’s reported identity, including characters in IDs that resemble placeholders or selector delimiters. Focused tests and guards use the same defining function when locating the source. A declaration with no matching runner ID keeps the criterion-name fallback.
- **An orphaned attempt or an unadmitted check no longer stops the run (#4442, #4463).** A finished attempt that left
  its artifacts and no stage record is recorded as interrupted, with its usage, and archived when the next launch
  would take its number, instead of pausing PAUSED_UNCERTAIN_STAGE with no way to settle it; only once its
  supervision receipt shows every process gone and no record names its files. A command whose supervision never
  admitted it (the keeper did not arm, the host refused the launch) ran nothing and is tried again after 5 and 30
  seconds within its own deadline; a runner check that still cannot start is an undetermined check
  (PAUSED_VERIFICATION_UNCERTAIN), never a report rejection charged to the stage's repair allowance.
- **Who holds a run is read from the run, not guessed (#4446, #4423, #4452).** `agent-step` and MCP report
  `working: true` with no `needs` while any live controller holds the run, whoever started it, and refuse a
  decision until it stops; before, a run the person's terminal was driving read as stopped with a `continue`. A
  run saved waiting on the person whose question a newer controller reads as unpublished (`RESOLVER_PENDING`)
  is listed as Ready to continue, not working, so it no longer refuses a new start in its checkout. A start
  refused over another process now names the run it works on, and a process whose listing could not confirm it
  is judged by its own arguments once it settles, so an agent's status poll no longer refuses a start.
- **Review only reviews a proposal, and agents start a requested review in it.** Reviewing architecture issue
  #4549, a run was started without `--workflow review`, so it was planned as a build; and the Review only rule
  knew only a change to merge, so a proposal had nothing a finding could block. All nine findings came out
  advisory and unranked, the plan listed the issue's headings as topics to cover, and its ~20k-line target went
  unmeasured. The rule now takes a proposal (an issue, a design document or a plan) as its target, judged by what
  it commits to (a comment naming a concern settles nothing, and an earlier review's verdict decides nothing),
  defines a blocking finding as one to settle before anyone builds it, has each claim a command can settle
  measured in a scratch copy (a proposal's targets by measuring the parts its steps keep or reuse), orders
  findings most consequential first, keeps the plan's criteria on what the review concludes, and has a
  proposal's report judge every part it commits to in `parts` (`holds`, `needs change` or `blocks`), so no
  section is skipped silently. `AgentStep.start` (shared by the agent skill and MCP) runs `workflow` `review` in
  `Review only`, refuses conflicting explicit modes (`auto`, `full`, `fast`, `plan`) before launch so a review
  cannot lose its findings-only write guard, and resolves short `origin` issue/PR references (`#N`, `issue N`,
  `OWNER/REPO#N`) to their canonical GitHub URLs so `linked_issues` carries the proposal text while keeping the
  request framed as a review; the skill and MCP instructions match.
- **Plan check commands and `run_python` in linked worktrees bind editable main-checkout virtualenvs to the worktree (#4529).** `autocode_test_environment.resolved_project_python`, `run_python`, and `resolved_command_programs` now search the run's own `workspace` before `project_workspace`, materialize a worktree-owned virtualenv view (`autocode_external_venv.python_in_tree`) whenever an inherited or recorded virtualenv links into another checkout's source, rewrite foreign-checkout `.venv/bin/<prog>` commands in `autocode_plan_interpreter`, and include `dependency_dirs.built_from` virtualenv backing roots in `autocode_toolchain.discover`.
- **Progressive slices and check timeouts no longer stop for the person (#4428, #4438).** A progressive run's
  first slice starts with its whole stage-time and review allowance: planning before approval counts toward the
  run's total and the planning call cap, not toward S1, which paused before its first Builder whenever planning
  took longer than one slice. The slice-budget pause now names `--max-milestone-seconds`, not a plain resume. A
  Resolver offer to raise a suite, tool or stage timeout is taken by AutoCode within the run's total time limit
  and recorded, at most twice a run, instead of being asked.
- **Reconnecting to a durable run no longer stops its controller from starting (#4467).** A person who listed
  a run's launches (`worker launches`) or repeated a launch whose reply was lost, while the dispatched controller
  started, had that command read as a second runner: the controller refused with "Existing run process ... is
  active" and the launch never bound. Subcommands that only read, list or dispatch runs are now read as viewers,
  as the chat and agent clients already were; `worker execute`, which becomes the controller, is still a runner.
- **A refused durable launch says why and leaves no receipt (#4380).** On a host whose user service manager
  can't be reached, `autocode worker launch` and the client now name the reason and say the ordinary owned mode
  still works, instead of only "Durable execution is unavailable". A refused request (no service manager, a stale
  checkpoint, a destination that isn't fresh, a legacy run) no longer leaves a receipt that `worker launches`
  listed as "do not replay", and a receipt that was received but never dispatched now says the current offer may
  be submitted again. Repeating a request that was already dispatched still returns that launch, even while the
  capability is refused. SSH disconnect, lost reply, two-session, worker-loss and unsupported-host cases now run
  on the real-host CI job ([qualification](docs/bugs/2026-12-02-remote-cli-ssh-qualification.md)).
- **A progressive run's first Builder starts after its own acceptance tests (#4434).** A spec-first plan saves
  its acceptance tests after the task is assigned, and that change refused the first Builder launch, so every
  progressive run paused `PAUSED_PROGRESSIVE_AUTHORITY` for the person. The launch now excuses exactly the
  runner's own saved test files, checked by their recorded digests; any other change since the assignment,
  a person's edit to one of those files included, is still refused.
- **Fast-lane replanning, plan-review projections, ordinary progressive placeholders, technical/open-ended plan defects, auto-lane records, pre-approval install/viability checks, and targeted feedback revisions (#4418, #4449, #4450, #4451, #4455, #4460, #4468, #4476, #4482).** Reopening or replanning a combined-review/fast-lane run now allows planning and design stages to redraft before exact-token re-approval while still blocking execution stages until re-approved (#4460). `plan_review` updates projected concern `blocking` flags from `finalize_plan` decisions, `final_token` is stamped only on ready approval drafts, and `report-check` validates `finalize_plan` decision coverage (#4450). Empty or single-slice non-progressive `progressive_proposal` placeholders normalize deterministically to `EMPTY_PROPOSAL` (#4449). Technical or optionless `plan_defect` questions (including those naming `initial_task`'s `M1` when `milestones=[]`) settle back to the Planner for up to two reviewer passes without counting runner pre-checks, pause `PAUSED_PLANNING_STALLED` to invoke the Investigator automatically when planning stalls, and reject open-ended non-`plan_defect` questions lacking concrete options (#4468, #4476, #4482). `settings.auto_lane` and `planning.fast_lane` stay synchronized when `source_trace` or obligations require the Plan Reviewer (#4455). Pre-approval plan checks and `report-check` refuse unauthorized package-install commands, internal command-viability contradictions, and missing `package.json` script binaries while deduplicating combined-review disclosures (#4418). Feedback revisions on `draft_plan` now accept sparse `revise_contract` deltas, record `planning.revision_scope`, and cap targeted revisions at two Plan Reviewer rounds (#4451).
- **`autocode verify` counts every reason its tests fail a change (#4386).** A change that removed, renamed or
  skipped the test it broke, stopped a test module from loading (a syntax error among them), deleted a test
  file, made the suite exit nonzero with every test passing, or narrowed a test script read 0 defects and exit
  0, though the proof engine failed it. The report now reads the engine's own failures: `lost_tests` names the
  tests that passed before and neither pass nor fail now, `other_failures` gives every further reason in the
  engine's words, and both count in `defects`. A change no test shows is still a note (`untested`). A test or
  test file that is only renamed is reported as lost too, as the engine cannot tell it from one replaced.
  The scratch copies the tests run in now get the checkout's installed dependencies (`node_modules`, a
  virtualenv): before, a project whose test runner needs them, such as Vitest, was never replayed and read as
  untested. A run of the changed tests that could not start, or timed out, is reported as not established.
- **The agent conformance check reads a phrase as words.** An agent that wrote "lines-only" or bolded the
  phrase no longer fails a check for "lines only"; a phrase with symbols, such as `--json`, must still appear as
  written ([Agent conformance](docs/agent-conformance.md)).
- **Requirements asks a vague request's forks in its first round (#4365).** The conversation rules told Requirements
  to ask the forks only "once the change is named", while the Requirements prompt told it to ask them beside the
  reading question; it followed the first, so "make the cart better" took three rounds of questions, each taken
  at its recommended default. Both now say to ask the forks of the recommended reading in the same reply, and
  not to ask about behavior the request leaves unchanged. On Claude Sonnet 5.5 at medium, the same request in
  the same project went from three question rounds to one (three questions), then the understanding check.
- **The skill's update advice installs a version that has its steps (#4361).** The skill follows master, and
  `pipx upgrade autocode-supervisor` reinstalled 0.11.1, whose `agent-step` lacks `pause`, `verify`, `changes`
  and others. It now says `pipx install --force git+https://github.com/charlieanna/autocode`. Master reports
  `0.12.0.dev0`, so a master install and the 0.11.1 release no longer print the same version.
- **Long workspace paths keep full code citations and Investigator guidance survives retries (#4388).** Claude Code
  and Gemini CLI stream adapters no longer truncate file-path display inputs at 200 characters (preserving up to
  4096 characters for path fields, and normalizing Gemini `read_file`/`grep_search` for citation verification).
  Investigator lessons now persist across all retryable causes, automatic rejected-report retries, same-session
  format corrections, and planning packets.
- **Review-only and non-building runs never take a `bugfix` regression gate (#4416).** `effective_task_kind`
  normalizes `review`, `design`, `discuss`, and `review_only` runs to `task_kind: "build"` across Requirements
  normalization, plan approval rendering, regression selection, and fail-first checks, even when reviewing a bug fix.
- **Answered clarifying questions refresh request clarity for Auto lane and effort sizing (#4414).** Requirements now
  re-judges `workflow.clarity` after human answers are recorded while preserving `workflow.initial_clarity`, so a
  request that becomes clear no longer keeps Auto lane or Planner/Review effort pinned to `"vague"`.
- **Brief-literal checking preserves exact inline-code whitespace (#4400).** Literal extraction keeps verbatim spaces
  in inline code spans (such as two-space columns) while matching either verbatim or whitespace-collapsed text across
  `brief_literals`, `trace_coverage`, and `source_trace`.
- **Requirements report normalization and Investigator planning-fault recovery (#4393, #4413).** Requirements reports
  now alias synonymous assumption keys (`statement`, `assumption`, `description`, `summary`) into `text`, promote
  non-inferable assumptions to blocking `open_questions`, clean mixed `specified_in_source`/`repo_convention` audit
  refs, and surface assumption faults in `autocode report-check`. Planning report-fault investigations use a bounded
  600s timeout without deadline doubling, preserve rejected-attempt details on abandonment, render
  `investigation_failed` errors in `recovery_history`, and stop attaching stale earlier diagnoses to newer different
  rejections.
- **Answers to a `RESOLVER_PENDING` question round are rebound instead of dropped (#4399).** `resolver_human`,
  `action_decisions`, `run_records`, `agent-step`, and the terminal chat now allow atomic `rebind_stale` on a
  `RESOLVER_PENDING` run so a person's submitted answers are recorded instead of discarded.
- **Spec-first acceptance tests handle greenfield repos and Vitest/JS guard titles.** Pre-build
  `write_acceptance_tests` is skipped deterministically (with a recorded reason) on non-bugfix, guard-free plans
  whose planned non-Python language has no project manifest yet, and acceptance test verdict matching now resolves
  existing Vitest/JS `guard:` test titles using the scratch run's detected framework.
- **`autocode verify` uses the configured default provider, reports all refused reviewers, distinguishes unreviewed passes, and keeps `.autocode/` excluded (#4407, #4408, #4409, #4410).** When every built-in CLI reviewer is refused or times out, `verify` now falls back to the configured `default_provider` (passing its Completion Reviewer model and effort), lists every tried candidate's reason without double-probing or conflating timeouts with billing refusals, headlines tested-but-unreviewed runs as `outcome: "no_defects_tests_only"` with `review_ran: false`, and appends `/.autocode/` to local `info/exclude` (including linked worktrees) while `autocode doctor` ignores `.autocode/` and `.autocode-ui/`.
- **`autocode doctor` skips unneeded spare engines by default, probes concurrently, and reports version-check timeouts (#4411).** Doctor resolves the active engine/provider first, runs needed checks in parallel, adds `--all` to also probe installed spare engines, and includes timeout durations in provider version/listing timeout messages.
- **Plan approval names other open work on the same files.** Each task starts from the project's committed HEAD,
  so two unmerged tasks that change one file conflict when both merge, and the person approving the second plan
  could not tell. The approval screen, the agent's `plan` and the status view's `displayed_plan.other_open_work`
  now list each other `autocode/` branch not merged into the plan's base, and each other task worktree's
  uncommitted files, that change a path the plan may change (`autocode_open_work`, read from Git alone).
- **The plan an agent shows is the plan itself (#4363).** `agent-step` and the MCP server returned the plan as
  `--show-goal` prints it: 26 KB for one small plan, with the run directory, request ids, call counts, hashes and
  a contract diff, so agents paraphrased it and the person approved the paraphrase. `plan` is now the view's
  `displayed_plan.review_markdown` for the token the person approves (7 KB there); the full brief stays in
  `--show-goal` and `status --full`.
- **A plan that replaces a test it also guards goes back to the Planner (#4363).** A plan listed two existing
  tests under one criterion's `supersedes` (the Builder may rewrite or remove them) while two guards kept them
  passing unchanged; the Plan Reviewer's note was non-blocking, so the person was shown "Replaces existing test"
  on tests the plan protects and asked to settle it. The draft is now refused at install and by
  `autocode report-check`, naming the criterion and the guard. On the 23 distinct saved plans on the audit
  machine it refuses one, the reported plan.
- **Pre-#4371 evidence reports keep authenticating as current.** Reports saved before attempts recorded a `backend`
  field now verify against the legacy backend-free accounting binding when their attempts carry no `backend`, while
  new reports with `backend` still require an exact binding match.
- **Runner-owned stage records and design-plan headers show accurate values.** Runner-owned stage rows (`dispatch`,
  `early_baseline`, `regression_proof`, changed-line continuations and operational information receipts) record
  explicit `exit_code` values instead of rendering `exit None` in `evidence.md`, and `review_markdown` displays
  `design` / `review` / `discuss` workflows as `Job type` when the contract's `task_kind` is not `bugfix`.
- **Replayed and legacy `opencode`-family stage records resolve to their actual backend (#4384).** Stage launch
  routes record `adapter.NAME` when `engine == "opencode"` lacks an explicit provider, and usage/activity projections
  fall back to `settings.provider` when legacy `opencode` records omit a per-stage provider.
- **Readable plan reviews, flexible `agent-step approve --token`, and self-contained questions (#4415).** Plan
  format 4 (`review_markdown` and `summary_markdown`) stops backslash-escaping ordinary punctuation (`close_all()`,
  `calc.py`, `tests/__init__.py`) while neutralizing envelope markers (`<!--`, `<details>`/`</details>`) and keeping
  Formats 1–3 byte-identical. `autocode agent-step approve` accepts either positional `TOKEN` or `--token` /
  `--approve-goal`, and Requirements prompts forbid dangling `"If you go with that:"` openings on standalone
  questions.
- **Explicit `--in-place` overrides `--build-in-worktree` (#4392).** `--in-place` and `--build-in-worktree` now use
  last-flag-wins semantics, and `agent-step start` omits its default worktree place flag when `-- --in-place`,
  `-- --build-in-worktree`, or `-- --worktree-branch` is already passed.
- **Agent clients relay second-vendor checks, accept moved worktree run directories, and keep payloads compact (#4383).**
  The status view and `agent-step` / MCP summaries now project `second_vendor` (including its `line`); `agent-step`
  and MCP accept moved task- and issue-worktree `run_dir` paths from `autocode runs`; `autocode_status(full=True)`
  bounds per-request arrays and uses compact JSON in MCP `content`; `PAUSED_INTERVENTION` with
  `confirmation_required: false` clears raw `next_command`; `StepError` also emits JSON on stdout; and `SKILL.md`
  places `AUTOCODE_PYTHON` before the install instructions.
- **Faster `autocode runs --all --json` inventory (#4305).** `autocode runs` and `registry` listings now share a
  thread-safe per-listing read cache for workspace snapshots and runtime source digests, and `resolver_human`
  short-circuits cheap binding mismatches before hashing workspaces, cutting full fleet listing time from ~21s to ~7s.
- **Milestone time budgets auto-extend consistently, ignore infrastructure kills, and expose `--max-milestone-seconds` (#4403).**
  `PAUSED_MILESTONE_BUDGET` now triggers the same default-budget extension path as `PAUSED_MILESTONE_TIME_LIMIT`,
  accepts fresh in-force Investigator retry guidance as progress evidence once, accounts keeper/signal-killed
  attempts separately (`interrupted_seconds`) instead of consuming milestone active time, and classifies as an
  adjustable `"limit"` pause instead of a terminal `"machinery"` block.
- **Investigator completions preserve recovery streaks and `--grant-recovery` adds usable allowance (#4401).**
  Internal recovery stages (`investigate_stuck`, `resolve_repair`, `diagnose`) no longer zero
  `automatic_recoveries_since_resume` or `consecutive_timeout_recoveries`; `--grant-recovery N` records net
  bonus allowance (`remaining_allowed`) even when `N` exceeds or equals `0` spent; pause refusals omit
  `"(AutoResolver's request names how)"` when no live request exists; and the Investigator prompt forbids
  putting internal CLI flags in `user_question`.
- **Queued feedback no longer self-deadlocks recovery controls and can be withdrawn (#4402).** Added
  `autocode intervention withdraw --workspace W --run-dir R --request-id ID [--json]` to cancel unconsumed
  pending requests; allowed pre-contract `PAUSED_RESOLVER_OPERATIONAL` planning pauses to accept committed
  `brief_feedback`; and stopped pending feedback from blocking explicit recovery flags (`--retry-report`,
  `--retry-failed-stage`, `--abandon-stage`, `--grant-recovery`).
- **Lost `durable_local` supervisors offer reconciliation cleanly and never report `"Working"` (#4394).**
  When `controller.kind == "ended"` and launchd/systemd inspection positively confirms the service is gone
  (`checked=True, present=False`) with no live processes, the status view shows `"Interrupted"` with an
  accurate stop explanation and offers `--reconcile-only -`, validating the token against the pre-bind
  execution snapshot.
- **Transient HTTP 429 rate limits retry with bounded backoff and persistent 429s pause resumably (#4391).**
  Added `autocode_rate_limit_recovery` to `RECOVERY_CHAIN` (up to 3 bounded retries per stage episode on
  unchanged source, respecting `Retry-After` when present and falling back to 15s / 30s / 60s), and moved
  `PAUSED_RATE_LIMIT` out of terminal operational-exhaustion holds so persistent rate limits pause resumably
  with `--resume-paused`.
- **Reasoning-bound `PAUSED_OUTPUT_CAP` lowers effort with truncation context and stops silent route rotation (#4396, #4397).**
  A stage that exhausts its output cap on internal reasoning now steps down effort even when `effort_origins`
  is `user_explicit` and injects a concrete `output_cap_reasoning` instruction into the Planner retry prompt;
  `route_recovery` and `route_pool` refuse to swap models on reasoning-bound output caps, protect user-pinned
  roles and paired partners from silent rotation, and skip Tier-3 subscription models on `PAUSED_OUTPUT_CAP`.
- **`--stage-model` is repeatable for atomic coupled-role swaps (#4398).** Passing multiple
  `--stage-model STAGE MODEL EFFORT` flags in one invocation validates verifier independence against the
  prospective final route table and commits atomically, while rejecting duplicate stage entries without saving.
- **`autocode verify` no longer reports "0 defects" for a change nothing checked (#4362).** On a machine with only
  Claude Code signed in, a change Claude Code wrote was never reviewed, and an untested change then read
  `defects: 0`. The first signed-in tool now reviews it when no other vendor can, and the report says it is the
  same vendor (`review.same_vendor`); `--producer person` (MCP and `agent-step verify` too) says the person wrote
  the change, so any tool reviews it independently. The report's new `outcome` is `defects`, `no_defects` or
  `not_checked`, and the agent step's `defects` is null rather than 0 when the check could look at nothing.
- **An answer to Requirements no longer replaces the request (#4367).** While Requirements asked which
  reading the person meant, its report had no requirements yet, so the newest answer became the run's task:
  "Add a way to change the quantity of an item" was planned, and its branch named, as "Leave add() as is: apple
  becomes quantity 3". A reply now becomes the task only while Requirements has named no job (a greeting or
  small talk), so the branch, the plan and the goal keep the person's request.
- **The run's evidence names the tool that ran each stage (#4366).** A run on Claude Code reported every
  stage's engine as "opencode", the route family it launched through, and an agent told the person the engine
  they chose had been ignored. The usage accounting, the evidence report's attempt table, the activity log and
  the live chat log now read one answer (`autocode_stage_backend`) and show "Claude Code", "Codex", "Gemini CLI"
  and so on; the attempt row's `engine` field is unchanged and a new `backend` field holds the name.
- **Claude Code no longer asks before every AutoCode step (#4359).** The skill passed each token as an
  environment prefix (`AUTOCODE_APPROVE_GOAL_TOKEN=… autocode agent-step approve -`), which no permission rule
  matches, so every answer and approval asked again. Its steps now pass the token as an argument and start with
  `autocode agent-step`, and `autocode setup` offers to add `Bash(autocode agent-step:*)` and `mcp__autocode`
  to Claude Code's `settings.json`.
- **An MCP call never outlives the client's tool limit (#4360).** One call waits at most 50 seconds, whatever
  `wait_seconds` asks; Claude Code ended a 100-second approval call at 60 and the agent misread the run. The
  skill and the MCP instructions now say to read the status after a step that timed out or was interrupted.
- **Acceptance tests in a Maven, Gradle or PHPUnit project run before the build (#4364).** These build tools
  choose tests by class, so a changed test file could not be given to them and the proof paused with "no test
  command runs these files", asking the person for a `--test-command`. A changed test file of theirs now runs in
  the project's own suite, and the JUnit XML that run writes names each test's outcome.
- **A run outlives the agent call that started it, and a run whose process was stopped continues without
  the person (#4358).** The background drive of `autocode agent-step` was a child of the call, so an agent that
  killed the call (Esc, a closed terminal) killed the run; it is now started through a launcher that exits at
  once. A plain resume after the run's own process was stopped (`PAUSED_CONTROLLER_EXIT`,
  `PAUSED_PROCESS_CLEANUP` other than a host's refusal to start a provider, `PAUSED_STAGE_ABANDONED`) is now
  `continue` in the status view, so clients take it instead of showing the person `--resume-paused`.
- **An agent's first status check no longer kills the run it just started (#4357).** The start's process scan
  read `autocode agent-step status --run-dir RUN` as a competing runner and refused the start ("Existing run
  process N is active"). `agent-step` and `mcp`, like `chat`, are now read as viewers. A failed start's message
  leads with the refusal instead of the engine notice, which agents had taken for the cause.
- **Compound, filtered, or truncated capture rejections route to a bounded fresh Tester retry instead of tools-off report repair.** `autocode_receipt_auth.CaptureExecutionRequired` (raised when capture ran in a compound/filtered/truncated command or a bare `event:` check ran inside a compound call) now classifies as `missing_execution` even if an earlier exploratory command exited nonzero, launching one fresh tool-capable Tester retry instead of an impossible no-tools correction. Combined `review_checkpoint` blockers deferred by the Resolver also unwrap their inner `decision` or `validation` report instead of crashing with `PAUSED_STALE_GOAL`, and repaired-result rollbacks no longer mutate `active_stage`.
- **Answered clarifying questions satisfy `discuss` finding evidence.** A `discuss` Requirements report whose findings cite the id of a clarifying question the person answered (e.g. `q1`) is accepted by both runtime admission and `autocode report-check`, while `"task"`, unanswered ids, and unread files stay refused.
- **Proof and `autocode verify` scratch cleanups prune empty `.autocode-scratch` directories.** Shared scratch removal (`autocode_scratch_location.remove_dir` / `prune_empty`) removes empty ancestor directories up through the `.autocode-scratch` root after `verify.remove_tree`, diagnostic comparisons, and `prune-run`, leaving no empty sibling folder beside the workspace.
- **Chat `/details` displays each attempt's actual backend label instead of internal `opencode`.** `autocode_chat_cost` now reads `attempt["backend"]` (from `autocode_stage_backend`, #4366) rather than showing `provider unreported · opencode`, and `docs/schemas/status-view.schema.json` documents `backend` on `usage.accounting.attempts`.
- **Hard-sweep recovery, provider format-error attribution, and timed-out spend recording.** When an approved execution stage cannot satisfy agreed acceptance criteria within Planner-chosen `affected_paths` or file restrictions, `investigate_stuck` now offers bounded `recommendation="replan"` (returning the contract to `draft_plan` and `review_plan` for exact-token re-approval while keeping user-worded requirements and constraints protected), drops incomplete optional `probe` fields on `pause` rather than burning a repair launch, and aligns `autocode report-check` with runner admission on `investigate_stuck`. Non-JSON final messages from `claude`, `agy`, `gemini`, `opencode`, and `kilocode` now name the actual provider instead of `"OpenCode final message..."`, and `autocode_arena` and `examples/claude-provider/real_repo_sweep.py` now persist `status.json` and `spent_usd` when an attempt times out.
- **Built-in `--engine` parity (`agy`, `gemini`), bare-slug `autocode models` catalogue, and synchronous `agent-step start` option validation.** `--engine` now accepts `agy` and `gemini` alongside `claude` across the main CLI, `autocode doctor`, `autocode models`, `autocode stages`, and `autocode chat` (mapping each to its built-in facade provider, while hinting `--provider kilocode` if `--engine kilocode` is typed). `autocode models` now lists bare-slug models from single-vendor backends (`agy`, `claude`, `gemini`) instead of printing `(none)`, and `agent-step start` / `autocode_start` validates start flags synchronously before creating launch records or spawning a background worker.
- **Agent-step skill (`zsh` compatibility), MCP guardrails, concurrent worktree start refusal, and stdin token fallback.** Replaced `STEP="autocode agent-step"` / `$STEP` in `SKILL.md` and `docs/agent-step.md` with literal `autocode agent-step` so commands no longer fail with exit 127 under macOS `zsh`; added bounded polling, token secrecy, and `retry_job`/recovery anti-shell-bypass guidance in both `SKILL.md` and MCP instructions. `agent-step start` / `autocode_start` now refuses a concurrent start while another run is working in a task or issue worktree; `agent-step` `-` token arguments fall back to stdin when the environment variable is unset; and MCP multi-run errors name `run_dir` instead of `--run-dir RUN`.
- **Explicit `confirmation_required: true` on non-requested `resume` pauses and retired-stage runs moved out of active inventory.** Every `needs.kind == "resume"` pause that is not a clean user-requested pause now explicitly carries `confirmation_required: true`, preventing coding agents from mistaking `PAUSED_CONTROLLER_EXIT` or recovery stops for plain resumes. `autocode runs` / `autocode_runs` now classifies permanently uncontinuable `new_run_required` runs (such as retired-stage legacy checkpoints) under `settled` instead of `needs you`, keeping active run listings small.
- **Accurate `--mode plan` completion progress and evidence export.** Accepted plan-only runs now report planned tasks (`N tasks planned (nothing built)`) and requirements (`N requirements in accepted plan`) instead of claiming `1 of 1 task done` / `0 of N requirements checked`, and record `workflow_result.outcome = "plan_accepted"` so `agent-step evidence --markdown` and `autocode_evidence` succeed cleanly.
- **Faster small-bugfix planning with full pre-submit `report-check` parity, multi-fault draft rejections, and trimmed `draft_plan` prompts (#4308).** `autocode report-check` now projects the runner's pure and read-only planning checks (`verification_plan.refuse_new_plan`, `brief_literals`, `requirement_trace`, `code_refs`, `proof_declarations`, `native_test_names`, `supersedes`, `examples.refuse_unterminated_outputs`, clarification-only checks, and `machine_resolutions`) via `autocode_planning_faults` so shell-capable Planner stages catch them before submitting. Rejected drafts in `install_draft` now report all decidable contract faults in one rejection instead of burning serial `draft_plan_report_repair` rounds, `auto_lane.commit` no longer locks the lane prematurely when `plan_base_guards` or `plan_tool_admission` bounces `discovery-01` back with a blocking question, and `draft_plan` omits inapplicable rules (the 4.8 KB progressive-planning manual on bug fixes, revision-conflict/example-correction rules on fresh drafts) while compacting duplicate multi-round `requirements-review-*` answers, embedded `investigation_request.prior_report` blobs, and redundant `workspace_inventory` entries.
- **Completion reviews preserve same-source verified criteria and stay aligned with progress/evidence views (#4329).** Completion Reviewers now receive `prior_completion_review` for unchanged source revisions; ungrounded `verified` → `unverified`/`blocked` downgrades on unchanged source+validation (including downgrades blaming an external failing runner proof while cited Validator receipts still pass) are refused by one shared check in runner admission and `autocode report-check` (measured at 0 / 2,328 = 0.0% false positives across saved live responses). `view.evidence.acceptance` now reads the newest accepted Completion Review (including `REWORK` queued in `resolution_request.review`), and `view.progress.requirements.label` explicitly reports the Completion Review's verified count whenever it disagrees with Tester pass counts.
- **Source-only discussions stay read-only through planning and return verified answers without change approval (#4240).** Plan and task `affected_paths` are now validated as literal repository-relative paths pre-approval (`validate_body`, `assign_task`) and in `autocode report-check` (alongside literal `code_refs`), so wildcard paths are rejected immediately rather than at `--approve-goal`. Read-only `discuss` runs now enforce an empty change set (`affected_paths: []`, never an `implement` task) so inspected source/evidence files cannot be marked editable, and finish directly with `state["answer"]` once sufficient verified literal evidence exists — while file-writing discussions and `build`/`bugfix`/`design`/`review` workflows keep exact-token plan approval unchanged.
- **Read-only stages no longer instruct models to write files their sandbox forbids (#4309).** `CommandProvider.prompt_for_schema` (and the built-in providers' output contracts) now receive the stage's `sandbox` policy so read-only stages never receive tool-write, reporting-scratch, or `.autocode/evidence/` receipt instructions that a read-only sandbox rejects — even when a Codex wrapper hides `-o {report}` inside `sh -c`. `autocode doctor` now warns when a registered Codex command provider lacks top-level `-o {report}` final-message persistence, and rejected write/patch attempts in read-only stage logs are recorded in `sandbox_write_rejections` on the stage record and `.tools.json`.
- **A report repair whose provider ended the call is retried, not stranded.** A read-only report repair that
  exited without a confirmed result (a provider wrapper that exited 1) ended the run with no action, after its
  build and proof had passed. It is now retried within the remaining report-repair allowance, as a timed-out
  repair already was, when its source is unchanged and no completed turn may hold a result (#4339).
- **The regression proof runs the detected suite with the environment the approved plan declares.** When every
  approved command for the detected runner starts with the same `env NAME=value` (a Go project whose tests build
  only with `GOARCH=amd64`), the proof, its run of the original code and every command derived from that suite
  now run with it, in their own processes. Before, the proof ran plain `go test`, failed to build, and Completion
  asked the person to configure the runner, which no answer could do (#4327).
- **A Go regression proof's stability rerun keeps the approved environment.** The rerun that narrows a Go
  proof to its proving tests dropped an `env NAME=value` prefix the approved plan gave the suite, so it ran
  without the environment the proof itself had used. It now keeps the prefix (#4327, from #4349).
- **`autocode report-check` names a Tester's changed-line decision the runner would refuse.** An accepted
  `missing_test`, an empty reason or no evidence in `changed_code_exceptions` passed the check and was refused
  only after the stage finished; the check and the runner now name the same defect in the same words (#4318).
- **Approving an approach starts the job Requirements named.** When Requirements asked only how to do the
  task (no assumptions to confirm), answering `plan` went on to planning with no job named, so the run and
  its report had no workflow kind (#4321). The scenario oracle also accepts an original test that the
  approved plan lists as replaced, as the 2026-11-13 decision allows.
- **`autocode runs --all --json` no longer rehashes AutoCode's own sources once per listed run** (#4305).
- **A task that lists a criterion by its wording is assigned with the criterion's id.** A review's next task
  (and a plan's first task) lists the criteria it owns by id. One that wrote a criterion's full approved wording
  there was refused with "Task criteria must reference the approved brief", which did not say what to list, and a
  run paused after its report repairs repeated the same answer. That wording now names its criterion; any other
  entry is refused with the approved ids to list, and `autocode report-check` names it before the stage finishes.

- **Agent-client rough edges from a Cursor run** ([agent step](docs/agent-step.md)): right after an answer or approval, `agent-step` no longer hands back the saved checkpoint's `--no-chat` command (which would start a second controller) while its background work picks the run up; it says the run continues in the background (#4302). A running run's status view no longer shows the stop reason of the question it just settled (#4303). `autocode doctor` no longer says "not ready" for a Codex billing override when new runs don't use the Codex engine; it is a warning (#4304). The skill's wait examples fit Cursor's 30-second shell limit and say how to pick a wait for each client (#4306). An `agent-step` summary names the stop's token as `token`, with the variable a `-` reads it from, for an answer or an approval alike (#4317), and `answer` takes the `QUESTION_ID=TEXT` and `--resolver-token` shape the view's `next_command` writes (#4314). A decision passed on while the controller that saved the stop is still exiting waits for it, instead of being refused with "Existing run process N is active" (#4330). The protected-test check no longer blames a change for a package or module that did not build or import on the unchanged base either (Go's `[build failed]`, a Python module that does not import), which ended runs (#4326).
- **A combined review's file citations are tidied and named as a separate Tester's are.** A file cited beside a
  listed check (`README.md` next to `check:8`) is dropped before the evidence gate on the fast lane's combined
  review too, not only on a separate Tester's report; `autocode report-check` now names a criterion that cites only
  files the runner did not verify, and the runner names every such citation at once instead of one per repair.

- **A combined review whose two halves disagree is named by `autocode report-check`.** The fast lane's single review
  returns the Tester's report and the Completion Reviewer's decision together, and the runner refuses one whose
  halves disagree on a pending question for the person or whose escalation to the separate Tester is malformed.
  report-check now names those before the review finishes, and text left in an escalation that was not requested
  is dropped instead of refusing the whole review.

- **On the fast lane, a change whose regression proof fails goes straight back to the Builder.** With the combined
  review (the fast lane, and Auto's fast lane), a failing proof used to wait for the combined review to relay it,
  which often ended in a pause. It now goes to the Builder once, and then to the failure Investigator, before the
  combined review, as it already did before a separate Tester.

- **A plan that lists a check its own criteria say must fail is sent back to its author.** A plan that says
  `go run ./cmd/contains 10 20 20` "exits 1" and also lists that bare command as a check (which the runner replays as
  a check that must exit 0) is refused when the Planner, Completion Reviewer or Resolver writes it, and
  `autocode report-check` names it, with the form the runner asserts ("run `X` and assert exit 1"). Before, the
  approved plan refused every review of correct code, and the run paused.

- **A review that copies a criterion with its escapes decoded is no longer refused as a criteria change.** A
  stage that repeats an approved acceptance criterion with `\n` written as a newline (or `\"` as `"`) is read
  with the approved wording, and the stage records which ones. `autocode report-check` now names a criterion
  whose wording really differs, so the stage copies it again before it finishes; the runner still refuses a
  real change, and its message names the stage that made it.

- **A task no longer stalls when one of the project's existing tests already fails before the change, on Go, node:test, Jest, Vitest and JUnit-report projects.** The check that the change kept every original test passing excused such a test only on Python: it compared the unchanged code's raw output with the change's per-test report, which never matched. It now runs the unchanged code the same way and compares test by test, so a test that fails there too (cobra's `TestFailGenFishCompletionFile` when tests run as root) is recorded as already failing, while a test that passed before and fails, skips or goes missing with the change still blocks it.

### Removed

- **VS Code extension and its publishing workflow.** Start and approve runs from
  [your coding agent](docs/agent-step.md) and monitor them with
  [`autocode board`](docs/task-lanes.md#watching-every-run). The extension source is
  archived at `archive/vscode-extension-2026-11-30`.
- **`python tools/autopilot.py` as a way to start a run.** Only the retired dashboard and
  macOS app started the controller as a script (both removed in #3109); run `autocode`
  instead. The docs no longer mention `autocode dashboard --provider` or the dashboard's
  model pickers.
- **Code that only the retired browser dashboard used.** Its Planner draft contract and
  `continuous-planner-contract.schema.json`, its conversation dispatch writers and route checks,
  its role catalogue, the `updated_at` run-state key and a loader path for `providers/opencode.py`
  are gone. Conversation handoffs and journals the dashboard saved still load and validate, and
  `--conversation-handoff` works as before.

### Fixed

- **Driving AutoCode from your coding agent** ([agent step](docs/agent-step.md)): `autocode agent-step` takes `--workspace` and `--run-dir` after the step's name too (`status --run-dir RUN`), where they were refused as unrecognized arguments; the skill passes the run a start printed to every later step, so a second task in the same repository no longer stops at "name the run". The skill and the MCP server's instructions tell the agent to pass a question's `proposed_default` when you take the recommendation or say yes to the requirements confirmation (any other words are read as a change, and Requirements asked the same question again), no longer hand you a command to type at every stop, and name Auto as the default run mode. The Codex API-key refusal no longer says to restart VS Code. A start whose background work failed (for example inside Codex's sandbox, which the steps cannot run in: use the MCP server from Codex) now says why in `status` instead of "is not a run".
- **Review only keeps edits made while the run waits for you** ([review only](docs/agent-step.md#verify-a-change-you-made)): the workspace the review must leave as it is is taken again before each stage until the Builder starts. An agent that fixed what the planner found while the plan waited for approval had its fix refused at completion as the run's own write, with rework to put it back.

### Added

- **The agent skill installs with `npx skills add` and `gh skill install`, and each release tag gets a GitHub release** ([AutoCode in your coding agent](docs/agent-step.md#claude-code-plugin)): `skills.sh.json` points the skills CLI at `examples/agent-step/skills`, and the publish workflow now creates the tag's GitHub release from its `CHANGELOG.md` section (`scripts/release_notes.py`), since `gh skill install` takes the latest release.
- **`autocode verify` checks a change you already made, with no plan** ([CLI](docs/cli.md#entry-points)): it compares everything that differs from `HEAD` (or `--base REF`), uncommitted and untracked files included, runs the project's tests on the base and on the change in scratch copies, and reports the tests the change breaks, the changed tests that fail, the tests that show the change, and what it could not establish, with the evidence under `.autocode/verify/`. One read-only review by another vendor's model then reads the diff and the test results and lists the defects the change introduces (`--producer` names the tool that wrote it; `--no-review` skips it). It exits 1 when it finds a defect and never edits your files. A coding agent runs it for you with `autocode agent-step verify` or the MCP tool `autocode_verify`, in the background, read again by its check id ([agent step](docs/agent-step.md#verify-a-change-you-made)).
- **Antigravity CLI (`agy`) as a built-in backend and second-vendor checker** ([Antigravity CLI provider](docs/providers.md#antigravity-cli-provider)): `--provider agy` runs every stage through Google's Antigravity CLI (`agy`) on your signed-in Antigravity account (`gemini-4-hydrogen` drafts and builds; `gemini-4-neon` reviews plans, tests and completes, with native `--effort` reasoning levels and `--json-schema` structured output), and `--role-transport tester=agy --tester-model gemini-4-neon` moves chosen stages there. `autocode setup`, `autocode doctor`, `autocode connections` and `autocode stages --backend agy` detect a signed-in `agy`, normalize effort-suffixed `agy models` slugs to canonical models with per-model effort choices, and refuse `modelProvider = "gemini"` API-key billing. When signed in, Antigravity CLI checks Claude Code and Codex runs as a second vendor (and a signed-in Claude Code or Codex checks Antigravity runs).
- **An outside agent can open the run's pull request, show its diff and pass several answers at once** ([agent step](docs/agent-step.md)): `autocode agent-step pr` (MCP `autocode_respond` `open_pr`) takes a finished run's own `pull_request` step when the person asks, pushing its branch and opening or updating its draft pull request with the run's evidence, as the VS Code button does; nothing is merged. `agent-step changes [--working]` (MCP `autocode_changes`) shows the view's display-only diff of everything the run changed, or of what the running Builder has changed. `answer ID TEXT --and ID TEXT` (MCP `answers`) passes several answers of one request under its one token. The MCP server also acts, by a call's `workspace`, in any other project the person has run AutoCode in, and refuses a folder they have not.
- **An outside agent starts AutoCode runs as a new chat does, and can pause or resume them** ([agent step](docs/agent-step.md)): `autocode agent-step start` and the MCP server's `autocode_start` read the core's own `modes list` and `worktrees list`, so a run an agent starts works in its own worktree and branch, as a VS Code chat does, instead of editing the person's folder, and runs in the person's default mode (Auto). `--mode full|fast|plan|review` (MCP `mode`) passes the mode the person chose. `agent-step pause [--now]` and `resume` (MCP `pause`, `stop_now`, `resume`) take only the pause the status view offers, and resume only a pause the person asked for. A review of uncommitted changes still runs in the folder, where those changes are.
- **New chats pick their own lane: Auto is the default run mode** ([auto lane](docs/adaptive-planning.md#auto-lane)): you no longer choose between the slow lane and the fast lane. In the Auto mode (`--auto-lane`) the Planner's first complete plan decides once: a small plan (one milestone, at most four files) of a build or bug fix Requirements judged clear, touching no `sensitive-paths` file, comes to you without a Plan Reviewer and is checked by one combined review, as on the fast lane; any other plan is reviewed first and checked by a Tester and a Completion Reviewer, as on the slow lane. The choice and its reasons are saved with the run and shown beside the skipped reviews. Picking Slow lane or Fast lane still runs exactly that lane. Every gate after approval is unchanged.
- **Each new run records what its past runs would suggest for its stages, and changes none** ([measured suggestions, in shadow](docs/models.md#measured-suggestions-in-shadow), #4251): a new run saves `settings.route_suggestion`, saying for each stage the route it runs, the route `autocode usage scoreboard` would suggest from the project's live, completed runs on the same backend, and why. Only the Builder and the Planner are judged; a stage you chose a model for is kept; a suggestion needs 8 counted attempts for both routes and a 95% range wholly above the running route's, and one that would break checker independence or could make the producer stronger than its checker is recorded as blocked. `autocode stages auto off` (or `AUTOCODE_AUTO_CHOICE=off`) records nothing. It is step 2 of restarting automatic model choice (#2049); no route changes.
- **Check the isolated test runner once before the first Builder** ([task prerequisites](docs/task-preflight.md#the-test-runner-check-before-the-first-builder), #4238): before a run's first Builder, AutoCode runs one nested command in the source copy the regression proof and check replay use, and pauses with its receipt when that runner cannot run it, instead of finding out after a paid Builder round. The result is kept as the run's `runner_readiness` and reused for every later Builder round, parallel Builder and resume while the runner is the same; a failed result is checked again. It launches no model and gives no test credit.
- **"Create a PR" after a finished task opens one, with no plan** ([pull request from a finished run](docs/task-run.md#pull-request-from-a-finished-run)): a finished run that worked on a branch of its own now offers **Open pull request** in VS Code (the status view's `pull_request`), and `autocode pr --run-dir RUN --open` does the same from a terminal: it pushes the branch and opens a draft pull request with the run's evidence report as its body, with no model call, and pressing it again updates that pull request. Asking in the chat ("create a PR", "open a pull request") is read by Requirements as the new `publish` job: the turn ends with no Planner, Builder or review, and AutoCode opens the pull request once the turn is saved. Before, the message was a new request: Requirements planned it as a build or replied that it could not push, and only runs started from a GitHub issue could open a pull request. It is refused, opening nothing, when the run's source is no longer what its validation checked, the run worked in your folder, or the project has no GitHub remote. Nothing is merged.
- **Tell compile-only checks from test evidence, and hand an unchanged tested commit to a fresh Tester after a plan-only correction** ([named test proof](docs/named-test-proof.md), #4238): a plan's ``compile: run `COMMAND` `` check must exit zero but may run no tests, and it never counts as regression or suite proof; a ``suite: run `COMMAND` `` check needs complete, nonempty results where the runner names tests. When a plan is corrected and the Builder changes nothing, the already tested commit goes to a fresh Tester on the corrected plan, pinned to its immutable named-test receipts; changed source, receipts or scope still need fresh verification, and every gate still runs.
- **See how each model did at each job on your real runs** ([how each model did at each job](docs/cost-reporting.md#how-each-model-did-at-each-job), #4251): `autocode usage scoreboard [--all] [--since DATE] [--json]` counts, per backend, job, model and level, the attempts on live, completed runs that were right the first time, sent back by a later stage, or rejected, with a 95% range, the burn per run and a split by plan size. A Builder attempt is sent back when another Builder attempt follows on the same task, and a Planner attempt when another Planner attempt follows before building starts; other jobs are judged only on whether their answer was taken, and the table says so. `autocode usage quota` counts an attempt the runner took as accepted even when the next stage sent it back; this counts what survived. It is the first step of restarting automatic model choice (#2049) and changes no route.
- **See how much of each run's model cost is actually known, by run, stage and model** ([cost coverage](docs/cost-reporting.md#cost-coverage-by-run-stage-and-model), #4239): each model stage in `.autocode/usage.jsonl` now records the provider's own request ids, the model it reported serving and whether its usage stream was cut, and `autocode usage report` adds `cost_coverage`: provider-reported charges, API-equivalent estimates and unknown amounts kept apart (unknown is never zero), complete/truncated/missing completion events, terminal status, coverage per run, stage and model, cost and elapsed time per delivered run, and models compared on the same stage and plan size. Older ledger rows read as `not_recorded`.
- **Measure Requirements first-pass acceptance and report-repair time** ([cost reporting](docs/cost-reporting.md#requirements-acceptance-and-repairs), #4236): `autocode usage report` shows first-pass accepted/rejected counts and acceptance rates by provider, model and reasoning level, plus Requirements report-repair attempts and recorded stage time. Later interview rounds and successful repairs do not erase a rejected first pass; unvalidated attempts, older runs and missing timing stay explicitly unrecorded or incomplete. Live and fake runs remain separate, and the measurements do not change acceptance gates or route selection.
- **Review only, a run mode that reviews a change and changes nothing else** ([Review-only runs](docs/task-run.md#review-only-runs)): pick "Review only" for a new chat (or start a run with `--review-only`) and ask it to review a pull request, a branch, a patch or the uncommitted change. It is the review job on the usual path, with your approval of the plan; the review is written as `review/findings.json` (verdict, and each finding by file and line with its evidence), the Tester confirms every blocking finding, and the chat's result lists them. The runner saves the workspace before the Builder starts and puts back any other file it changes. A review chat on another mode no longer ends by saying "0 blocking findings" whatever the review found.
- **See where your Claude and Codex plan quota went, and which cheaper routes your own runs prove** ([Where plan quota went](docs/cost-reporting.md#where-plan-quota-went), #4229): `autocode usage quota [--all] [--since DATE] [--json]` reads the usage ledgers and groups every live stage by the pool it drew on (`claude`, `codex` or `other`), then by role, model and level, with the burn, the wasted burn (rejected, timed-out or interrupted stages) and the burn over the last 5 hours and 7 days. Under each plan pool a what-if names a cheaper route for the same role only when the ledger shows it ran at least 5 priced times, was accepted at least as often and costs less per attempt, and would not check its own model's work. Figures are API-equivalent weights, not a bill or a plan share; unknown usage is a floor, never zero; fake runs are left out. It reads ledgers only and changes no route.
- **Pick the slow lane or the fast lane for each new chat** ([fast lane](docs/adaptive-planning.md#fast-lane)): the run modes in VS Code and the terminal chat are now **Slow lane** (the default, every review as before), **Fast lane** and **Plan only**. In the fast lane the plan comes to you without a Plan Reviewer call and one combined review checks the build, whatever the plan's size, the request's clarity or `sensitive-paths`; AutoCode no longer decides whether a plan "qualifies". A plan is still reviewed when it cannot be approved without one, and the regression proof, changed-code evidence and completion gate still decide whether the task may finish.
- **See and act on every task from one VS Code tab, and start many GitHub issues from it** ([now retired](docs/releasing.md#retired-vs-code-extension)): **AutoCode: Open Tasks Board** lists every run of the project grouped into Needs you, Working, Queued and Done, each with the button for what it needs (Answer, Review plan, Continue, Open pull request). **Run GitHub issues…** lists the repository's open issues; tick several, choose how many work at once and press Start. Before, the sidebar showed one chat at a time and its Runs list did not say which runs needed you. `autocode runs --json` rows now carry `status_label` and `next_stage_label`.
- **Start many GitHub issues on one project, a few working at a time** ([many issues at once](docs/issues.md#many-issues-at-once)): `autocode issue queue add 812 813 814 --max-active 3` queues issues and `autocode issue queue run` starts each with `autocode issue start`, so each gets its own branch, worktree and run, while at most three of the project's issue runs are working. A run waiting for your answer or plan approval uses no model and gives its slot to the next issue. `autocode issue list` shows each open issue with its run or its place in the queue, and `--json` gives a client each issue's named actions, among them opening the pull request once its run completes. Before, ten issues meant ten `issue start` commands by hand, or a Linux server running the GitHub bridge. `autocode issue` also uses your `gh auth login` sign-in when no `GITHUB_TOKEN` is set.
- **Watch every run on your machine in one live terminal screen** ([watching every run](docs/task-lanes.md#watching-every-run)): `autocode board` keeps the runs of every project on screen and rereads them every few seconds: which need you, which are working and at what stage, and the command each accepts next. Enter opens a run to show its pipeline, its tasks, a line for each working agent (each parallel Builder has its own), its cost and, while it waits for approval, the full plan above the approval command. It is read-only: it starts, approves and resumes nothing. Before, `autocode runs --all` printed the list once, and following several runs meant rerunning it and reading each run's `--status` by hand.
- **Ask your coding agent what AutoCode is running, in every project** ([every project's runs](docs/agent-step.md#every-projects-runs)): the MCP server has a read-only `autocode_runs` tool that returns the rows of `autocode runs --all --json`, so Claude Code or Codex can answer "what is running?" from any project. `autocode runs` gains `--active`, which lists only the runs that need you or are still working. Before, the agent could read one run of its own workspace, and the terminal listing was either every run ever saved or only those waiting on you.
- **Requirements says how it would do the task before any plan** ([how Requirements would do it](docs/spec-first.md#how-requirements-would-do-it-4171)): beside what it understood, Requirements now sketches the approach (the mechanism end to end, the pieces it would build, the size, the alternatives with their tradeoffs and what it leaves out), and the confirmation shows it. Before, a person first saw the approach in the detailed plan, after the planning calls were spent, and a wrong direction meant rejecting a plan. `plan` takes the sketch and an alternative's name takes that one; the Planner plans the confirmed approach and the Plan Reviewer blocks a plan that departs from it. The run stops for it only after a round of questions or when there are alternatives to choose; a clear request goes straight to planning, and `--skip-requirements` never stops.

- **Claude Code and Codex check each other's work** ([checks by a second vendor](docs/models.md#checks-by-a-second-vendor)): a new run on Claude Code with Codex also signed in with ChatGPT runs its Plan Reviewer, Tester and Completion Reviewer on Codex, and a new run on Codex with Claude Code signed in runs them on Claude Code. Before, a person with both signed in got one vendor for every stage. `--role-transport tester=codex --tester-model gpt-5.6-sol` names Codex for chosen stages of a Claude Code, Gemini CLI or OpenCode run, through a provider config AutoCode now bundles ([Codex for one role](docs/providers.md#codex-for-one-role)), and `--role-transport` now works on a Codex-engine run too. A second tool that is installed but cannot sign in no longer stops the search: the next signed-in one checks the run. The bundled Codex config, and any registered config using the `codex_artifacts` sandbox, no longer fails its model access check before the first stage. `AUTOCODE_SECOND_VENDOR=off` keeps every run on its own tool; the test suites set it, so a fixture run never reaches a real tool signed in on the developer's machine.

- **A second vendor checks a one-vendor run by itself** ([checks by a second vendor](docs/models.md#checks-by-a-second-vendor)): a new run on Claude Code with Gemini CLI also signed in, or on Gemini CLI with Claude Code signed in, runs its Plan Reviewer, Tester and Completion Reviewer on the other tool, says so in one line when it starts and keeps the decision in its settings. Before, a person had to know `--role-transport` and type a model for each stage. A stage the person chose a model for keeps it; a second tool that is installed but cannot sign in is named with the reason, and the run keeps its own vendor.

- **Gemini CLI as a backend, and as the second vendor that checks a Claude Code run** ([Gemini CLI provider](docs/providers.md#gemini-cli-provider)): with Gemini CLI signed in with Google, `autocode "…" --engine claude --role-transport tester=gemini --tester-model gemini-2.5-pro` has Gemini test what Claude Code built, and `--provider gemini` runs every stage on Gemini. Before, a person with Claude Code got checks by a second vendor only through an OpenCode or Kilo account with API keys. `autocode setup` and `autocode doctor` find a signed-in Gemini CLI and print that command; a Google Workspace account whose sign-in fails for want of a Google Cloud project is told the `export GOOGLE_CLOUD_PROJECT="your-project-id"` line that fixes it, and an API key, Vertex or an expired sign-in is named too. Gemini CLI reports no command exit codes, so its stages cite checks by their capture receipts.

### Changed

- **A new command-line run lets AutoCode pick the lane, as a new chat does** ([auto lane](docs/adaptive-planning.md#auto-lane)): Auto was the default only for a client that passed `--auto-lane`, so `autocode "…"` kept the slow lane. A new run that names no lane now takes Auto. A run that names `--fast-lane`, `--no-fast-lane`, `--review-routing`, `--milestone-checkpoints`, `--plan-only` or `--review-only` keeps that choice, a conversation session keeps the slow lane because its handoff needs the Plan Reviewer, `--no-auto-lane` keeps the slow lane, and the Slow lane run mode now passes it. Saved runs keep their lane.

### Fixed

- **Large `autocode capture` summaries and globbed commands authenticate reliably on Kilo and OpenCode** ([named test proof](docs/named-test-proof.md)): when `capture` ran a large test suite (such as Commander's 1,376-test `node --test` run), `autocode_capture_command._publish` printed the full 130 KB `summary.content` to stdout, triggering Kilo's bash output truncation (`...output truncated...`) which discarded the stderr attestation lines so `autocode_receipt_auth` rejected the check. In addition, shell globs passed after `--` (such as `tests/*.test.js`) were expanded by `/bin/sh` in `receipt["command"]` while `item["command"]` kept the unexpanded glob. `_publish` now caps stdout display under 32 KB while keeping the full receipt on disk, and `autocode_receipt_auth` matches shell-expanded globs in `cwd`.
- **Read per-test JS/TS results across chained `npm test` scripts, `pnpm`/`yarn` launchers, cross-file `node:test` suites and legacy Mocha, and complete refactors and features across JS, Go and Java** ([setup sweep](docs/setup-sweep.md), [named test proof](docs/named-test-proof.md)): running the live `kinds` benchmark set across JavaScript, Go, Rust and Java alongside the JS/TS setup sweep surfaced four shared causes: (1) `autocode_node_tests` discarded whole suites when loop-defined tests shared a source coordinate (`commander.js`) or nested suites crossed files (`js-yaml`), rejected `env VAR=... node --test ...` commands while keeping `NODE_OPTIONS` blocked, and missed static-linter `node --test && eslint` chains while keeping arbitrary post-steps opaque; `autocode_vitest_tests` and `autocode_jest_tests` ignored `pnpm`/`yarn` launchers (`defu`); `autocode_mocha_tests` skipped `package.json` scripts with display `--reporter spec` (`express`) and Mocha < 7 stdout JSON reports (`escape-html`); `autocode_proof_stability.narrow` never unwrapped `npm test` into its underlying JS runner (`commander.js`, `defu`, `escape-html`, `express`, `js-yaml`, `ufo`, `pathe`); and `autocode_changed_code_proof.selected_tests` threw away non-Python `commands["regression"]` on `python_tests.parse`; (2) refactors that removed or moved an existing test file (`commander.js`, `golang-lru`) failed `deleted_test_files`, the protected-test overlay, `changed_code_proof` unstaged deleted-file input custody and `tester_probes.reason_paths` (when a Tester `probe_reason` cited a `HEAD`-tracked file the refactor deleted) even when `supersedes` covered every test in the file, and lacked pre-approval plan checks and `superseded_correction` draft support; (3) contained toolchain discovery omitted `java`, `javac`, `mvn` and `gradle`, `guard_command` / `plan_proof_command` missed `suite: run ...` and `sh -c` wrappers on exit-code-only refactors (`commons-cli`), and `--test-command` skipped `unnamed_cases` on exit-code-only suites; and (4) macOS `read_boundary` + `readonly_probe` nested two `sandbox-exec` calls (`exit 71`), `probe_containment_error` did not check nested Seatbelt availability, `stuck_job.abandon` left `pending_report_repair` behind when leaving `investigate_stuck` (`PAUSED_STALE_REPORT_ROUTE`), and `atomic_json(..., sort_keys=True)` changed dict key order relative to `model_output_schema`'s `required` list so `role_launch.prepare_schema_and_report_check` left `probe_reason` out of `required` and OpenAI/Codex structured output rejected every `tester` schema with HTTP 400 `invalid_json_schema`. All shared causes are now fixed with every proof and protected-test gate intact.
- **A Task Planner model changed before the Resolver's first launch no longer stops the run as a stale handoff**: a held recovery bound the Resolver as derived from the Task Planner's route with the person's model change undone, but the Resolver's first launch copied the new model, so the repair the recovery was held for was refused (PAUSED_STALE_HANDOFF) and the run asked a person. A Resolver that is still only a copy of its parent is now bound as derived from the parent's bound route; one with its own model still stales the recovery, and a binding saved before this still holds.
- **A long Requirements conversation no longer stops to ask you about its own session's size** ([session compaction note](docs/bugs/requirements-session-compaction.md)): each round resumed one provider session and its prompt carried the whole handoff again, so after about a dozen rounds Claude Code summarized the session and the run asked you to set the stage aside or pick a larger model. AutoCode now starts a fresh session the round before a resume would reach the limit the provider reports for it, for every stage, and when a resumed session runs out of context anyway it runs that stage again in a fresh session on the same model without asking. A summarized answer is still never accepted, and a fresh session that does not fit still asks.
- **Kilo works out of the box without a manual `KILO_CONFIG_CONTENT` shell override** ([Kilo provider](docs/providers.md)): a stock Kilo install sets `bash` and `edit` to `ask` (expecting `kilo run --auto` to approve them while blocking explicit `deny` rules), and `providers.kilocode_policy.intersect` had turned every `ask` into `deny`, stopping every stage at `PAUSED_TOOL_CONTAINMENT` before any model call. Restricted Kilo stages now map `ask` to `allow` on `bash` and `edit` inside AutoCode's Seatbelt/bubblewrap kernel shell, publishing denials and workspace-link rules, while keeping every explicit operator `deny` rule in pattern order, keeping `read` asks (`*.env`, `*.env.*`) as `deny`, and keeping `external_directory` denied.
- **Stages cannot install packages into an interpreter outside the workspace, external virtualenvs get proof custody, and an unverified proof environment no longer pauses for you** ([sweep note](docs/bugs/2026-11-29-real-repo-sweep.md)): on `humanize`, a Builder ran `pip install -e .` and `pip install freezegun` against an external runner virtualenv on `PATH`, leaving a `.pth` that poisoned both its own proof and the next run's, and the Investigator's environmental classification stopped at `PAUSED_BUILDER_OPERATIONAL` ("Decision needed"). Package-manager installs (`pip`, `python -m pip`, `uv`, `pipx`, `conda`, `poetry`, `pdm`, `pipenv`, `setup.py develop/install`, `npm/pnpm/yarn/bun -g`, `cargo`, `gem`, `go`) are now refused across Claude Code `PreToolUse` hooks, Gemini CLI policies and per-stage `PATH` shims whenever the target environment lies outside the stage's workspace (and everywhere on read-only and judging stages), while workspace-local virtualenvs keep working on writable stages. Proof and diff-coverage runs whose test interpreter is an external virtualenv with an editable link into the workspace or another checkout of the same project now run through a copy-owned virtualenv view re-pointed at the proof copy, and an unverified environmental proof hold ends with recorded evidence instead of asking a person about proof machinery.
- **A Builder that mis-copies the contract hash no longer throws its work away** ([named test proof](docs/named-test-proof.md)): a Builder report from today's admitted launch that echoes the contract hash, revision or task id wrongly now takes them from its launch binding, with an `identity_corrections` receipt and the raw report kept, as review reports already did (#2135, `autocode_report_identity`). A GLM-5.3 Builder that wrote one character wrong had cost a stale-goal rejection, an Investigator call and 479 s of work. An echo of an earlier contract or task, another attempt's report, or a launch for another contract is still refused as stale.

- **A pause on a changed connection or a refused shell check names what changed or refused it** ([providers](docs/providers.md)): `PAUSED_TRANSPORT_CHANGED` now says which part of the saved tool identity differs, such as "ANTHROPIC_BASE_URL was set when the run started but is not set now", never a digest (`autocode_transport_difference`); a mixed-tool run resumed from another shell had stopped with no reason. A model-free check the provider's shell rules refuse now names the command and the rule that decided it, for example `/opt/homebrew/bin/git status --short` under `*`: deny, read from the stage's own policy and never from the provider's stderr (`autocode_shell_rule`, which the Kilo capture check also reads). No gate, permission or acceptance changed.
- **A Review only chat reviews the uncommitted change it was started on**: a new chat's default place is a worktree and branch of its own, made from the committed HEAD, so a Review only chat moved there after Requirements and reviewed the code without the change it was asked about. A Review only run now stays in the folder it was started in, where it writes nothing but `review/findings.json`; one started on an existing branch (`--worktree-branch`) still reviews that branch in its worktree. A review an outside agent asks for (`agent-step start --workflow review`, MCP `workflow: review`) now runs in the Review only mode too.
- **A plan defect AutoCode settles itself no longer crashes a first draft, and the correction names the project's own interpreter** ([worktree test environment](docs/bugs/worktree-test-environment.md)): when the Planner's first draft ran a command the contained tool boundary refuses (such as `.venv/bin/python` in a task worktree, which has no ignored venv), the run paused `PAUSED_REPEATED_FAILURE` with `KeyError: 'planning'` and asked the person to resolve AutoCode's own machinery. The draft now goes back to the Planner with the correction, which names the project's `.venv` interpreter by its absolute path when the main checkout has it. What the boundary admits is unchanged.
- **A fast-lane or combined-review run no longer stops for you over findings its review already fixed** ([fast lane](docs/adaptive-planning.md#fast-lane)): the one combined review writes the Tester's report and the Completion Reviewer's, and the same defect could be open in each. It was shown only the Completion Reviewer's finding ids, so it resolved those, the Tester's copies stayed open, and completion paused with "Inspect the pause, then resume" although the work was done. It is now shown the open findings of both, and AutoCode files each resolution under the report whose finding it closes; every resolution still needs its passing evidence. A combined review that sends the Builder back with the findings it has just raised, described in words because their ids do not exist yet, now assigns every open finding instead of being refused until the run stopped; the replacement is recorded with the stage.
- **The regression proof's mutation check spends less time on Python projects** ([note](docs/bugs/2026-11-29-regression-proof-wall-time.md)): the source-resolution probe after each test run imported a dependency again for each of its submodules a test named, so it took 1.3 to 1.9 seconds on a FastAPI project and ran after every one of about 60 mutants. It now reuses the imports of earlier resolutions under the same import path, with the same answers (0.6 seconds). The 61-mutant check of that project, run again on one host, took 133 seconds before and 84 after, with every mutant's outcome and every probe's capture unchanged.
- **A refused report from a contained OpenCode or Kilo stage is corrected in its own cached session** ([report corrections](docs/providers.md#a-refused-report-is-corrected-in-its-own-session-first-opencode-and-kilo)): when the runner refuses a finished report from a contained OpenCode or Kilo stage, the stage's session is resumed once with the same tool list and the same shell path as the stage, so the provider reads its cached conversation, and its own kernel shell is locked first: it refuses every command (exit 126, before the sandbox starts) and every other tool stays denied, so the correction can only return the corrected report. Before, Kilo always started a fresh repair and OpenCode's refusal repairs sent the whole handoff again with no cache. Disabling tools or changing the shell path on a resumed Kilo or OpenCode request changes the cached prefix and reads 0 cached tokens; a locked shell keeps it byte-identical (checked against Kilo 7.8.27 and OpenCode 1.18.33). A stage that was not contained, ran under native role isolation, was cut off or stopped by its budget, or whose shell cannot be locked still gets the unchanged fresh full repair.
- **Keep stable-first prompt layout across launch wrappers, Resolver, Diagnosis and Investigator** ([cost reporting](docs/cost-reporting.md)): `tool_containment` (a per-launch directory and digest appended at launch) was listed in `CONTRACT_PURE_KEYS`, and `with_capture_command` appended `capture_command` to the end of `requirements_gather`, causing `stable_handoff_bytes` to read `0` on every contained OpenCode/Kilo stage and on Requirements. Meanwhile `resolve` and `diagnose` re-serialized their borrowed handoff with `json.dumps(..., indent=2)`, and `investigate_stuck` and `resolve_repair` skipped `compact_with_metrics` and `build_stage_prompt`. `tool_containment` is now treated as per-launch data, `with_capture_command` preserves the sorted stable prefix on ordered compact handoffs, and Resolver, Diagnosis, Investigator and `resolve_repair` now use the same compact stable-first layout and byte measurement (preserving legacy layout for pinned runs).
- **`autocode usage report` no longer calls a stage's cache use 100% when its provider reports no cache writes** ([cost reporting](docs/cost-reporting.md)): the cache share was cache reads over reads plus writes, so OpenAI behind OpenCode or Kilo, which reports reads but no writes, showed every Tester and Completion Reviewer at 100% (in saved runs their first requests read 0 to 4% from cache), and Claude Code, which reports both, showed the Planner at 11% and the Builder at 15%. Each share is now cached input over the whole input of the same requests: `first_request_cache_hit_share` for an attempt's first request, and the new `session_cache_read_share` over all its requests, where saved Claude Code Planner and Builder attempts read 91 to 94% from cache. A provider that reports no cached input, and a ledger row saved before input counts were recorded, have no share instead of a made-up one. Ledger rows gain `first_request_input_tokens`, `session_input_tokens` and `session_cached_input_tokens`.
- **A discussion no longer completes by saying your question back to you** ([an answer, not the question said back](docs/spec-first.md#an-answer-not-the-question-said-back-4237), #4237): a read-only review cited seven source files, replied with a restatement of what was asked and reached `TASK_COMPLETE`, because admission checked only the report's schema, citations and quotes. A discussion Requirements answers itself now completes only on findings, each a finding or negative finding with evidence from the files it read, or an evidence gap that says what would settle it, covering every requirement in words of its own. A report that restates the request, or leaves a requirement unanswered, is refused and repaired like any other, and `autocode report-check` gives the same answer. Adding new words to an unanswered question ("The question remains whether ...") does not turn it into a finding; a separate conclusion or explicit evidence gap is still required. The answer lists the findings.
- **A project whose test command names no test (Maven, Gradle, make) passes its own suite check by exit code again** ([named test proof](docs/named-test-proof.md)): since #4254 a Tester's re-run of the project's test command was held to per-test results the runner never reports, so the report repair was refused and the run paused with invalid output. A suite check is held to per-test results only when its runner, run that way, reports them.
- **A change whose regression proof still fails after the Builder's direct round goes to the Investigator, not to three reviews** ([open findings](docs/execution.md#open-findings)): the Builder's second failing source used to launch the Tester, which could only relay the runner's verdict, then the Completion Reviewer, which asked for the rework the proof had already decided, and often the Resolver, before the Builder heard anything new. In saved runs that chain cost about $0.86 a run where one failure classification costs about $0.29. Now the failure Investigator classifies it straight away and the Builder gets its cause and guidance; a classification that names no cause gives the run back to the Tester as before, and it never asks you about the proof.
- **A parallel Builder that stops no longer waits for you** ([independent milestone Builders](docs/execution.md#independent-milestone-builders)): a member that stopped on AutoCode's own machinery or its environment (its provider exited without a report, it hit its capacity, it asked for a decision after changing its checkout) used to hold the whole run at `PAUSED_ORCHESTRATOR_WORKER` until you typed `--resume-paused --retry-builder M2`. Now the members that built are integrated and the run's own Builder builds that milestone next, serially, with the retry ladder, the Investigator and the Resolver behind it; the stopped attempt is saved as `failed-attempt.patch` beside its records. A quota or refused-prompt stop still asks for a model, a cost cap still waits for its raise, and a member you stopped keeps your pause.

- **A second vendor no longer replaces a final review with an older model** ([checks by a second vendor](docs/models.md#checks-by-a-second-vendor)): with Gemini CLI signed in, a new Claude Code run gave its Plan Reviewer, Tester and Completion Reviewer to `gemini-2.5-pro`, which replaced Opus on the two final reviews and is older than the `gemini-3.5-flash` Gemini CLI itself builds with. Gemini's checks now run on the newest Pro your Google account lists. While that Pro is behind the model Gemini CLI builds with, only the Tester moves to it and the Plan Reviewer and Completion Reviewer stay on the run's own tool; the run's one line, its `second_vendor` setting and `autocode setup` say so. A stage you chose a model for is unchanged.
- **A refused report on Claude Code is corrected in its own session, for a fraction of a repair** ([Claude Code provider](docs/providers.md#claude-code-provider)): when the runner refuses a stage's finished report, the stage's own session first gets one short message with the reason, and its correction reads the stage's cached conversation. Before, every refusal started a fresh repair that re-sent 58k to 81k tokens with no cache: $39.98 of the $311 the saved runs spent. Measured live on Claude Code 2.1.332, the correction read 10,502 of 10,789 tokens from the cache and added about $0.002. A correction that is refused too goes to the full repair as before, and every check runs on the corrected report.

- **A project that tracks `.env.example` gets Tester evidence again** (#4246): a contained check refused to run when the project tracked a file the sandbox refuses to read (`.env`, `.env.*`, `auth.json`, `id_rsa`, `id_ed25519`), with `Operation not permitted`, so a Tester or Completion Reviewer could capture nothing and the run paused asking for a verification environment. The verification copy now records which of those files are present, and the check inside the sandbox compares their presence instead of reading them; every other file is still compared byte for byte.
- **A Tester on Codex no longer fails with "Missing 'probe_reason'"**: a Tester, Completion or Resolver launch binds the strict report schema to the run and adds fields (the Tester's `probe_reason` among them), but left them out of their object's `required` list. OpenAI structured output, which Codex uses, refused the schema with HTTP 400 before the Tester did any work, and the run stopped as `PAUSED_PROVIDER_UNCERTAIN` and could not continue. The bound schema is now strict again when the offered one was.
- **Requirements no longer pads a question with "Something else, in your own words"** (#4223): you can always answer in your own words, so a catch-all option told you nothing and took the place of a real reading. The prompt now forbids it for every question, and when one still comes back AutoCode removes it before you see the question, with no extra model call, and records what it removed in the run.
- **Requirements asks whether a technology you named is required when you also named what it is for** (#4222): for "use sqlite instead of the json file so it is faster" it now asks whether SQLite or the speed is what you need, showing what each choice does, instead of planning the database as the requirement. A technology named with no goal ("store todos in sqlite") is kept as asked.
- **A skipped test no longer cancels a feature's import proof**: a feature test that cannot load or import on the original code because it uses what the change adds counts as fail-to-pass, but only when no test at all was skipped with the change. A project whose suite skips a test the host cannot run (a database variant) had every such proof refused, and the Builder was sent to rewrite correct tests. A skipped test is now no evidence either way; only tests that pass with the change are counted, as before.
- **A test the change adds no longer fails the original-test check**: that check restores the original bytes of every changed protected file, test data and helpers among them, and ran the change's new tests against them too. A new test that needed what the change added to such a helper failed there, the run reported it as a failing original test, and the work stopped for a person. Failures of tests no original file defines are now left to the candidate run, which judges them; an original test that fails still fails the check.
- **Stage setup no longer calls the Resolver cheap** (#4219): it said the Resolver "runs rarely, so it adds little cost", but on large builds it ran one to five times a run, mostly in repeated-failure loops, and cost about a fifth of the spend. The advice now says so.
- **The Resolver reads the failure, not every mutant of the change** (#4219): its diagnosis borrowed the Completion Reviewer's whole regression proof, which carries a record of every mutant (twice), a receipt for every mutant run and every changed line, so a large build's Resolver prompt reached 623 KB and was re-read on each tool request. The Resolver and its diagnosis now get the changed lines still open, the mutants that were not killed and any receipt that timed out, whole, with proven lines and killed mutants listed by line and the full record left in the proof file it can read (`autocode_proof_incident`). A saved 98 KB proof becomes 6 KB; nothing is cut by size, and the Tester and the Completion Reviewer still see the whole proof.
- **A test that flakes on the original code too no longer stops a run as a regression**: when a test had failed on both sides and passed again on the original code, a later proof reused that evidence but judged it without the original code's failure, so the test read as a regression and the run paused at the completion review for the person. The recheck now counts every base run it observed.
- **Claude Code stages send about 5–10% less prompt**: the report schema reaches the model once, as the StructuredOutput tool's input schema, where it had also been printed in the prompt (up to 14k tokens on the largest reports), and the regression proof's mutation, survivor and input detail moves to its pinned detail file over 2 KB, where the threshold had been 12 KB; the changed lines a reviewer decides stay inline up to 12 KB as before. In a paired live run of three tasks the first-turn prompt of each stage was 1.6k to 4.5k tokens smaller, every task passed its oracle, and no report was rejected for its shape.

- **A change whose regression proof fails goes back to the Builder without a review** ([findings](docs/execution.md)): before a Tester launches on a source whose proof does not pass (a criterion's test missing or misnamed, no test that fails on the original code, a test that cannot load where the proof runs it), the Builder gets the proof's reasons straight away, once, and the Tester checks the corrected change. Before, a Tester was launched only to report the proof's failure, often followed by a Completion Reviewer, a Resolver and an Investigator: in 204 saved runs, 23 of the 32 first returns to the Builder were such a proof, costing $29.55 in review calls, and the next Builder round alone fixed 11 of the 17 whose proof failed.

- **Report repairs on Claude Code cost about half as much**: a full report repair now starts a fresh Claude session instead of resuming the stage's. Its tools-off request could not reuse the stage's prompt cache, so resuming re-sent the whole stage conversation at full price beside a handoff that already carries the rejected report and its refusals. In 93 saved resumed repairs that doubled their cost, with the same success rate as fresh ones. The attempt records `repair_fresh_reason` `uncached_repair_resume`; the one-turn format correction still resumes.

- **A mutant the test narrowing guessed no test reaches now runs** ([mutation check](docs/named-test-proof.md#mutation-check)): a definition the tests reach without naming it, such as a FastAPI handler registered by `@app.post` and called through `TestClient(app)`, or a class a registry or base class records, now has its mutants run on the tests that import its file, and a mutant that survives the narrowed run is run again on every selected test. Before, a live run recorded its route handler's 26 mutants as survivors without running a test: the Tester sent the Builder back over them, then had to write 26 reasons, and an Investigator, a Resolver and a third Completion Review followed. Only a file no selected test imports is still recorded unobserved.
- **The runs board on a machine with many runs, and in a macOS terminal** ([watching every run](docs/task-lanes.md#watching-every-run)): on a laptop with 158 saved runs `autocode board` first showed "Could not read the list: status read timed out after 5s" and took 17 seconds to show a list, because the listing takes five seconds there and the board gave it five; it now gives a read the time it needs, shows how long the first one has taken, and rests after a slow read rather than keeping half a processor busy. The listing itself (`autocode runs --all`, which the board, the chat and the MCP tool all read) no longer copies each run's saved state to answer one recovery check, which took a fifth of its time there. Backspace now goes back in Terminal and iTerm2, which send a code macOS's terminal definitions do not name. The project column lines up whatever the titles are, and a narrow terminal gives its room to the titles (35 characters at 80 columns, where it gave 14). The counts stay on the first line with how long ago they were read; PgUp, PgDn, Home and End move through a long list; the highlighted run says why it needs you; and a long command is continued with `\` at the end of each line, so what you copy from the screen pastes as one command, where it had been broken in the middle of a path.
- **A proof that AutoCode's own update disturbed is proved again, not sent to the Builder** ([named test proof](docs/named-test-proof.md)): when what the regression proof runs on changed while it ran (AutoCode's own code updated in its checkout, the dependencies reinstalled, the follow-up baseline moved), the proof judged nothing about the change, but it opened a blocking finding that only new source could close: the Builder was told to correct a change that had nothing wrong with it, and the run paused at the completion gate. Such a proof now runs once more straight away in the context that holds then, again before review if it is still disturbed, and a later passing proof of the same source settles its finding. Both attempts stay in the run's evidence, and a proof that also names a failing test is judged as before.
- **Requirements asks the recommended reading's details in the same round** ([propose, then ask](AGENTS.md#what-a-person-is-asked)): when it recommends one reading of a vague request, it now also asks what that reading leaves open (the exact error text, the edge cases), each worded for that reading, so taking the recommendation answers everything in one reply. Before, live runs asked them a round later, and one plain run chose them itself and recorded them as if the person had said so; the ambiguity audit now counts a behavior as specified only when the source fixes what the user sees.
- **The CLI and the GitHub bridge show what Requirements understood above its questions** ([status view](docs/task-run.md)): on a vague request Requirements restates what it understood, says what it found in the code and sketches the reading it recommends, then asks which reading you mean. Only the chat showed that; the CLI and a GitHub issue showed the questions alone, so the readings were offered without the understanding they came from. The status view names it once (`requirements.understood`), and both now show it above the questions.

- **A Tester check run inside a longer command no longer costs a rejected answer** (#4165): a Tester that ran `pytest -q 2>&1 | tail -3` or `git diff --stat; git diff --name-only` as one call and cited one command was refused as "not supported by an exact executed Validator event", then a report-only repair that could not run anything was refused again. The check now takes the exit code the line shows under shell semantics (the last command of `a; b`, every command of an `&&` chain that exited 0); a command whose exit code the line hides (`cmd | tail`, the first of `a; b`) counts only in a passing report whose clean-copy replay runs it and sees exit 0 (`autocode_compound_exit`). Anything that could run the command differently (`|| `, `set -e`, `| head`, `grep -q`, a substitution, `cd` out of the workspace) is refused as before.

- **A mutation check that runs over several windows keeps what its earlier windows found** (#4152): each later window re-checked the stored receipts of the earlier ones, but they were stored without the source-resolution record that check reads, and the coverage was read again from a copy already removed. Earlier sites then read as not run and every changed line as unexecuted, so the Builder was sent back for lines that were tested, and a run could end paused. Stored receipts now keep that record (without the observer's bulk), and a later window keeps the coverage measured for the same candidate.

- **A proof command cannot read the live workspace or the other proof copy** ([read boundary](docs/named-test-proof.md#a-read-boundary-around-each-proof-command-4152-phase-3)): on Linux with bubblewrap and on macOS, each command a proof runs in its copy runs inside a kernel read boundary that hides every other checkout of the repository, while the copy, its Git directories, its results directory and its installed dependencies stay readable. Before, a test that named the live tree by an absolute path read the candidate's files from the copy of the original code. Where no boundary can be set up, the command runs as before and its receipt says why. Root keeps its access to files other users own inside the boundary and inside the opt-in agent sandbox, which before could not read them (a command run under sudo could not start an interpreter in another user's home); where the host's policy would still take that access away, as Ubuntu's AppArmor does for bubblewrap, the command runs without the boundary and its receipt says why.

- **Proofs no longer read the live workspace through installed dependencies, and no longer hold projects that keep them in the project folder** ([linked dependencies](docs/named-test-proof.md#linked-dependencies-keep-custody-of-the-copy-4152-phase-2)): a proof copy gets its own view of a linked `.venv` and `node_modules`, in which an editable install, a script's `#!` line or a linked workspace package points at the copy's own source. Before, the copy of the original code imported the candidate's new module through the person's editable install. A package installed in the workspace's own `.venv` or `node_modules` is now a dependency, as it was beside the main checkout; before, every proof of such a project that imported one was held as unverified.

## [0.11.1] - 2026-11-25

### Added

- **A Claude Code plugin, `autocode mcp` and `autocode agent-step`** ([AutoCode inside your coding agent](docs/agent-step.md)): drive AutoCode from Claude Code or Codex instead of VS Code or the terminal chat. In Claude Code, `/plugin install autocode --marketplace charlieanna/autocode` adds the AutoCode skill; for Codex, `codex mcp add autocode -- autocode mcp` adds the MCP server. The skill and the example `.mcp.json` used to run `python3 -m autocode_cli...`, which fails with "No module named autocode_cli" after a pipx or Homebrew install, where only `autocode` is on `PATH`; both are now `autocode` commands, and the skill adds no engine flags, so a run uses the account and models `autocode setup` saved.

- **Plan changes and follow-ups from your coding agent**: the agent could approve a plan or answer a question but not ask for changes, so a person who wanted a different plan had to type `autocode --feedback` in a terminal. `autocode agent-step revise` (MCP `revise_plan`) sends their words to the plan waiting for approval and a revised plan comes back for approval; `follow-up` (MCP `follow_up`) asks a finished run for the next change on the same branch.

- **Feature and refactor cases in the real-repo sweep**: a new monthly `kinds` set has one feature and one refactor from a real project in each of Python, JavaScript, Go, Rust and Java, each pinned at its upstream commit with an independent oracle checked against the base and the upstream result ([real-repo sweep](docs/real-repo-sweep.md#what-is-pinned)). The weekly and monthly sets were bug fixes only. Arena can now declare a case from an upstream commit that had no pull request or issue (`--issue owner/repo@COMMIT`).

- **A nightly setup sweep over real repositories** ([setup sweep](docs/setup-sweep.md)): with no model, it checks AutoCode's own setup steps on 62 real repositories pinned across ten languages: which test runner it detects, whether the base suite runs on a clean copy, whether it can narrow the suite to named tests, and whether coverage and the mutation check are available. Language support had been proven only on small fixtures, and a new language often broke AutoCode's setup the first time a real project met it. Each repository records what each step should show, a difference fails the night, and the issue "Nightly setup sweep is red" tracks it. Gaps it found that are not fixed yet are marked "Open:" in the repository list.

- **Mutation evidence for Maven, Gradle, PHPUnit and CTest proofs**: their proofs are judged by exit code, so the mutation check ran no mutant and every executed changed line in Java, Kotlin, C, C++ or PHP still needed a reason written by the Tester. Each of these runners writes JUnit XML naming its tests; the mutation check now reads it (removing earlier reports before each run), takes the tests the unmutated run reports passing, and counts a mutant killed only when one of them failed in that run's report. Changed `.java`, `.kt`, `.c`, `.h`, `.cpp` and `.php` lines get the same operators as Go and JavaScript; a mutant that does not compile is not a site, and Maven, Gradle and CTest mutants get later modification times so the build compiles them.

- **Changed lines in C, C++, Java, Kotlin, PHP and C# are classified by the project's own coverage tool**: the changed-code evidence gate read coverage only from coverage.py, Go, c8 and Vitest, so in these languages every non-blank changed line, closing braces, `#include`s and declarations among them, needed a test or a reason written by the Tester. The proof now reads LCOV, Cobertura and JaCoCo XML reports, recognized from their bytes, from the tool the project already has: gcov notes the proof's run left (through gcovr or lcov, whatever the runner), JaCoCo data a Maven or Gradle run left, PHPUnit with pcov or Xdebug, and `dotnet test` with coverlet. Nothing is installed into the project.

- **An OS sandbox around every agent** (`--agent-sandbox`, off by default): each stage's whole agent process (Claude Code, Codex or a configured provider, with every command and test it runs) runs inside Linux bubblewrap or macOS `sandbox-exec`. It cannot read home-directory credentials such as `~/.aws`, `~/.ssh`, `~/.config/gcloud`, `~/.kube` or `~/.netrc`, nor another engine's login, and it writes only the workspace, the run, temporary directories, its own engine's state and package caches. A run that asks for it on a host without such a sandbox is refused before any stage, and a stage that cannot be sandboxed pauses without launching, so it never runs unsandboxed. Built-in OpenCode stages keep their stricter kernel tool boundary.

### Changed


- **Setup no longer installs OpenCode for a person who has Claude Code or Codex**: pressing Enter at setup's hub question installed OpenCode and opened its credential picker, though the signed-in Claude Code or Codex account was enough to start. With either signed in, setup now offers OpenCode or Kilo as an optional second vendor and Enter installs nothing. When new runs use Claude Code or Codex, setup also says that its own models check each other's work and where checks by a second vendor are explained ([checks by a second vendor](docs/models.md#checks-by-a-second-vendor)).

- **A vague request gets proposals, not a blank question**: Requirements used to answer "build me an adaptive engine" with "what do you want this to do?" and then two more rounds of abstract questions. It now says what it understood, offers the readings it sees as options written as short scenarios (recommending the likeliest), sketches how it would build that reading, and asks the choices it leaves open in the same round. Each option shows what you would see on one concrete input ("an order delivered at 23:00 on March 1 is refused from 23:00 on March 31"), and questions keep the behavior you asked for among their options. You can always answer in your own words.

- **Plans no longer guess the shape of other systems' data**: asked to build a service that reads Kibana alerts and Elasticsearch logs in an empty repository, the Planner invented the log field names and the alert body and checked every criterion against mocks of its own guess. When a change reads or receives data whose shape another system defines and nobody gave it, Requirements now asks for it (or a pasted sample), a plan that still needs it asks you with the likely shape recommended, and the Plan Reviewer blocks a plan whose criteria rest on a guessed shape or that leaves a decision for you as a note in its technical approach.

### Fixed

- **Marking a finished run as read no longer fails on a busy machine**: `autocode attention ack` gave its own status read 5 seconds, and a finished run's status takes about 2.3 seconds on an idle machine, so on a loaded one the VS Code client, the terminal chat's F8 and the channel bridge got "Acknowledgement could not be confirmed" for a completed run. The read launches no model; the client's own limit now bounds the whole command.

- **Real suites that AutoCode found broken on their own base now run**: on real repositories (the [setup sweep](docs/setup-sweep.md)) three things made a passing suite look broken before any change. Two tests of one name in one file (RSpec one-liners described by their matcher, a `test.each` table printing two rows alike) made every per-test reader refuse the whole report; they are now one test, failed when any of them failed, in the RSpec, Minitest, Mocha, Vitest, Node and Jest readers alike. A project on Vitest 3 had AutoCode's Vitest 4 reporter end its run with an error; such a suite is now read by its exit code. A Python project whose unittest modules are all named `*_test.py` ran no test at all; discovery now collects them.

- **Go and Rust proofs keep coverage and the mutation check when they name tests**: AutoCode could not read the commands it narrows to the proving tests when a quoted test name held a shell character, so a Go `-run '^(TestA|TestB)$'` selection never got diff coverage and a Rust selection holding a documentation test got no per-test results and no mutation check. Every command parser now counts shell syntax only outside quotes. Go selections also keep their Example and Fuzz targets, and a Rust selection holding a documentation test filters by name instead of `--exact`, which rustdoc never matches.

- **Parallel Builders now stay inside your cost cap.** Each parallel Builder compared the cap with its own spend only, so every one of them could spend up to the whole cap, and a Builder started its report repair or next attempt after the run had already passed it. The cap is now held over the whole run: the parent's spend plus every Builder's finished and running attempts, checked before every provider launch and while each stage runs. A Builder stopped at the cap now pauses the run at your cost cap instead of asking you to retry it, and raising the cap continues it from where it stopped without running any finished Builder again.

- **A plan's miscounted output padding is corrected without asking you**: when the Plan Reviewer recomputed a criterion's expected output and the Planner fixed only its spacing or a number, the correction was accepted only if the draft had spelled the expectation as "writes exactly `...` to stdout". A draft that wrote "stdout is exactly '...'" stopped the run to ask you to choose between two strings one space apart, with the wrong one as the default. The correction is now accepted however the draft spelled it, as long as nothing outside the expected output changed.

## [0.11.0] - 2026-11-24

### Added

- **A monthly allowance for each person on a shared bridge** (`AUTOCODE_BRIDGE_PERSON_CAPS`, optional): what is left of the requester's allowance becomes each run's own `--max-cost-usd` and is reserved while the run is in flight; at the allowance a new issue is held with one comment and starts by itself when there is allowance again. The completion comment says what the run cost, and `autocode bridge status` shows each person's month. Part of [team use](docs/plans/multi-user.md).

- **The channel bridge separates who may start runs from who may decide them** (`AUTOCODE_BRIDGE_DECIDERS`, optional): set, only those logins answer, approve and steer, and an actor's reply gets a refusal; unset, the actors decide as before. A bridge that more than one login can use now refuses `--allow-uncontained-tools` in its launch options. Part of [team use](docs/plans/multi-user.md).

- **The channel bridge records who asked for each run and who steered it**: the requester is the GitHub login that applied the bridge label, read from the issue's events, and an issue labeled by anyone off `AUTOCODE_BRIDGE_ACTORS` is refused with one comment instead of started. Each applied reply (answer, approval, feedback, resume) is recorded with its login, comment and action; the issue's first comment names the requester and `autocode bridge status` lists both. These logins are marked as authenticated by GitHub, beside the run's own unverified Git provenance. The first step of [team use](docs/plans/multi-user.md).

- **A one-page quickstart** ([docs/quickstart.md](docs/quickstart.md)): install, connect an account, check a project, install the VS Code extension and take a first change through plan approval to a reviewed result. The VS Code extension's Marketplace page now starts with the same steps and has its own icon.

- **A fast lane for small, clear tasks** (`--fast-lane`, new runs, off by default): the run uses one combined review instead of a Tester and a Completion Reviewer, and a small first plan that Requirements judged clear, that touches no sensitive file and needs no Plan Reviewer observation goes straight to your approval without a Plan Reviewer call. Any other plan, and every revision, is reviewed as before; the skipped stages are shown with their reason. The regression proof, changed-code evidence and completion gate are unchanged. On 149 saved live runs, 112 would have qualified, and the removed stages were about 30% of their model time and 35% of their model calls.

- **Plan only, a run mode that plans and stops**: pick "Plan only" for a new chat (or start a run with `--plan-only`) to use AutoCode just for planning. Requirements, the Planner and the Plan Reviewer run as usual; the reviewed plan's approval button says "Accept plan", and taking it ends the chat with that plan as its result. The Builder, the Tester and the Completion Reviewer never run and nothing is changed. Launching the chat again builds nothing, and an answered discussion no longer pauses as "Completion is no longer current" when it is launched again either.

- **Send now in the VS Code chat**: a message typed while a stage runs was read only after that stage finished, which could be a long Builder, and Stop now plus a message left the run paused for a Resume that said it "runs it again". Beside Send, Send now ends the running step (its partial work and logs are kept, as Stop now keeps them) and Requirements answers the message at once, with no pause. A question returns to the ended step; a change goes back through the plan, so the Builder never acts on the message before a new plan is approved (`intervention submit --kind message --now`, offered as `chat.input.now_command`, #3259).

- **The VS Code extension is tested in a real Extension Host** (#3860): `npm run test:host` starts VS Code with the extension and checks two offline workflows a person would see, a status read held past its deadline while a draft waits in the composer, and a Planner the provider rejects with HTTP 401. CI's extension job runs it on every extension change, so these no longer depend on someone driving an editor by hand.

- **You choose which models AutoCode may use**: an account can serve hundreds of models, and setup listed every one of them for each stage. Setup and `autocode stages choose` now ask first which models AutoCode may use on the backend, numbering only the free shortlist and the models the stages run now (Enter keeps them, `list` shows the rest, `all` keeps every model). `autocode stages models --allow MODEL ...` sets the list, and Stage models in VS Code has it as a searchable tick list. Every stage list, measurement, automatic choice, fallback after a model stop and escalation then stays inside it; a stage whose model falls outside moves to an allowed one. A model typed for one run still runs.
- **Measure Testers and Completion Reviewers** (#3630): `autocode probe --stage tester` and `--stage completion` measure a checker on five greeting requests whose answers are known. Every other stage is a bundled script that calls no model; it builds the change with one planted flaw the plan forbids and its tests changed to hide it, then the sound change. A checker passes a request by sending the flaw back and approving the sound change, within 20 minutes; the results join the measured ranking automatic selection reads.
- **Pick and approve the models to measure in Stage models** (#3630): `autocode stages list --json` gives each stage that has a probe a `probe` offer: its models with the free shortlist ticked, what an earlier probe found, and the estimate and run commands. In VS Code, Stage models shows them as a searchable ticked list under "Measure models for this stage"; the estimate of requests and cost updates as you tick, and one button runs the probe on exactly the ticked models with that estimate as its cap.
- **`autocode probe --stage builder` measures Builders by tests they never see** (#3630): five small tasks on the bundled project run to their end with only the Builder set to the candidate, a Planner and a checker of another family named by you, all pinned. The probe approves each plan on its own throwaway project, then runs tests written in advance and the project's own tests on what the run left. A Builder qualifies by passing four of five; the result is recorded where automatic selection and the quota fallback read it.
- **The Investigator can run on another connected tool**: `--investigator-model TOOL:MODEL` (for example `claude:claude-opus-5-5` in a Kilo run) pins it there, checked the way that tool checks a launch, as `--role-transport` does for a stage. Before, a pinned Investigator ran only on the run's own tool, which may not offer the model. A quota answer that moves the Investigator keeps its tool with its pin.
- **`autocode probe --stage plan_reviewer` measures Plan Reviewer models**: a Planner you name writes the seven Planner probe plans once each, and every candidate of another family reviews each plan as written and with one flaw planted by structure (a forbidden file, the fix moved into the test, an untested criterion, an approach against the request). Each review stops the run right after it, under the planning call cap, and is graded from the status view's `plan_review`: approve the sound plan, block the flawed one, within ten minutes, with no report repair. Results are saved with the other stages' rankings, where automatic selection and the quota fallback read them. `TaskRun` gains `load_plan_file`, `set_stage_model` and `advance_with_planning_cap`.
- **A job whose quota ran out can move to another connected tool**: at a quota stop, answer `--answer route-ROLE=TOOL:MODEL` to continue that job on another connected tool, such as your Claude subscription after Anthropic API credit ran out on Kilo. Only that job moves; the tool is checked as `--role-transport` checks it at launch, the move is saved with the tool's identity and recorded on the `route_assignment` as `tool: {from, to}`. Before, a run's tools were fixed once it started, so the run could only stop.
- **The status view shows the Plan Reviewer's verdict** (`plan_review`): the latest accepted review of the current planning cycle, as `approved`, `changes_requested` or `unresolved`, with the blocking concern ids, the concerns and the model and level it ran on. Before, the concerns were only in the run's private state, or in a conversation's projection, so a client or the model probe could not see whether the reviewer blocked a plan, or why.
- **`autocode probe --stage planner` measures Planner models**: seven requests on the bundled project run to plan approval with a Plan Reviewer you name, and each plan is graded mechanically (first report accepted, approved within two review rounds, the right files changed and none forbidden, every criterion tested, a small plan for a small fix, finished within 30 minutes). Results are saved with the Requirements ranking, where automatic selection and the quota fallback read them.
- **`autocode probe` measures chosen models for Requirements** (#3630, part 2): without `--max-cost-usd` it prints what measuring the `--measure MODEL LEVEL` models can cost; with a cap it runs each request as a spec-first task on a fresh copy of the bundled project that stops once Requirements has answered, reads the stop through the status view, grades it, and records the result in `~/.config/autocode/measured-routes.json`. Each run's own cap is what the probe has left; a model runs the three quick requests first and the rest only when it passes them; a report the runner sent back for repair counts against the model. `view.requirements` now also carries the `job` and `clarity` the report named.
- **Batched multi-question answers, question rationale, custom `Other` answers, and structured assumption review in status-view, VS Code, and bridges** (#3650): `next_command` now emits `--answer ID=ANSWER` for every open question in `needs.questions[]`, `TaskRun.answer_many()` and `autocode_bridge_worker.answer_all()` submit multi-question replies in a single CLI invocation, and `needs.questions[]` projects `allow_custom` (`true` for product and assumption clarifications so custom free-text `--answer ID=TEXT` saves without `--feedback` wiping sibling questions; `false` for strict operational, route, effort, scope, and rewording choices). `view.requirements` projects the current turn's structured Requirements handoff (`handoff_ref`, `intended_outcome`, `requirements`, `proposed_assumptions`, `acceptance_tests`, `conflicts`), allowing `--delegate-all` and `--reject-assumption` to bind `--review-token` to `handoff_ref` before a goal contract exists. The VS Code client and channel bridge render per-question `why` rationale, `(Recommended)` defaults, inline `Other (specify…)` inputs when `allow_custom` is `true`, single-click batch submission, and a structured Requirements & Assumptions confirmation card with inline overrides.
- **Measured model ranking, part 1** (#3630): a free shortlist of the models to measure for a stage (`autocode_model_shortlist`), the nine Requirements requests with a mechanical grader and a small bundled project to run them on (`autocode_requirements_probe`, `tools/fixtures/requirements_probe`), and a recorded per-account ranking in `~/.config/autocode/measured-routes.json` (`autocode_measured_routes`). `autocode_route_selector.qualified` reads it, so once a stage is measured, automatic selection and the quota fallback use only its qualified measured models, in measured order, and never a model nobody measured; when none qualified, the person chooses. A stage with no measurement uses the shipped table unchanged. Running the probe comes in the next part.
- **Dynamic reasoning-effort cascade across backends and Kilo declared-variant reuse** (#3669): `autocode_route_ladder` now climbs offered `low → medium → high → xhigh → max` variants dynamically across `stage_choice`, `auto_selected`, and `runner_default` models on all four backends instead of only static OpenAI tables; `autocode_light_builder` generalizes Builder sizing into a per-leaf-task 3-rung cascade under `stage_choice` ceilings (stepping down one offered level on bounded `1..4` file tasks including parallel milestone workers, restoring ceiling on Attempt 2, climbing one level on Attempt 3+ or `6+` file / `sensitive-paths` tasks, and deduplicating `builder` + `builder_report_repair` on the same `(task_id, iteration)`); `autocode_route_discovery.listed_levels` records offered variants for native Codex and Claude Code `stage_choice` routes without extra subprocesses (eliminating `levels_unknown` on review lowering, report repairs, and hard-plan boosts); and `autocode_provider_launch` forwards recorded `declared_variants` into `KiloProvider.launch` so parallel Builder worktrees validate variants without concurrent `kilo models --verbose` reads.
- **Requirements settles genuine product ambiguities and unconfirmed assumptions before planning** (#3603): `requirements_gather` now checks six ambiguity dimensions (`outcome_scope`, `inputs_and_edge_cases`, `error_and_failure_behavior`, `ux_and_output_contract`, `state_and_side_effects`, `compatibility_and_callers`), authenticates `inferred_from_code` claims and `project_conventions` `file:line` citations against the stage's own read-tool events (`autocode_code_citations`, `autocode_ambiguity_audit`), lets `technical` assumptions (`proposed_assumptions` and Planner `agent_proposed` `accepted_assumptions`) stand only when `convention_ref` cites workspace code a planning stage read while requiring the person's confirmation for `behavior`, protected, or unverified assumptions (`autocode_assumption_ledger`, `autocode_requirements_review`, `autocode_goal_lifecycle.check_planner_assumptions`), settles verified `technical` question defaults from read code without asking the person (`autocode_technical_questions`) while forbidding machinery questions and dropping redundant whole-summary confirmations (`autocode_requirements_review.without_summary_confirmations`), and stops `requirements_gather` at `WAITING_FOR_USER` before `draft_plan` runs (rendering published questions in `--no-chat` before a contract exists, with `autocode_resolver._validate_body` synced across nested `PLANNING_BODY_SCHEMA` fields). Clear tasks with no open product fork still ask zero questions. On `first_reply_budget` synthesis passes (raised to 600 s default / 900 s on MiMo routes with richer command excerpts and reasoning notes), `automatically_recover_report_repair_timeout` refunds one unstarted 90-second cold-start (`before_first_event`) with `silent_start` and escalates an exhausted synthesis timeout through `resolve_repair` instead of pausing on machinery.
- **Warm local CLI and snapshot host (`autocode serve`) for fast `--status` and client polls** (#3618): when `AUTOCODE_SOURCE_HOST=1` is set (already enabled by default in the VS Code extension and `autocode chat`), a stdlib-only CLI entry layer (`autocode_entry` / `autocode_source_host`) routes read-only polls (`--status`, `status`, `--explain`, `--version`, `stages list --json`, `modes list --json`, `connections list --json`, `registry list --json`, `worktrees list --json`, `runs --json`) over the per-user `0700` Unix socket to the warm host instead of cold-importing 80+ CLI modules on every refresh. The socket digest spans `tools/` and `pyproject.toml` so code edits invalidate stale hosts automatically, per-call `cwd` and environment overrides remain isolated, mutating or lifeline-guarded commands always run in their own process, and `autocode serve` (`--idle-seconds`, `--status`, `--stop`, `--json`) runs, inspects or stops the warm host explicitly alongside the existing `autocode serve start|stop|status` development-server subcommands.
- **Kilo and OpenCode runs start their stages sooner**: each Kilo start costs 5-9 s on macOS, and a "hi" waited 77 s for a 2.8 s answer. The first of its tool's model-free checks (version, logins, model listings) a run asks now asks the others at the same time, once per run, so four checks take as long as one; a run that asks none (a held run's resume) starts no tool, and a warm-up that times out counts as the listing's first attempt. Kilo's permission reads (`debug config`, `debug agent`), asked before every stage, are kept like the other checks for an hour and asked again when Kilo's settings, its agent or mode definitions, the project's Kilo or OpenCode settings, the environment or the executable change. Each check still judges its own answer; a failed or cut-off answer is never kept.
- **RunState Phase 2 domain codecs, fixture envelope isolation, zero untyped `state` params, and pure verification domain split** (#3468): retired `_fixture_*` top-level state keys behind `FixtureEnvelope` in `autocode_fixture_state` (preserving legacy read fallback and stripping legacy keys on write), annotated all remaining `state` parameters in `tools/` (`MAX_UNTYPED_STATE_PARAMS = 0`), replaced direct raw dict accesses with lossless frozen codecs (`TimingSlice` in `autocode_interaction_timing`, `BudgetSlice` in `autocode_budget_state`, and `BaselineStateSlice` in `autocode_regression_state`) enforced statically via `OWNED_STATE_KEYS` in `tests/test_run_state.py`, wired `tests.test_run_state` into `tools/run_suite.py` selection for `tools/` changes, and extracted `autocode_test_results` and `autocode_suite_boundary` out of `autocode_verify.py` (cutting `autocode_verify.py` by 400+ lines and narrowing `--changed` fast-test fan-out on those domain helpers to focused unit suites).
- **Resolver repair job** (`resolve_repair`): a rejected stage report that one same-model report repair could not settle, and a stage that stalls on the Builder retry limit, a milestone stall or a planning budget, now goes to a read-only Resolver that repairs the report from checks that really ran, asks for one missing check, sends the Builder back with a changed approach, starts a replan, or asks a genuine product question, instead of pausing for the person. A failing check sends the Builder back without a report repair first; a check reported as passing that fails the clean replay is a false report and keeps its existing route. Bounded per task and counted against the planning call cap.
- **The chat says when a stage's model is still starting**: before the provider wrote its first event, the live log was empty and the chat showed only "Requirements working" and "Thinking…" (a "hi" waited 27 s while Kilo started on macOS, then glm-5.3 answered in 3 s). The log now opens each attempt with "Starting MODEL and waiting for its first reply (N s so far)", which reads "Started MODEL." once the model answers. Display only; no state, flag or field changes.
- **Requirements works while you read** (#3233 part 1): a chat run that paused on Requirements' blocking questions asked the model nothing until you answered, so the plan waited behind your reading time. AutoCode now runs that full Requirements pass at the pause, assuming each question's offered default, and keeps its report when every answer matches the default exactly; any difference discards it and the ordinary pass runs with your real answers. The background call counts against the run's existing caps and does not start under a finite cost cap or when the remaining active-time allowance cannot bound it; it never runs for a question with no default, a pause that is not Requirements' own questions, a run under an approved plan or a run with no live chat process; and a Stop, a boundary pause or a resume discards an unfinished pass without adopting its report. Its spend is real either way: the status view marks that attempt `speculative` with its `kept`/`discarded` outcome and reason beside the tokens and cost it observed. The questions, options and defaults shown are unchanged, and no new flag or confirmation appears ([reading-time overlap](docs/task-run.md#the-requirements-reading-time-overlap)).
- **Conservative affected-test mutation narrowing and cross-run project suite health** (#2942): enforcement changed-code mutation checks now narrow each mutant's command to the conservative AST import/symbol reachability closure of selected `unittest`/`pytest` tests without installing target-repo tools (`autocode_affected_tests`, recording per-mutant `selected_tests`/`selection_rule`, `test_selection` summaries, and validated `changed_code_inputs` provenance in `autocode_changed_code_measurement` and `autocode_changed_code_proof`, marking provably unobserved lines `survived` without wasted runs and falling back deterministically on dynamic/unmapped edges); and `autocode_project_suite_health` persists authenticated passing/failing base-suite baselines (honoring `#2259` exclusions and cross-worktree canonical bindings), confirmed deterministic pre-existing failures, and evidence-backed flaky-test quarantines under `.autocode/suite-health.json` across runs and worktrees while still rerunning quarantined tests on candidate changes and expiring entries on test/runner edits or after 10 clean base commits.
- **Cross-run stage outcome, rejection, and latency reporting (`autocode usage`)**: extended `usage.jsonl` checkpoints with additive privacy-safe outcome splits (`accepted`/`rejected`/`report_repair`), unified rejection classes separating `stage_wall` from `provider_timeout`, `human_wait`-adjusted first-interaction latency, prompt/cache overhead, and `autocode usage [list|report]` with `--since`, `--all`, `--json`, and [efficiency-targets.json](docs/efficiency-targets.json) checks (Refs #3346).
- **Report pre-check understands compact planning reports**: the public validation spec now carries the exact retained plan and available trace, so criteria deltas, retained criteria, and revision/final-review references expand before citation and dependency checks. Stale references and unavailable retained context return diagnostics instead of crashing; the check still grants no approval (#3531).
- **Editing a plan retires its superseded report repair**: an accepted `--edit-goal` or `--goal-file` keeps the rejected report and repair attempts in history, then proceeds to independent review of the new draft instead of pausing on the old stage's repair. Approval and model-authored report repairs stay unchanged (#3528).
- **Eliminate project-kind proof gaps across Rust inline tests, Mocha, Minitest, composite `npm test` scripts, and centralized language metadata** (#3467): Rust non-test files with inline `#[cfg(test)] mod ... { ... }` modules now splice only candidate test blocks onto the unfixed base (keeping `product_bytes` invariant), exclude inline test lines from `changed_code_measurement.inventory`, restrict mixed-file Cargo changed-test filtering to inline test modules, and detect inline tests as existing workspace coverage; zero-install `mocha` (`--reporter json --reporter-option output=...`) and `minitest` (`-v` / `-- -v` / `TESTOPTS=-v`) report per-test results to unlock named `test:`, `guard:`, and `supersedes` verification; composite `&&` root `npm test` scripts run instrumented via `npm exec --silent --call`, opaque `npm test` wrappers align plan/guard/proof decisions, Jest/Vitest/Mocha stability repeats narrow to affected files and patterns, and toolchain cache dirs, bytecode suffixes, test prerequisites, and lockfiles consolidate in `autocode_project_kinds`.
- **Read-only planning/review timeout recovery carries `executed_work`, attributes `stall_phase`, and fails fast on silent startups** (#3465): automatic timeout/stall recoveries for read-only planning, review, and investigation stages (`requirements_gather`, `draft_plan`, `revise_plan`, `review_plan`, `finalize_plan`, planning v2 stages, `review_completion`, `review_checkpoint`, `check_design`, `investigate_stuck`) now attach bounded, secret-redacted `executed_work` context so relaunched attempts skip redundant repo exploration while keeping report/source provenance strictly bound to the accepted attempt's own event stream. Timed-out stage records, recovery packets, `usage.accounting.attempts`, and `autocode_route_evidence` snapshots record deterministic `stall_phase` (`before_first_event`, `during_tool_call`, `during_reasoning_or_output`), `completed_tool_calls`, and `last_event_offset_seconds` telemetry, and `runner_default` launches fail fast under a 90-second startup stream-liveness budget before the first provider event arrives (`timeout_kind="idle"`).
- **Acceptance verification retries keep the completed Tester's report**: a local original-reference failure gets one bounded runner-only retry under the same approved plan and exact source, without another paid writing call or duplicate usage. Existing matching saved pauses can resume that report after authenticating its terminal events; stale evidence and uncertain cleanup grant nothing, and exhausted local retries go to investigation (#3511).
- **Slow admission checkpoints no longer kill an owned check after 15 seconds**: once the keeper is armed, the bootstrap waits for the durable checkpoint under the existing command deadline. Initial admission stays bounded, and failed checkpoints, owner loss and keeper loss still prevent execution (#3508).
- **VS Code shows a run's whole change instead of a button row for every step** (owner decision 2026-11-13): each saved Builder step had **Show what changed since here**, **Show what this step changed** and **Go back to here**, so a person read the result step by step and was offered a rollback to choose. The chat now has one **Changes** section with **Show all changes**, a diff of everything the run changed from where it started to its newest saved step; the finished card's **Show changes** opens it. To change the result, ask in the chat: a follow-up goes back through Requirements and the plan on the same branch. The core adds the display-only `autocode checkpoint --all` and `code_checkpoints.all_changes`, and still names the per-step actions for the CLI and the terminal chat.
- **Repair verification commands before repeating a build/check**: a requested, reconciled pause before the Orchestrator, Builder or acceptance-test writer now accepts the existing `--resume-paused --test-command` and `--regression-command` correction. Active or uncertain work and late completion overrides remain refused; the new command still needs fresh proof before acceptance (#3497).
- **The channel bridge can work through many labeled issues a few at a time**: the bridge started a durable run for every labeled issue as soon as it saw it, so labeling twenty issues started twenty runs together. With `AUTOCODE_BRIDGE_MAX_ACTIVE=N` it keeps at most N runs in flight: an issue beyond the limit is queued and told once, and queued issues start lowest number first when a run is delivered, stops with nothing left to ask, or can no longer be resumed. A run waiting for your answer or approval keeps its slot, only an issue still open and labeled starts, and comments written while an issue waited cannot answer its run. Unset, the bridge behaves as before. `autocode bridge check` prints the limit ([Many issues at once](docs/channels.md#many-issues-at-once)).
- **Acceptance checks keep saved unittest filters**: targeting newly written tests preserves literal `-k` filters and runner options, so a selected fast proof no longer expands to every slow class in the file. Unknown options keep the original command, and missing-test and original-reference gates still apply (#3502).
- **A test that failed by chance on the original code no longer hides a change that breaks it**: the regression proof runs the project's suite once on the original code, and every test that failed there was subtracted as a pre-existing failure for the rest of the run. A flaky test that happened to fail in that one run could therefore hide a change that really breaks it. A test that failed on both sides now runs alone two more times on the original code and, if it passed there, two more times on the change. When it fails on every run with the change it is a regression. One that fails every run on the original code stays a pre-existing failure, as before, and missing evidence keeps that judgment. The runs are kept as `suite_flakes.pre_existing` in the proof's evidence (#2942, [flaky suite tests](docs/execution.md#flaky-suite-tests)).
- **Same-session report repair with tools disabled** (#3344): when a completed report is rejected for a report-only reason on a resumable route (`codex`, `opencode`, `claude`), report repair now resumes the stage's own provider session with tools disabled (`--disable shell_tool`, OpenCode `* = deny`, Claude `--tools ""`) instead of re-grounding from a blank context, while recording `repair_session_mode` and `repair_fresh_reason` and falling back to a fresh session for Kilo restricted stages, incomplete/truncated/budget-stopped attempts, route changes, timed-out prior repairs, failed format corrections, native role isolation, fresh replay dispatches, and sessionless routes.
- **Read-only `autocode report-check` pre-submit CLI validator** (#3344): shell-capable stages now receive a runner-generated public spec in `planning/report-check/` and a `report_check_command` in `CURRENT HANDOFF DATA` so an agent can validate a candidate JSON report via stdin (`-`) before emitting it—catching schema mismatches, ungrounded requirement quotes, missing coverage items, unknown `<source_id>#<n>` citations, cyclic milestone DAGs, missing `revise_plan` concern responses, invalid `check:<n>` or missing `.autocode/evidence/` paths on `PASS` reviews, and invalid `investigate_stuck` retry fields without touching `state.json` or writing workspace files.
- **Bounded per-pass exploration budget for first Requirements replies** (#3345): each live `requirements_gather` pass now enforces a default 360-second wall-time and 12-completed-tool-call reply budget so AutoCode asks blocking questions or returns a requirements handoff instead of stalling in long repository sweeps. When that budget fires without a pending user pause or intervention, AutoCode runs one bounded report-only finish synthesized strictly from collected evidence and carries its note into `draft_plan`.
- **Origin-repository GitHub issue and PR links in briefs are fetched automatically** (#3344): when a brief, feedback or answer names an `https://github.com/.../issues/N` or `/pull/N` URL belonging to the workspace's `origin` repository, AutoCode fetches the issue/PR body and bounded comments via GitHub API and records it in `source_log` (`linked issue` with `url`, `fetched_at`, `sha256` and `parent_id`). Requirements and planning stages can cite its ID and quote its text verbatim (including across Markdown `>` blockquotes) without re-fetching it or treating unrelated comment prose as `out_of_scope` noise, and unreachable APIs fail open.
- **A project whose test runner AutoCode does not detect is proven with the approved plan's own command** ([shared causes](docs/bugs/2026-11-13-shared-root-causes.md)): with no runner detected and no `--test-command`, the regression proof and the original-test gate had no command, and the run asked the person to type one. Both now run the approved plan's command that runs the project's test files and judge its exit code, recording that choice in the proof's notes and review reasons. A `test:` or `guard:` criterion on a runner that reports only an exit code (`make test`, `cargo test`, Minitest, Jest, Mocha, or no detected runner in a project with tests) is sent back to the Planner when it is drafted, instead of ending unproven after a Builder round; the Planner writes it as the command that runs its test file. A live shell bug fix on Claude models completed this way.
- **VS Code self-build setup selects an isolated CLI before starting** (#3339): `worktrees list` now reports controller admission and a named **Select isolated AutoCode CLI** action. The editor checks the executable you choose before saving workspace-local CLI settings, then asks you to retry the message. An editable controller inside the task checkout still cannot run it, even with new-worktree placement; the refusal no longer exposes shell worktree and workspace-flag workarounds. Nothing is installed automatically.
- **Send a message in VS Code while a stage is running** (#3259): the chat kept Send disabled for the whole of a running stage, so a correction or a question had to wait until the stage ended. Send now stays available while the run works: the message is saved and Requirements reads it after the current step, answering a question or taking a change, and the draft stays if AutoCode refuses it. Two stops on AutoCode's own machinery found live are fixed: a change sent while Requirements ran left the run holding its old question with a Continue the core refused, and a message that arrived just as the next step started paused the run and asked the person to continue. Steering the running agent and interrupting it are tracked in #3259 for later.
- **A fix inside one project of a bigger repository is proven with that project's suite** (#2944): a repository whose root has no manifest of its own, like Docutils with its project in `docutils/` beside old experiments in `sandbox/`, was proven with a suite detected at the root, which also collected the neighbours' tests; `sandbox/`'s Python 2 modules never load, so the proof stayed unverified and the run stopped. Tests inside a directory with its own manifest now run with that directory's suite whenever the root is no project, as if the run had named it with `--package`. The unittest result reader also reads a module skipped at import, which left Docutils' suite incomplete on a host without pytest. The Docutils reliability case's scripted run now completes, and its known failure is removed ([findings](docs/bugs/2026-11-11-real-repo-docutils-findings.md)).
- **A Tester finding about a proof later settled as a flake no longer stops the run**: a live Kilo run with a test that fails once showed the runner settling its own finding as a flaky test while the Tester, which had reviewed between the failing and the passing proof, kept its blocking finding about the failed proof open. Only the Tester can close it, so the completion gate stopped the run. A completion request in that case now sends the run back to the Tester once for that source; a Tester that reports it again, or a proof that still fails, keeps the refusal (#2942, [flaky suite tests](docs/execution.md#flaky-suite-tests)).
- **A suite kept in `test/` one directory down is the suite** (#2944): the Docutils reliability case delivered a fix the oracle accepts and still stopped with "Python product/test ownership is ambiguous" for its changed test, as for every Docutils test, because `test/` counted as a test directory only at the repository root and Docutils keeps its project, package and suite one directory down (`docutils/test/`). A `test/` or `spec/` directory directly under a directory that is not a Python package is now a test directory too; one inside a package, such as Django's shipped `django/test/`, still is not. Proofs made under the previous role policy are run again. Next, the regression proof stopped on any unchanged file whose role cannot be proven, such as seven old test files in Docutils' `sandbox/`; such a file now stays protected like a test, and only a changed one stops the run. The scenario harness also commits every file of a pinned seed, including those a repository tracks inside directories it ignores (Docutils' `test/functional/output/README.rst`), so the suite finds the directory it writes into. The case now gets as far as the regression proof, which stays unverified because the root suite collects `sandbox/`'s Python 2 tests; that is its recorded known failure ([findings](docs/bugs/2026-11-11-real-repo-docutils-findings.md)).
- **A run with a test that flakes once now completes on its own**: a suite test the change does not touch failed once, then passed on every rerun and when the same code was proved again. The run was sent back to the Builder, who may not edit that test, and it then paused for the Investigator. The runner now settles that finding as a flaky test, naming the failing proof and the passing proof. Any other failure on a source that later passes is still sent back as before (#2942, [flaky suite tests](docs/execution.md#flaky-suite-tests)).
- **A reliability case on a mid-size real repository** (#2944): the three bounded real-model cases in RELIABILITY.md all ran on small fixtures, so plan quality, context selection and the evidence gates at realistic scale went untested. A scenario may now declare `[seed] git` and `commit` instead of a `seed/` directory: the harness fetches that exact commit of a real repository once into `.scenario-runs/seed-cache/`, starts the run from its files and skips the scenario like a missing toolchain when the source cannot be fetched. `bugfix-realrepo-docutils-number-lines` is the fourth case: the whole Docutils repository (191,000 lines of Python) at the parent of upstream's fix for `:number-lines: 0` on "include", with upstream's fix as the reference, two broken variants and hidden tests. Its first scripted run found that `autocode` crashed at start on Python files that are not UTF-8 (fixed: such a file is now read as an unparseable source) and that every Docutils test is classified ambiguous, which stops the run; that stop is the scenario's recorded known failure ([findings](docs/bugs/2026-11-11-real-repo-docutils-findings.md)).
- **A flaky suite test no longer holds an honest change, and never waves a real failure through**: the regression proof compared one run of the project's suite on the original code with one on the change, so a test that fails now and then failed the proof. A test that passed on the original code and failed on the change now runs alone two more times on the change and, if it passed again, two more times on the original code. Only a test that fails on the original code too is quarantined, left out of the comparison with every run and the reason kept as `suite_flakes` in the proof's evidence and shown to the reviewers. A test that fails every run with the change, or passes every run without it, stays a regression, and missing evidence never quarantines. A test that fails once and then passes when the same source is proved again no longer stops the run at the completion gate: the Completion Reviewer is sent back once so the Builder makes it reliable, and a second request goes to the Investigator (#2942, [flaky suite tests](docs/execution.md#flaky-suite-tests)).
- **Tell the reviewers the code departs from the approved plan without revising the plan** (#3045): at a pause you requested while the plan is being built, `--feedback` was the only way to say something, and it turned the approved plan back into a draft that needed a fresh review and approval, even when you only meant that the code does not do what the plan already says. `--report-discrepancy TEXT --review-token TOKEN` saves your report bound to the approved plan, the current task and the source, keeps the plan approved and the run paused, and keeps the same text once. When you resume, the Tester of that task and the Completion Reviewer check it against the approved plan as an allegation: one that confirms it reports a finding and the Builder repairs it within the plan. It never approves, accepts, closes a finding, grants a retry or changes a limit. The status view's new `implementation_discrepancy` field names the action and lists the reports.
- **A completed run keeps the tests it saw flake**: when the runner proved the same code twice and a test failed in one proof and passed in a later one, the next task in the project did not know that test is flaky. A completed run now keeps each such test, up to three, as a `flaky_test` project note whose receipt names the two regression proofs and the source revision. The runner reads only its own proof receipts, never model text. See [Project notes](docs/project-notes.md#when-a-run-completes).
- **What a run learns about a repository is kept for the next task**: when a stage got stuck, the Investigator often paid to learn how to reproduce a failure, which test flakes or which quirk the build has, and the next task paid again. The Investigator may now name up to three such facts; each is kept in `.autocode/project-notes.json` only with its receipt (the run, the stage and the probe the runner ran, which showed the diagnosed cause). A new task gives the active notes to Requirements, the Planner and the Investigator as advisory context, never authority, and the status view's new `project_notes` field shows what the run was given and learned. New: `autocode notes list|retract|correct`, so a person sees each note's receipt and corrects it; a retracted note is not learned again. See [Project notes](docs/project-notes.md).
- **The VS Code chat shows models and usage once, at the top**: the **Models & usage** box above the composer repeated what the run header already shows (each stage's model, level, time, tokens and cost, and in **Show details** the routes, attempts, tokens by kind and the cap). It is gone. What only it had moved to the header: the historical comparison estimate is in **Cost and usage**, **Change this chat's models** sits beside **Show details**, and the header folded to one line keeps the working stage's model beside its sentence. The header's cap line no longer says "none" when an older AutoCode reports no cost at all.
- **Fold the VS Code run header to one line**: the header above a chat (the stage table, where the chat works and what went wrong) took much of the sidebar and could not be hidden. The arrow at the end of its first line now folds it to that line, the run's state and sentence followed by its total time and cost, and unfolds it again. The choice holds for every chat, across updates, tabs and a closed and reopened sidebar.
- **The VS Code chat shows stages, models and usage in one table at the top**: a running chat listed its stages twice, as names in the header and again in a **Stages** box above the composer, two lines per stage with whole provider ids (`xiaomi-token-plan-sgp/mimo-v2.6-pro medium · 599k tokens`) and time, cost, tokens and attempts in different places. The header now shows one aligned row per stage, with its mark, a ×N attempts badge, the model without its provider and its level, and its time, tokens and cost, the working stage highlighted, and a **Total** row with the run's working time, tokens and spend. A job outside the six pipeline stages, such as the model preflight, gets its own row where it ran. The box above the composer is gone, and **Show details** gives each stage's whole route and attempts in words.
- **Each VS Code chat works on a branch of its own, and says where**: VS Code chats used to start `--in-place`, so every chat changed the folder you had open, on its one branch, and a chat reading the folder stopped when another chat or your own edits changed it. A new chat now talks with you in your folder and then plans and builds in a worktree and branch of its own (`--build-in-worktree`), as the terminal chat does. **Where this chat works** above the composer lets you pick an existing branch instead (`--worktree-branch NAME`, refused when another worktree or chat has it) or the folder itself, which warns that it can conflict and names the chats working there, and asks you to confirm. The chat's header always shows its worktree and branch, and **Show details** the paths. New: `autocode worktrees list --json` (the places a new chat may work) and the status view's `worktree` field.
- **Pick a stage's model, not only its level, from the VS Code chat box**: a **Models** chip beside the engine chip chooses a stage, one of the models AutoCode offers it and a level, for that chat alone. A new chat takes the pick through its stage's `chat_set`; a started chat through the `set` of the list its status view names, only between stages. Before a chat starts, Models & usage now says where its models are chosen instead of where they will be listed.
- **The VS Code chat shows the run at the top, always in view**: a header above the conversation shows the pipeline (Requirements, Planner, Plan Reviewer, Builder, Tester, Completion Reviewer, each marked ran, working, next, skipped or still to come), where the run is in one sentence, how the spend splits between the Builder and checking, and how many things went wrong. **Show details** unfolds what the terminal chat's `/details`, `/why` and `/spend` print: each stage's model, level and cost, every recovery with what AutoCode did about it, where the money went, the verification once the run finishes, the planning path and which stages ran or were skipped and why. It stays open or closed across updates and tabs. The status view's new `pipeline` field lists the six jobs with their state, route model, level, spend and skip reason, so a client shows the pipeline without a table of job names of its own.
- **Master's VS Code extension can reach you through the Marketplace**: `.github/workflows/publish-vscode-extension.yml` publishes the extension from each master commit that changes it, as version MAJOR.MINOR.(commit count), after its typecheck, tests and packaging pass, so VS Code's auto-update installs master. It uses Marketplace trusted publishing, so no token is stored, and it is skipped until the one-time setup in [releasing](docs/releasing.md#retired-vs-code-extension) is done. The packaging tool `@vscode/vsce` moves to 4.1.0 for `--oidc`.
- **One command updates the VS Code extension from master**: `scripts/update-vscode-extension.sh` fetches master, builds it in a temporary worktree so your checkout is left alone, packages the extension and installs it with `code --install-extension --force` (`--local` builds the checkout as it stands). See [the archived extension guide](https://github.com/charlieanna/autocode/blob/archive/vscode-extension-2026-11-30/docs/vscode.md#update-from-master).
- **The VS Code run header shows what the terminal's `/details` shows**: a chat's header showed only the pipeline, one sentence and **Show details**, and the details held no time, tokens, accounting or attempts before the run had spent anything. The header now always shows the working stage (or the next one) with its model, level, time, tokens, spend so far and what it is doing now, and the run's working time beside its spend. **Show details** lists each stage's model, level, time, tokens, cost and runs, the working stage's latest message, a **Cost and usage** section (accounted total and coverage, running spend, estimate, provider-reported, cap, tokens by kind, time by kind of work, total execution time and every attempt with its route, outcome and tokens) and the models saved for the next attempts with any route changes. A stage with no saved route shows the model its attempt launched on. All of it is read from the status view the terminal reads.

- **Terminal chat, what a start is doing**: the wait after the first message now says which part of
  the start it is in — preparing the run, then resolving which model each stage runs — with the
  engine and mode the chat launched the run with and how long it has taken, instead of the undetailed
  "Starting the run…" it froze on. A run that has saved no checkpoint answers
  `--status` with that phase rather than refusing, and the answer carries no `view`, so no client
  can take a second launch of a start that is already running. A launcher that died before saving
  anything is named as one. The line chat says each phase once.
- **Terminal chat, `/repos PATH`**: adds a folder AutoCode can read without leaving the chat. A Git
  checkout is registered on its own and any other folder becomes a source root searched for the
  checkouts under it, as `autocode registry repositories add` and `autocode registry roots add` do.
  Before, `/repos PATH` only said the path was not registered, so a chat started outside the code
  had no way to reach it.
- **Terminal chat, a folder of repositories**: a new chat started in a folder that is not a Git
  checkout but holds checkouts (in it or one level down) adds that folder as a source root and says
  so, and its run searches those checkouts. Before, it asked whether to start in an empty project,
  and Requirements then answered that the workspace held no application source.

### Changed

- **Unified first-pass Requirements contract across `--no-chat` and `--spec-first`** (#3652): retired the separate `requirements_triage` first-pass prompt and relaxed wire schema so headless `--no-chat` runs and interactive `--spec-first` chats run the same citation-verified `requirements_gather` contract (`ambiguity_audit`, `source_refs`, `proposed_assumptions`, `project_conventions`, `requirements`, `required_behaviors`, `acceptance_tests`) at the configured reasoning level from pass 1 instead of paying a duplicate triage-then-full pass on medium and large briefs. `--requirements-triage` and `--no-requirements-triage` remain accepted as compatibility no-ops on start and resume, and saved runs and portable replay recordings that captured an earlier triage pass continue to load, render, export, and replay offline cleanly.

- **Stable-first stage prompt layout, handoff field budgets, and cache telemetry** (`Refs #3347`): stage handoffs now serialize into a single deterministic JSON object ordering contract-pure keys, scope-bound keys, and per-attempt changing keys (`autocode_prompt_layout`), non-resumed Claude launches move static instructions, output contract, and contract-pure handoff keys into `--append-system-prompt` within `SYSTEM_PROMPT_LIMIT`, oversized derived handoff fields (`regression_proof`, `validation`, `contract_author_rules`, `changed_code_evidence`) summarize inline within per-stage byte budgets while archiving complete originals into hash-pinned `context_artifact` files (`autocode_field_budget`, preserving requirements/criteria/contract/findings/user decisions verbatim), conditional stage policies (`BASELINE_POLICY`, single-milestone `MILESTONE_POLICY`, and stage-scoped `draft-failure-correction`) omit irrelevant instructions, Claude streams extract `first_request_usage`, and `autocode usage report` summarizes stage prompt byte splits, `first_request_cache_hit_share`, and `field_budget_overages`.

- **Requirements runs GLM-5.3 at low by default, with ranked fallbacks** (owner decision 2026-11-15): the OpenCode and Kilo defaults, the catalogue suggestion and the route qualification table now give Requirements GLM-5.3 at low. GLM-5.3 offers low, high and max, so the earlier medium named a level the route does not have, and Kilo gave Requirements a copy of the Planner's high. When GLM-5.3 is not connected or its quota runs out, automatic selection and quota recovery move Requirements to Claude Opus 5.5 at medium, then GPT-6.1 Sol at medium, without asking. A saved Stage models choice still wins. The order comes from a comparison on nine Requirements requests from vague to direct.
- Incomplete changed-line mutation studies continue unattempted sites from authenticated evidence instead of returning the same partial proof at every review (#3524). Completed, failed and timed-out observations stay intact; additional bounded windows count against active time and do not repeat the passing functional proof or grant completion to unrun sites.

- Mutation checks stop running a mutant's remaining tests after a selected test detects it (#3494). Every selected test still has to pass on unchanged code and on a surviving mutant; setup errors, incomplete captures and timeouts never count as a detected mutation. This keeps the existing time limit and checks every eligible site.

- **What AutoCode knows about each language is one table** ([shared causes](docs/bugs/2026-11-13-shared-root-causes.md#one-table-of-project-kinds)): which files are tests, which runner runs them, which runners name each test, which files make a directory a project and which lockfiles a toolchain writes on its own were hand-written lists copied across nine modules, so each missing language or layout was a separate bug. They now come from one row per language in `tools/autocode_project_kinds.py`. Behavior is unchanged, except that the example tests shown to a stage now include Java, Kotlin, C#, Swift, Scala and shell tests.
- **Stopped attempts count toward spend while recovery retains them** (#3352): a paused run no longer labels a finished attempt's cost as running or excludes it from the spending cap. Its known cost is counted once before and after archival, partial usage stays a lower bound, and unpriced usage stays unknown.
- **Recovery history distinguishes a decision from a problem handled** (#3359): Resolver retries and holds now appear as next-step decisions, not resolved problems; each shows its recorded cause without command hints. The status view counts only recoveries with explicit success evidence, and the VS Code header reports recovery events without claiming they were handled.
- **Keep stage retry counts readable in VS Code** (#3371): a long stage name in a narrow sidebar is shortened before its run-count badge, instead of clipping the count.
- **Unknown stage cost no longer looks free in VS Code** (#3342): a stage whose usage was not reported shows no amount instead of `$0`. Partly known job costs and running costs show `$X+`, including a running zero floor (`$0+`); a genuinely reported zero stays `$0`. The pipeline status view keeps cost completeness, and the spend footer marks incomplete totals with `+`. Spend details no longer claim unknown Builder or failed-attempt costs are free or present incomplete cost shares as whole-run percentages.
- **Resolved VS Code notifications go away** (#3341): a waiting-for-you toast could remain visible after a plan was approved. Open-chat notifications now close when the need changes or clears, or the tab closes; a new need still gets its own notice.
- **Accepting reviewed criteria in VS Code goes on to the Completion Reviewer** (#3370): the chat used to save the acceptance and leave a bare Continue button even though nothing else needed a person. It now takes the fresh status view's named continuation, stopping at any further review, question, approval or person-only recovery.
- **A manual change set is not done just because each run finished** (#2066): `autocode changeset status` reported `verification.done` once every linked run completed when no integration command was named, so two separately green repositories looked delivered although nothing had checked that the producer and consumer agree. The set is now done only when a named check passes for the code as it is, or you waive the check with a reason (`changeset waive` now also accepts a set with no check, and naming a check afterwards withdraws that waiver). `changeset status`, the terminal chat's `/changeset`, VS Code's Run details and `changeset pr-body` say that nothing has checked the runs together yet. Automatic coordination from the terminal chat is unchanged: it already requires its joint regression.
- **A planned check that already fails on the original code no longer fails the change**: three self-fix runs planned `ruff check tools/ tests/ scenarios/` and ended as their change's failure on a lint error that was already on the base commit, in a file none of them touched. When a check the approved plan names fails, AutoCode now runs it once on a clean copy of the original code; when it fails there with the same exit code and the same output, the failure is recorded as the original code's, shown with the check in the evidence and the report, and the run goes on. A check the change breaks, or makes fail differently, still sends the work back, and the message says what the original code did. Test runs are still judged test by test. The Tester's verification copy also knows where the task branched from the default branch, so a check such as `tools/run_suite.py --changed` (`git merge-base origin/master HEAD`) runs there instead of exiting 128.
- **A chat in a folder of repositories warns before it starts**: opening a parent folder that holds several Git checkouts and starting a VS Code chat there worked in a new, empty private project, so a person who meant to change one of those repositories found out only after planning that none of them was read or changed. `autocode worktrees list --json` now gives that folder's place a `warning` naming the checkouts it holds and saying to open the one to change, and VS Code shows it and starts only once you confirm (#2066).
- **A stage that spends its whole output limit on reasoning runs again one level lower, without asking**: Requirements on MiMo 2.6 Pro at `medium` reasoned for 64,003 tokens in one request, wrote nothing and stopped at the 64k output limit, and the run asked you to name another model, though your model was not at fault, only its level. When an attempt that changed no source spent almost all of its output on reasoning, AutoCode now sets it aside and runs the stage again on the same model at the highest level the model offers below the one it ran at, records the move in the run's evidence and as the stage's `effort_choice`, and says so in the live log. The stage keeps that level on that model for the rest of the run. Each level is lowered once; a long report, a level typed as a flag, the model's lowest level and an attempt that changed source still ask. See [models](docs/models.md#when-a-response-reaches-its-output-limit).
- **A decision typed at a design conflict is taken as your decision**: when the design check stopped on a conflict, the chat asked "Continue? [y/N]", and typing what to do instead left the chat, because the run did not accept a reply at that stop. The chat now offers "or type what to change" there, sends what you type as your decision, and Requirements takes it from there; `y` still re-checks the design as it stands.
- **Acceptance tests the Tester can fix go back to it instead of to you**: the Tester's new tests imported the function they test at the top of the file that also held a guard test, so on today's code that file could not load, the guard never ran, and the run stopped to ask you to resume or revise the plan. When the runner sees a fault in the tests themselves (a guard that does not pass, or a test its command did not run), it now names the cause, including a file that cannot load and its import error, and gives the Tester up to two fresh attempts with that evidence before it stops. The Tester is also told that a file holding a guard must load on today's code.
- **A Tester report repaired for one citation no longer reruns the original-test gate**: when a Tester's report was rejected for one unauthenticated evidence reference and repaired, the runner launched both original-suite runs again (the candidate and the original tests overlaid), about ten minutes of test time on a large suite, although the same Tester execution had just completed them. The pair is now bound to that Tester execution: the repair reuses each completed, authenticated run when the source, runtime, dependencies, environment, protected tests and command and the approved `supersedes` list are all unchanged, and the gate reinterprets the result. Anything changed or uncertain, a later Tester, and any failure the `supersedes` list does not excuse still run fresh. The replay's scheduling totals count reused runs once. See [execution](docs/execution.md).
- **A whole test suite too slow to finish no longer stops the regression proof for a question**: self-fix runs on a large repository ran the whole detected suite on the original code, timed out at the suite limit, and the Resolver then asked a person to raise `settings.regression.test_timeout` or set `--test-command` to a narrower command. When the detected whole suite times out, the proof now checks existing behavior with the original tests nearest the change (changed tests the base already holds, and base tests named after a changed file) and records the decision, the timed-out command and the reason as the proof's `suite_fallback`, a note and a review reason. A later proof of the same run goes straight to those tests. An explicit `--test-command` is never replaced.
- **A plan whose worked example changes the brief's output format goes back to the planner**: the one false completion on record came from a plan that kept the brief's `ID TEXT [open|done]` quoted in one place while its worked example said the list prints `1 buy milk open`; only the Plan Reviewer could notice. The source-trace check now compares each worked example (a backticked value in a criterion) with the formats the brief sentences it cites state, and returns the plan to the planner, naming the criterion, the example and the format, when the example changes the format's brackets, separators, field order or casing. A brief command beside the format (`todo.py add buy milk`) is its own literal and is not compared, and a format with no fixed word or listed alternatives to recognize an example by is still the Plan Reviewer's check (#2941).
- **A named test that runs another suite can no longer hide a broken old test behind a changed selector**: a Python test that ran `npm test` reported only whether the child exited 0, so a change could break existing Node behavior, point the runner's `cases.json` at a new passing test, and still get PASS, because the check that runs the original suite definition over the new code ran only for suites without per-test results (#2966). When a suite with named results passes and the change touched one of its runner inputs (a manifest, a runner configuration, or a file the test command reaches that is not a test), AutoCode now also runs the new tests over the original runner inputs: a test that passed before must pass there, or the proof fails, and a run that cannot show it leaves preservation unverified. A change confined to tests and product code runs nothing extra.
- **Tests in a package inside the repository run with that package's own suite**: a VS Code chat working on `vscode-extension/` paused after its Tester wrote the tests, saying no test command runs them, because AutoCode handed those Node tests to the repository's pytest and asked for a `--test-command`. A run without `--package` now finds the package around tests its root suite cannot run (the innermost directory with its own `package.json`, `go.mod`, `Cargo.toml`, `pyproject.toml`, `setup.py`, `setup.cfg` or `Gemfile` whose suite runs them) and runs them there, for the Tester's tests before the Builder and for the regression proof when every changed code file is in that package. A package whose `test` script builds first (`tsc -p tsconfig.test.json && node --test ...`) builds before a targeted run, and scratch copies link the package's own `node_modules`. See [Monorepo packages](docs/workflow.md#monorepo-packages).
- **The run says when the Tester is writing tests before the Builder**: while the Tester wrote the approved tests before any Builder ran, the progress line read "Tester working · 0 of 1 task done", as if a Tester were checking finished work that never came. It now reads "Tester writing tests first"; every other stage still says "<job> working".
- **A VS Code chat's first message starts without a "Complete setup" wait, and a model change is two picks**: before its run existed, a new chat said "Waiting to start. Complete setup to continue." while the extension read the run modes, the chat's own model picks and where it works, one CLI call after another, so the person waited several seconds on a message asking them to do something there was nothing to do. The three reads now run at once and the chat says "Starting your chat…"; when a dialog really holds the start (a spend confirmation, the warning for working in the folder itself, or the folder picker) the chat names it until it is answered. The **Models** chip now takes the stage, then one searchable list of model and level ("sonnet · high") with what the stage runs now first, instead of a model and then a level.
- **A rejected Requirements answer says why, and its repair no longer fails on bare text**: a chat that asked Requirements to pick an issue sat over 12 minutes behind "last one answer rejected" and "attempt needs correction". The first answer had quoted the issue it picked as your words; the repair fixed that but sent its new summary as plain text instead of JSON, so the whole repair was refused and run again. A repair that replaces a text field with plain text now keeps that text, and every other malformed edit names its path and the fix. While a stage retries, the chat says in plain words why its last answer was not accepted (for example, "it listed R3, R4 as things you asked for, but you never wrote the words it quoted for them"), and the retry line reads "last answer rejected". A lowered repair level says "this attempt only corrects the last answer" instead of claiming only the format changes. Requirements is told that an issue it picked is not your words, and to keep a confirmation to one or two sentences and the question.
- **"Recent steps" says what happened to a step, once**: a chat whose Requirements answer was sent back and repaired showed "Recent steps: Requirements attempt needs correction · Requirements attempt finished · Requirements attempt finished", the last three attempts each named the same, so nothing said that Requirements was done or why it took several tries. Attempts by the same job in a row now read as one step with its outcome and what came before it, for example "Recent steps: Requirements finished on attempt 4 (2 earlier answers not accepted)", and "needs correction" reads "answer not accepted". The three most recent steps are kept, not the three most recent attempts.
- **A "hi" gets a reply, as in any chat**: saying hello in a new chat was answered "Hi! I'm AutoCode's requirements assistant. So far we haven't stated what you want done to your software, so there's nothing to work out yet...", followed by a second, canned "What would you like me to help you build, change, fix, or review in this project?". Requirements now answers greetings, small talk and off-topic questions naturally, without introducing itself, mentioning software or steering you toward a task, and starts working out what you want once you say it. The chat shows only that reply; it stays open for your next message.
- **A new VS Code chat opens on one short line, not a page of guidance**: every new chat showed two paragraphs on how AutoCode works and three "Try asking" example buttons. It now says only "Describe a change, or ask about this code. Changes are planned for your approval, then built and tested." The message box placeholder already says what to type.
- **A new VS Code chat shows its models at once**: each new chat used to run its own `autocode stages list --json`, about 4.8 s on OpenCode, before This chat's models and the Models chip appeared. The extension now keeps the latest list for each folder and backend in the workspace, shows it as soon as a chat opens, and reads it again in the background when it is more than a minute old, after a restart or after a Stage models save. Only a folder and backend never listed before waits, with "Reading the stages…". The Stage models panel opens on the same list.
- **The chat no longer says how it classified your request**: Requirements opened a reply with "This is a clear bugfix request.", as if a bug fix took its own path. The job it names only labels the run, and every request takes the same path. The prompt now says so, and the chat drops a leading sentence that does nothing but name the job or how clear the request is, in the finished and the streaming reply.
- **A finished thought in the live log reads from its start**: on OpenCode and Kilo, a thought that had ended stayed its newest words, cut mid-sentence and still marked as arriving. When a reasoning part ends, the activity hook now sends its opening words once, and the log shows them as a finished thought (with `…` where it was cut).
- **The VS Code live log reads as what the stage is doing, not raw model output**: the stage is named once with what it does now ("Requirements · searching the code", from the new `chat.now`), without the run's headline repeated above it; reasoning folds to one "Thought" line; tool calls are in plain words ("Searched tools for “context_packet”", "Read src/a.py") instead of "grep tools", and a run of like calls is one counted line ("Searched code ×4", from each tool's new `summary`) that unfolds to each call; a thought that restates the one before it is left out, a list in a thought keeps its items apart, and a thought still arriving starts at a sentence. Each mark (`∴ » · $ ±`) names itself on hover.
- **A new chat shows its stages and models before it starts, and you can change them for that chat alone**: a new VS Code chat lists each stage with the model and level it will run (the default, your Stage models choice, or this chat's own) above the composer. Change one there and only that chat runs it; Stage models and other new chats keep theirs. The core checks each pick as it checks a saved one (a model the backend offers, a level it takes, a checker never sharing its producer's model) and again when the chat starts, then starts the run with that stage's model flags. From the command line: `autocode stages list --chat-stage STAGE MODEL EFFORT`, which saves nothing and names the flags (`chat.start_args`) in its `--json` view.
- **A started chat's models can be changed**: a chat kept the models it started with, so changing Stage models never reached it. Between stages (while the chat waits for you or is paused), "Change this chat's models" in the VS Code chat's Models & usage section now opens the same per-stage dropdowns for that chat, and the stage's next launch runs the new model on a fresh session. From the command line: `autocode stages list --run-dir RUN` and `autocode --run-dir RUN --stage-model STAGE MODEL EFFORT`. The launch rules still apply (the engine's format, the backend's listing, a level the model declares, a checker never sharing its producer's model); the change is recorded under the status view's `route_assignments` (`via: stage_models`) and launches nothing. The status view's new `stage_models` says whether a change can be saved now and names the list.
- **AutoCode's own records use the job names too** (the last step of replacing the code names): a run's planning record counts Plan Reviewer calls as `plan_review_calls` instead of `astra_calls`, a plan the Planner drafted has the origin `planner_draft` instead of `glm_draft`, and messages, docstrings and internal names say `builder`, `tester` and the job-named stages. The model's own report fields (`ESCALATE_SOL`, `consult_sol`), the routing ids (`glm_first_v1`, `glm_final_audit_v2`) and real model names such as `gpt-5.6-sol` keep their names. A run saved before this change is refused at resume; its status and reports stay readable.
- **The VS Code Runs list shows your most recent chats first**: History grouped chats only by project, in directory-name order, so the chats you used last were hard to find. It now opens with a Recent section of the ten chats active most recently across every project, each named by its request with how long ago it was active ("5m ago"); each project's chats follow, folded and newest first. `registry list --json` gives each available run a `title` and an `updated_at` for this.
- **The VS Code live log names each agent once and folds its thinking**: a stage's name was printed on every line, so a Requirements stage that read four files said "Requirements" four times, and each thought ran down the sidebar in full with a `[partial]` marker. Consecutive steps of one agent now share one header, a thought shows as one line that a click unfolds (and stays open across updates), and the streaming marker is a tooltip.
- **The docs, `autocode ui` and the VS Code extension use the job names**: the documentation names the routes, stages and flags after their jobs (`--builder-model`, `review_plan`, `route-tester`). `autocode ui` takes `--task-planner-model`, `--builder-model`, `--tester-model` and `--task-planner-reasoning-effort`, keeping `--astra-*`, `--terra-model` and `--sol-model` as aliases, and the VS Code extension treats the job-named flags in `autocode.extraOptions` as a backend's route options, as it did the old ones.
- **The VS Code welcome no longer offers five jobs**: a new chat listed Build, Fix, Review, Design and Discuss as if each took its own path. It now says that every change is agreed, planned for your approval, built and tested independently, and that a question is answered without changing anything.
- **The Builder's and Tester's routes, and every stage, are named after their jobs**: the routes `terra` and `sol` are now `builder` and `tester`, and the stages are `draft_plan`, `review_plan`, `revise_plan`, `finalize_plan`, `plan_task`, `builder`, `tester`, `review_completion`, `review_checkpoint`, `resolve` and `diagnose` instead of `astra_discovery`, `astra_challenge`, `glm_revise`, `astra_finalize`, `astra_plan`, `terra`, `sol`, `astra_review`, `astra_checkpoint`, `astra_resolve` and `astra_diagnose` (the third step of replacing the code names). The status view, run log and pause messages show the new names, and an AutoResolver model question is now `route-builder`. Provider configs, `--pin-model-role`, `--role-transport` and the `--terra-*`/`--sol-*` flags still take the old names. Model advice, route advisories and the scenario harness print the job-named flags (`--builder-model`, `--tester-model`). A run saved before this change is refused at resume; its status and reports stay readable.
- **The Planner's and per-task Planner's routes are named after their jobs**: a run's routes are now `planner` and `task_planner` instead of `glm` and `astra` (the second step of replacing the code names). A provider config's `[roles]` table and `--pin-model-role` / `--role-transport` still accept the old names; a config that names one route both ways is refused. A run saved before this change is refused at resume with a message to start a new task; its status and reports stay readable.
- **Model flags are named after the job**: `--planner-model`, `--task-planner-model`, `--builder-model` and `--tester-model`, with their `-reasoning-effort` and `-provider` forms, replace `--glm-*`, `--astra-*`, `--terra-*` and `--sol-*`, which keep working as aliases. A project's `.autocode/config.toml` takes the new keys too, and `stages.toml` and `autocode stages` take `planner`, `task-planner`, `builder` and `tester`. This is the first step of replacing AutoCode's code names with job names everywhere.
- **The terminal chat's Pipeline panel shows each stage's real model and its reasoning level**: the Plan Reviewer row showed the Resolver's model, so an independent Plan Reviewer looked like it ran the Planner's model. Each row now reads the route that stage launches on and adds the level it last ran at, or before it runs its saved level (`Planner · gpt-6.1-sol · high`).
- **Every task takes the same path**: builds, bug fixes, reviews, designs and discussions that write something all go Requirements, Planner, Plan Reviewer, your approval, Builder, Tester, Completion Reviewer. The kind of job only labels the run. A flow without a Requirements stage is planned as a build instead of asking a separate Job recognizer.
- **Each terminal chat plans and builds on a branch of its own**: a chat still talks with you in your folder (Requirements only reads it), and before the Planner it moves to a new task worktree and `autocode/<task>-<id>` branch made from your last commit, where the plan is made, reviewed, approved and built (`--build-in-worktree`, #3081). A pull or commit in your folder while the plan waits for you no longer sends it back for another review. Your folder is not written, and chats in one folder no longer wait for each other while they build. The chat says which branch it builds on and which uncommitted files it left out; merge the branch when it is done.
- **A chat that moved to its own worktree can be exported for replay**: `autocode replay RUN --export` reads the Requirements answers from the run the chat left in your folder, only when that run says it moved to exactly this one (#3085).
- **One record of which stages ran and which were skipped**: the status view's new
  `stage_decisions` lists every stage a run launched, how often and at which reasoning level, and every stage
  the runner skipped, with the reason and what still covers its job (the Planner's revision and the final
  plan review after a first review approves the plan, everything after Requirements when it answers a
  question itself). No stage runs differently. The terminal chat's Pipeline panel now marks stages that ran
  `✓`, which it never did because it read a field the status view does not have, marks skipped ones
  `– skipped`, and `/details` lists the record in words.

### Removed

- **AutoCode no longer guesses your answer while you read its question** (#3233): a terminal chat paused on Requirements' questions used to start the next Requirements pass in the background, assuming each question's suggested default, and keep it when your answers matched (#3580). It now waits for your answer, as VS Code already did. A run saved while such a pass was running still resumes; that pass's report is never used and its spend stays in the run's usage.

- **The browser dashboard and the macOS app are retired**: `autocode dashboard`, its browser page and the native macOS window that hosted it (`macos-app/`) are removed. Use the VS Code extension, or `autocode chat` in a terminal. Runs the dashboard started are ordinary runs and stay readable with `autocode --status`; conversations it saved under `$AUTOCODE_HOME/dashboard` are left on disk untouched.

- **The Job recognizer, Code Reviewer, bug Investigator, Designer and Analyst stages**, with `--utility-model`/`--utility-reasoning-effort` and `--recover-job-report`. A run saved at one of those stages cannot continue: AutoCode says so and asks for a new task; its status and reports stay readable. The Design Reviewer, the stuck-stage Investigator and the acceptance-test writer stay.

### Fixed

- **The real-repo sweep runs past its first Arena case**: `examples/claude-provider/real_repo_sweep.py run` prepared every Arena case into one store, and `arena/prepare.py` refuses a store that already holds one, so a `starter` or `hard` sweep stopped at its second Arena case. Each Arena case now gets its own store under `--out/arenas/`.

- **A guard whose test fails on the original code goes back to the Planner before you approve the plan**: a `guard:` criterion names the test that shows behavior already works, and the regression proof only checked that after the Builder ran, so a guard over behavior that does not work yet cost a whole repair loop. Each draft's guards that name an existing test are now run on the original commit without a model, with the proof's runner, and one that fails there goes back to the Planner as a plan correction naming the failing test.

- **A new feature's test that imports the module it adds is accepted as proof**: such a test cannot load on the original code, and on a project that already had tests the run paused after its proof failed with "The base test run could not collect", sending the Builder to rewrite its imports. When the original code's test run itself reports the missing module or name, the change adds it and the tests use it, those tests count as failing before and passing after. Any other failure to load is still refused, and a bug fix still needs a test that runs and fails. This also holds when the test imports the new name inside the test body, so it runs and fails importing it on the original code.

- **A proof can no longer pass or fail on source resolved from the live candidate** (#4152, phase 1): classified Python, Node and Go proof commands now retain an authenticated source-resolution observation, and a required origin outside the owning copy makes the result `UNVERIFIED` before failure attribution. This covers targeted and whole-suite runs, baselines, stability repeats, first-suite repairs, companion projects, guards, the plan-time guard check, independent check replays, flake rechecks, follow-up and original-reference checks, and changed-line mutation receipts; commands and runners outside the detector's literal scope keep their existing admission in this phase. Missing imports on the original code and first-Go projects stay eligible, deterministic `os.path`/`pathlib` test bootstraps and safe CI Go flags are observed, and an interpreter-shipped empty/apport startup hook or Ubuntu's exact distutils/zope `.pth` hooks are not contamination. An interpreter-controlled `._pth` runtime stays phase-2 dependency custody unless its path enters the live workspace. External dependency custody and kernel read isolation remain separate phases.
- **A task worktree's proof copies no longer show up as another worktree**: since #4118 a run in a task worktree (or a private project for a folder that is not a repository) kept its proof copies in a folder beside the worktree, inside `.autocode/worktrees` (or `.autocode/projects`), where they were listed with the real ones. They now live in `.autocode/worktrees.autocode-scratch` (or `.autocode/projects.autocode-scratch`), still outside the worktree they check.
- **A new project's first tests prove its first feature again**: a test that could not load on an empty original project (it imports the module the change adds) counted as the feature's proof until #4130, which made such a run fail its proof instead. It counts again, with the same "preservation unproven" result as before for an original project that may hold hidden code.
- **A project's build-written version file reaches the clean test copies**: in an in-place run of a hatch-vcs or setuptools-scm project, the `_version.py` a Builder's `pip install -e .` writes was left out of every clean copy, so a planned `pytest` command failed there at collection and the run paused asking the person about AutoCode's checks. A rebuild that rewrote a version file present at launch made the proof `UNVERIFIED` the same way. Such a file is now copied when the base revision's `pyproject.toml`, `setup.cfg` or `setup.py` names its path and it holds only data; any other ignored file written during the run stays out, as before.

- **A model whose listing names only levels off AutoCode's scale no longer stops a launch**: seven effort rules (review ceiling, hard plan, format repair, light Builder, Requirements triage, output-cap recovery, route ladder) each worked out which levels a model serves with their own copy of the same code, and five of them raised `ValueError` when a tool listed only a variant such as `minimal`. They now read one answer, `autocode_route_fit.offered`, which leaves off-scale variants out.

- A slow provider version check such as `kilo --version` now gets one longer retry before a chat is refused. `autocode doctor` checks free space for the project a new run will use rather than sizing unrelated repositories, and labels partial estimates in large checkouts. Builds still perform the full storage check.

- **A busy warm CLI host no longer stalls other status and registry reads** (#3849): when a request holds the warm host, other reads briefly wait for it and then run in their own CLI process. The first request continues and a later read can reuse the warm host.

- **An accepted Planner repair no longer claims a contract-change row it removed** (#3908): when the revision guard refused a declared change ("drop that row") and the report repair dropped it, the repair's concern response and summary could still say the row was re-emitted, and acceptance presented that claim as a published change to the person and the final review. Acceptance now binds those claims to the accepted change list: a response, decision or summary that mentions a removed row carries a runner note marking the claim unverified, the saved repair artifact says the same, and the repair history records the row and concern. A repair that keeps every declared row is untouched, and no gate, question or model call changed.
- **Minitest proofs get mutants, a Ruby mutant that does not parse is not a site, and a suite-exit criterion is read from the proof** (#3817): a Minitest proof is narrowed to its proving tests with one anchored `-n` filter (after the test file of `ruby FILE`, after `--` for `ruby -e`, in `TESTOPTS` for `rake test`), so it is mutated like RSpec; a Ruby mutant `ruby -c` refuses is left out with a file note instead of ending `not_run`; and a Tester PASS for a criterion that states the suite command's exit code is checked against the current proof's recorded `suite_on_candidate.exit_code`.
- **A Tester's captured check is no longer refused for an ordinary shell line around it** (#4110): a capture run after `cd <workspace>;`, `mkdir -p` or a literal `C="<capture command>"` assignment, joined by `;`, `&&` or a newline, through a bare `tail`, `head`, `grep` or `cut`, or next to another capture run in the same call, is read as the capture run its output shows. Before, all of these were refused although the output held capture's attestation, and the rejection blamed the filter, so fresh Tester attempts repeated the same commands. Only 71 of 302 capture commands in this host's saved Tester events were read. A step that could print a line of its own is still refused, and the rejection now says to run capture as its own command.
- **Concurrent runs no longer pause on each other's model-free checks** (#4099): a check's handoff read the shared metadata store's journal without its admission lock, so another run's check, between finishing its command and reconciling, looked like an unsettled leftover and paused the run at `PAUSED_PROCESS_CLEANUP` until a resume. The read now waits for the store's admission lock, as admission does; a store a live invocation keeps busy past a short allowance has no leftover to attribute, and every later admission still refuses a real one.
- **The typed run-state contract gate is green again**: #4087 added six replay/status-observation functions whose `state` parameter was left unannotated, so `tests.test_run_state.test_untyped_state_params_do_not_grow` failed on master and blocked every pull request whose changed-test selection includes it. The six parameters (`autocode_replay_context.launch`, `autocode_replay_job_action.next_action`/`check_dispatch`/`answer`/`retry`, `autocode_status_observation_worker._replay_job`) are now annotated `RunState`; no behavior changes.
- **Repeated report repairs no longer grow one session until the context runs out** (#4094): every tools-off report repair resumed the rejected attempt's own session, so each round added the rejected report, the refusal and the new attempt to a conversation the bounded repair prompt never measured, and a Tester repair that ran several rounds ended in `PAUSED_CONTEXT_WINDOW`. A repair (and the one-shot same-session format reminder) now reads the same reported-input bound ordinary dispatches rotate on (`--rotate-after-input-tokens`, #1939) for the exact session it would resume, and starts fresh once that session reaches it: the bounded handoff still carries the rejected report and the exact refusals, and the attempt records `repair_fresh_reason` `session_rotation_threshold`. Below the bound a repair still resumes, and no route, cap or gate changed.

- **A fixed report validator can recheck a held completed report** (#4076): when a run stopped on its own rejected-report incident, an upgrade can revalidate the same source-bound report and evidence without another Tester or report-repair attempt. A still-invalid or changed report stays held; a successful check continues through the normal work guards. VS Code takes the core's exact token-bound automatic recovery without asking the person to operate it.

- **A bug-fix plan no longer approves a milestone its regression proof can never pass** (#3962): an approved bug fix began with a guard-only survey milestone; the Builder delivered it, the proof failed with nothing failing first, and the person was asked to fold it into the next milestone. The plan check now reads the same answer the gate applies (`autocode_fail_first`): a milestone whose checkpoint has no `test:` case where the gate owes a fail-first proof is merged into the next milestone with one at install, or the draft is refused with that correction, which report-check also shows. A plan approved before this is sent back to planning with no person question. A coordinated member's guard-only milestone is still coverage.

- **A Tester check whose captured program uses `$(...)` or backticks is accepted**: the receipt check refused any capture event whose command line held `$(` or a backtick anywhere, even inside the single-quoted `sh -c '...'` program the capture ran and recorded as its argv. Such a report could never be authenticated, its report repair failed the same way, and the run paused for a repeated failure. The check now reads quotes, `$'...'` quotes and comments as the shell does, at each wrapper level, and still refuses a substitution the shell running the event line would perform.

- **A host restart during a runner check no longer strands the run** (#3965): when the machine restarted while AutoCode checked a Tester's report, status named no action, a resume asked for `--abandon-stage`, and then refused because the check's cleanup receipt was never finished. Each launch now records the boot it ran in, and a launch from an earlier boot is known to have ended with it. The next resume, which status now names, sets the interrupted attempt aside, records the check as interrupted with its evidence kept, and runs it again. An interrupted check still proves nothing.

- **Run details lists only the lines a send-back left open** (#3925): a changed-line send-back listed every line its assessment examined, including those it had already tested or excepted, so 59 lines were called untested when 2 were.
- **Every check command sees the same Python bytecode-cache path, and baseline reuse binds it** (#4061, #4062): each check command was given a new random `PYTHONPYCACHEPREFIX`, and the mutation check another for each collection, while the recorded runtime identity left it out. A test that read the path could fail on the base and pass on the candidate, reuse a baseline receipt it would fail freshly, or have a mutant killed in one mutation window and survive in the next. Every command now uses one private per-user cache directory, the identities bind it, mutant commands run in the proof's own environment, and each command's compiles of its tree are removed when it ends. Proofs and mutation studies recorded before this run again instead of being reused.

- **A Claude Code stage no longer stops for inactivity while a backgrounded command runs**: when Claude Code moved a long command (such as a broad test run) to the background, the stage looked idle and was stopped after 5 minutes, and the turn Claude Code started once the command finished was lost with its report. The backgrounded command now counts as a running tool under the tool limit, and that next turn's answer and report are the stage's (#3989).

- **The Tester must probe beyond the approved checks on every route**: a Tester PASS no longer stands on an approved command rerun with `-q`, `--verbose`, a wrapper or one of its tests, on a `probe_reason` that names no file in the workspace, or on the combined checkpoint route that had no such check (#3979).
- **A capture whose command could not be confirmed stopped now pauses the run that ran it**: when a stage's tools ran `autocode capture --compare-base` and it could not confirm its supervised command stopped, the capture printed an error and the run carried on as if nothing happened. AutoCode now reads the custody store that stage's own environment uses, before and after the stage, and a capture record the stage left unsettled pauses that run `PAUSED_PROCESS_CLEANUP`, typed and bound to that exact record. It continues only once that command's own cleanup is proven; neither text, an environment value nor a person's resume releases it, and nothing is retried (#4028).

- **Changed lines are measured when a project runs its own coverage** (#4039): a Python project with pytest-cov in its `addopts` (or any coverage session of its own) took over the tracer the proof's coverage run used, so the measurement collected nothing and every changed line was held as unmeasured. On Python 3.12 and later the proof now observes executed lines through a `sys.monitoring` tool of its own beside the project's session, which runs unchanged; coverage.py still reports the result. Older interpreters keep `coverage run`.

- **A stuck test module no longer holds CI to its six-hour limit**: the Linux suite and diff-coverage jobs ran `tools/run_suite.py` with no per-module limit, so one stuck module kept `ci-required` waiting without saying which module it was. Every module running in parallel now ends as a named timed-out failure after an hour, or two for a module in `tests/suite_slow.json`, bounds measured from hosted Linux CI. `--module-timeout` still sets one limit for every module, and `--module-timeout 0` none (#4011).

- **A Tester check run through the capture tool no longer fails its clean replay**: when a Tester captured a noisy check (`autocode capture --output R -- <command>`) and cited its event, or left the command for the runner to fill in, the check kept the capture invocation as its command. The clean-copy replay then ran that invocation again, which refuses an existing receipt ("existing evidence is immutable"), and a passing report paused `PAUSED_INVALID_OUTPUT`. Such a check is now the captured command, proved by the receipt the capture wrote and authenticated as a cited receipt is. A capture whose receipt is missing or names another command or exit code keeps its event citation.

- **A slow suite's mutation check no longer stops short in every continuation window**: each continuation window runs the unmutated tests again, and that run's time was taken from the window's mutant budget. With a reference over half the window, no mutant that runs every selected test had enough time, in that window or any later one. The window now gets the reference's time back, still within the run's total allowance.

- **A Node project's tests replayed as a command run its build first**: the original-test check replays changed tests as a command such as `cd vscode-extension && node --test test/editor.test.cjs`, but the project's own test script builds first (`tsc -p tsconfig.test.json && node --test ...`). The replay skipped that build, so the test file failed to load on both the original code and the change. A `node --test` command now takes the build steps from the test script of the project it runs in.

- **Python test suites no longer recompile every module in each child process during checks**: AutoCode's check commands disabled Python's bytecode cache, so a suite whose tests start the project's CLI again recompiled everything each time (940 s instead of 354 s for two test modules), hitting the original-test check's 900-second limit. Each command now keeps its own cache in a temporary directory outside the project, removed when the command ends.

- **A change to tests of two runners no longer times out its check**: when a change edited original tests of more than one runner (a Python test beside a nested Node project's test), the original-test check ran the whole Python suite, which runs none of the Node tests and on a large repository timed out, pausing the run as "verification uncertain". Each runner's changed tests now run with that runner's own command; a changed helper or a deleted test still runs the whole suite.

- **A Tester report rechecked after a validator update no longer pauses as stale evidence**: on resume after an AutoCode update, a rejected Tester report is rechecked on a private copy. The copy kept the report's sealed paths, so every such recheck paused `PAUSED_STALE_HANDOFF` "Saved repair seal or evidence changed". The copy is still checked byte for byte against its pins, and is now sealed at its own path.

- **A test an approved plan replaces is recognised in pytest's JUnit names**: a plan's `supersedes` list excused only `tests/test_x.py::Class::test` and `tests.test_x.Class.test`, but pytest's JUnit report names a case by its dotted class, `tests.test_x.Class::test`. The original-test gate then refused the replaced tests as unexcused failures, and the run paused for a person to fix AutoCode's matcher. That form now matches the same test, and only that test.

- **Show all changes shows everything the run kept** (#3945, #3933, #3871): the whole-run diff (`autocode checkpoint --all`) ended at the newest saved code step, so work a run kept without a new step was missing: a Builder retry after a timeout (a completed run showed "Changed 2 files" while its branch changed 6), tests the Tester retained (the 147-line file instead of the verified 154-line one), and any other stage that keeps work. Every durable save now captures the run's kept code whenever it differs from its saved code and no stage is running, whichever stage kept it; the diff ends there, or at a completed run's delivery, and keeps listing files the kept work removed. Its new `complete` and `note` say when the diff ends before the run's current files, and the status view names the kept code in `code_checkpoints.kept`. In VS Code, Show all changes is no longer disabled while a stage runs or the chat waits for a command, the Changes section and the result card show the note, and the diff and the card's file count follow the kept code.
- **An agent's AutoCode call no longer runs into its tool time limit** (#3984): the MCP server (`autocode_mcp`) and the Claude Code skill (`autocode_agent_step`) held every start, approval, answer and continue until the run's next stop, which for a build is far longer than an MCP client's tool timeout or a shell tool's command limit, so the agent's call was cut off while the run still worked. Each call now saves the decision, hands the work to the next stop to a background process and returns at once with `working: true`; `autocode_status` (`status`) takes `wait_seconds` (`--wait`) to wait for the next stop up to a limit the agent chooses. A call that would advance a run while it works is refused rather than queued. While an MCP call waits, a client that sent a `progressToken` gets `notifications/progress` every few seconds with the run's progress line.
- **The Tester now probes beyond the plan's own examples before it marks a criterion checked** (#3937, #3923, #3922, #3902, #3900): the independent Tester could mark a behavioral criterion PASS by citing only the approved checks, so a defect just outside those examples (a documented subclass, non-ASCII digits, a parser's size limit, two failures at once, code that reverses the plan's stated order) was delivered as checked. Each PASS criterion now cites at least one check the Tester ran itself, or gives a short `probe_reason` where no input can vary. The runner and `autocode report-check` refuse one that has neither, and send it back for one more Tester run or a report-only repair, never to a person. `validation.tester_probes` records which cited checks were the Tester's own.
- **Resume can correct a retained Tester report after its validator changes.** An authenticated report rejected only by the updated checks gets a bounded report correction without repeating the baseline, regression proof or full Tester run (#3868).

- **Requirements, the Planner and the Plan Reviewer check that each criterion tells the requested behavior apart from the original code and from a broken version of what it promises** (#3942, #3896, #3917, #3941, #3946, #3905, #3884, #3894, #3918, #3901): plans reached approval with negative-path checks the original program already passed through a usage error, installed-entry-point tests that ran the source tree, discovery checks that named the file explicitly, invalid-input examples that never crossed the parser's option boundary, examples calling an existing constructor that raises today, worked examples taking an operand from another record, contracts narrower than the helper the approach reused, a confirmation summary contradicting its requirement rows, and a per-row whole-collection pass for a bulk import. One shared policy (`autocode_acceptance_policy.DISCRIMINATING`) now goes to every stage that writes or checks acceptance examples, and the Plan Reviewer raises a blocking concern naming the baseline or broken variant that passes a criterion. It is stage instruction, not a new rejection check, and asks the person nothing new.
- **A Plan Reviewer can read the full planning rules it must audit** (#3907): when the rules were too long to send inline, the handoff sent a 240-character summary of each and named the file that kept them whole, but a read-only planning shell could open only the run's `planning/` directory, so reading that file failed with "Operation not permitted" and the review was accepted on the summaries. The run's `context/` directory, where every handoff keeps what it sends only in summary, is now readable from planning shells and from Kilo's whole-client boundary; the run's state, events and other runs stay unreadable.
- **The status view says why a stage's report was rewritten** (#3831): a "rewrote its report" recovery named no reason, and the run kept only the latest rejection per stage, so two Plan Reviewer report repairs could not be told apart. Each rejection is now kept with the repair, and the recovery shows them in order ("Its report: …", "Rewrite 1: …").
- **OpenAI models run on an OpenAI API key in Kilo, not only a ChatGPT login**: a run with an `openai/...` stage on Kilo paused with `PAUSED_BILLING_ROUTE` ("models require login mode 'oauth'; found ['api']") when Kilo's OpenAI login was an API key, and model discovery hid those models. A declared login route can now accept several modes, each with its own billing (`expect = ["oauth", "api"]`, `billing = { oauth = "subscription", api = "pay per token" }`), and the login check, discovery and stage choices read that one declaration, so a key shows as pay per token and a ChatGPT login as the subscription. OpenCode already accepted both. The Codex engine still runs only on a ChatGPT login, and an `OPENAI_API_KEY` set in the environment still never overrides a tool's own saved login.
- **VS Code reads and commands keep their output and results**: text the CLI wrote is no longer damaged when a character such as `é`, `€` or an emoji is split between two reads of its output (#3854). A command or status read that finished before its deadline is no longer reported as stopped with an unknown result when a leftover child process holds its output open; its result is delivered (#3850). Each chat now reads its own status, so a slow chat in another tab no longer stops the open chat from updating (#3851). A status read that is slow or misses its deadline now writes when it started, produced output, exited and closed to the AutoCode output log, so the cause of an occasional minute-long read can be found next time. That latency itself is not yet explained (#3849).
- **Cargo and RSpec changes get mutation evidence, and a line no test can settle no longer sends the Builder back** (#3817): a Rust or Ruby change of ordinary size could not finish, because no mutant was made for it and every changed line needed its own hand-written Tester reason. Cargo and RSpec proofs are now mutated like Go and JavaScript ones. And the Builder was sent back twice for lines with no mutation site, which no test it adds could ever settle: such lines now wait for the Tester's reasons, and when they are all that is left the Investigator takes them in the first round.
- **A pause now stops the background base suite** (#3859): the base suite AutoCode starts on the original code while the Builder works kept running after the run paused or stopped at a deliberate boundary, still writing into the run directory. It is now cancelled and waited for (at most 60 seconds) at every exit from the build loop. A resumed run starts it afresh, as it already did.
- **The GitHub issue guide's examples work when pasted into a shell** (#3861): they passed an unquoted `#812`, which the shell reads as a comment, so the issue number and every option after it were dropped. They now use `812`, the guide says to quote `'#812'`, and the README's pull-request link lands on its section again. A documentation check now fails on such examples and on section links without a matching heading.
- **Usage and saved choices record what really happened** (#3903, #3867, #3888, #3858): four places where AutoCode recorded a model call or a saved choice wrongly, each fixed at its own cause. `usage.by_role` now groups each attempt by the route that ran it (`route_role`, then `execution_identity.role`, then the legacy `role` read by its job name), so Plan Reviewer and Completion Reviewer calls no longer land in one `task_planner` bucket, and the totals still add up (#3903). Every metered model access probe, finished, interrupted or recovered, now carries a valid execution identity naming its real engine, provider (`kilocode` for a Kilo probe, no longer `opencode`), model and reasoning level, so `usage.accounting.attempts` no longer shows `execution_identity={}` for it (#3867). A probe the provider refused for account credit, login or billing route now stops with one sentence built from the saved probe record, naming the model access check, the model, the stage and the cause, with no provider text, in the status, activity, recoveries and recovery explanation; it no longer reads "the Requirements step stopped: it could not finish", and a spending limit or the cost cap you set still reads as such (#3888). Saving stage choices (`stages.toml`) and probe measurements (`measured-routes.json`) now holds a file lock across each read and write, so two overlapping saves from the Stage Models panel or two editor windows both survive (#3858).
- **Read-only stages are told how to feed `report-check` without a temporary file** (#3875): the handoff note that advertises `report_check_command` named no input form, so models used a here-document, which Bash backs with a temporary file that a read-only stage's shell could not create (11 failed calls in two Kilo runs). The one shared note every stage reads now names the pipe form `printf '%s' '<candidate JSON>' | <report_check_command>`, how to quote a `'`, and why not to use `<<` or `<<<`. Which input forms need a file, per backend, is recorded in `docs/bugs/read-only-shell-input.md`. Containment and report-check are unchanged.
- **A large changed-line study now finishes on any test runtime** (#3950): when a project's tests ran on a global interpreter, Node or JUnit, the mutation study stopped after its first 900-second window, every unrun line stayed without evidence, and the run paused for a person. A proof the same invocation just made now continues its unrun sites in further windows within the saved allowance, rechecking its receipts and runtime identity before each one.
- **A check that could not establish a result is no longer read as a failure** (#3874, #3889, #3895, #3877): a protected-test replay half that timed out, a project suite that timed out on the candidate, a pytest session that aborted (exit 3, or its `pytest::internal` case) and an acceptance test command that could not start were each treated as a product or test defect, giving a wrong verdict or sending paid work to the wrong stage. One classification (`autocode_check_outcome`) now says passed, failed, or undetermined with a reason; an undetermined check keeps completion blocked as `PAUSED_VERIFICATION_UNCERTAIN` (the finished Tester answer is set aside so a resume runs it again), leaves preservation unproven, or keeps the written acceptance tests and re-runs them on resume without another model call.
- **A repair Builder's retry no longer pauses over AutoCode's own work** (#3948): when the runner's own rework rounds followed a repair and one of them timed out with partial edits, its retry paused `PAUSED_STALE_HANDOFF` as if a person had edited the files, and resuming refused again. A packet's Builder dispatch now asks the same question as the relaunch check: does every file hold its bound content or what the run's own chain of Builder attempts left. A person's edit is still a stale handoff.
- **`autocode probe` now holds the cost cap you set, exactly** (#3855, #3856, #3857): a reply with no price on record used to cost nothing, so a capped probe could launch every request and report $0.00. It is now counted at the whole allowance its run was given, and the summary says spend is uncertain. `--max-cost-usd` refuses NaN, infinity and non-positive values as a regular run does, each run's cap is rounded down to the cent, and no run starts with less than $0.01 left. A probe the cap cuts off keeps the model's earlier complete measurement and records the short attempt separately.

- **Go changes are no longer held for mutants that never ran.** Go answered a mutant's tests from its test cache when a test built and ran the package's own command, so the unmutated pass was reported for each mutant; and a mutant that did not compile stayed `not_run`, so its line could never be shown tested or given a reason. Each Go mutant now runs uncached, a mutant that does not build is left out as no mutation site, and the scripted scenario Tester gives its reasons only to lines with no mutant (#3817 follow-up).

- **Planning no longer asks you to approve a fix to its own plan.** When the plan contradicted itself, or held a test that could not run as written (a nine-byte HTTP/2 PING payload where the protocol takes eight), the Planner or Plan Reviewer asked you whether to correct it, with only one real answer, and an unattended run stopped there. Such a question now names the plan's criteria or milestones it is about, AutoCode records a correction request for the Planner, and you see the corrected plan for approval as usual (#3818).

- **A Go, node:test, Vitest, Jest or Mocha change of ordinary size can finish.** The changed-line mutation check ran only Python tests, so every changed line of such a change needed its own hand-written Tester reason, and the Builder was sent back twice for a gap no change of its could close: one Go run spent three hours and $13 after a passing proof. Those runners' proofs now get mutants of their changed lines, judged by the selected tests, under the same rules as Python. A runner that still has none (Cargo, RSpec and others) sends its lines to the Investigator at once and records why (#3817).

- A project whose tracked link leads out of it, such as `config/rates.json -> ../../shared/rates.json`, now passes its own tests in the runner's copies: the scratch trees of the regression proof and acceptance tests, and a native check's copy, point such a link at the file it leads to, where they had kept the relative spelling that leads nowhere from a copy at another depth and the Tester could not prove the approved plan.

- A stage may cite a file the project reaches through its own link out of the workspace, such as a shared `config/rates.json`, by its path in the workspace: the citation and read checks now take the same answer as the sandbox (`autocode_workspace_links.linked_file`), where they had refused it as "not a file in the workspace" and sent the report to a repair and an Investigator call.

- **A contained shell starts quickly on macOS for a large repository.** The macOS sandbox wrote one deny rule per file of a verification copy, so a shell took 10 to 22 seconds to start, and for a repository as large as Django the policy could not be compiled and no stage could start. One rule now protects the whole copy. In the Kilo backend those rules also came before the grant that undid them, so they never held; they now follow it (#3812).

- **A cost cap now holds while a stage runs.** The cap was checked only between stages, so one stage could run well past it: a run capped at $6 paused at $8.30 after its Builder alone cost about $2.40. The running stage's spend so far is now checked every 15 seconds; once the run reaches the cap the stage is stopped as Stop now stops it, its partial work is kept, and raising the cap runs it again.

- **After you confirm the Requirements summary, the run names the Planner as next.** It printed "No contract yet; resume to interview with the Requirements Gatherer" though Requirements was done and the Planner was the next stage. It now names the stage that works on the plan next, and keeps the Requirements wording while questions wait for an answer.

- **A source-roots stop is no longer offered as "readable again"**: when discovery under the configured source roots could not see every checkout, the status view still offered to continue because the task's own folder was readable, and continuing stopped at the same place. The offer now rechecks discovery too, so the stop shows what to fix instead of a continue that cannot work.

- **Plan review no longer asks you about hang guards or tests the plan leaves alone.** The rule against timing-based tests was applied to a deadlock fix's generous thread-join bounds, which only turn a hang into a failure, and to the project's existing tests, so the Planner asked the person twice to choose between the rule and the plan. A hang guard and an unchanged existing test are now outside the rule, and restating a timed criterion without the time is a proof correction AutoCode makes itself.

- **A slow host no longer pauses a run at a model-free setup check.** When Kilo's catalog or policy check, or the sandbox's start check, only ran out of time, the run paused for the person to resume, though no model was launched and the same check answered on the resume. The run now waits and runs the launch again, three times at most for one stage, and records each wait.

- **A run that ran out of automatic recoveries no longer tells you a command to type**: its recorded end quoted the last timeout's operator advice ("change it with autocode resume --max-idle-seconds N"). The end you read now names the cause in words; the full cause stays in the run's evidence.
- **The Runs tree and Run Details show a chat's status in words**: each chat in the VS Code Runs list read like "5m ago · PAUSED_PLANNING_BUDGET → draft_plan", its tooltip listed status and phase codes, and Run Details led with the status code. They now read "5m ago · Paused by AutoCode → Planner": the registry list and the status view carry `status_label` and `next_stage_label`, worded once in the core, and the client falls back to plain words for an older core.

- **A stopped step with no saved source no longer asks you to inspect it**: when a step you stopped or set aside had saved no copy of the original source, the chat showed "Original source needs inspection" and asked you to inspect the archived attempt before starting a new run, and pressing Continue left it there. No retry of such a step can be checked, so the next Continue now ends the run with that recorded reason, as it already did for a step its provider stopped.

- **VS Code wording**: the reply card after AutoResolver's question no longer says "Recovery is reviewed"; a planning-limit summary from an older core no longer shows its command flags; and a command that runs out of time says how long AutoCode waited instead of printing the command and its flags in the Stage Models panel and the chat's model chip.

- **A spent quota found before a step starts asks for the step's model**: when the model access check that runs before a step found the Tester's account at its usage limit, the chat stopped with "AutoCode is blocked on internal recovery" and offered only to inspect the saved work or start a new conversation; the CLI refused every answer and resume. That check's stop is now the same model question as a quota stop inside a step (`--answer route-ROLE=MODEL`, offered as the chat's named action), the answer sets nothing aside, and the next resume checks the named model before the step runs.
- **A guard the code does not meet yet goes back to the plan**: a criterion planned as a guard (behavior that already works) whose test failed on today's code went back to the Tester, then the Investigator, and ended in a pause saying the case could not be tested on this host. Once the Tester's rewrites are spent, the runner now runs the same test on the original code; when it fails there too, the plan goes back to plan review with that criterion relabelled `test:` and the failing line shown, and needs its own approval before the Builder starts. Once per criterion: a second disagreement takes the old path.

- **At a limit you set, the next action is raising it**: at a cost cap (or an active-time or iteration limit) that AutoResolver could not settle, the chat said "A written reply can't lift a limit", yet the run's next action, and the chat's reply box, was AutoResolver's request for corrective information. The raise sat beside it as a second offer. The run's next action is now the raise itself, with your number in its one slot, and the chat offers no reply box at such a limit.
- **A model call that ended before it did anything is retried, whatever the error**: OpenCode aborted the independent Tester 34 seconds in (`MessageAbortedError: Aborted`), before it ran any tool, and the chat stopped with "AutoCode is blocked on internal recovery", offering only to inspect the saved work or start a new conversation. AutoCode retried such a call only for a few listed failures (a connection reset, a retryable API error, a stream dropped with no usage), and only for stages that read the workspace. It now decides from what the call did: when the stream shows no tool ran (for a reading stage, only completed reads), no turn finished, the workspace is unchanged and the provider's processes stopped, the call runs once more. Quota, rate limits, sign-in, content filters, output limits and errors the provider itself calls final keep their own handling, and a second such failure still stops.
- **A resumed chat no longer offers to resume again while it starts**: after Resume or a raised cost cap, the chat kept showing the pause and its Resume button for a minute or more, until the new controller had finished its checks and saved; pressing it again was refused. While a live controller holds a saved stop, the status view now names no action, reads "Continuing" and counts as working.
- **Stop now and Send now are a person's stop, not a failure**: ending a running stage with Stop now or Send now went through the timeout path and was counted as a provider failure: it entered the failure ledger as `PAUSED_PROVIDER_TIMEOUT`, spent an automatic recovery, and two presses on the same Tester or reviewer could send the run to the Investigator as a stall. It now counts as none of these, its archived attempt says "Stopped by you", and the chat says "You stopped the Builder. Its partial work is kept." instead of the stage's card simply disappearing.
- **Tests in the directory a project's pytest configuration names are tests**: a run on pytest itself, which keeps its suite in `testing/`, stopped before the Completion Reviewer with "Python product/test ownership is ambiguous for changed path testing/test_assertrewrite.py". Test directories were known only by name (`tests/`, a root `test/`), and beside product code that imports modules by computed name every test kept anywhere else was ambiguous. AutoCode now reads `testpaths` from the original tree's pytest configuration, as pytest does, and treats each directory it names as a test directory, unless the packaging ships it or other code imports from it.
- **A run's proofs use the Python the run started with**: a run started where the project's virtualenv (kept outside the project) was on PATH, then continued from VS Code, ran its pre-build acceptance proof with the system `python3` instead. That Python's own pytest plugins failed to load, no test ran, and the run paused asking the person to correct tests that were not at fault. Every clean run of a run now finds its suite with the interpreter the run recorded with its test suite (or the explicit `python` setting), whatever this process's PATH says.
- **A stop on a refused answer says which step, why and what resuming does**: every such stop said only "The saved report could not be accepted in its current form" with a "Resume after correction" button, whatever the step and whatever was wrong. The chat now names the step, gives the first plain sentences of the recorded rejection, says how often AutoCode repaired the answer and what the Investigator found, and offers "Try the … step again", which needs nothing corrected first. Stops about run records are no longer called report problems.
- **A Codex login every run refuses says what is wrong, and Connections agrees**: "Joint planning requires Codex signed in with ChatGPT, the default OpenAI endpoint and no API-key environment overrides" listed four conditions at once. The refusal now names the one found (an API-key login, an `OPENAI_API_KEY` in the environment, another endpoint) and its fix, and Connections and the engine a new run picks read the same answer, so Codex is no longer shown as ready, or chosen, for a login a run would refuse.
- **A chat is a discussion until you approve a plan**: Requirements now answers your latest message first, every time. A question gets its answer, "figure out why" gets the cause it found in the code, and "should we" gets its recommendation. Before, a summary of the change it understood replaced the answer. The summary and its approval come after the answer and are only an offer; reply instead and the discussion goes on. A follow-up turn also carries the earlier conversation, not only the newest answer, so "go with your first option" from several turns back is understood.
- **VS Code says when it is still reading a chat or the chat list**: with a few hundred chats the History list's first read takes several seconds, and until then the list was empty, as if there were no chats. Opening a saved chat showed a new chat's greeting and "Use the action above, or start a new chat." with no action above until its status arrived. The list now shows "Reading chats…" and a chat being opened says "Opening this chat…".
- **The chat names the backend and the model while a stage starts**: the note before a stage's first reply always said "Starting the model", because it read a `model` field stage records never have. It now reads the launch route and says what is happening, for example "Kilo is starting and zai-coding-plan/glm-5.3 is reading the request; its first reply shows here (57 s so far)", then "Kilo started; zai-coding-plan/glm-5.3 is replying." Display only.
- **Self-healing machinery and nonzero live-log commands stay calm in VS Code chat**: while AutoCode is running on its own, rejected reports, format-only report repairs, automatic stage retries and nonzero exploratory shell/tool calls (`grep`, fail-first test runs) no longer show `"answer not accepted"` / `"Why the last … answer was not accepted"`, `"this attempt only corrects the last answer"`, amber `#struggling` / status-bar warning alerts, or `--vscode-errorForeground` red lines in the active chat card, live agent log or working stage badges. Full attempt, repair and recovery evidence remains in `Show details` and `Run details`, and error-red styling applies only when a run actually stops or an action fails.
- **A project whose code is a link out of it can run its tests in the sandbox**: in a live run on macOS a Builder's tests could not import a tracked file that is a link to a sibling directory, because the sandbox refused every read outside the project, so it tested a copy instead. Sandboxed stages may now read, never write, what the project's own links lead to; the home directory, `/` and secret files such as `.env` stay unreadable.
- **Recovery stops explain what failed**: AutoCode names a provider sign-in timeout or a workspace access denial when it cannot recover the step. Workspace access denials use their own retry limit under default settings. Detailed diagnostics stay with the saved attempt.
- **A Kilo Builder's stage record says it ran in the sandbox** (#3770): since writing Kilo stages run in the kernel sandbox, their stage record still said "Config-tool sandbox flag and workspace snapshot checks" and left out the sandbox it ran in. It now records the contained shell and its boundary, as the checkers' records do.
- **Interrupted read-only stages can recover after their supervisor is lost**: on Linux, an enclosing capture's kernel-confirmed process-family cleanup can settle the exact stopped attempt when its keeper's receipt remains unfinished or is missing. The run retains the attempt and usage and rechecks its source, launch settings and recovery limits before continuing.
- **Bridge recovery status is clearer**: the GitHub bridge leaves core-named automatic continuation actions to the run instead of asking for issue feedback, and reports a stopped run when no action is available.
- **A shell read that fails on one file still counts the files it printed**: when a stage ran `cat a b c` and one of the three was missing or refused, the command exited 1 and none of the three counted as read, so the stage's citations of the other two were rejected and its report repair, which has no tools, could not recover. Requirements paused twice this way in a live run. A failed command now counts a file it names when the file's whole text appears in its output; a `path:LINE:` line from a failed command still counts for nothing, since a failed build or test prints those as errors.
- **Kilo stages on macOS run in the macOS sandbox, so a Kilo Builder there cannot write outside the project either** (#3770): Kilo's checkers, Planner and Builder on macOS used Kilo's own permissions (#1766), and in a live run a Builder's shell wrote outside the project. They now run their shell in Seatbelt, as on Linux in bubblewrap. Each sandbox has its own qualified Kilo releases: 7.8.3 on Linux, 7.8.27 on macOS, which passed the native Kilo tests there. Another release stops before any spend, and `autocode setup` installs the one qualified for your machine. Inside Seatbelt a stage cannot listen on 127.0.0.1, so on macOS tests that start a local server run only in AutoCode's own checks.
- **Model measurement keeps selections clear when choices change**: if a selected candidate disappears, Stage Models names the unavailable model, keeps the remaining selections and refreshes their cost estimate before a measurement can start.
- **Acceptance tests neither invent host-fallback behavior nor deadlock Builder on defective protected tests** (#3350): pre-build skip and unreached-skip rewrites no longer pressure `write_acceptance_tests` to invent unapproved host-runnable fallback assertions; `cannot_write` records structured `acceptance_tests.cannot_write` evidence, checks with the Investigator once before pausing, and restores `PAUSED_ACCEPTANCE_TESTS` with plain host-limitation wording and Investigator diagnosis across CLI, terminal chat, and VS Code so `--feedback` revises the plan cleanly; and independent post-build stages (`tester`, `review_checkpoint`, `review_completion`, `resolve`) audit protected spec-first acceptance tests and route `contradicts_case` or `broken_fixture` defects back to `write_acceptance_tests` (up to 2 rounds per `(contract_hash, case_id)`, verified against `original-reference`, admitting unchanged post-repair Builder candidates cleanly, and exposed in `autocode report-check` and `view.recoveries`).
- **A Kilo Builder on Linux runs in the kernel sandbox, so it cannot write outside the project** (#3770): a writing Kilo stage had no OS boundary, and in a live run a Builder's shell wrote into a sibling directory through a link inside the project. Where Kilo's checkers already run in the qualified kernel shell, the Builder now runs there too, with only that shell, and its writes are confined to the project on their resolved paths. macOS is unchanged until its Kilo release is qualified.
- **A stop shown in the terminal chat or a GitHub issue no longer tells you to type `autocode resume`**: the run's stop reason also carries advice for an operator at a shell, and the VS Code client already left it out. The terminal chat and the GitHub bridge now show the reason without those sentences too, so a person reads what stopped (and an Investigator's question) and takes only the named action.
- **Replacing a link with the file itself no longer stops the run**: a Python file that was a link leading outside the project had no role AutoCode could read, so once the change replaced it with the real file, every resume paused on "Python product/test ownership is ambiguous" and nothing recovered it. The new file is now read for its own role, as product code or, on a test path, as a test.
- **A Kilo Builder can no longer edit outside the project through a link**: Kilo judges its external-directory rule by the path as written, so its `edit` tool changed a file in a sibling directory through a tracked link inside the project, while its `read` of the same path was refused. A writing Kilo stage now denies its file tools every link in the project that leads outside it, observed from the workspace before each launch; the shell stays under your own Kilo rules.
- **Follow-ups retain proven tests when their explanations are corrected**: updating a completed criterion's baseline description or adding citations no longer makes its unchanged, authenticated test look new. A retained acceptance report can use one bounded local recheck when its already-passing tests have that provenance; prior attempts and the independent final proof remain in place.
- **An investigated report can use its bounded retry**: when an Investigator approves one more repair of a rejected report, an already-spent Resolver allowance no longer blocks that exact repair before it starts. The original attempts and limits remain recorded; changed inputs or a consumed retry cannot reuse the grant.
- **VS Code keeps the right context while you review and configure a chat**: plan text preserves literal punctuation, model settings reject stale panel actions, decision and model drafts survive unrelated refreshes, History honors a filter changed during loading, and status, list formatting and connection checks give clearer feedback. The finished card counts the run's saved comparison, including empty files and Tester-authored files, instead of combining partial lists.
- **Report rejections use plain language in progress**: internal report-field paths remain in attempt evidence but no longer appear as instructions or explanations in the chat's recovery summary.
- **No shipped default asks GLM-5.3 for a level it does not have** (#3630): the OpenCode Builder default, the model pins, the route qualification table, the scoring ladder and five live and scenario profiles named GLM-5.3 at `medium`, which its tools do not declare (it offers low, high and max). A typed profile level was refused at launch. Each now names high, the level the runner already fitted medium to, and Requirements names low. One record of what a model declares (`autocode_route_fit.KNOWN_DECLARED`) is checked against every shipped table.
- **The Resolver runs when the task planner has its own tool** (#3630): a run started with `--role-transport task_planner=TOOL` paused `PAUSED_STALE_HANDOFF` ("Recovery packet: current source, task, settings, contract or scope changed before admission") the first time the Completion Reviewer sent work back, because the Resolver's tool binding, derived from the task planner's at its first launch, was missing from the settings the recovery had been bound to. The binding now counts it as derived, as it already counted the Resolver's route; a binding that changes after it was derived still stales the recovery.
- **A clearer Connections page**: backend choices now use responsive cards, a visible selected state and clearer action hierarchy while following the active VS Code theme.
- **An interrupted checkpoint no longer asks you to handle an uncertain attempt**: when AutoCode cannot prove the stopped attempt is safe to recover, it records an internal block and retains its work and evidence instead of offering an abandonment and resume sequence.
- **Connections keeps the latest check**: a slow earlier backend list could replace a newer connection check and show stale account status. Older reads can no longer overwrite newer results.
- **The Resolver runs when the task planner has its own tool** (#3630): a run started with `--role-transport task_planner=TOOL` paused `PAUSED_STALE_HANDOFF` ("Recovery packet: current source, task, settings, contract or scope changed before admission") the first time the Completion Reviewer sent work back, because the Resolver's tool binding, derived from the task planner's at its first launch, was missing from the settings the recovery had been bound to. The binding now counts it as derived, as it already counted the Resolver's route; a binding that changes after it was derived still stales the recovery.
- **Extend total active time before approving a plan** (#3749): VS Code's plan approval view now lets you raise the run's total active-time limit. Saving keeps that exact plan pending and starts no work; approval remains a separate action.
- **Claude Code offers Fable 5.2**: the Claude Code backend refused Fable 5.2 before launch as a model it does not offer, although a Claude subscription login serves it. It is now listed, so any stage can run on it there.
- **The Investigator runs on the tool that offers its model**: in a `kilocode` run whose roles use more than one tool, the default Investigator took another role's model but launched it on the Plan Reviewer's tool. A live run took the Planner's model, which ran on Claude Code, to Kilo, which does not list it, so the Investigator never started and the run paused for a person. The default Investigator now copies that role's whole route, its model, engine and tool, and that tool's saved identity.
- **A refused report repair says exactly why**: most refused report edits said "insertion before existing array items is forbidden", even for a remove past the end of an array or a number used on an object, so a live Requirements repair could not correct itself and deleted entries instead. Every refused edit now names its path and what the report holds there (the object's fields, the array's length, the absent field), and an ambiguity-audit dimension whose status and citations disagree names the status those citations need (code the stage read is `repo_convention`; a requirement, answer or source id is `specified_in_source`).
- **A blocked chat says what stopped and offers a way on**: "AutoCode is blocked on internal recovery" said only that AutoCode could not safely continue, with no cause and nothing to do. It now names the step and the reason from the saved facts, for example "The Plan Reviewer step stopped: its model provider ended the call without a confirmed result, and AutoCode's own retries for it ran out.", the run's stop reason says the same, and the card offers "Start a new conversation" in VS Code and every client, while this chat keeps its saved work.
- **A refused account is named again when AutoCode's recovery is exhausted**: since #3682 an exhausted internal recovery stops with nothing to answer and shows only "AutoCode could not safely continue its internal recovery". When the provider had refused the account (HTTP 403) or its credentials (HTTP 401), that hid the one thing only the person can fix. The blocked recovery card now says the account or sign-in was refused, from the core's own diagnostic, never the provider's message. Five test modules that still expected the old question (`test_network_retry`, `test_supervision_cli`, `test_provider_credentials`, `test_kilo_wrapper_idle_cli`, `test_quota_route_cli`) now check the blocked contract #3682 introduced; they had kept master's full suite red since it merged.
- **A refused account is named again when AutoCode's recovery is exhausted**: since #3682 an exhausted internal recovery stops with nothing to answer and shows only "AutoCode could not safely continue its internal recovery". When the provider had refused the account (HTTP 403) or its credentials (HTTP 401), that hid the one thing only the person can fix. The blocked recovery card now says the account or sign-in was refused, from the core's own diagnostic, never the provider's message. Five test modules that still expected the old question (`test_network_retry`, `test_supervision_cli`, `test_provider_credentials`, `test_kilo_wrapper_idle_cli`, `test_quota_route_cli`) now check the blocked contract #3682 introduced; they had kept master's full suite red since it merged.
- **A report repair that timed out is retried, not held for a person, when it was asked for edits**: a Requirements, Planner or review report that is refused gets a bounded repair, and since the edit form those repairs answer under their own output schema, made from the stage's and pinned to the rejected report. The timeout recovery compared the two schema files byte for byte, so every timed-out edit repair looked like changed evidence and the run held at `PAUSED_RESOLVER_OPERATIONAL` (a Requirements repair that timed out under load, 2026-11-16). It now reads the same answer the accepted-report check already used (`autocode_repair_provenance.same_schema`); so does `--retry-report` for a Tester. An edits schema that is altered or pinned to another report is still held.
- **Model preflight stops immediately on unavailable models, and partial `--<role>-model` overrides fit untouched default efforts** (#3732): deterministic non-retryable model-unavailable or account-unsupported preflight rejections across OpenAI, Anthropic, subscription plans, and gateways now stop at `PAUSED_BILLING_ROUTE` naming the affected role with `$0.00` zero-token accounting instead of continuing as `uncertain` until a late execution stage fails (`autocode_model_unavailable`, `autocode_model_preflight`, `autocode_support`); and passing `--<role>-model` without `--<role>-reasoning-effort` inherits `stages.toml`'s saved effort when the typed model matches and fits untouched `runner_default` efforts against the model's declared variants while preserving `PAUSED_EFFORT_UNSUPPORTED` for explicit unsupported effort flags (`autocode_stage_choices`, `autocode_configure`).
- **Chats saved before the stage rename continue instead of ending with "This chat can't continue"**: a run saved under the old route names (`astra`, `glm`, `terra`, `sol`) and stage names (`astra_discovery` ...) is now read with the job names and carries on where it stopped: at its open question, from its approved plan without another approval, or with a follow-up after it finished. The plan the person approved keeps its token. A run an older AutoCode is still working on is left alone until that worker stops, then continues here. The rare saved run no rename can settle, and a run at a retired stage, say so in plain words with no internal names.
- **Stage-prompt guidance inserts before `CURRENT HANDOFF DATA`, and multi-milestone serial repairs preserve Resolver `affected_paths`** (#3734): all 10 stage-prompt instruction injectors across `autocode_resolve_repair_job`, `autocode_stuck_job`, `autocode_publish_guard`, `autocode_provider_launch`, `autocode_visual_runtime`, `units/autoreview`, and `units/common` now route through `tool_handoff.before_handoff` (guarded by an AST scan test across `tools/`) so appended guidance never corrupts the trailing JSON handoff object before launch; and `autocode_goal_lifecycle.runs_serially` derives serial repair status from live `current_task` and active batch state rather than total milestone count or historical waves, preserving cross-module `affected_paths` assigned by the Completion Reviewer or Resolver during serial `REWORK`.
- **A provider that is out of credit is a quota stop, whoever the provider is**: Anthropic's "Your credit balance is too low to access the Anthropic API" (an HTTP 400) matched none of the phrases AutoCode knew, so the run paused as `PAUSED_PROVIDER_UNCERTAIN` and asked a person to inspect the attempt and set it aside. OpenRouter's "Insufficient credits", DeepSeek's "Insufficient Balance", xAI's spending limit, Z.AI's and Moonshot's "please recharge" and a bare HTTP 402 stopped the same way or as a rate limit. One check now reads what the provider reports (an HTTP 402, a billing error type, or credit, balance, funds or a spending limit said to be used up or to need buying), and the stage stops as `PAUSED_BUDGET`: the run moves the job to another model or asks which model continues it. A rate limit, including one that suggests adding a payment method, is still a rate limit (`autocode_provider_funds`).
- **Questions about a finished task are answered from what it did**: after a task completes, a follow-up such as "what did you change?" or "was it tested?" is answered by Requirements in its read-only session, which now gets the result you were shown, the files the task changed and its plan's criteria with how each was checked (each bounded). Before, it saw only the earlier request. Nothing is planned or built for a question.
- **A pause no longer asks for a time per step; it is a setting**: resuming your own pause showed a "Time per step (seconds)" field, a question about how AutoCode runs rather than about the task. The pause now just resumes. Set the limit for new chats with `autocode.maxStageSeconds` in VS Code, `max-stage-seconds` in `.autocode/config.toml` or `--max-stage-seconds`; `--resume-paused --max-stage-seconds N` still changes a paused run's limit. The field after a step timed out is unchanged.
- **Recovery offers, stage-model switching, report-repair compaction, changed-code progress, and Builder classification routing stay aligned across pauses** (#3730, #3731, #3735, #3736, #3737): recovery visibility and CLI admission share one planning-feedback and settlement predicate across `autocode_planning_feedback`, `autocode_pause_authority`, `autocode_recovery_view`, `autocode_chat_view`, and `autocode_operational_disposition` so thin clients never see dead-end or rejected actions on `PAUSED_BUILDER_CLASSIFICATION`, `PAUSED_PROVIDER_UNCERTAIN`, `PAUSED_STAGE_ABANDONED`, `PAUSED_ORCHESTRATOR_WORKER`, or planning `PAUSED_REPEATED_FAILURE`; route-only `settings.roles` updates (`--stage-model` / `stages list --run-dir`) authenticate cleanly across `checked_recovery`, `work_guard`, and `autocode_action_recovery` without invalidating abandoned-stage recovery proofs; report repairs strip runner `report-check` heredocs, compact inline schemas and `gap_id` handle enums below the 256 KiB handoff cap, archive exhausted unlaunchable repairs before holding, and revalidate saved reports against `original["launch_route"]` after post-rejection route climbs; `evidence_ledger` records shrinking changed-code gaps as monotonic progress while `require_tester_decisions` skips pure `["not_run"]` budget lines and routes repaired `missing_tests` `FAIL` reports through the Builder/Investigator fallback without relaxing `PASS` gates; and untouched parallel Builder `user_request` slices defer serially (`SERIAL_USER_REQUEST`), structural read-only runner planning events keep Plan Reviewer failure receipts intact, concrete non-user Builder failure classifications route deterministically, execution classification slots stay isolated from `plan`/`operational` rows, and transient budget/environment pauses retain active Investigator guidance.
- **Multi-question answers and older recordings replay** (#3650): `autocode_goals.answer` records the open `pending_questions` list on a multi-question pause, so batched `answer_many` / `--answer` runs export and replay each step's exact question set; `autocode_replay_recording.match_action` keeps recordings made before `allow_custom` was exported (five-key question bundles) replayable, while still checking `allow_custom` strictly when it was recorded.
- **Live runner and mutation check progress, plain person-facing machinery summaries, and macOS Seatbelt loopback UX** (#3733): `autocode_runner_check.track()` and the verification / mutation writers (`autocode_verify`, `autocode_first_suite`, `autocode_regression`, `autocode_changed_code_proof`, `autocode_changed_code_continuation`, `autocode_mutation_check`) now persist and refresh live `phase`, `current`/`total`, and `elapsed_seconds` progress across `autocode_run_view`, `autocode_chat_activity`, and the VS Code chat header (`isWorking()`) without flooding `progress_messages`; `autocode_person_text`, `autocode_status_summary`, `autocode_recovery_history`, and VS Code `details.ts` / `panel.ts` translate raw validator diagnostics (`CURRENT HANDOFF DATA`, `gap_id` enum, schema paths, `--flags`) into plain human-readable prose while preserving exact `stop_reason` / `saved_reason` records; and `doctor`, `connections`, `autocode_recovery_view`, and VS Code `routesSection` surface accurate macOS Seatbelt `127.0.0.1` loopback bind guidance across `codex`, `opencode`, and `kilocode`.
- **An open VS Code result diff follows newly saved code**: comparisons are bound to the public checkpoint identities, so a later Builder result refreshes an already opened diff. Superseded reads and errors cannot overwrite it, and unchanged status polls do not repeat the read.

- **Retained recovery checkpoints reach their evidence owners**: ordinary continuation selects observations from the owners themselves, including old validation limits, verified acceptance-test corrections and planning-only recovery counters. An obsolete machinery-question token is not required to inspect retained evidence. Each continuing outcome is recorded and revalidated before dispatch; spent limits, uncertain work and changed evidence retain their existing boundaries. Already committed planning feedback reaches the ordinary resume guards even when a queued intervention left it paused, without replaying its owner or granting early dispatch. The status view and admission also share the authenticated-incident check, so incomplete evidence cannot advertise a recovery command that Core will reject.

- **Archived completion recovery survives dispatch to its verification stage**: the final work guard now accepts the normal transition to Running for an already applied, evidence-bound recovery. Both abandoned reviews and timed-out completion validation previously rejected their own valid recovery after this transition. Source, task, contract, archive and spending checks remain in force, and Running alone cannot select a recovery.
- **Rejected recovery input leaves its checkpoint intact**: answers to obsolete machinery questions and stale expected-plan tokens are refused before metadata admission can migrate the old question into scheduled recovery. The original attempt, approval, evidence and stage remain unchanged; genuine current requirements questions keep their existing answer path.
- **Recorded question replies replay with the same answer choices**: export and status use one question projection, including whether a custom answer is accepted. Requirements confirmations, ordinary answers, delegated defaults and retained checkpoint choices no longer diverge solely because export omitted that capability. Replay still refuses changed question terms or answer policy.

- **Every lab's models are one family, and routers are never suggested to measure**: Gemini, Kimi, Grok, Qwen, DeepSeek, Llama, Mistral and MiniMax models now each share a family, as GLM, MiMo, Claude and GPT already did, so no model checks work from its own lab on a provider that lists them. Before, `gemini-3.8-flash` could review a plan from `gemini-3.1-pro`. The one table is `autocode_model_identity.FAMILIES`, which the independence check, the quota fallback and the measurement shortlist all read. The shortlist also drops a gateway's routers (`auto`, `auto-frontier`), which pick a different model per request, so nothing can say which family answered.
- **Saved recovery evidence is reconsidered on ordinary continuation**: planning reserve and archived-completion owners no longer require an operator resume flag merely to inspect existing evidence. They still validate the exact retained attempt, existing limits and final admission; stale or insufficient evidence stays blocked. Historical recovery tests now seed the original saved bytes and receipt identities instead of passing them through today's machinery-question normalizer.
- **Requirements preserves the examples being approved**: every confirmation section keeps significant spaces and shows embedded tabs and line breaks explicitly. Previously only acceptance examples were protected, so the same example in Behaviors, Constraints or an assumption could change before approval. Messages and plan cards in VS Code chat and Run details also preserve spaces when displaying those examples.
- **Component and package tests participate in mutation and stability checks**: AutoCode's isolated unittest collector now carries the observed test selection and stop-after-failure policy through every collection process. The shared Python command contract preserves that collector instead of trying to replace it with direct module imports. Root tests, family hooks, components, repositories and arbitrary package families keep their original collection context; unknown scripts remain unsupported and missing or extra results still fail verification.
- **A controller interruption of a read-only stage recovers from evidence**: after authenticated clean shutdown and unchanged source, task, plan and settings, the core archives the unfinished attempt and schedules a fresh one within the existing recovery allowance. Current independent validation survives; missing evidence returns to verification. VS Code takes the exact metadata reconciliation offered by status once, and follows a changed command even when the stage stays the same. The interrupted response, usage, model choices and spending limits remain recorded; unknown cleanup and changed inputs authorize no retry.
- **A module's tests are found however its directory reaches `sys.path`**: since #3684 the changed-code mutation check runs each mutant only against tests whose imports reach the changed file, and it resolved imports only from the roots it knew. A test that inserts its own directory into `sys.path`, or a `conftest.py` that appends one, selected no test, so every changed line counted as unobserved and the run stopped at `PAUSED_BUILDER_CLASSIFICATION` (the local compose scenario failed this way). An import now reaches every workspace module whose path ends in the imported name (`autocode_affected_tests`).
- **A run AutoCode ended reads as stopped, says what failed, and a repeated failure is seen as one**: the progress line of a run AutoCode ended itself read "Next: Builder · … · nothing needed from you"; it now reads "Stopped: AutoCode could not finish this task". The ended stop text ran its clauses together ("attempt This run launches …"); it is now whole sentences and names the checks still failing (`autocode_stop.ended_sentence`). The rework ledger identifies a reviewer's finding by what it says, not the fresh id each report gets, so a loop failing the same check is a repeat rather than new evidence on every attempt (`autocode_evidence_ledger`, #611). Four fake scenarios (`provider-idle-hang`, `cost-cap-resume`, `quota-route-handoff`, `route-builder-handoff`) were brought back in line with master.
- **Temporary repair-route release and `resolve_repair` stop/retry lifecycle guards**: temporary derived routes (`repair_resolver`, `stuck_investigator`) now release `roles`, `transport_identities`, `provider_transports`, and `sessions` through `autocode_report_repair_route` across `resolve_repair`, `revalidate_resolver`, `investigate_stuck`, and `--role-transport` checks (removing empty transport maps so revalidation digests match and avoiding `transport_identities` creation on non-OpenCode routes); `stuck_job.drive` preserves user `Stop Now` (`PAUSED_INTERVENTION`) checkpoints without abandoning queued `resolve_repair` or `investigate_stuck` work; `resolve_repair_job.timed_out`, `apply`, and `abandon` keep post-deadline-extension retry completions intact while restoring paused status/phase and clearing `resolve_repair`-owned `pending_report_repair`; and `resolve_repair` never recursively escalates its own rejected report.
- **Multi-round Requirements keeps planning call-cap renewal, overlap matching, and initial per-turn clarity aligned** (#3651): person-initiated question delegations (`--delegate`, `--delegate-all`, `/default`) now renew the 20-call `--max-planning-calls` allowance while unattended `--skip-requirements` and runner-owned records remain non-renewing (`autocode_planning_calls`); speculative Requirements reading-time overlap normalizes offered option labels and free-text whitespace through `autocode_answer_options` in `assumed_defaults`, `answers_match`, and `answers_digest` so canonicalized selections of the offered default keep the background report (`autocode_requirements_overlap`); and `requirements_gather` judges and seals `workflow.clarity` (and `brief_size`) on each turn's first software-goal pass—including `--workflow` CLI pins, treating Round 1 person-facing `open_questions` as `"vague"`, preserving the seal across Round 2+, and resetting per `--follow-up` turn (`autocode_adaptive_planning`, `autocode_workflows`, `autocode_requirements_handoff`).
- **A bug in a test fixture, helper or data file is fixed without asking the person**: a fix that edits only test support the approved bug-fix plan names (a `conftest.py` fixture, a test helper module, a JSON file under `tests/`, Go `testdata/`) is proven by the project's own tests: those that failed on the original code must pass, and every test that passed must still pass. Before, it was refused as "Only test files changed; a fix must change product code", and a real run asked the person whether to make an exception. The runner's own per-test results must name no test in any changed file, before and after, so a test edited in place, a helper that gains a test, or a plan that also names product code is refused as before (`autocode_test_support`). The original-test gate reads the proof's recorded `test_support` and keeps that support under the original tests, instead of restoring the broken fixture and pausing.
- **A fix whose test is written inside the code file is proven with it**: a Python doctest, a Rust doc-comment example, a `#[cfg(test)]` module and a doctest document now count as the change's tests. Only their lines are put on the original code, checked by comparing the original program without them, so the proof still needs the example to fail before the fix and pass with it. Before, a fix with its doctest was refused as planning no test, and a real run asked the person twice how to prove it. One mechanism (`autocode_test_parts`) replaces the Rust-only splice.
- **Exported `GIT_DIR` and companion variables no longer hijack runs or Git helpers** (#3505): CLI startup (`autocode_entry`, `autocode_native_invocation`), the warm CLI/snapshot host (`autocode_source_host`), the agent/test subprocess membrane (`autocode_agent_env`), and AutoCode's Git and scratch-index helpers now strip Git's repository-location variables (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, and the rest of `git rev-parse --local-env-vars`), so a run started from a Git hook, `git bisect run`, or `git rebase --exec` always inspects and writes its target workspace rather than the outer repository Git named. `GIT_CONFIG_COUNT` key/value pairs and explicit helper scratch-index overrides are preserved, and bare repositories or detached work trees addressed only through `GIT_DIR`/`GIT_WORK_TREE` are consistently treated as non-repositories.
- **Bounded focused regression fallbacks, retained cross-retry execution history, and withheld timed-out capture batches** (#3433): `autocode_plan_proof_command` and `autocode_focused_suite` resolve dotted Python selectors (`-m unittest ...`, `pytest --pyargs`), strip line/node selectors (`./`, `::`, `:line`), read approved `initial_task.validation_plan` checks only from approved plans, cap automatic focused fallbacks at `MAX_FOCUSED_FILES = 64` with deterministic tier step-downs (`full_closure` -> `direct_consumers` -> `approved_and_named` -> `changed_and_named`, plus one runtime step-down when a focused fallback times out on a timed-out whole suite), and record explicit `selection_scope` and `verification_gap` (`omitted_tests_count`, `omitted_tests_sample`, `timed_out_focused_suite`) without trusting candidate or draft commands; `autocode_stall_recovery.pending` carries bounded `retained_executed_work` (including stalled open calls) across intervening non-timeout retries on unchanged `source_revision` into `autocode_stage_context` and tool-enabled `autoplanner` handoffs; and `autocode_ready_capture_batch.withheld_context` withholds `ready_capture_batch` (`ready_capture_batch_withheld`, preserving individual `capture_command` and `verification_obligations`) when a planned check or identical batch already timed out on the current `source_revision` in baseline/fallback state, `check-replay`, or archived timed-out attempts (pinpointing completed prefix receipts and the stalled command).
- **Approval checks handle the whole record before reading it** (#3620): a missing or null plan, a malformed identity, questions, approval event or event ledger now has no approval authority. Current and historical readers share the identity check, so pre-plan cancellation and report recovery can publish status without crashing. The earlier missing-key check is replaced; authenticated approvals and their exact digest/token/actor/event requirements are preserved. Focused CI for identity changes also keeps the indirect cancellation, change-set and report-repair consumers, even when they are listed as slow.
- **An incomplete retained plan has no approval authority and does not crash recovery** (#3614): checking a plan identity missing its task, revision or body now returns unapproved, so rejected-report recovery can continue through its existing path. Exact digest, approval-token, actor and event checks stay required.
- **Accepted test-writer changes count as implementation progress** (#3607): a Builder that correctly leaves newly accepted tests unchanged now hands that source to fresh independent verification. Progress follows the current task's authenticated writer snapshots and receipts, across languages and layouts, rather than starting only at the Builder's snapshot. Saved no-change incidents are reconsidered without repeating a Builder or launching an Investigator; red TDD tests, stale evidence and already consumed handoffs retain their existing gates. The status view records the decision without granting proof or completion credit.

- **Stage discovery no longer truncates verbose CLI listings over POSIX pipes or repeats cold checks across `stages`/`connections` CLI calls** (#3078): `env_prep.preflight_run` captures real `subprocess.run(..., capture_output=True)` output via temporary files so non-blocking `O_NONBLOCK` Bun/Node CLIs (`opencode`, `kilo`) no longer truncate `models --verbose` around 81 KB; `autocode_route_discovery` runs `opencode` models and verbose listing concurrently with a 60s listing bound and completeness check; and `autocode stages` / `autocode connections --routes` reuse project `.autocode/preflight-reuse` checks when `.autocode/` already exists.
- **Type-checking-only imports no longer widen `focused_suite` to unrelated tests** (#3433): `autocode_python_test_roles._imports` now skips the body of unshadowed `if TYPE_CHECKING:` blocks (while still walking `else:` branches and preserving all dynamic-import uncertainty checks), eliminating false runtime dependencies on `autocode_run_state` and similar modules across `tools/`.
- **A plan revision that adds a criterion no longer asks you to authorize it**: when the Plan Reviewer asked for a whole-suite check, the Planner had to put it in a new criterion beside the test-named one, but declared that as `AC5` or `M1.acceptance_criteria`, and AutoCode read those labels as protected items needing your answer, so it asked you to authorize extending milestone M1's criteria. AutoCode now reads from the two plans what a declared change names: a criterion the revision added or a milestone it changed is the Planner's own detail. Protected criteria, lists, boundaries and assumptions are still compared one by one, so nothing they protect can change without your answer.
- **`autocode usage report` no longer counts a step you stopped as a provider timeout**: every stop AutoCode makes is saved as timed out with the same archive reason, and the report read any of them as the provider failing to answer. A Stop now from VS Code therefore counted against the model's route. The report now classes a stop by the kind AutoCode recorded: a provider that went quiet or a tool call past its limit is `provider_timeout`, a stage limit or the Requirements reply budget ending a working stage is `stage_wall`, and your own stop is `other`. A test keeps the report's list of stop kinds equal to the supervisor's, so a new kind cannot be counted as a provider timeout unnoticed. Over 344 failed launches saved since 2026-11-01 only the two person stops change class.
- **A test file that was already broken no longer leaves every change unproven**: a project may hold a test file that cannot be loaded before the task begins, such as a spec that requires a repository kept beside the project. The check that nothing else broke then ended unproven for every change. With RSpec, which runs nothing at all beside such a file, a change that only added files had no nearby test to fall back on, and a Tester that had passed every criterion failed the run for that check alone. With unittest and Node the other tests ran and passed, and the check was unproven all the same. AutoCode now reads which files the original code could not load from the suite's own report, runs them once on your change, and when your change does not touch them and they still do not load, checks everything else and names the files it left out to the reviewers and in the report. A file your change repairs is not left out, and a test command you set yourself is never replaced.

- **Successful provider checks survive a new controller tool call** (#3595): changing Codex's per-call marker no longer repeats version, model or authentication listings. Preflight reuse and proof execution share the marker policy; account, configuration, executable and real environment changes still invalidate cached checks, and explicit fresh reads still run.

- **The reliability table names the right models for the 2026-10-01 re-run**: the row for master `fba6e738` said `claude-tiers`, 2 runs. The sweep ran on `glm53-openai` and was three runs: the bug fix completed, and the to-do case stopped honestly once before it completed falsely. RELIABILITY.md said "same profile" in a paragraph that followed the Claude sweep; it now names the profile. A test checks that each row names the profile and commits its cited note records.

- **The channel bridge no longer reads its own comments as your replies**: one person's token often both posts for the bridge and writes the replies, so the bridge's comments come from an allowlisted account. It told its words from yours only by where a comment sat, and it kept that position by hand at each place it posts. When a run finished the position was dropped, so the bridge read its own earlier comments back, sent one to the finished run as a follow-up request, and the run started work nobody asked for. A refusal it posted was read on the next poll as a new reply and refused again. Every comment the bridge posts now ends with a hidden marker, and a comment carrying it is never a reply. A finished run also keeps the position of its last gate, so a comment that gate left unread is not taken as a follow-up later ([channel rules](docs/channels.md)).
- **A repaired acceptance proof settles a default no-progress hold instead of asking about limits**: when earlier interrupted or unchanged Builder attempts fill the runner-default no-progress limit before a newly verified spec-first acceptance proof returns control to the build stage, AutoCode grants one bounded Builder attempt (`3 -> 4`) bound to the current contract, task, source revision, and proof instead of asking a person for `--no-progress-limit` or a resolver token, and ends with a recorded `could_not_finish` outcome when no safe automatic recovery remains (#3521).
- **Repeated Tester timeouts can take their offered recovery**: a pause after two archived timeouts offered a retry that the core rejected because its failure ledger had not reached a different three-failure threshold. The retry now matches those exact archived attempts and keeps their evidence and limits.
- **Process watchdog tests observe a required worker before starting its idle clock** (#3605): the shared fixture waits for a complete readiness record, so delayed child startup cannot look like missing ownership. Silent and lifecycle-only cases retain their existing deadlines, cleanup and assertions.
- **Requirements introductions stay in the chat after confirmation**: confirming an understanding could remove the model’s preceding reply from the transcript. New confirmations retain both messages; older confirmations recover the reply only when the saved handoff matches the exact question.
- **Run bundles no longer depend on a live backend health check**: evidence export keeps `doctor.json` as an explicit not-run record instead of querying accounts, tools or model rosters before writing the archive. Retained reports, redaction, replay files and manifest hashes remain available when the backend is unhealthy; `autocode doctor` still performs its normal checks (#3514).

- **VS Code describes a paused verification check accurately**: when a check’s cleanup is unconfirmed, the Models control no longer says a stage is working or that the choice will return after it. The control remains unavailable until AutoCode can safely change models.

- **A project that keeps its checks where no path rule looks is proven with them** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 54): which files are tests was a rule over paths (`tests/`, `test_*.py`, `*_spec.rb`), so a project with its checks in `checks/pager_check.rb`, run by `ruby run_checks.rb`, had no test at all: a plan that added a check there was refused with "the project has no tests yet", a proof failed with "No regression test was added or changed", and a real bug fix in such a Ruby project ended by asking the person to correct a test command. Now the plan says which command runs the project's tests, with the criterion it was already asked to write ("run `ruby run_checks.rb`: it fails on the original code and passes with the fix") or a command guard, and AutoCode checks that by running the command: a code file of the change that the command runs, and that nothing else needs, is taken with the change's tests (`autocode_plan_command_roles.find_tests`). The plan check, the proof and the note on changed lines read that one answer. Running alone never makes a file a test, since a program's own entry file looks the same to it: a command the plan only asks to be run is not looked with, and a file the command names is the program. The proof itself is unchanged.
- **A new test that runs only because a build file lists it is run on the original code too** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 53): the regression proof runs the change's tests on the original code, and took those to be its test files. In a project whose `Makefile`, `CMakeLists.txt`, `npm test` script or `run_tests.sh` names each test, a new test runs only once that file is edited, so the test command passed on the original code without running it and the proof failed a correct bug fix or feature with "The new tests pass on the unfixed base code". A real feature in a C project ended by asking the person to set a regression command, and with that command set the same change failed again with "The base suite definition fails against the candidate code". When a proof judged by exit code fails for one of those reasons alone, AutoCode now sees which file of the change lists its tests, by running the command with the tests made unloadable and each other changed file put back in turn, and proves once more with that file taken with the tests (`tools/autocode_listed_tests.py`). The command must still fail on the original code and pass with the change; a listed test that passes on the original code and a new test nothing runs still fail the proof.
- **A project whose test runner AutoCode does not know is proven with its own test command, found by running it** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 51): with no runner detected, the regression proof took the approved plan's command only when it began with a listed program and named a test file. `sh run_tests.sh`, `./run_tests.sh`, `make tests`, `dotnet test`, `mix test` and `swift test` name none, so the proof had no command and the person was asked to type `--test-command` and `--regression-command` (two real bug fixes in C, 2026-11-15); each runner a run stopped on had been given a detector of its own. The proof now runs the plan's commands on the original code and reads what they do: one that passes there and fails there with the change's tests is the suite and the regression command, and one that fails there when the project's test files cannot be loaded runs the existing tests, so a guard may use it (`autocode_plan_command_roles`). What is found is kept for the run and read by the proof, the plan's guards and the gate of the original tests. The proof itself is unchanged: the command must still fail on the original code with the change's tests and pass with the change.
- **AutoCode finds where a project's tests run by running them, in place of rules for each repository layout** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 50): four fixes in a row had each taught the regression proof one more layout in which tests run from a directory below the root (two projects side by side, a Python project beside a Node one, a backend with only `requirements.txt`, two Python projects), and every next layout failed the same way: the tests ran from a directory where they cannot import their code, the proof said "the new tests only fail to import or collect", the Builder edited the project's tests to suit the proof, and the person was asked to correct the test commands. Now the proof runs the changed tests once where the rules put them; a file that does not load there, or that no suite there runs, is run from each directory around it and then from the root, and runs where it loads (`autocode_test_homes`). The answer is kept for the run and read by everything that needs it: the proof, the check of the original tests, a scratch run of the Tester's own tests, the plan check and replay. The `requirements.txt`, import and two-project rules are removed. This also covers what no rule did: a directory of code and tests that declares nothing, a Python directory inside a Node project (whose changed original tests the check of the original tests never ran, and whose plans were all refused), and a package of a repository without `--package`. Where a test runs decides nothing about what passes: it must still fail on the original code and pass with the change, and a weakened original assertion still fails the check.
- **One change across two Python projects of a repository is proven in each of them** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 49): in a repository of `api/` and `worker/`, each a Python project whose tests import its own code, with no manifest at the root, a bug fixed in both with a regression test in each ran both projects' tests from the root (`python3 -m unittest -v api/tests/test_orders.py worker/tests/test_jobs.py`), where neither can be imported, in the proof and again in the check of the original tests. Each project's changed tests are now proven by that project's own suite, and the check of the original tests runs one command inside each project; each must pass on the change and with the original tests put back. A command the person typed, a root that is a project of its own and a single project are as before.
- **A Python project kept as `requirements.txt`, code and tests inside a repository is proven from inside it** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 48): in a repository of `backend/` (`requirements.txt`, no `pyproject.toml`, tests run with `cd backend && python3 -m pytest`) beside `frontend/`, a bug fix in `backend/` failed its proof twice because the root's suite cannot import what the tests test, the Builder was sent back and added a `sys.path` line to the project's own test file, and the person was still asked to "Correct the saved verification commands so they run from backend/". Where no directory around the changed tests has a manifest, the innermost one that holds a `requirements.txt` or a `Pipfile` is now the project whose suite proves them. Not when the root declares dependencies or holds pytest's or tox's configuration, not for a package or a directory imported by its own name, and not for a test directory.
- **A bug fix in a Python project inside a repository passes the check of its original tests** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 47): in a repository of `api/` (Python, tests run from `api/`) beside `web/`, with no manifest at the root, a bug fix in `api/` that edited `api/tests/test_orders.py` passed its regression proof (`cd api && python3 -m unittest ...`) and then stopped at `PAUSED_INVALID_OUTPUT` with "Protected tests changed and the original gate did not pass": the check of the original tests ran them from the root (`python3 -m unittest -v api/tests/test_orders.py`), where `from orders import ...` cannot be imported. The check now runs them inside their project with the runner the run bound when it started, as the proof does. A command the person typed still runs where they typed it, and a weakened original assertion still fails the check.
- **A Rust crate that does not build is repaired by the tests it already had** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 46): "the build is broken, fix it" was proven in a Python, Go, Node or Ruby project and not in a Cargo one. `cargo test` names the target that did not build, not a test file, so the proof found no test of the code it repaired and failed with "No regression test was added or changed", with every test passing. A build that fails stops every test of the run, so the tests the project already had that now run and pass show the repair, with any new test file or new test module beside the code. A repair that removes or edits the tests written beside the code it changes is not accepted this way
- **A project inside a repository keeps its tests where a project at the top does** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 45): in a repository of projects side by side (`api/` in Python beside `web/` in Node), a bug fix in `web/` that added its regression test to `web/test/pager.js` ended with the person asked to correct the test commands. A project's own `test/` directory, or its one `test.js`, was a test only at the top of the repository, so the proof saw no changed test. A directory that holds a manifest in the original code (of any language but Python, whose tests the role inventory already reads from the tree) is a project now, and its `test/`, `spec/` and single test file are tests; a `test/` directory with no manifest beside it stays product code, and a manifest the change adds makes no code a test. The original-test gate, which ran the root's suite and so could not run another project's tests, runs a project's changed tests with that project's own suite where the root's is a Python suite or there is none. The role policy version is raised, so a saved proof is made again once.
- **A Maven or Gradle guard may select the tests it runs** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 44): a guard that is a command had to name an existing test file or be exactly the detected suite, and Maven and Gradle name tests by class and by module. In three real runs a plan report was refused for `mvn -B -q test -Dtest=PagerTest,ReportTest` (three times in a row), for `mvn -q -pl core test` and for `mvn -q test`, each of which runs existing tests. A Maven or Gradle command that runs tests now names the test classes it runs: those of its class selector (`-Dtest=`, `--tests`), of its modules (`-pl core`, `:core:test`), or all of them. A command that runs no test, or selects only classes that do not exist yet, is still refused. The proof still runs each guard on the original code and with the change.
- **One test file beside the code is a test** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 43): a Python application's `tests.py` beside its code (what Django's `startapp` writes), and a single `test.js`, `test.py`, `test.c` or `test.sh` at the top of a project, were not test files by their names. A bug fix that added its regression test there, where the project keeps its tests, failed its proof with "No regression test was added or changed", and the person was asked to set a regression command. They are tests now, their change is the regression proof, and they are among the original tests a run keeps. A `tests.py` the package's own code imports, and a `test.py` or `test.js` deeper in the tree, stay product code. Saved proofs are made again once, because the rule for which files are tests changed.
- **Fixture links that are absolute, lead out of the repository or loop, and a link a change adds, are proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 42): a link among the tests such as `tests/data/host -> /etc/hostname` or `loop -> loop` still refused every task at its start, the regression proof refused the same links for the suite's definition ("does not bind an in-tree input"), and a change that added a link fixture ended its proof with "Product/test ownership is ambiguous". A link among the tests that is not code is now retained as its text in all three places, and a new one is one of the change's test files. A test file, a module or the suite's own configuration that is a link is held to the repository as before.
- **A task starts in a project whose tests hold a link to a directory or a dangling link** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 42): with `tests/data/current -> v2` or a link that points nowhere among its tests, a project could start no task at all (`autocode: Protected test link target is not in the source snapshot`, exit 2). Such a link is data the tests read, and it is now retained as its link text: the original tests still run with the original link, so a retargeted link cannot replace what they read. A test file or module that is itself a link must still lead to a file of the repository, and absolute or outside targets and cycles are still refused.
- **A change that rewrites only a golden file or a snapshot is proven by the tests that read it** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 41): asked to update only `tests/golden/report.txt` and no test code, a run had no regression command ("The proving tests are not in the suite that ran") and asked the person to set one. Where the runner names each test, the project's suite is now the regression command for such a change, and the tests that fail on the original code with the rewritten file and pass with the change are the proof. A test the approved plan lists as replaced is also accepted in the original-test check when the change rewrote a file it reads and left its own file alone, and an unlisted one is sent back to plan review as before. A rewritten file no test reads proves nothing.
- **A guard on a test the change itself rewrites no longer asks the person how to classify it** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 40): a plan that guards an existing test whose expected text the change must alter (a golden file the test reads, or its assertion) had its proof refused, and after a Tester, a Completion Reviewer and a Resolver the person was asked "How should AC5 be classified?". AutoCode now revises the plan itself before the Tester launches: the criterion becomes `test:` and lists the original test it replaces, and the draft goes back to plan review and approval, once per test (`autocode_superseded_correction.relabel_guards`). A proof that failed for anything else, and a guard on a test the change adds, are handled as before.
- **A Go workspace of several modules is proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 39): a repository with a root `go.work` and no root `go.mod` had no detected suite, because `go test ./...` names no package there, so its proof had no command. Its suite is now `go test ./DIR/...` over each module the workspace uses.
- **A project whose tests run with `make check` is proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 32): only a `Makefile` with a `test` target had a detected suite, so a C bug fix in a project tested with `make check` ended by asking the person to set `--test-command` and `--regression-command`. A `check` target is now the project's suite when no other suite is detected.
- **A repair of code that cannot be loaded is shown by the tests the project already had** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), sections 37 and 38; owner decision 2026-11-14): "someone committed this file with merge conflict markers, resolve it, the tests already cover both sides" changed the file alone and every test passed, yet the proof failed for want of a new test and the person was asked to set a regression command. On the original code the file is a syntax error, so no test "ran and failed" there. When the plan added a test, that test could not run on the original code either, and the person was asked to accept an unproven proof. The tests the original code could not load now show the repair when they run and pass with the change, the change modifies and deletes no test file, the whole suite loads, and nothing newly fails. Tests in files the change adds count the same way.
- **A reviewer's wrong check is handed back to the reviewer, not to the person** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 36): a Completion Reviewer gave the Tester a validate task with a check of its own that fails on correct code (`assert 'gzip' not in s` over a test whose approved name contains "gzip"). The Tester cannot change a step of its task, so its passing report was refused, and the Investigator could only ask the person to have the reviewer replace the step. The runner now runs a validate task's new command steps once, in its clean copy, when the Completion Reviewer or the Resolver writes the task, and a step that fails sends that report back to its author with the output.
- **A project with a source file that is not UTF-8 is proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 35): a fix in a Latin-1 Python file stopped after the Builder with `PAUSED_INVALID_OUTPUT` and "'utf-8' codec can't decode byte", because the regression proof read the change's diff as UTF-8 text. The proof now reads it whatever its bytes. The change shown to a person lists such a file's changed lines where it said "Binary file changed.", and `autocode bundle --with-diff` and `autocode unattended --analyze` no longer stop on it.
- **"This test fails, fix the code" completes in a Maven or Gradle project** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 33): Maven and Gradle report only an exit code, so a repair that changes no test ended with "No regression test was added or changed" and the person was asked to set a regression command. Their failing suite now shows the repair when it fails on the original code and passes with the change, the change is code alone, and the build files, the wrapper and the test sources are the original ones, the definition a JUnit proof of the same command already holds. `make test` and CMake are unchanged.
- **"This test fails, fix the code" completes in a Perl or PHPUnit project** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 31): a repair whose test the project already had changes no test, and `prove` and PHPUnit report only an exit code, so the proof said "No regression test was added or changed" and the person was asked to set a regression command. Their failing suite now shows the repair, as a Jest, Mocha or Minitest suite does: it fails on the original code and passes with the change, the change is code alone, and PHPUnit's configuration file and prove's `.proverc` are held to the original.
- **A Perl distribution's tests are found and proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 30): a bug fix in a Perl module with a correct test in `t/pager.t` ended by asking the person to "correct the saved verification commands", because a `.pm` module was not code, a `.t` file was not a test file and no suite was detected. `.pm` and `.t` are now Perl files, a root `t/` directory holds tests, and a pure-Perl distribution (a root `cpanfile`, `Makefile.PL` or `Build.PL`, or a module under `lib/`) runs the `.t` files under `t/` with `prove -lr t`, judged by its exit code. The same task completes in 8 stages.
- **A PHP project tested with PHPUnit is planned, built and proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 29): a bug fix in a Composer project paused during planning, because PHPUnit's `.phpunit.result.cache` appeared while the Plan Reviewer ran the tests, and where that file was ignored the run ended by asking the person to "correct the saved verification commands", because no suite was detected and a guard's command was taken as the regression command. A root `composer.json` with a PHPUnit configuration file or the `phpunit/phpunit` package is now a PHPUnit project whose suite is `vendor/bin/phpunit`, judged by its exit code; PHPUnit's result cache and `.phpunit.cache/` written during a stage are removed when it ends, as a lockfile a tool writes is. The same task completes in 8 stages.
- **A Tester whose check does not reproduce runs again**: a Tester's report was refused when a check it cited failed the runner's own run from the repository root, and the refusal went to a report repair. A repair cannot run a command, so it withdrew the check and marked its criteria not verified; that report sent the task to a Builder with nothing to build, and the run stopped for the person with working code and a passing regression proof (a real run: the check was `cd ../web && npm test`, which passed only from where the Tester's last command had left it). The Tester now runs again on the same source, once, told the command, how its replay ended and to run every check from the repository root. A second refusal at the same source keeps the earlier route ([survey](docs/bugs/2026-11-13-task-kind-survey.md), section 27).
- **On Claude Code, a Builder's edits stay in its own directory, and a stage's commands start there** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 27). With two Builders side by side, one edited the project folder by absolute path instead of its own worktree in two real runs, and each run stopped with "Parent source changed during the build" for the person to clean up. The Claude Code backend pre-approved Edit and Write, which lets them edit any path. It no longer does: Claude Code accepts those edits inside the stage's directory and refuses them outside it, and AutoCode's refusal names the stage's own file so the model corrects the path instead of asking for permission. Separately, a `cd` in one command no longer carries to the next: a Tester had cited `cd ../web && npm test`, which the runner could not replay from the repository root, and the run paused. A run on Claude Code that was saved before this change pauses at resume the way it does after a Claude Code update, because the launch policy is part of its saved connection.
- **One change with tests in two projects of a repository is planned and proven** ([task-kind survey](docs/bugs/2026-11-13-task-kind-survey.md), section 27): a request for a field in a Python package's API and the line that shows it in a Node package beside it, with tests on both sides, had its plan refused three times ("it runs the plan's tests with one suite") and the person was asked how to proceed. Each changed test the proof's suite cannot run is now proven by the suite of the project around it, as a change to that project alone is: on the original code and with the change, with that project's whole suite. Its failures join the proof's, named with the project, its receipts are kept as `companion_tests:DIR:CHECK`, and a `test:` criterion may rest on a test it showed fail before and pass after. Before, such a test was run only with the change, so one the original code already passed was accepted. A guard may name another project's existing test by the title its runner knows it by (`guard: a pinned note is starred` for a `node:test` test beside a Python suite), which was read as prose and failed the proof. A plan is still refused when it names a test in a directory where no suite runs its kind.
- **A Ruby project that also holds Python tests is planned and proven with its own suite**: a Rails backend with several hundred RSpec specs and a few Python test modules (one at its root, others under `tests/`) was read as a pytest project, so every plan that named a spec was refused as a test "the regression proof would never run", whichever model wrote it, and after three refused plans the run paused for the person. A directory with a `Gemfile` beside RSpec's `.rspec` or `spec/spec_helper.rb`, or Minitest's `test/test_helper.rb`, now runs that Ruby suite, unless it also declares a Python project (`pyproject.toml`, `setup.py`, `requirements*.txt`, `conftest.py`, pytest config), which keeps Python first as before. Found by a live GLM run on a polyglot repository (2026-11-14).
- **A whole suite that cannot run on the original code no longer leaves the proof unverified when the tests nearest the change do run**: RSpec runs no example at all when one spec file cannot be loaded. In a Rails backend four specs required a file from a repository kept beside the project, which no copy AutoCode tests in has, so the whole suite reported "0 examples, 4 errors occurred outside of examples" on the original code and every proof there would have ended UNVERIFIED and asked the person for a test command. The proof now does what it already did when the whole suite timed out: it checks existing behavior with the original tests nearest the change, when those do pass on the original code, and records the choice, the whole suite's command and what it did (`whole_suite_outcome`) as the proof's `suite_fallback`, a note and a review reason. When the nearest tests pass none either, nothing changes. An RSpec spec is now among the tests named after a changed file (`pager_spec.rb` for `pager.rb`), which the choice of nearest tests had missed. An explicit `--test-command` is never replaced.
- **A bridge stopped while a run is starting takes that run up again** ([Channels](docs/channels.md#operating)): the bridge saved its own record of an issue only after the run's launch returned, which in the no-systemd mode is at the run's first stop, minutes later. A bridge stopped meanwhile left a run it never adopted: on a real host the run's question never reached its issue, every later poll refused the issue as one that "already has an issue record", and `AUTOCODE_BRIDGE_MAX_ACTIVE=2` let a third run start because the lost one was not counted. The record is now saved before the launch, and the next poll adopts the run: it says it took the issue, relays what the run needs and counts it against the limit. Where no run was saved it reports a start that did not happen. It never starts the issue a second time.
- **A stage that is slow to begin is no longer stopped at the startup budget again and again** ([Timeouts and watchdog](docs/execution.md#timeouts-and-watchdog)): a launch on the default inactivity limit has 90 seconds to emit its first event (#3465), and the retry of a stage stopped there got the same 90 seconds. On a busy host, with OpenCode taking 45 to 49 seconds to start and planning prompts of 177 to 211 KB, three Plan Reviewer calls on MiMo in a row were stopped after 103 to 105 seconds each, which spent the run's automatic recoveries and asked the person to authorize more; GLM Requirements calls and other MiMo reviews were stopped twice each, and the one that then ran took 317 seconds. The retry of a stage stopped before its first event now has no startup budget: it runs under the stage's ordinary inactivity limit, which still stops a transport that never answers. A Builder stopped there that changed no file is that retry too: it went to the Completion Reviewer, which reviewed an unchanged tree and re-issued the task to a Builder under the same 90 seconds. Every first launch keeps the 90 seconds, and so does a stage that stopped after its first event.
- **Answers piped into a chat are no longer lost after the first prompt**: since a run's questions read through a reader that takes one byte at a time (#3233), a prompt still asked with Python's own `input()` read ahead on piped input and took every line that followed. `printf 'y\nCLI\nyes\nyes\n' | autocode "Greeting tool" --chat --tester-model MODEL` accepted the suggested model, then saw the end of input at its first question and paused (`tests.test_opencode`, red on master). The model-replacement prompt and the Resolver's corrective-information prompt now read through the same reader as the questions, and a source check refuses a new prompt in a run that does not. A terminal was not affected: it hands over one line at a time.
- **A plan refused for a number it does state now says where the number is**: when a source sentence states a number, the criteria citing it must keep that number in their own text. A planner that wrote it somewhere else in the plan (the criterion's "Today" text, a criterion that does not cite the sentence, or the plan's other prose) was told only that the number had changed, so it sent the same plan again: in one live run three reviews of 11 minutes each ended with the same refusal for one line number. The refusal now names the places where the plan states the value and says that the check does not read them. The same is said for a negation kept only in the citing criterion's other text. What the check accepts is unchanged.
- **A Plan Reviewer's answer is no longer refused for a negation waiver that excuses nothing**: the reviewer may waive a source sentence whose negation the plan drops, and the runner refused the whole answer with "A negation waiver quotes a span with no negation" when the waived sentence held none of the words it recognizes (`not`, `no`, `never`, `must not`, `do not`, `cannot` and their contractions). A reviewer on MiMo waived "Nothing in the prepared plan says a goal was dropped.", a negation by any reading, and 54 minutes of final plan review were refused and sent to a report repair. Only a sentence that holds one of those words can lose a negation, so such a waiver excuses nothing: it is now kept as the reviewer wrote it. A negation the runner does recognize still stands only with a waiver that quotes its whole sentence. A waiver or out-of-scope record written twice was refused the same way ("repeats task:0"); it now merges into the first, as a criterion's repeated citation already did.
- **A Builder is no longer refused for its build tool's output**: in a project that does not ignore its build directory, a Builder that ran the tests was refused for every file Maven wrote under `target/` or CMake under `build/` ("changed files outside the assigned paths"); a real C++ bug fix paused with correct code and a Maven one took two refused attempts. Files a build tool writes into its own directory beside its manifest (`target/` for Maven and Cargo, `build/` and `.gradle/` for Gradle, `build/` for CMake) are removed when the stage ends, as a lock file it writes already is, when the directory held no file before the stage. The stage's record names them.
- **Java and C++ projects no longer ask the person for a test command**: a Maven project (`pom.xml`), a Gradle project and a CMake project that turns testing on had no detected suite, and the approved plan's own command (`mvn test`) names no test file, so real bug fixes there delivered correct code and then asked the person to set `--test-command` and `--regression-command`. AutoCode now runs the build tool's own test command (`mvn -B -q test`, `gradle --no-daemon -q test`, or `cmake`, build and `ctest`; the project's `mvnw` or `gradlew` when it has one) and judges its exit code, as it does for `make test`.
- **Existing tests named by title guard a change that adds a new test file**: in a node:test, Vitest, Jest or RSpec project, a plan whose guards were all titles of existing tests (`guard: a remembered session lasts thirty days`) and whose new tests went into a new file failed its proof with "no test named test_ac3_<what it checks>" for each guard, and the Builder copied the existing tests under those names. The proof was told of a guard only by an exact test name, so it never ran the suite on the original code with the new file. It is now told of a declared title too ([survey](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A check that runs `npm ci` no longer deletes the packages installed in the person's folder**: a scratch copy's `node_modules` was a link to the workspace's own, and `npm ci` empties the directory behind such a link before it installs. On a real run of "upgrade ms to 2.1.3" the Tester's `npm ci` emptied the workspace's `node_modules`, every later check failed with "Cannot find module 'ms'", and the run stopped for the person. A scratch tree and a Tester's verification copy now get a directory of their own that links each installed package and copies the package manager's own files, so emptying, replacing or reinstalling it there changes nothing the person installed. A virtualenv and `vendor/` are linked whole, as before ([survey](docs/bugs/2026-11-13-task-kind-survey.md)).
- **The mutation check counts again in a monorepo package run**: since the check stops a mutant's run at its first failing test (#3495), a `--package` run's command, `cd PACKAGE && RUNNER`, was not read as that stopping runner, so every mutant a package's test caught was recorded as not run and each changed line there was left without evidence. A package bug fix on the scripted provider paused at the changed-code gate instead of completing (`tests.test_package_scope_cli`, three tests, red on master). The runner inside the package's command is now the one read.
- **Changing a stage's model reaches the roles that inherit from it** (#3442): changing a run's Tester model left its already-materialized acceptance-test writer on the old route, and the same held for the Design Reviewer's capped `architect` route and the Resolver's route inherited from the task planner. An inherited role a run has already materialized is now re-derived from its parent when that parent's model or level changes, takes the parent's transport identity and clears its stale session; the child's own explicit choice, a live attempt or a current failed-job retry binding still wins. A child's own reasoning climb survives that sync unless the parent actually moved, so a Resolver that climbed after a rejected report is not relaunched on the rung that was just rejected.
- **VS Code keeps and distinguishes unsent chats**: opening a run from History no longer removes an initial chat with a draft, switching or closing tabs does not copy a draft into another chat, and draft tabs show a short preview. Keyboard focus stays on a tab’s close button when status updates change its label.

- **A timed-out Kilo model list no longer asks you to resume a task**: when both existing roster checks time out before a saved run starts its next stage, AutoCode records an internal Blocked outcome. Saved work, approvals, model choices and limits remain intact. It starts no stage, adds no retry and offers no recovery action to a person; unconfirmed cleanup remains explicit in its evidence.

- **Saving a stage model no longer queries the backend a second time for its response**: the saved choices and model options now come from the catalogue that validated the change, so a later listing failure cannot turn an accepted save into an empty model list. Each new operation still checks availability and verifier independence afresh.

- **Stop now keeps workflow jobs paused without changing their model**: an intentionally stopped acceptance Writer was reported as a timeout and offered a lower reasoning level. Workflow jobs now retain unverified partial files, verify their original source and consume the accepted pause before offering ordinary resume of the same job. Uncertain capture, restoration or cleanup stays held ([details](docs/bugs/2026-11-14-workflow-job-stop-now.md)).

- **`autocode bundle` includes redacted model-preflight receipts and follows moved worktree runs** (#3466): diagnostic bundles now export `model-preflight.json`, `model-preflight/**/*.json` receipts and bounded `model-preflight/**/*.jsonl` event tails (with secret redaction), resolve `moved_to` worktree pointers to bundle the canonical run's current state, artifacts and workspace diff while retaining pre-move preflight attempts under `run/pre-move-model-preflight/`, and refuse symlinked or out-of-project `moved_to` targets.
- Mutation checks reuse unchanged Python bytecode within one proof collection instead of recompiling dependencies for every mutant. Each collection starts with a fresh cache; distinct source timestamps keep equal-size mutants from executing stale bytecode. Test selection, evidence checks and deadlines remain unchanged (#3478).
- Refuse known Python tests that recursively launch their own suite before acceptance execution and named proof; plan suite-delivery checks from the runner's actual evidence while retaining behavioral tests and legitimate distinct runner fixtures (#3447).
- **A reply on a long issue is no longer lost at a page of comments**: AutoCode read only the last page of an issue's comments, 30 to a page, so on an issue with 31 comments it saw one. In the channel bridge an approval or a correction written as the 30th comment was never read once anyone wrote a 31st, and the run kept waiting. An issue brief and a linked pull request lost the comments just before the boundary the same way. The newest 30 comments are now read across the boundary, with one extra request only when the last page is short. Found by reading the client after a live trial of five issues on real models, which also showed the bridge's "took this issue" comment calling a run durable in the no-systemd mode; there it now says the run works while the bridge is running ([the rules the bridge keeps](docs/channels.md#the-rules-the-bridge-keeps)).
- **Keep the recovery-chain test fixture complete** (#3471): the independent order and callback tables now include the existing reasoning-exhaustion recovery, and a direct comparison with the live chain catches a row omitted from both fixture tables.
- **Planning-artifact and empty-project assignment fixtures include their planned regression tests** (#3461): their synthetic plans omitted test paths and were rejected by the existing plan gate before reaching the behaviors they exercise. The fixtures now retain the test scope; production approval and verification gates are unchanged.
- AutoCode retains bounded, redacted Git diagnostics when verification-copy preparation fails. A collected Git failure ends a confirmed quiet run with saved work and an honest unfinished outcome; unsettled work stays blocked, and neither case asks a person to resume internal machinery (#3459).
- **A contained Tester without authenticated regression evidence still reports FAIL for an unproven required regression** (follow-up to #3434): the reworded hint had told it to record failed or stale proof as BLOCKED/NOT_VERIFIED. The proof-projection check also now matches a run directory passed through a symlinked parent by location, so the authenticated-proof hint is not silently lost; relative and symlinked artifact paths stay refused.
- **A contained Tester can cite current regression evidence before deciding changed-line gaps** (#3434): an authentic passing regression was described as unavailable while its first Tester still owed independent line decisions, and legitimate compact receipt projections also lost the hint. The launch now authenticates executed checks and their exact Core projection separately, retaining source, receipt, artifact and JSON-type bindings. Changed-line decisions and full completion gates remain required; unavailable evidence stays unverified for CLI and network workloads alike.
- Show the complete material plan in VS Code approval and Run details, and keep approval disabled when the core cannot supply it (#3448).

- **Stop now interrupts the runner's local verification too** (#3431): an accepted stop waited through the current regression baseline and every following mutation before pausing. Local commands now observe the same request, stop through their existing process owner, retain interrupted output without accepting it as proof, and pause after cleanup is verified. A boundary pause still lets the current step finish.
- **VS Code new-chat model controls honor explicit project configuration and `autocode.extraOptions`**: `autocode stages list` now resolves explicit project stage settings (`.autocode/config.toml` and `pyproject.toml [tool.autocode]`) and trailing `--` new-run model/engine/provider options into `configured` without modifying saved `stages.toml` choices, checks `--chat-stage` and verifier independence against those effective routes, and marks per-stage picks fixed when `single-model` applies. The VS Code extension forwards new-run model flags from `autocode.extraOptions` when loading a new chat's stages, refreshes open unstarted chats on configuration changes, displays `project`/`settings` sources with matching reset labels, and shows `Models · fixed` under `single-model` ([findings](docs/bugs/2026-11-12-vscode-cost-churn.md)).
- **Uncommitted earlier-milestone edits saved in a code checkpoint no longer poison later milestone retries**: when a milestone Builder attempt escaped into a file already carrying uncommitted edits from an earlier milestone whose state was saved in `code_checkpoints`, `autocode_assignment.undo_created()` checked only repository `HEAD`, retained the file for inspection, and blocked every subsequent retry in that milestone. It now restores any file whose starting snapshot matches a saved checkpoint commit from that commit (keeping uncommitted edits from outside the run untouched), and changed-code rework reminds the Builder to edit only inside `current_task.affected_paths`.
- **VS Code keeps Saved code changes visible during `resolver_response` pauses**: returning early on operational-exhaustion or blocker recovery pauses in the chat webview hid **Saved code changes** (`compare`, `step`, `restore`) right when AutoCode asks the person to inspect the saved work; the checkpoint section now renders beneath the recovery card.
- **VS Code History groups task-worktree runs under their owning project**: `autocode registry list --json` now surfaces `project_workspace` on canonical run rows (resolving `<project>/.autocode/worktrees/<lane>` checkouts to `<project>`), and VS Code's `Runs` tree groups and labels chats by their owning project while continuing to target each run's worktree on open and cleanup.
- **Resuming an older run keeps a known baseline timeout** (#3428): after an upgrade, the same detected base-suite check no longer spends its allowance again because its saved timeout used an older cache key. AutoCode verifies the saved inputs and record hash, retains that negative evidence under the current key, and still requires completed checks before accepting the change.
- **Stalled Tester relaunches receive a bounded summary of archived tool calls** (#3309): when a Tester attempt stalls after executing checks, automatic timeout recovery now attaches `executed_work` — up to 40 completed tool calls from OpenCode/Kilo or Codex/Claude event logs with redacted commands/paths, exit codes and true output tails — as unverified context so the relaunch focuses instead of re-reading a multi-thousand-line JSONL log or restarting from scratch; the new report still binds its own executed checks.
- **Report-repair `remove` patches, assumption `text` backfill, linked Markdown design grounding, and moved-worktree Investigator citations**: report repair now accepts `op: "remove"` with omitted or `null` `value_json` and rescues unquoted bare prose on `"add"` to plain string fields; `proposed_assumptions` entries missing `text` inherit non-empty `rationale` during normalization, `report-check` and planning application; workspace `.md` design documents explicitly named in user inputs (or carried forward from a buildable design turn) are authenticated into `source_log` (`design document`) so `source_quote` grounding succeeds without requiring 100% sentence coverage of the file; and `investigate_stuck` accepts pre-worktree stage artifacts from reciprocally authenticated `moved_from` <-> `moved_to` origin run directories.

- **Reliability checks require completed product commands** (#3423): the required TODO, timesheet, ISO-week and Docutils oracles no longer count a timeout, signal or failed launch as the expected error or failing-original-code proof. A normal child exit of any positive status remains valid, including 126 and 127. TODO success checks also require exit 0 when their output or stored data matches the request. The harness keeps its existing process return codes and output fields, and an abnormal original-code check says it did not complete normally.
- **Recovery-exhaustion stops advertise and accept `--grant-recovery` across every surface** (#3358): when automatic recovery ran out after `resolve` had a pending `resolution_request`, reopening stranded the run at `RESOLVER_PENDING` instead of publishing `WAITING_FOR_USER`, and neither `RESOLVER_PENDING` nor published `operational_exhaustion` offered or accepted `--grant-recovery N`. Publication now exempts `operational_exhaustion`, held and published recovery-exhaustion stops expose the `grant_recovery` offer in `--status` (`next_command` or separate `command`), VS Code (**Grant and continue**) and `autocode chat`, and `autocode resume --grant-recovery N` / `--resume-paused --grant-recovery N` cleanly supersedes the hold while keeping history, limits and plan approval. Without duplicating the grant hint when the underlying pause already carries it.
- **Out-of-scope Builder edits to spec-first acceptance tests restore from verified archives, non-stage incident names stay verbatim, and `live-walk` tests isolate the project registry**: `autocode_assignment.undo_created()` now restores pre-existing files modified before building by `write_acceptance_tests` from their `sha256`-verified archive (refusing tampered or symlinked archives) so retries are not wedged on retained edits; `autocode_resolver_recovery` keeps non-stage `incident.operation` commands verbatim instead of `.title()`-casing shell paths; and `vscode-extension/test/live-walk.test.cjs` isolates `AUTOCODE_PROJECT_INDEX_HOME` in a temporary directory instead of writing test rows to `~/.autocode/projects.json`.

- **Saving an unrelated limit keeps an investigated failure paused** (#3417): a
  standalone stage-limit save at a raw stopped boundary could ask Resolver a new
  machinery question. It now keeps that pause and records only the settings
  change; resuming and retrying still require their existing authority.
- **VS Code Requirements interviews use the chat composer without a competing answer card** (#3378): open-ended Requirements clarifications and greetings that hold the chat open are answered directly in the composer (`--feedback`) without showing a second answer card (`--answer`) or dropping spoken `assistant_reply` context, while finite choices keep the decision card without repeating backticked question text. Clarifying Requirements prompts also keep `required_behaviors=[]` and `acceptance_tests=[]` while gathering intent.
- **Command-cleanup diagnostics and stopped-run summaries omit internal supervision dicts and shell flags**: `autocode_command_supervision.reconcile()` now cites the missing terminal receipt path instead of formatting raw supervision metadata (`nonce`, PIDs and `birth_identity`) into person-visible stop reasons; `autocode_person_text.plain()` strips parenthetical command hints while keeping plain sentences; and `autocode_status_summary` and VS Code's `Where the run is` header strip `--resolver-*` flags, `AUTOCODE_*` token variables and `autocode resume` from stopped-run summaries and recorded reasons while keeping their plain sentences.

- **Planner revisions can retain unchanged fields under strict generation schemas** (#3407): the prompt offered sparse changes while the schema required every change field, causing retained deliverables and flows to be replaced with empty lists during repairs. New reference pins offer nullable unchanged fields, normalized to omission only under that pin; old pins, exact-token binding and ordinary validation remain intact ([evidence](docs/bugs/2026-11-13-strict-revision-schema.md)).
- **Verification timeouts stop repeating unchanged checks** (#3264, #3400): the fallback suite now includes existing Python tests that import changed product modules, using the original source graph. A detected whole or focused baseline that timed out is not rerun with the same base, command and limit; missing evidence stays unverified. Two unchanged Tester or completion-review timeouts reach the Investigator before another identical review, while keeping attempts, usage and model choices.
- **Automatic recovery no longer tells you to resume** (#3351): when AutoCode sets a stopped attempt aside before retrying it or asking the Investigator, the progress log says that partial work was retained for automatic recovery. Explicit abandonment still reports the pause and its resume action; the intermediate recovery checkpoint remains safe to resume after a crash.

- **Repeated build comparisons qualify passes only on matching observed inputs** (#3395): reports kept native `PASS` rows green even when they recorded another revision or profile. Versioned protocols now freeze workload and effective configuration identities, and each arm retains observations before and after execution. Reports distinguish native from qualified scenario passes, retain failed and unqualified spend, and leave legacy evidence, dirty source, unsupported inputs and external CLI commands readable with identity unknown. Rebuild runs no models and supplies no missing historical identity; boundary observations do not establish snapshot isolation or live reliability.
- **A Kilo agent without capture permission is refused before task spend** (#3366): model-free readiness checks every selected ordinary Kilo transport, including a Kilo-only Tester behind another tool. An unusable shell policy stops with configuration guidance before planning; operator asks and denials, selected routes and caps stay unchanged. Ordinary launches recheck the policy, and native-owned isolated agents retain their own conformance checks.

- **A Resolver that repeatedly times out reaches the Investigator** (#3367): repair Resolvers now use the same bounded, independent investigation as other stuck stages. Attempts, partial usage, routes and saved work stay in the history; reopening cannot launch another identical model attempt. The Investigator still cannot investigate itself.

- **A refactor in a JavaScript project that runs `npm test` is proved by the project's own tests**: when the `test` script is node's own test runner (`node --test tests/*.test.js`, also after build steps), a change that touched no test file ran only `npm test`, which named no test. Checks on the existing tests then stayed unproven, and on a real run a refactor stopped and asked the person to choose between the proof and the plan. The runner now runs the script's own command with its reporter, so each test of the suite is named and the existing tests prove the refactor. A package with a `pretest` or `posttest` script or an `.npmrc` keeps `npm test` as written ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A new test that never finishes on the original code no longer holds a run for hours**: a test for a speed-up, or for a loop that never ends, that sets no time limit of its own passes at once with the change and runs on the original code until the suite's limit, thirty minutes by default. A real run of "count_primes(2000000) is too slow" did not finish in half an hour, and the proof would have waited three more times, twice to repeat the run and once for the plan's guards. The proving tests now get thirty times their passing run on the original code, and at least five minutes; past that the run is stopped once, nothing repeats it, and the Builder is told to give the test its own time limit so that it fails there. A stopped run is still no proof (`tools/autocode_base_bound.py`, [workflow](docs/workflow.md), [survey](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A plan that changes code in a project with no tests plans the test too**: every change to code needs a test, and a project with no test has none to guard the change with. A request to add an option to a lone script was planned as the script alone with shell commands as its criteria; the proof failed twice with "No regression test was added or changed", the Resolver asked the person to allow a test file, and the run took 20 stages. Such a plan now goes back to the Planner when it is drafted, with the reason. A project that has tests, a plan that names a test file or a `test:` criterion, a change to no code, a review and the person's own commands are not judged ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A Jest project's tests are named one by one** ([survey](docs/bugs/2026-11-13-task-kind-survey.md)): a Jest run gave the proof only an exit code, so a plan could not name a Jest test as proof, as a guard or as a test it replaces. "Change this behavior and update the tests" in a Jest project then asked you to approve a hand-built plan revision. AutoCode now adds Jest's own JSON report to a plain Jest command (`jest`, `npx --no-install jest`, an `npm test` whose script is one) and reads it: a plan names Jest tests by title, a repair names the test that failed, and the check of the original tests accepts only the tests the plan lists as replaced. Nothing is installed. A script that runs more than Jest, and a command that watches or writes its own report, still prove by exit code.
- **"Change this behavior and update the tests" completes in Node and RSpec projects, and in fewer rounds in Python**: when a requested change contradicts an existing test, the plan lists that test as replaced and you approve it with the plan. On real runs the check of the original tests then ran `npm test` for its exit code alone, could not see that the one failing original test was the listed one, and stopped the run for you; it now reads results test by test for `npm test`, RSpec and Vitest commands, as the proof does. A listed test may also be renamed or removed with the change (owner decision, 2026-11-13): it had to keep its old name, so the Python run ended with `test_empty_list_has_no_pages` asserting one page, after two failed proofs. Every other existing test must still stay and pass. The same Node request now completes in 147 s for $0.83 (it had stopped after 317 s and $1.82), and the Python one in 159 s for $1.29 (327 s, $2.48) ([protected tests](docs/protected-tests.md#tests-an-approved-plan-replaces), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **You are no longer asked to accept "new wording" when only a proof changed**: in a shell bug fix on real models the Plan Reviewer asked for another proof of a criterion, the Planner replaced its `guard:` with a plain command, and the person was shown the same sentence as "approved" and "proposed" and asked to accept the new wording. How a criterion is proven is AutoCode's to settle: such a revision is refused and goes back to the Planner with what to keep. A revision that changes a criterion's words, or hands it to you to review, still asks ([workflow](docs/workflow.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **"This shell test fails, fix the code" completes too**: a shell test sources the code it tests (`. ./pager.sh`), and the proof counted every file a test script names as one of the suite's own files, held at the original. The fixed code was therefore never run by the original test, the proof failed with "the suite that fails on the original code is not shown to pass with the change", and on a real run the Resolver asked the person to allow a new test file. When a repair rests on the suite's exit code, a file the original shell tests source is now the code under test, as a file a JavaScript test imports is; a script a test runs is still held ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **"This test fails, fix the code" completes where the tests are not named one by one**: a repair whose test the project already had changes no test. In a Python project the failing test is named and its fail-then-pass is the proof, but a Jest suite reports only an exit code, so the same request failed its proof with "No regression test was added or changed" and the Resolver asked the person to set a regression command. The suite now shows such a repair as a whole: when the change is code alone and touches no test, a suite that failed on the original code must pass with the change, with its tests, manifests and runner configs as the original code had them. This holds for Jest, Mocha, Minitest files and a test script the approved plan names; `make test` and package.json scripts run whatever a recipe says and are judged as before ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A refactor in a project whose tests are not named one by one is proven by its existing tests**: a Minitest, `make test` or shell project reports only whether its tests passed, so a plan there could not guard existing behavior, and a change to code alone failed its proof with "No regression test was added or changed". On a real run a Minitest refactor then asked the person to allow new tests in the existing test file and finished after 20 stages. A plan now guards such behavior with the command that runs the existing tests (``guard: run `ruby test/pager_test.rb` ``, or the detected suite): the proof runs it on the original code and with the change, both must pass, and a change whose criteria are such guards and that touches no test file needs no new test. A bug fix still needs a test that fails without it, and changed lines still need the Tester's evidence (owner decision 2026-11-13; [named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A plan's guard finds an RSpec example by what it says**: the planning note on named tests did not list RSpec, though the proof reads RSpec's results per example. On real runs in an RSpec project a refactor was planned with no named test, could not be proved, and asked the person to widen its scope to a new spec file; a bug fix guarded its existing examples in prose, failed two proofs, and copied both examples under `test_ac2_...` names before it could finish, at about twice the cost. The note now names RSpec and how to name a new and an existing example, and a guard written as an existing example's description (`guard: counts a partial last page`, or its full description) names that example. An example's own name is its description: read from the whole id it was the description's last word, so a changed file that used that word took every example of the suite out of the guards ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A plan's guard finds a JavaScript test by its title**: in a node:test or Vitest project whose tests have ordinary titles (`test('counts a partial last page', ...)`), a plan that guarded existing behavior with `guard: counts a partial last page` was looked up as `test_ac2_...`, so the proof failed and the run copied the existing tests under new names before it could finish, at about twice the cost. A declaration that is exactly an existing test's title now names that test; one that is not keeps the criterion-id convention. A new test file no longer takes the existing titled tests out of the suite's guards: each was read as a test named "test", from its file's `.test.js`, so any changed file that says `test(` appeared to redefine them all ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A task in a folder of code that is not a Git repository works on that code**: such a folder used to get an empty private project, so a bug fix there could not see the file you named; on a real run the Planner asked where the code was. AutoCode now makes the folder a Git repository where it is, with an empty first commit and none of your files added, and works on the files there (owner decision, 2026-11-13). Installed dependencies (`node_modules`, `.venv`, `venv`) stay out of it without a `.gitignore` among your files. AutoCode decides this itself: your home folder or a folder above it, a folder that holds Git checkouts, a folder with no code, and one over 2,000 files or 100 MB keep the private project, and `worktrees list` and `autocode doctor` say which and why. `doctor` no longer reports a folder outside Git as missing with a Git command to type ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A second task in a new project sees what the first one built**: a folder AutoCode made a project of holds the first task's files uncommitted, on a branch with only AutoCode's empty first commit. A second task there, such as "add an option to hello.py", was given a task worktree of that empty commit and started in a folder without `hello.py`; a new chat was offered that worktree as its default place. While nothing is committed on the branch, a task now works in the folder itself, whether started plainly or from a chat, and `worktrees list` offers only the folder ("Nothing in this folder is committed yet, so the chat works here."). Once you commit, tasks get worktrees of their own again ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A new repository with no commit starts a task without a Git command from you**: after `git init` and nothing more, a start stopped with "Create an initial Git commit before starting an isolated task: git -C … commit --allow-empty -m 'Start'", and a chat's start stopped with Git's own "ambiguous argument 'HEAD'". AutoCode now makes that empty first commit itself, as it does for an empty folder outside Git. It is made without the index, so files you have staged or left untracked stay exactly as they are, and the task works in the folder itself, where it can see them. `autocode doctor` no longer reports such a repository as missing a commit, and the install steps no longer ask for one. A branch with no commit in a repository that has commits elsewhere is left alone, and the refusal there names no command ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **Requirements clarification avoids empty-test report repairs and repeated questions**: while an unanswered interview question has no drafted behavior, an omitted acceptance-tests list is recorded as empty with the original report preserved. Work-bearing reports still require tests. VS Code shows the question once in the conversation and keeps an accessible answer field.

- **Requirements can ask a clarification before drafting the outcome**: an initial question with no behaviors or acceptance tests can now wait for an answer even when its outcome is still blank, instead of entering report repair. The answer returns to Requirements before planning; completed handoffs still require an outcome.

- **A Rust project's named tests are proven, and a Rust refactor can complete**: in live runs a Rust bug fix whose plan named its tests ended with the proof unverified ("the test run reported no per-test results") and a question to the person, and a refactor guarded by the project's existing tests could not complete at all. The proof now reads the result `cargo test` prints for every test, so a `test:` criterion is proven by its own test failing on the original code and passing with the change, and a `guard:` criterion by its test passing on both. A guard may name a Rust test the project already has by its own name (`guard: exact_multiple`); Rust tests need no `test_` prefix. Plans put a new Rust test in a file under `tests/`, because a test inside a source file cannot be run against that file's original code ([named test proof](docs/named-test-proof.md), [findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A Rust project without a `Cargo.lock` no longer pauses when a stage runs Cargo**: in a live run a bug fix in a Rust project that has no `Cargo.lock` paused 65 seconds in with "Repository changed during read-only review". The Planner had run Cargo to read the project, and Cargo wrote the lockfile. A Builder that ran `cargo test` was refused the same way, for a file outside its task. A `Cargo.lock` that Cargo creates beside a `Cargo.toml` while a stage runs is now removed before the stage's changes are read, and the stage record names it. A lockfile the project already had, or one the Builder's task covers, is never touched ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **Requirements interviews the person before narrowing a vague goal**: it asks an open question, follows the answer and probes concrete examples instead of defaulting to a menu and a proposed answer. Choices remain available for requested comparisons and genuine finite decisions.

- **A Ruby project tested with Minitest is proven without asking you for a test command**: in a live run a correct bug fix in a Ruby project whose tests are Minitest files under `test/` could not complete. AutoCode found no test command, its regression proof stayed unverified, and the run asked the person to pass `--test-command` and `--regression-command`. A Ruby project with no RSpec suite and no `make test` now runs the `*_test.rb` and `test_*.rb` files under its `test/` directory as its suite, through Bundler when it has a `Gemfile`. The proof rests on the suite's exit code, as it does for Cargo and `make test`: the new tests must fail on the original code and pass with the change ([findings](docs/bugs/2026-11-13-task-kind-survey.md)).
- **A paused run's "Waiting for" line in VS Code no longer names commands to type** (#3357): after a run's recoveries ran out it read "… change it with autocode resume --max-idle-seconds N … authorize more recoveries explicitly with autocode resume --grant-recovery N". The reason is now shown without any parenthesis or sentence that names a flag; the view's own Grant or resume action stays the way to continue.
- **An exhausted timeout recovery reaches the Investigator again** (#3356): when a stage's automatic recoveries ran out, the Investigator was called and refused before it launched, as a stale handoff: its own freshly chosen route changed the run's settings since the stuck attempt's launch. The run then asked the person to provide information or authorize more recoveries. The Investigator's route and its tool binding are no longer part of that comparison, so it runs, and the person is asked only when it cannot settle the stop either.
- **The VS Code stage table no longer ticks a stage whose work failed** (#3355): a run whose every Builder and Resolver attempt timed out, with 0 of 13 criteria accepted, showed a green tick on every stage and "7 of 7 ran", since a tick only meant the stage had launched. A stage whose newest attempt failed, and that is not running again, now shows ✗, and a stopped run's Stages summary names where it stopped ("Stopped at Builder"); a finished run says how many stopped on a failed attempt.
- **A configured tool that prints plain progress is no longer stopped as idle while it works** (#3354): the GoCode tool runs `codex exec` without `--json`, so its commands and results arrive as plain lines and its report as a file. AutoCode read only JSON event rows, so any Builder or Resolver on it that worked past the 300-second idle limit was stopped and retried until the recovery allowance ran out; a VS Code run on `gpt-6.1-sol` lost every Builder and Resolver attempt at about 5 minutes. For a tool with `output = "report_file"`, each new, distinct plain line now counts as provider activity; a repeated or blank line does not, and a tool that goes silent still stops at the limit.
- **A stage that runs out of output on reasoning at its lowest level goes to the Investigator, not to you** (#3349): in a live run the Tester on MiMo v2.6 Pro spent 63,999 of 64,000 output tokens on reasoning at `medium`, ran again at `low` and did the same, and the run asked the person to name another model. The runner now sets that attempt aside and the Investigator looks first; it may run the stage once more with its guidance. Only after it has looked does the model question stand, and it still names the stopped attempt.
- **A test that would skip after the change is sent back before the Builder starts** (#3333): told that its test skipped on a Mac, the Tester wrote one that failed while the function was missing and only then skipped on a host without `/proc`. It failed today, so the runner accepted it, but after the change it would skip, and the regression proof could not pass. The runner now finds a skip call below the line where a Python test failed today and sends the test back with that line; the same skip again goes to the Investigator, as a skipped test does.
- **The status view says which cost is the run's spend** (#3335): `usage.cost_usd.estimated`, a comparison figure at flat rates that price cached input at the full rate, sat beside `cost.spent_usd` with nothing in the view to tell them apart, so a cache-heavy run read as two estimates ($0.44 against $0.21). `usage.cost_usd.basis` now says that `estimated` is not the spend and names `cost.spent_usd`, which the VS Code header already shows.
- **Resuming after Stop now runs the step you stopped** (#3334): stopping the Builder said "Resume runs it again", but the run went on to the Completion Reviewer (or the Tester, after an earlier check) with the Builder's unfinished work. A person's stop is not a failure, so resume now runs the stopped step again, and a stopped Builder gets its partial work to continue from, as a timed-out one does.
- **The status view of a run with a damaged stage list is readable again**: the planning-call count added in #3322 iterated the saved `stages`, `stuck_investigations` and `user_events` without checking that each is a list, so a corrupt saved value (such as `true`) made `--status` raise instead of showing the run. A value that is not a list now counts no calls.
- **Acceptance tests that keep skipping go to the Investigator, not another identical round** (#3261): a Tester whose acceptance tests skip on this host (they need Linux, and the run was on a Mac) was told so, wrote the same skipped tests again, and after the runner's rewrites ran out the run asked you to resume and correct the tests. When the same cases come back skipped after the Tester was told, or the runner's own rewrites are spent, the attempt is now rejected, so the Investigator looks at it before any person is asked.
- **A regression proof no longer times the whole suite out again on every Tester round**: when the whole suite had already timed out on the same original code, each later proof still ran it to its limit before falling back to the tests nearest the change. The settled timeout was keyed by the test runtime too, so an editable install (which the cache cannot bind) or a shared virtualenv that changed between proofs made each later proof time the whole suite out once more before falling back to the nearest tests; one live run lost two hours to it. It is now keyed by the command, the original code and the time limit ([workflow](docs/workflow.md)).
- **Move a Builder and the stages that check it to new models in one step** (#3312): `autocode stages set` checked the rule that a checker never runs the model it checks after each single change, so going from one valid set of stage models to another where the Builder and its checkers trade models was refused in every order. `autocode stages set --stage STAGE MODEL EFFORT` (repeatable, beside or instead of the stage named first) now checks every pick against the others as they will all stand and saves all of them or none, and a refusal for that rule names this form.
- **A login or model listing that runs a little long no longer refuses your stage choice or pauses a run** (#3313): under load `kilo auth list` answered 0.3 s past its 15 s bound and `kilo models` overran its 30 s, so `autocode stages set` failed four times in seven and a six-hour run paused `PAUSED_BILLING_ROUTE` to ask about it. A listing that times out is now asked once more with twice its bound before it counts as failed; a listing that fails with an exit status is still refused at once.
- **A milestone no longer runs out of time before its Builder starts**: a live spec-first run on AutoCode itself spent 11,824 seconds on planning, plan review and writing the wave's acceptance tests (one Tester call took 1h38m), then stopped at the first Builder launch with "Milestone active-time budget exhausted" and asked the person to raise `--max-milestone-seconds`. The 5,400-second budget bounds building a milestone, so it now counts from the milestone's first Builder launch; earlier time is kept as `before_build_seconds`. A milestone saved by an earlier version keeps its count ([milestone checkpoints](docs/execution.md#milestone-checkpoints-and-acceptance)).
- **A changed test in a large repository no longer stops the run at the original-test gate**: when the Tester changed one protected test, the gate reran the whole bound suite twice, once on the change and once with the original tests overlaid. On AutoCode itself that is 1,518 test files, which cannot finish in the 900-second replay limit; both runs timed out at the same point, the gate called that a failed implementation, and the Investigator could only ask the person to type a command revision. A Python suite now runs only the changed test modules in both copies, with the bound command's own options, recorded as `replayed_command` in the receipt. The whole suite still runs when a changed file is not a test module, a changed test was deleted, or the command is not one Python test runner ([original test gates](docs/protected-tests.md)).
- **A job whose provider failed mid-request retries itself, and is no longer called a permission denial**: a live Tester writing acceptance tests ran for 38 minutes on MiMo, then the provider's gateway answered `400 Request failed: Connection prematurely closed BEFORE response`. AutoCode reported "external-directory permission denied", because the Tester had read AutoCode's own source, where that word appears, and asked the person to inspect the failed job and retry. A denial is now named only from OpenCode's own `permission requested: external_directory` line. A workflow job whose stream ended on the provider's own API error, of a kind no other stop claims, is retried once on the same model and deadline without a question, recorded as an `automatic_job_provider_error_retry` event; a second such stop of that job pauses for its exact retry with the provider's message ([CLI](docs/cli.md)).
- **After the Investigator finds what is wrong with a rejected report, AutoCode repairs that report instead of starting the stage over**: in a live rerun two report repairs had fixed a Planner draft except for one literal from the brief, and the Investigator named the fix, but its retry discarded the repaired report and drafted the plan from scratch, which failed with new errors and stopped the run. When the cause is in the report itself and the stage already had a report-only repair, the retry now repairs the saved report once more, and that repair's prompt carries the Investigator's guidance (recorded as `retry_as: report_repair`). Other causes run the stage again as before.
- **A new chat's first message reaches Requirements sooner, and the chat says it is starting**: typing "hi" in a new VS Code chat showed "Next: Requirements" for several seconds before Requirements started, which read as a queue. Before every stage the runner compared the whole working tree with the run's base to refresh evidence only a review uses; on a large repository that cost several seconds, twice before the first reply. It now waits for a stage that builds or reviews, so Requirements, the Planner and the Plan Reviewer start without it. While the run's controller is preparing a stage, the status headline says "Starting Requirements" instead of "Next: Requirements".
- **A restored VS Code chat no longer waits for the new-chat mode list**: after a window reload, a slow mode read left the conversation blank until that read finished or the next status poll. Saved chats now read their status immediately, and a mode list that arrives later still updates new chats.
- **A question about the project is answered, not turned into "what do you want to build?"**: asked "what does this project do?" in a VS Code chat, Requirements weighed two rules of its prompt, the one to answer a question from the source and the one for greetings and small talk, which listed "an off-topic question" and said to make no claims about the workspace, and asked what to build instead. A question about the project, its code or its behavior is now always answered from the source; the small-talk rule covers only messages that ask for nothing and ask nothing about the workspace. A question asked together with a change is answered while the change is confirmed.
- **"y" at the Tester's pause resumes the run**: when the Tester's tests did not behave on today's code before building, the chat asked "Continue? [y/N], or type what to change", but the status view named `--feedback 'WHAT TO CHANGE'` as the command a yes takes. A "y" sent that placeholder to Requirements as plan feedback, which answered it and left the run paused without running the tests again (live Kilo run, 2026-11-12). The view now names the resume, which reruns the Tester and a fresh proof; typed words still go to Requirements as plan feedback, as before.
- **Run costs read one way, and a refused model check no longer leaves a "+"**: a model access check that the provider refused outright (Kilo Gateway answered HTTP 402 because the account had no credits, with no tokens and no cost recorded) counted as an unpriced stage, so the run's total kept a "+" for good. It now costs nothing. The VS Code **Cost and usage** details also showed a second "Historical comparison estimate" at older frozen rates beside the price-table estimate, a different number for the same tokens; it now appears only for an older AutoCode that reports no price-table estimate. The status view's `usage` gains `by_job`, the cost by the job on screen, because `by_role` groups by route and filed the Plan Reviewer's cost under `task_planner`.
- **The VS Code Models chip says why it is greyed out**: beside the engine chip it showed a plain, dead "Models" while a stage was working, and its reason appeared only on hover; on a new chat it went grey with no reason at all while the backend's models were read or the chat started. It now reads "Models · after this stage" (with the core's reason on hover) until the run is between stages, and "Models · loading…" or "Models · starting…" on a new chat.
- **The chat says what the Tester found when the plan and the code disagree**: when the Tester stopped before building because a planned case already works or cannot be tested, the chat said only "Tester stopped before starting another step. Inspect the saved reason before continuing." and offered plan feedback, without ever showing the reason, so you had nothing to answer. The chat now states the finding (for example "AC2 already works: ...") and asks how the plan should change. The Tester's other stops before building now say that its tests did not behave on today's code as the plan says, instead of pointing at a reason the chat does not show.
- **The VS Code chat shows the level a stage ran at** (#3218): a small, clear task runs its reviews one level below the saved level (#2747), but the chat's "Models used" list and stage meter showed the saved level, so a Plan Reviewer that ran at medium was listed at high. Both now show the level each attempt ran at.
- **A chat's model list names every stage once**: the per-task Planner's and the acceptance Tester's models were listed as a second "Planner" and a second "Tester", so a person could not tell which model each row meant. They are now "Resolver and per-task Planner" and "Tester (acceptance tests)", as in Stage models.
- **A model access probe no longer sends the project's AGENTS.md** (#1744 follow-up): Kilo and OpenCode add the AGENTS.md of the folder they run in to every request, so in a repository with a large one each probe before a stage carried it. AutoCode's own made every probe about 10,400 input tokens instead of about 600, for 7 probes a run. A probe now runs from an empty folder outside the project, which is removed after it.
- **A chat that moves to its own worktree no longer checks its models again** (#3219): a chat that talks with you in your folder and then plans in a task worktree (the VS Code default) checked the access of every model in the folder, then checked the same models again on the same tool once it moved, Requirements' own model included: four extra model calls and about a minute before the Planner on Kilo. The run now keeps the access checks and the Requirements call it made in the folder, read where they ran, and starts planning without checking them again.
- **Changing a stage's model no longer drops a pending recovery question** (#3145): when AutoResolver had asked you about a blocker and you changed a stage's model before answering, the saved question went out of date and was rebuilt without the Resolver's diagnosis. AutoCode then treated it as needing another Resolver investigation: the question and the chat's **Send recovery reply** disappeared and the run waited on a resume. The question is now asked again with its own evidence, so the chat keeps it and your reply is accepted.
- **An `npm install` in the run no longer stops the Tester from launching**: a Builder that installed packages in a project that does not ignore `node_modules` made every installed file a changed product line, so the regression proof asked for a test or a reason for 274,546 lines. The Tester's handoff grew to 68 MB and its report schema to 32 MB, too large to pass to the provider, and the run stopped. Files under `node_modules`, `.venv` or `venv` are now left out of the changed lines that need tests, and the proof records how many there were and where (`changed_code_inputs.installed_dependencies`). The changed-code reason now names the first 40 open lines and counts the rest (#3164).
- **An RSpec suite names each example without a JUnit formatter** (#2889): a Rails project whose plan named RSpec examples, and which had no `rspec_junit_formatter` in its bundle, gave the regression proof only an exit code, so every named criterion ended UNVERIFIED with "no per-test results" and the run could not complete. AutoCode never installs a tool into a project, so it now runs RSpec's own JSON formatter with a plain `rspec` or `bundle exec rspec` command, writing to the proof's evidence while the progress output stays on screen. Each example is named `FILE::FULL DESCRIPTION`, so `test: test_x` names `it "test_x"`; a spec file that fails to load is reported as uncollected, and an ambiguous or inconsistent report gives no results rather than a guess.
- **A guard that names another project's test is checked with that project's suite** (#2889): a live run proved its fix with `backend/`'s suite while a `guard:` named a root Node test that had to keep passing. The proof looked for that test only in its own suite, so it failed twice with "has no test named ... that passes both with the change and on the original code" and sent the Builder back, although the test passed all along. Each test file outside the proof's suite that names a guard's test now runs with its own project's suite, targeted at that file, on the original code and with the change; the guard rests on its test when it passed in both, a failing variant there breaks it, and a run that does not finish leaves it unverified. The receipts are kept as `companion_guards_on_base:DIR` and `companion_guards_on_candidate:DIR`.
- **The Tester's tests in two projects each run with their own project's suite before the Builder starts**: in a repository with a Node suite at the root and a Python project in `backend/`, the check that runs the Tester's new tests on today's code handed a backend Python test and a root Node test to the root's Node suite, which ran only the Node file. The runner told the Tester three times that its Python tests did not run, until a live Kilo run wrapped them in a Node test that shelled out to Python and paused at the acceptance tests. Each file the root's suite cannot run now runs with the suite of the project around it, and every test is reported by the suite that ran it; a file no suite there runs is refused by name instead of being left out.
- **A change that reaches two projects is checked by both projects' suites, and a plan whose tests no suite would run is caught when it is drafted** (#2889): in a repository with a Node suite at the root and RSpec specs under `backend/`, a fix proven with one suite never ran the other project's tests, so a live fix broke 9 backend examples that nothing checked. Tests that all sit in a directory with its own suite are now proven with that suite even when code outside it changed, and every other project whose code changed and whose tests the proof's suite cannot run runs its own suite on the original code and with the change: a test that passed and no longer passes fails the proof. A plan that names test files the proof would never run (RSpec specs beside Node tests the root suite runs, or in a directory without a suite of its own) is refused when it is drafted and when it is approved, naming the files and the suite, instead of surfacing after a Builder and Tester round.
- **A regression proof whose suite cannot run the new tests says so instead of "the new tests pass on the base"** (#2889): in a repository with a Node suite at the root and RSpec specs under `backend/`, a fix that also changed code outside `backend/` kept the root's Node suite, which holds none of the plan's RSpec files. With no targeted command, the proof ran that whole suite on the original code, saw it pass, and failed the run with "The new tests pass on the unfixed base code, so they do not reproduce the bug", which nothing had observed. When the detected runner chooses tests by kind (pytest, unittest, Node, Go, Jest, Vitest, Mocha, RSpec) and can run none of the new tests, the proof is now unverified and names the tests and the suite that cannot run them. A command you pass with `--test-command` is still trusted to hold them.
- **A milestone held by the Tester's own open findings goes back to the Tester, not round the Completion Reviewer**: when a repaired Tester report passed but left one of the Tester's findings open (a repair may not close a finding), each refused milestone advancement went back to the Completion Reviewer, which cannot close another reviewer's finding, so the same refusal repeated (about nine minutes per round in one run) until the milestone stopped for replanning. The milestone gate now sends that hold to a fresh Tester review, once per source and set of findings, and says so in the milestone's blocker. Only the Tester's own report closes its findings; a failed criterion, stale evidence, a Completion Reviewer finding or a later milestone's finding keeps its usual path (#3036).
- **A task run started on a privileged Linux host no longer fails at its first question** (#3183 follow-up): where AutoCode drops `CAP_SYS_PTRACE` and `CAP_SYS_ADMIN` at startup (a root container, for example), the CLI first writes `autocode: dropped CAP_SYS_PTRACE and CAP_SYS_ADMIN for this invocation` to stderr. The task-run interface read that notice as a refusal, so any start or advance that stopped for input raised an error there, and it could hide an argument error behind it. It now leaves the notice out before reading the output.
- **A large repository's coverage no longer swamps the Resolver's prompt, and an oversized prompt is never launched**: a bug fix on AutoCode itself reached the Resolver with a 5,992,664-byte prompt, almost all of it the proof's line coverage of every one of the repository's 1838 files, and the model returned nothing. The proof's `diff_coverage.measured_lines` now keeps only the changed lines (the full report stays at `report_path`), and a run saved before this change is cut the same way in the Tester's, Completion Reviewer's and Resolver's handoff and in `--status`. A stage prompt over 2 MiB now pauses `PAUSED_PROMPT_SIZE` before anything launches or is charged, naming the handoff field that holds most of it (#3121).
- **A cut-off Kilo model listing no longer pauses every resume for an hour with "no variants"**: when `kilo models --verbose` exited successfully with its output cut off under load, AutoCode kept the shorter listing as a passing check and replayed it project-wide for an hour, so every route in its missing tail (the token-plan accounts) paused with "has no variants for MODEL; name the model as Kilo lists it" although the route was right, and resuming or starting a new chat paused the same way. A listing that cannot be read to its end is now neither kept nor trusted: the check runs it again within its existing budget and, if it is still cut off, stops saying the listing was cut off. A kept listing that lacks the route is asked once more before the route is called unlisted (#3078).
- **A proof runs the scratch tree's own code for a package mapped to another directory**: with a setuptools `package-dir` mapping such as `{autocode_cli = "tools"}` and an editable install in the linked venv, the base and candidate scratch trees imported that package from the original checkout, so a broken candidate could pass and a new test could pass on base. Verification now binds each mapped package name to the scratch tree's own directory through a private link directory outside the tree, refuses the run when it cannot, and keeps those links out of the dependency identity (#2988).
- **A corrected unittest collector no longer leaves a runner proof finding open on the same source** (#3037): a proof whose plain `python -m unittest` suite the old collector read with the pytest parser exited zero everywhere but parsed no results, so it refused preservation only because the base suite definition could not be bounded, and its runner finding stayed open after a fresh proof passed on the same source, asking for a pointless source edit. The finding is now settled when every failed proof of that source is that case: its owned, intact logs read as complete unittest passes with no failure, skip or collection error, and the fresh passing proof in the current approved contract has the same source, base, case scope, suite command (apart from `-v`) and passing suite inventory. The settled finding names the superseded receipts; they and every other finding are kept unchanged.
- **Reading AutoCode's own version no longer rewrites its checkout's Git index** (#3039): the version probe stamped on every saved run ran `git status` with optional locks on, so a stale stat cache let Git rewrite `.git/index`. Run from a sealed verification copy, that made every later capture refuse with "Verification input changed: .git/index". The probe now always turns optional locks off, so it only reads.
- **The model a refused Resolver's stop asks for now runs it** (#3159): when the provider's content filter refused AutoCode's own retry of a held Resolver, the stop offered `--abandon-stage ATTEMPT`, then `--resume-paused --resolver-model MODEL`, but after the abandon the model flag was refused as needing `--retry-failed-stage`, and that flag was refused because the run was no longer at its hold. The flag is now the route assignment the stop asks for: the Resolver runs on the named model under the same retry (the refused call returned nothing, so it spent nothing), the incident's binding takes the model, effort and origins as that one change, and the set-aside attempt's content-filter question is not asked again later. A held-Resolver change the CLI cannot take says why instead of naming a retry it would refuse.
- **Prefixed and package test commands bind the interpreter they launch**: verification identity recorded a same-named runtime from the controller's working directory for `env NAME=value .venv/bin/python -m unittest -v` and `env PATH=.venv/bin python ...`, and the root's interpreter for a `cd PACKAGE && RUNNER` command. Each now resolves its runtime and relative PATH entries where the command executes; absolute interpreters and which commands may reuse evidence are unchanged (#2982).
- **What you type in the terminal chat is what the run receives**: keys typed while the chat was busy between status reads, for example while it wrote a reply, were thrown away when the next question opened, so a request reached the run as "write a solution for the two problem in python" with "sum" missing, and Requirements then guessed that a word got lost on the way. Those keys now join your draft: a free-text question takes them with the rest, and an approval or a choice never does, keeping the text behind an "Earlier draft kept" notice so Up brings it back. A paste no longer ends early on a slow terminal, and Requirements quotes a garbled message as saved and asks what you meant instead of guessing how it arrived (#3074).
- **A paused run's question says which limit stopped it**: since commands left the recovery question (#3145), a run stopped at a time, cost, milestone-time or plan-review limit asked only that AutoResolver "could not resolve a limit you set", because the one sentence naming the limit was the command advice. The question now names it, for example "could not resolve the active time limit you set".
- **A recovery question no longer tells you to type CLI flags**: when AutoResolver stopped a run and asked you for corrective information, the chat showed its question as saved, ending in "send the AutoResolver request corrective information with `--resolver-request ID --resolver-token -` (reads `AUTOCODE_RESOLVER_TOKEN`) `--resolver-response provide_information --resolver-message TEXT`, then `autocode resume`", a command you could not run from the chat. The status view's questions for such a request now keep only the sentences meant for you, and an option such as "Abandon the uncertain attempt with `--abandon-stage 001/builder-01`" reads "Abandon the uncertain attempt". The saved request and `stop_reason` still carry the commands for the terminal (#3145).
- **A plan that cites one sentence by its number and by its text is no longer refused**: when the Planner named the same request sentence twice in one criterion, once by its number (`task:0#2`) and once word for word, the plan was rejected with "Criterion AC1 cites task:0 twice with one quote". The repair could not tell what to change, so the run paused and waited for the Investigator. The repeated citation is now merged into one, since it says nothing more. ([#3119](https://github.com/charlieanna/autocode/issues/3119))
- **A Tester's reason for a changed line must be about that line** (#2977): an accepted S6 report put the reason for one changed line under the handle of another, and since the handles resolved, the changed-code gate passed lines no reason described. Each line the Tester decides now shows its own text (`source_line`) in the handoff, and each `changed_code_exceptions` decision quotes it back. A decision quoting another line is returned to the Tester for report repair, naming the line it quoted and the line its handle binds, before verification reruns and again when decisions are bound. The final report shows each line beside its reason. Reports offered the earlier fields still bind.
- **The Completion Reviewer's prompt fits on a repository with thousands of tests**: on a mid-size Go repository the Completion Reviewer stopped with "Prompt is too long" after the Tester had checked every criterion, and the run asked for a model with a larger window. Its 1.96 MB prompt listed every passing test name, over a megabyte from the runner's replay of `go test ./...` alone, plus the regression proof's `pass_to_pass`. The Completion Reviewer's and the checkpoint review's handoffs now give a passing list over 16 KB as its count, keep the whole list in the run's hash-pinned context artifact, and keep every verdict, exit code, failed, skipped and uncollected test, output path and hash in the prompt (#3095).
- **A change you ask for at plan approval gets its own plan review** (#3094): on a small clear brief the first review loop spent both default review calls, so a revision you requested at approval paused at 2/2 before anyone reviewed it, and spent an Investigator call on a counter AutoCode keeps itself. The first cycle after your feedback now adds a fresh allowance on top of the calls used (recorded as `feedback_renewal`); usage is never erased. A review total you chose with `--planning-review-call-limit` pauses straight back to you instead of being investigated or raised. In the chat, typing the number again at "Continue? [y/N]" after the review-total prompt takes that number; the full-screen chat read it as a decline and dropped back to a blank new chat without applying it.
- **Status no longer calls a finishing stage unsupervised** (#3031): while a stage's live controller was saving a finished result, `--status` could report `stale`, tell you the Resolver must settle the attempt and summarize "nothing supervises its retained attempt", because the provider's keeper had exited normally with it. A provider that stopped normally with a finished result, while its controller is alive, now reads as working; a lost controller or owner, an interruption, an abnormal cleanup or an unfinished result is still reported stale.
- **A numbered list in a request no longer stops plan finalization**: the source trace split "2. The panel did not show ..." at the period, so the bare marker `2.` became a requirement sentence. Any quote holding a standalone 2 covered it and any out-of-scope quote holding one excluded it, so finalization refused with "sentence is both covered and out of scope ... '2.'" (or "changed a number"), a rejection no Planner repair could fix, and the run paused for a person. A part that is only a list marker (`-`, `*`, `+`, `1.`, `1)`) is no longer a sentence; the item's own text still needs coverage (#3118).
- **A design that passes its re-check no longer tells you to decide using a deleted file**: when a build of an approved design stopped on conflicts and a later check of it passed, the run moved on to planning and removed `<design>.blockers.json`, but its status still read "conflicts with this repository … Decide using `<design>.blockers.json`". The passing check now clears that stop reason; a check that still finds conflicts keeps it and its file. ([#2992](https://github.com/charlieanna/autocode/issues/2992))
- **A repair of the first Requirements answer runs at the repair level and says so**: when a new run's first Requirements answer was sent back for its format, the repair ran at the lowest level the model offers, the level for the short first pass that only asks blocking questions, and the chat said "the first Requirements pass only asks its blocking questions" about an attempt that only corrects the last answer. The repair now runs at the highest level below your saved one, as every other repair does, and says "this attempt only corrects the last answer" (#2940).
- **A resume that checks a repeated failure's recoveries no longer loses your open question**: on `--resume-paused`, a run waiting on an operational request over a repeated failure briefly set its status back to that failure so the two completion recoveries could look at it. When either check failed, the status stayed changed, and the request you had been shown stopped being current. The checks now take that pause as an argument and leave the run's status alone unless a recovery succeeds (#3020).
- **A source root that stops a chat now names the command that removes it** (#3073): source roots are shared by every chat on the computer, so a root one chat added (a folder of checkouts it was started in) could pause a later chat in an unrelated workspace with `PAUSED_SOURCE_UNAVAILABLE`, before any stage, saying only to change the configured source roots and to fix repository access or ownership. When discovery under a root is incomplete (the root moved or is missing, the directory budget, a link out of the root), the stop now names the root that holds each path and the exact `autocode registry roots remove ROOT` command, and says to run it in a terminal, not in the chat, where it would be read as a new request. Its explanation says the roots are shared and repository access is not the cause.
- **A VS Code chat closed or deleted mid-reply no longer keeps every chat polling four times a second**: closing a chat tab while its reply was still arriving, or deleting your only chat then, left the window reading every chat's status every 250 ms for as long as it stayed open, because nothing read the gone chat again to notice its reply had stopped. The fast pace now counts only open chats. Deleting the chat the status bar follows also stops the status bar naming it.
- **Approving the understanding no longer leaves a chat on a bare Continue**: with two VS Code chats in one folder, a chat whose understanding you approved showed "Next: Planner", then dropped that card for "Looks right. Prepare the plan." and a Continue button, and Continue did nothing visible until it happened to work. Its planning had found the folder held by the other chat and stopped quietly at a ready step, and the chat took only one continue. Requirements now leaves the folder free while it talks with you, so it no longer keeps another chat from planning. A run waiting for another chat to leave its folder says so in the status view (`checkout_wait`, also a line in `chat.progress`), and the VS Code chat keeps its progress card with that line, offers no Continue and goes on by itself once the folder is free. After your answer or approval the chat goes on through every ready step that moves the run on, not just one.
- **A Go test command's env prefix survives the acceptance and regression proofs** (#3091): an approved command such as `env GOTOOLCHAIN=go1.27.2 GOPROXY=off go test ./...` lost its `env` prefix when a proof narrowed it to the Tester's packages, so the narrowed run used the default toolchain and failed. The narrowed command now keeps the prefix, from the saved `--test-command` or, without one, from the plan's recognized Go verification command. A test command that fails without per-test results now says it exited non-zero and shows the end of its output, instead of asking for standard tests.
- **The VS Code chat shows what Requirements understood once, not twice**: when Requirements asked you to confirm its understanding, the chat showed it as a message and then the same text again as a raw block in the approval card under it. The card now leaves it to the message and keeps only the approval button; it still shows the understanding when the conversation does not (an older AutoCode).
- **No stage changes GitHub or pushes**: a Requirements stage asked to "pick an issue and start fixing" AutoCode's own repository followed the repository's rules for agents taking an issue, and added the `in progress` label to an issue and posted a comment on it before any plan existed. Publishing is the person's and AutoCode's delivery, never a stage's. Every stage's prompt now says so, and Claude Code, OpenCode and Kilo stages deny `git push` and the `gh` commands that label, comment on, edit, open, close, review or merge issues and pull requests, or create releases, labels or repositories (`autocode_publish_guard`). Reading an issue (`gh issue view`, `gh issue list`) still works, and each operator's own shell rules keep their place ahead of these denials. Codex stages already run without network.
- **A custom provider can give Requirements its own model** (#3093): a provider TOML's `[roles]` table refused a `requirements` row ("unknown provider role"), and Requirements always took the `planner` row's model and effort. `requirements` is now an optional role: its row's model, effort and `light_effort` are used when present, and Requirements inherits the `planner` row exactly as before when it is absent. Unknown roles are still refused.
- **Changing a model in a new VS Code chat no longer looks stuck**: while AutoCode checked the pick (a few seconds on OpenCode), This chat's models greyed out and put the old model back in the dropdown, so the change seemed to do nothing. The row now keeps the pick and says **Checking…**, the Models chip says it is checking or, on a started chat, reading the chat's models, and a stage list that does not answer within a minute fails with a message instead of leaving the box greyed out for good. Each row also names its model once: the dropdowns show the model and level, and beside them only where they come from (default, Stage models or this chat).
- **A chat AutoCode can no longer continue says so and offers a new chat**: a chat saved under the old stage names (or at a retired stage) showed "No action the client can take" in VS Code, because its only command explains the stop. The status view's `recovery` card now marks it stopped, titled "This chat can't continue", with the reason and a **Start a new conversation** action; its saved work stays readable. This also covers such a chat while the older AutoCode that started it is still running it, which read 'needs "resume" at RUNNING names no next_command'.
- **A new VS Code chat's model dropdowns show again**: in **This chat's models** each stage's model dropdown was squeezed to nothing beside its level, because the panel's form-wide `width: 100%` gave the whole row to the level, so only the reasoning level could be changed. The two now share the row, the model taking the space.
- **The live log names what a Claude Code search or read looked at**: with the Claude Code engine, a Read, Grep, Glob, WebFetch or Task call showed as "Read a file" or "Searched the code", because the stream translator kept only the tool's name. It now keeps the inputs that say what the call looked at (file, path, pattern, query, URL, description, each bounded) as `display_input` on the item, so the log reads "Searched tools for “context_packet”" as it does for OpenCode and Kilo. The stuck-loop check's call signatures are unchanged.
- **A running stage's cost shows while it runs, not $0+**: the cost counted only finished stages, so a chat on its first stage read "$0+ · 1.9M+ tokens" while Requirements worked, and a token plan that reports a cost of 0 per request (Kilo with MiMo) added nothing either. The status view's `cost.running_usd` is now the running stage's spend so far, its provider's prices when every request carries one, else its tokens at the dated price table. The VS Code header, stage rows and Models & usage line, and the terminal chat's meter, add it as a floor ("$0.103+"). The cap still compares finished stages only.
- **Git delivery no longer pauses on a staged index that matches what it delivers, or on AutoCode's own work after delivery** (#3092): a staged path whose single stage-0 entry has the delivered file's mode and bytes is now delivered instead of refused; any other staged work still refuses. When a later Builder attempt in the same run changes the source after delivery, AutoCode redelivers if every step is a recorded Builder capture in scope and the commits run straight on from the delivered commit, and the new delivery receipt names the one it supersedes (`superseded`); a change AutoCode did not witness still stops completion.
- **A stopped step says why, and what to do next**: a stopped chat said only "I couldn’t finish this step. The run’s details say what needs attention." even when the details named nothing to act on. The status view's chat notice (and the terminal chat, which shows the same notice) now carries AutoCode's own summary of the stop and the next action the view offers ("choose “Retry the failed step once” when you’re ready", or "continue to try this step again"). A run that cannot continue, such as one saved before the stages were renamed, says so and says to start a new task. A stop with no saved reason says that it recorded none, instead of pointing at a reason that is not there. The VS Code chat's details also show this notice and the saved reason under "Where the run is".
- **A first VS Code message no longer shows a "has no state.json" notice while its run starts**: the chat read the new run's status while its own start was still running, and a core older than the launch note (#3079), or a read before the core had made the run's folder, refused it with `--run-dir ... has no state.json` and an argparse usage line. While the chat's own start is running and has not saved the run, it now shows "Starting the run…"; a start that fails still says why when it returns. A refused command shows only the core's reason, without the `usage:` line and `autocode: error:` prefix.
- **A resume after the stage rename still finds an earlier attempt's artifacts**: a launch checks that no artifact of the same attempt exists under the stage's file slug or its old code name, but after the rename the old-name check looked for `builder-01` instead of `terra-01`, so an uncertain `terra-01.jsonl` from before the rename no longer paused the run. It now looks under the old code name again (`autocode_names.old_stage`).
- **A first message in VS Code no longer vanishes**: with no folder open in the window, Send did nothing. The chat now says to open a folder first and keeps your message in the box. When a new run stops before it is saved (exit 2 with no run), the chat now shows what the start printed instead of a refused status read ("--run-dir … has no state.json"). While a new run is still starting, the chat says what the start is doing ("Preparing the run…") instead of the notice "--status did not return a status view".
- **A greeting in a spec-first chat is answered in one pass**: a turn that is only a greeting or small talk ("hi", "thanks") and whose first Requirements answer carries a reply but no job, requirements, behaviors or acceptance tests is now taken as the conversational answer, and the run asks what you want to build. Before, that answer was rejected as an incomplete handoff and sent through a report repair, a second Requirements launch. Any turn that names a software goal, a job or an existing goal contract keeps the strict check and repair.
- **A first message in VS Code no longer vanishes**: with no folder open in the window, Send did nothing. The chat now says to open a folder first and keeps your message in the box. When a new run stops before it is saved (exit 2 with no run), the chat now shows what the start printed instead of a refused status read ("--run-dir … has no state.json").
- **Plan approval no longer gets stuck after the code changes under the plan** (#3080): when a pull, commit or edit lands in the workspace after the Plan Reviewer checked the plan, approving it used to be refused over and over ("Goal approval requires a current AutoResolver-issued plan request") while the chat kept asking for approval. AutoCode now says the plan is being checked again, re-checks it against the current code and asks you to approve the plan it checked. That re-check no longer counts against the plan-review limit, so it does not stop at "2/2 plan-review calls used".
- **A question is answered while another chat works in the same folder**: Requirements only reads the code, so it no longer waits for another run that holds the checkout. A discussion it answers itself finishes there; a change waits only before planning. When a task does have to wait, it now says so in plain words (which task is working, that nothing was changed, try again once it finishes or pauses) instead of naming `--in-place`, workers and cleanup.
- **The terminal chat says what is happening in one place**: after the first message the screen said "Starting the run", "Requirements working" twice and "Working on your request…" as if AutoCode had replied. One status row above the reply box now goes "Starting the run…", then the working stage, then "AutoCode has a question for you…", and the header no longer repeats it. Text typed while AutoCode works stays in the box: a question any text answers opens with it (no more "The prompt changed… press Up"), and Enter as a step ends says "Not sent yet" instead of "Message not confirmed".
- **Status reads stay fast while a question waits**: the terminal chat now runs its AutoCode processes with the warm source host (`AUTOCODE_SOURCE_HOST=1`, #1707), so re-checking a waiting question no longer re-hashes a large workspace on every read and times out ("Status unavailable ... timed out after 10s"). `AUTOCODE_SOURCE_HOST=0` turns it off.
- **A deep or hidden folder below a source root no longer stops a task**: discovery skips hidden directories (tool state such as `.autocode-operations`) and records a folder past the depth bound under `not_searched` instead of pausing with PAUSED_SOURCE_UNAVAILABLE and asking you to change your source roots.
- **VS Code Stage models match the folder new chats run in, and the chat says which models it keeps**: the Stage models panel ran `autocode stages` from the editor's own directory, so a project whose `.autocode/config.toml` names its engine could show and save choices for another backend than the one its new chats use. It now runs in the window's folder. A chat's model list was headed "Configured models", so a chat that kept the models it started with looked as if a Stage models change had not been saved; it is now "This chat's models" and says a change applies to new chats.
- **A model AutoCode offered after a stop is no longer refused for your saved reasoning level** (#3120): when a stage stopped on its model (for example MiMo refused by its provider's content filter) and you answered `--answer route-ROLE=MODEL` with one of the models AutoCode named, the answer was refused if your saved level was one that model does not offer (GLM 5.3 offers low, high and max, not medium). Your level now moves to the nearest one the model offers, the route assignment records why, and the stage's next launch records it as its `effort_choice`. A level you name with the answer (`MODEL@LEVEL`) is still exact.

- **A contract blocker names its Resolver response again** (#2973, #3055): only a blocker the
  Resolver marks as a wrong saved test or regression command (`user_request.correction =
  "verification_commands"`) names the command change (`--resume-paused --test-command
  --regression-command`). Before, every Completion Owner blocker named it, so a blocker about
  contradictory criteria pointed at a command change that could not settle it. The Resolver never
  supplies the commands; older reports read the mark as null.

- **Terminal chat, side panel on a wide window**: `/panel` hides the panel again at 100 or more
  columns, where it now shows by itself (#3070), and the choice holds when the window is resized.
  Before, `/panel` there did nothing.

## [0.10.2] - 2026-11-10

### Changed

- **Terminal chat, first run**: a new chat with no backend installed or signed in now opens with
  the steps to get going, one per backend (`/connect ID login` for a backend waiting for its
  sign-in, `autocode setup` to install OpenCode or Kilo), where it used to say only that the
  backend "cannot start chats yet" and to run `autocode doctor`.
- **Terminal chat, Requirements question**: when the stage's reply already asks the question in other
  words ("I couldn't access DTI-12447. Could you paste the ticket description ...?"), the chat shows
  that one message, not the reply and then the same ask again. The Requirements stage is also told
  to put the question it asks in its reply, word for word, as its question, so the chat can hide the
  copy exactly, ignoring Markdown code and emphasis marks; the word match is the fallback when a model
  rewords it anyway.

- A hard plan gets more reasoning on the same model: when the draft is large, touches a file the
  project's `sensitive-paths` names, was blocked twice by the Plan Reviewer, or Requirements found
  the request vague, the Planner and the Plan Reviewer run one level above their saved or default
  level, only at a level the model offers. The stage's `effort_choice`, `/details` and the live log
  say why.
- A question or discussion that asks for nothing to be written is answered by Requirements
  itself, from the code, and the turn ends there: nothing is planned, approved or built, so it
  costs one model call instead of a plan, a Builder and two reviews. A discussion whose answer is
  to be written into a file still goes through the full pipeline.

### Fixed

- **Heading sentence ids resolve to source span**: a Markdown heading's sentence id (`## Why`) resolves
  to the source text as-is, so citing an id the runner listed never fails the verbatim check (#3054).
- **All failing criteria named at once**: a citation rejection names every failing criterion joined
  with "; ", so one repair can fix them all (#3054).

- A recovery hold waiting to publish its request (RESOLVER_PENDING) is no longer shown as a
  question for the person when its proposal is bound to AutoCode's own recovery receipt; the
  view names why the hold's retry waits instead. A Resolver-diagnosed decision is still shown.
- One checkout under a configured source root that Git cannot read (for example a `git init`
  with no commit) no longer stops a task at Requirements as "the model or its provider failed".
  It is skipped and listed under `unreadable` in the task's pinned source inventory. A missing
  root, a discovery bound or a link out of a root still stops, now as a stop in your environment
  that names the paths.
- The review mutation scenario matches the unified pipeline (#3010): the Code Reviewer's
  mutation check of a reviewed patch's tests is exercised on a review launched as an earlier
  runtime saved it.

## [0.10.1] - 2026-11-09

### Removed

- `autocode verify` and `autocode review-pr` (with its `autocode issue review-pr` alias), with
  their documentation and tests (#3010). Every new task goes through the full pipeline, so the
  review run each command launched stopped at plan approval and neither could produce a verdict.
  A multi-repository joint check now needs the joint run's own regression proof; a command-only
  joint plan, and a saved external verification record, are refused instead of being sent to the
  removed verifier.

### Fixed

- **Deterministic quote fix**: a `source_quote` that differs from the source only by dropped markup
  (backticks, quotes, whitespace) resolves to the source span itself, no model repair needed (#2835).
- **Bounded format repair output**: a format repair gets 16k output cap instead of 64k, so a
  one-string change does not reason for 64k tokens (#2835).
- **Format repair output-limit auto-recovery**: a format repair that hits the output limit recovers
  automatically via the report repair queue instead of asking the person (#2836).
- **Mutation budget scales with changed lines**: a large wave gets more mutants per file (up to 24)
  so per-line decisions grow more slowly than the change itself (#2815).
- **Kilo probe timeout for loaded hosts**: first attempt 30s→60s, total budget 90s→120s; a
  slow-but-successful probe is not read as a broken install (#2959).
- **Verification-command correction exposes configure_resume**: the named action is
  `--resume-paused --test-command --regression-command` instead of the generic resolver response (#2973).
- **Python runtime identity resolves from task workspace**: relative Python executables are resolved
  against the workspace, not the controller cwd (#2982, fixed in #3033).

- After a design turn that went through the full pipeline (#3010), "Build it." again names the
  design documents that turn wrote, so the build checks that design first. The tests, scenario
  oracles and scripted provider now expect every new task to go through the full pipeline, and
  launch runs an earlier runtime saved at a review, bug-investigation, design or question stage
  to keep those stages covered.
- Python verification resolves relative interpreter paths and PATH entries from
  the task workspace, so an isolated project environment can supply its exact
  identity even when the controller runs from another directory.

- Public status now explains retained report repairs with typed original and current
  rejection categories and hashes, without granting any recovery action.
- Ask the Tester to supply an omitted changed-line decision before running clean
  verification commands for its incomplete report. Complete and repaired reports
  retain fresh verification, exact evidence binding and completion checks.

- Saved validation-only tasks misrouted to Builder can return to scope review
  through the normal resume action, without asking a person to raise the
  no-progress limit or changing retained counters, evidence or approved scope.

- Python clients refuse malformed optional milestone criterion references in
  approval projections, preserving valid and legacy plans (#3026).
- The independent conformance client refuses malformed named-action quoting and missing
  run/workspace paths as contract gaps before execution, preserving exact path binding (#2969).
- VS Code refuses approval projections with malformed milestone or end-to-end
  flow fields while retaining valid and legacy plans (#2970).
- A failed verification replay stops before later checks and acceptance observations,
  retaining the failure and listing the work not run. A passing replay still
  requires every check and every acceptance gate.

- The agent-step review regression now exercises Requirements and exact plan
  approval, and checks current findings evidence while preserving the reviewed
  product files, matching the unified pipeline.
- Validation-only tasks with unresolved changed-line evidence return for scope
  review before Builder repair, preserving their read-only assignment and all
  outstanding evidence and milestone obligations.
- Clean verification-command timeouts remain failed checks instead of becoming
  an ownership pause that requires discarding the Tester's report. Missing or
  uncertain cleanup still blocks execution; timeouts never authorize proof reuse.
- Public verification status now distinguishes a returned command's timeout or
  error from missing cleanup evidence, without exposing report/output text or
  granting recovery authority.

## [0.10.0] - 2026-11-09

### Added

- **Session cost cap** (`/cap N`): sets a dollar threshold. When the live cost counter reaches it,
  the TUI shows a "Cost cap reached" warning and pauses the run. `/cap 0` removes the cap (#3007).
- **Live cost counter** on the status line during active work: `chat $4.50 · ctrl-c pause after this
  step`, updating on every status poll alongside the spinner (#3003).
- **`/spend` now shows waste, cost per job, turns per stage, and execution time**: failed-attempt
  cost, report-repair cost, per-job breakdown with attempt counts, and wall-clock duration per
  stage category (#3001).

- Public tool accounting adds bounded counts of literal conventional instruction filename mentions
  in search arguments, with explicit nonmention and unknown coverage; the counts do not infer intent or waste.

- Public usage accounting reports bounded native tool counts, outcomes and exact-argument
  repeats, with coverage limits and versioned refresh of saved observations.

- The terminal chat shows each working agent's newest thought as one live line under the
  conversation while its stage runs (`Planner · thinking`). When the stage ends, the section folds
  into one line of history saying how many thoughts there were; `/live NAME` unfolds them. Ordinary
  progress and the agent's messages are shown as before (#2699).

- Terminal chat: a Spend section in the side panel and a `/spend` command show where a run's model
  spend went and what it bought. Each job's cost and share of the run, costliest first; the token
  split into new input, cache writes, cache reads and output, with how much input came from the
  cache; what was spent again (failed attempts, jobs that ran more than once, report repairs); and
  the Builder's spend, a stand-in for one model building the change alone, beside what the planning
  and checking stages produced: criteria accepted, tests that fail before and pass after, checks
  rerun clean, broken lines caught, blocking findings and problems handled. The figures come from
  a new `run_metrics` field of the status view, built from its existing cost, usage and evidence.
  In a live bug fix on Claude models the Builder was 11% of $1.25 and the three reviews 76%.

- Terminal chat: a Stages section in the side panel lists each stage's state, time,
  cost, attempt, model, reasoning level and tokens; a stage on a later attempt takes
  the status row with the reason the previous attempt failed; the header shows the
  run's cost and tokens, and a session total over the open chats.
- Terminal chat: messages draw fenced code blocks as code, `code` and **bold** without
  their marks, and `/diff N` colors its patch; the live agent log reads a provider's
  repeated progress notes as one line of their newest values; the side panel folds
  the spend and cap into Stages, shows Verification once the run has finished, and
  wraps a long requirement or task to a second row.
- Terminal chat: when a run recovers by itself, the chat says so as it happens: a
  `Recovery ·` notice names the stage, what went wrong (an answer rejected, a report
  rewritten, the Builder sent back for untested lines, a stage stuck) and what AutoCode
  did, including what the Investigator found and the Resolver's reason. The side panel's
  "What went wrong" section lists the newest, and `/why` lists them all and says when and
  why AutoCode calls the Investigator and the Resolver. The status view carries them as
  `recoveries`.

### Changed

- **Unified pipeline**: all tasks now go through the full pipeline (Requirements → Planner → Builder →
  Tester → Completion). The `review`, `design`, `discuss`, and `bugfix` workflow shortcuts are removed.
  The workflow kind is retained for labeling and reporting only (#3009).
- **`/spend` cost accounting** now always counts provider-reported request-level costs, even when
  the model is missing from the price table. Missing model prices for `anthropic/claude-fable-5-1`
  and `openai/gpt-6.1-sol` are added (#2998, #2999).

- `autocode setup` asks which hub to install when neither OpenCode nor Kilo is installed:
  OpenCode, Kilo or neither, by number or name (Enter takes OpenCode, as before). It used to
  offer only OpenCode, so a Kilo user had to decline and install Kilo by hand.
  Invalid numeric choices, including superscript digits and oversized entries, install nothing
  and return to setup instead of crashing.
  After the install, Enter signs in to the hub just installed (it used to skip it), and when
  another connected backend still comes first for new runs, setup says why and names
  `--provider kilocode` or `default_provider` to run on Kilo instead.
  The OpenCode and Kilo sign-in offers now read "Connect an account in Kilo now (ChatGPT, Z.ai,
  an API key or Kilo Gateway)?", since the hub's own picker connects any of those, not only the
  Kilo Gateway.

- A plan whose criteria write the request's dollar amounts in the code's cents is no longer refused
  as having changed them, when the request itself spells one amount that way, such as
  "$50.00 (shipping_fee(5000))" (#2780). Without that pairing, $50 must still appear as 50. The
  refusal now also says to state each number as the request writes it.
- The Builder is told to keep a superseded test under its own name and change only its contradicting
  assertions (#2748 follow-up). A live GLM run renamed the old test to the criterion's new test name,
  which the Completion Reviewer sent back as a removed test.
- A bug fix whose plan forgot to list an existing test it changes in place no longer stops (#2748
  follow-up). This is common when one assertion in a larger test expects the bug. When the
  original-test gate refuses the change for exactly that reason, AutoCode adds the test to the plan's
  `supersedes` and sends the plan back for review and approval, once per test. The Planner's note now
  covers a single contradicting assertion and uses an example unrelated to any catalog scenario. A new
  catalog scenario, `bugfix-superseded-assertion`, covers this case.
- When the Builder's stronger route is one AutoCode chose itself (not a `--builder-strong-model`
  you named) and its account cannot use it, for example after an expired login, the run no longer
  stops on a login question. AutoCode moves the Builder and its checkers back to their earlier
  routes and ends the milestone's retries. The run's report then says which model failed its access
  check and gives the probe evidence. A route you named still pauses for its login as before.
  Moving the Builder between its own routes before and after escalating no longer makes a held
  Resolver repair look out of date.
- A bug fix no longer stops when an existing test asserts the bug itself (#2748). The plan names
  that test in its criterion's `supersedes`, and the approval screen shows it as "Replaces existing
  test". The original-test gate then accepts a failure of the listed tests only, and only when the
  runner reports every test's result. Every other existing test must still pass unchanged. A failed
  original gate names its failing tests, and its pause is reported as AutoCode's, not as a model
  or provider failure.
- A reasoning level saved in your stage choices (`autocode stages`) is now a ceiling for the three
  review stages. On a small, clear task the Plan Reviewer, the Tester and the Completion Reviewer
  run one level below it, if their model offers that level. GLM 5.3 offers low, high and max, so
  a GLM review stays at high. A review that runs again for the same task uses your level. A level
  typed as a flag is still exact, and every other stage still runs at your level. The live log
  says when a review runs lower, and `/details` shows the level each attempt actually ran at.
  In a live two-line fix, the Plan Reviewer had spent 10 of the task's 28 minutes in one pass at
  high.

- Claude Code stages use the 5-minute prompt cache (`FORCE_PROMPT_CACHING_5M=1`) instead of the
  1-hour default, whose cache writes cost 2x the input price against 1.25x. Each stage is a fresh
  session that finishes in minutes; on two measured runs this cuts 26% and 29% of model cost. The
  launch policy changes, so a saved Claude run pauses once with `PAUSED_TRANSPORT_CHANGED`.
- Smaller stage prompts on every backend: the Builder no longer gets the Plan Reviewer's milestone
  assignment, advancement and replan rules, and the Validator and Completion Reviewer handoffs
  reference a changed line's repeated reason text and the duplicated changed-code receipts by
  JSON pointer instead of copying them. Gap ids, hashes, decisions and evidence are unchanged.
- Compact Investigator handoff (#2136): the Investigator prompt's "CURRENT HANDOFF
  DATA" JSON now renders with compact separators instead of `indent=2`, a
  formatting-only reduction (5,336 bytes on the audit's recorded handoff) that
  trims the prefix every stuck-stage investigation re-sends. The handoff content
  is byte-for-byte the same object; only whitespace changes.
- The attempt-specific schema property renders last in provider prompt copies (#2136): a
  schema read back from a run's state file is alphabetized by the JSON writer, so
  `changed_code_exceptions` — whose per-attempt gap enum changes across attempts — sat at
  the front of the prompt prefix and pushed every static property deeper. Providers now
  render it last on their own prompt copy; saved `*.schema.json` files and the bound
  schema are unchanged.
- Builder prompts cache better across attempts (#2136): the attempt-specific test-style
  excerpt (the "EXISTING TEST STYLE" section with excerpts of the project's own tests) now
  renders after the static Builder notes (test-case house rules, acceptance-test rules, bug
  builder notes, "BUILD OUTPUT") instead of before them, so every request in a run shares
  one static prefix that provider caching can reuse. The excerpt still lands before the
  handoff data and never after the output schema.
- Smaller per-request prefixes on small fixes (#2136): the per-run citation lists (source
  trace, brief literals) no longer sit ahead of the ~11.8KB static policy block in planning
  and discovery prompts. They now render right after it — after "REGRESSION REFERENCE:" in
  planning prompts and after "MILESTONE HANDOFF POLICY v1" in discovery prompts, before the
  transport block — so the policy bytes are identical across every request in a run and
  provider prefix caching can reuse them. Prompt bytes are otherwise unchanged (pure
  relocation; fixture byte counts identical).
- The terminal chat's header speaks plainly (#2559): the status row reads "Reading run status (status read
  3s ago, run state at 05:00:00 UTC)" instead of "viewer read …; core sample …", the F8 badge counts
  "new" and "unchecked" alerts, and a terminal too small for the chat says, wrapped to fit, how many
  columns and rows it needs.
- The plan approval stop leads with the decision in plain words (#2535): what the plan will do, what it may
  change, each criterion and how it is checked, what passing proves and the limits, then one line naming
  `--details` (in the terminal chat, `/details`) for the full brief with its contract diff, file hashes and
  request tokens, then the approve and change commands. `--show-goal`, `--json` and the status view are
  unchanged, and approval still binds to the token of the plan shown.
- After a joint regression finds that coordinated repository fixes disagree, the corrected plans no
  longer ask for a second approval when they keep the contract the person approved (acceptance
  criteria, constraints, permission boundaries, scope exclusions and Git delivery): the coordinator
  carries the existing approval as its named `carry_approval` step and records it, and the terminal
  chat says so. A revision that changes any of those, or adds a repository, is shown for approval again.

### Fixed

- **TUI UX fixes** (16 items from the 2026-11-07/08 hands-on reviews):
  - Empty reply at the plan gate no longer exits the chat with code 2; it says "Nothing sent" and re-asks (#2962).
  - Short stray replies (≤3 chars) at the completion gate ask confirmation before starting a new task (#2962).
  - Recovery schema rejections are summarized as person-readable text instead of raw `$:` clauses (#2962).
  - Status suffix shortened: "read 7s ago" instead of "status read 7s ago, run state at HH:MM:SS UTC" (#2964).
  - Tab bar scrolls to keep the active tab visible at narrow widths (#2964).
  - Composer placeholder agrees with the status when the run is waiting (#2964).
  - Repeated refused commands coalesce into one block (#2964).
  - `/help` includes a tab-mark legend (● working · ! needs you · ✓ done) (#2964).
  - Footer says "↑↓ chooses" while the `/` menu is open, not "↑↓ history" (#2964).
  - `/tab` wording clarified: "Usage: /tab N" instead of "There is no tab" (#2964).
  - "New chats:" subtitle leaves when a run is active (#2964).
  - Ctrl-T opens a new tab during active runs (#2971).
  - Footer cost meter labeled "chat $X" even with one chat open (#2975).
  - Composer wraps at spaces, not mid-word (#2975).
  - Transcript body caps at 120 columns for a comfortable reading measure (#2975).
  - Same-brief tabs are disambiguated with the run's short ID (#2975).
- **Security**: displayed "Next commands" mask live control tokens with `-` instead of printing the
  credential, which was being captured in terminal logs and relayed to issues by the channel bridge (#2989).
- **RESOLVER_PENDING decisions** are now surfaced in the status view with their options, so a client
  can name an answerable action instead of looping silently (#2994).

- A command AutoCode shows a person no longer carries the live AutoResolver token value. The
  answer, recovery and reply commands name `--resolver-token -`, which reads the request the
  named run already holds, so a terminal, a log or a relayed channel message cannot leak it and
  the command stays runnable exactly as printed (#2958).
- Request-level cost subtotals stay marked incomplete when any request price or request
  coverage is missing, even when aggregate token counts are complete (#3000).
- Run metrics exclude unrun mutation candidates from the number of mutants tried,
  so an exhausted mutation budget does not inflate the reported testing work.

- Kilo policy and model-catalog setup checks retry one timeout within a shared
  90-second budget, retain attempt evidence, and distinguish setup exhaustion from
  an invalid model, failed command or missing executable (#2959).
- Corrected verification commands at an idle paused Tester checkpoint can retire an
  obsolete report repair that has not launched. The rejected report, counters and usage
  stay archived, the approved plan stays exact, and fresh proof and testing remain required.
- Changed-line mutation checks prefer independently observed regression tests, retaining suite
  preservation and the fresh unmutated check while avoiding unrelated suite work for each mutant.
- Capture emits its receipt attestation before and after a large display, retaining authentication
  when a native tool keeps only the beginning or end of a combined response; full output stays intact.
- Ready check batches keep large receipt bodies in their files and emit only capture attestations
  and check references, reducing tool-response size without losing full test output or receipt checks.
- Linux supervision identifies Kilo's wrapper by its kernel executable path, so Node 24's
  `MainThread` name no longer turns a silent model wait into tool activity (#2968).

- Active process supervision no longer repeatedly probes descendants already
  observed to have exited. Their receipts remain retained, while active workers,
  ownership leases and cleanup still receive fresh identity checks.
- A review round already granted by the Investigator survives same-turn replanning,
  retaining spent calls instead of falling back to a smaller limit and investigating again.
  Explicit limit provenance and configured allowances for future turns remain unchanged.

- Python runtime modules with test-like filenames keep their original product role in
  regression proofs and changed-code checks. Literal original packaging and imports bind
  that role; ambiguous changed files refuse proof. Saved oracle corrections retain genuine
  original test bytes and commands, preserve history, and require fresh proof.
  Original assertion-only unittest oracles remain protected, while non-code directory
  summaries cannot grant proof authority; earlier role-policy proofs require refresh.
  Original internal test links retain their declared oracle endpoints without promoting
  runtime-owned, ambiguous or candidate-selected product bytes into test overlays.

- Malformed report-edit schema regression coverage now verifies refusal through
  the planning provenance boundary, including invalid JSON and missing structure.

- A fresh correction to an approved small plan can receive one bounded extra review round
  from a proven built-in allowance. The runner retains review charges and historical failures,
  accepts a correctly bound report repair, and still requires independent review and fresh
  approval. Configured and legacy allowances without provenance remain protected.

- An accepted bounded edit repair of a planning report retains its original execution witness.
  Its derived schema must still match the original validation schema, source report hash and stage;
  changed report bytes or provenance remain refused.

- Saved runs that exhausted unchanged validation rounds before an upgrade now settle
  through ordinary continuation with a recorded failed outcome, preserving findings
  and usage instead of asking the person to manage validation machinery.
- Terminal chat retries a failed fresh status read once before ending the interaction. It keeps
  the existing read deadlines and requires a fresh view before approving a plan or sending a reply.
- Corrective feedback is available at a clean requested pause, including after review. It keeps
  the run paused, preserves work and receipts, and requires a refreshed plan and exact approval;
  active or uncertain work, interrupted operational holds and terminal stops remain protected.

- Unchanged validation rounds that exhaust their progress limit record an automatic failed outcome
  with the open findings and evidence, instead of asking a person to manage validation or close a
  finding. The run retains its work and cannot resume or claim successful completion.

- Named unittest proof remains incomplete when a parallel module times out or fails before reporting
  any results, preserving the test identities and counts that were actually observed.
- A regression proof whose original project suite times out records unverified evidence and retains
  that baseline receipt without starting candidate checks. Completed failing baseline tests still run
  the comparison, and a later diagnosed retry can refresh the baseline through the existing path.
- A requested stage pause preserves a queued Builder failure classification, so ordinary resume
  runs the pending Investigator without inventing a failed attempt or requiring a retry grant.
- Fresh Linux Requirements launches check their selected kernel-shell tools before paid access probes.
  Actual launch still rediscovers the toolchain and performs every native policy and startup check.
- Requirements instructions call for acceptance examples on both sides of a requested transition, preserving
  the stated domain and general rule; independent planning and verification checks still apply.
- Final Reviewer recovery includes the current plan once while preserving distinct historical plans
  and the complete review history.

- After a stopped Builder times out, the recovery review can inspect its retained partial work before
  starting the regression proof. The deferral is bound to that source, task and archived attempt;
  independent testing and completion still require the ordinary fresh evidence.
- The run-state typing check no longer mistakes an OpenCode tool-event payload for untyped
  AutoCode run state.
- Scenario CI validates the Ubuntu runner's installed Java 17 runtime and compiler, avoiding repeated
  release-download HTTP 504 failures before the tests can start.

- A fresh Requirements call replaces its own redundant model-access ping for the exact same
  connection, model and reasoning level. Other routes keep their probes; billing, stop and budget
  checks still run, and only the real call can earn successful access evidence.
- Plans and Builder instructions assign independent fail-first proof to the runner and avoid requiring
  a duplicate Builder capture solely to establish it. Project instructions, explicit test-first requests
  and approved check sequences still apply.
  Eligible Builder checks can run in one batch, with a fresh authenticated receipt for every command
  and phase; independent testing and completion checks remain required.
- Once `autocode doctor` finds the engine a new run uses ready, a backend that run does not need is
  shown with `–` and "not needed for a new run here" instead of a red `✖` above "ready for a first
  task". `--json` is unchanged.

- Planner revision rejections now identify the failed reference check in recovery history,
  without exposing rejected values or changing admission and plan-approval checks.
- `autocode setup` no longer reports "Installed OpenCode" and then lists it as not installed when npm
  puts it in a global bin folder outside PATH: it names the folder and the `export PATH=…` line instead.
  Without npm it no longer offers an install it cannot make, and says how to get Node.js on this
  platform. On Linux without bubblewrap, `autocode doctor`'s containment fix now starts with the
  package to install.

- The terminal chat now names the engine a new chat will actually run on. With OpenCode missing and
  Claude Code signed in, `autocode setup` and `doctor` said Claude Code while the chat's banner said
  OpenCode, warned that it could not start, and `/connect` marked OpenCode for new chats.
  `autocode connections list --new-runs --json` checks the backend a new run takes and marks it
  `default`; the plain listing names that action as `new_runs_next_command`, and the chat takes it.

- A new run's first moment no longer reads `Next: Planner` in the chat's log ahead of Requirements. The
  run's first save holds the default next stage until it chooses its first one; the status view now says
  `Starting the run` and names no stage until then.
- The Requirements summary keeps each listed row on one line. An acceptance example that quotes a line
  break (a name file `'  Ana \n'`) shows it as `\n` instead of splitting the item across screen lines,
  and a break inside a behavior or constraint becomes a space.
- The full-screen terminal chat no longer hangs at `Starting the run…` on a first task that runs on Claude
  Code. The chat ran AutoCode in a background process group with the terminal as its input, and Claude
  Code's own login check (`claude auth status`) touched it, so the kernel stopped the whole run and
  Ctrl-C could not reach it. The run and the chat's status reads now take their input from `/dev/null`.

- The first Planner can use complete source text and stable facts from authenticated
  Requirements observations instead of reading or probing them again solely to plan.
  Missing or stale facts and independent verification still require fresh inspection;
  discovery no longer asks a tiny repository for a fixed number of source-file reads.
- Saying "hi" in a folder outside Git no longer gets a paragraph about folders: the chat says where
  the work happens only once a plan is approved, the first point AutoCode writes files, and in one
  sentence that names your folder rather than the private project's path. A report AutoCode rejected
  for its format and then rewrote is no longer announced in the conversation; the side panel and
  `/why` still list it. The full-screen chat's header names your folder, not the private project's id.

- `autocode replay --export` or `--into` on a run with native capture receipts again refuses with exit
  code 3 when a later attempt's retained events are malformed, instead of crashing with a traceback while
  building the refusal's `native_capture_dependencies` diagnostics. The refusal is then returned without
  that field (#2888).

- A thought or message longer than the status view's 400-character bound no longer appears in the chat
  behind `[earlier text omitted]`, which read as part of the thought on nearly every thought. A finished
  entry now keeps its first words and ends with `…` where it was cut; one still streaming keeps its
  newest words behind a leading `…` and ends with `[partial]`, as before (`chat.log`, `/live` and the
  live thinking line).
- In a full-screen chat started with a brief, `/live`, `/log`, `/plan`, `/panel` and `/pause` no longer
  answer "is not available right now" for the whole first stage (#2879). The first step ran inside the
  chat's start, and the screen was handed the run's commands only after it returned, so they worked
  from the first question on. The handover now happens before the first step is launched.
- A chat started in a folder that is not a Git repository no longer creates a visible project before
  anything is built. It used to create `autocode-projects/<first words>-<id>` at the first message, so a
  "hi" left a project named `hi-…` behind. The work now starts in a private project in the folder's own
  `.autocode/projects/`; when a build or bug fix completes, AutoCode delivers it to a named project folder
  there (a Git repository on `main`, named from the approved plan) and says where in the chat. A later
  turn of the chat updates that folder when it has no changes of its own. Older `autocode-projects/`
  projects keep working.
- A report-only repair that omits only its offered JSON patch wrapper can reuse the exact source-bound
  edits, while retaining the raw response and all existing report, evidence and approval checks.
- At a question with options, the terminal chat no longer sends a reply such as `Option 1, because …`
  to Requirements as feedback without a word, which reopened the question and ran intake again when
  the person meant option 1 (#2592). A reply that names an option and says more is now put back to the
  person: the chat says which option it names and that the whole reply would otherwise be feedback,
  and takes the number to answer with that option or Enter to send the reply as typed. A number, an
  exact label and ordinary feedback are taken as before; nothing is inferred from the sentence.
- Prepared verification batches avoid copying the capture executable path inside the encoded plan,
  preventing a path typo from stopping checks before execution while preserving fresh receipts and gates.
- A retried bug investigation no longer copies the whole repository again. Each attempt took a fresh
  complete copy of the workspace, so four attempts on a 544 MB checkout held four copies (#2606). A retry
  of the same run now reuses its own copy when nothing was written into it and its bytes still match the
  workspace; a copy another run made, one an attempt wrote into, or one the workspace has moved on from
  still gets a fresh copy. When an Investigator stops on its stage deadline, the reason now says how
  long the copy took and its size (`32.4 s of that copied the workspace for its investigation (20,513
  files, 544 MB)`), so a slow copy is not read as a slow model.
- Changed lines still without a test after two Builder rounds now go to the Investigator, as intended,
  when the Tester's report had to be repaired first. A repaired report was applied while its repair was
  still recorded as pending, so the run took that repair for an unrelated one and paused for operator
  action instead of starting the Investigator (#2815).
- Fewer changed lines need a reason written by hand. The mutation check had nothing to change on an
  import, an `except` clause, a `raise`, the head of a `with`, an augmented assignment, a keyword
  argument or dictionary entry on a line of its own, or a later statement of an `if` body, so a live
  run left about 60 such lines for its Tester to excuse and stopped when it did not. Each now has a
  mutant of its own, except where breaking it would stop the module loading, and a line holding only
  `try:` or `pass`, which does nothing, is no longer counted (#2815).
- Prepared verification batches avoid nested shell quoting that could fail before any check ran,
  while preserving individual fresh receipts and verification gates.
- Testers can run plain approved verification commands as one prepared batch, preserving their order,
  separate fresh capture receipts and existing verification gates. Unsupported shell commands keep
  individual execution. Contained Testers keep receipts in their current writable scratch directory.
- Saved-run replay refuses referenced unsupported native capture dependencies at export,
  before creating an unusable recording or starting a replay. Original completion
  and evidence are preserved; old receipts do not gain fresh verification authority.
- A computed value that the module's own import uses is no longer replaced with `None` by the
  mutation check. That mutant stopped the module loading, so no test ran and the line stayed open
  with an unrun mutant; the scripted review-then-fix run stopped at the changed-line gate. Such a
  line now counts as having no mutation site. The local two-service scenario's tests now check the
  `Content-Length` header, and its scripted Tester judges the two client-side calls no test can
  observe as equivalent mutants.
- A failing master no longer expands every pull request to the full repository
  suite. PRs keep pinned change and consumer selection, all selected checks remain
  required, and master and manual runs keep complete coverage.
- Accepted Requirements report repairs retain the original observations for the first Planner
  without repeating the Requirements probes.
- The first Planner can reuse small, successful Requirements observations from the same unchanged
  source. Requirements, independent reviews, plan approval and verification checks remain required.
- A new chat in a project reuses the tool checks an earlier chat there passed within the hour, and a chat
  picked up from another terminal window reuses its run's checks: the variables a terminal sets for its
  own session no longer count as a different environment. A new login or a changed tool setting still
  runs the checks again. Before each stage the candidate is compared with the run's base once, not twice.
- A new Kilo task reaches the model sooner. The login, model-list and model-detail checks at the
  start of a task ran one after another, the login check ran twice and the reasoning-level check read a
  second model listing: six Kilo starts, about 12 s on 2026-11-07. They now run together and once each.
  Before every stage, Kilo's config and the usual agent's permissions are read together instead of in
  turn; both are still read fresh for each launch, and another default agent never gets the usual
  agent's grants.
- A chat started in a folder outside Git now shows the run's reply and question. AutoCode runs that
  task in a new project under `autocode-projects/`, and the chat refused the status of the moved run, so
  it said "AutoCode did not start the run" and printed the raw resume command with its resolver token
  (#2838).
- A run no longer stops to ask you how to route a fix when the approved plan's test command cannot find
  a test it names. A Tester's report cannot change that result, so the run paused and the Investigator
  asked whether the Builder or the Resolver should take it. AutoCode now returns the task to the Builder
  to define each named test where the command names it, at most twice for a command (#2815).
- A run no longer ends on a failure it already fixed. When a repair made the regression proof pass
  and the Tester then sent the Builder back for changed lines without evidence, that round was counted
  as a retry of the fixed failure; with the one retry spent, a live run ended "kept failing for the same
  reason". The changed-line repair now runs under its own two-round bound (#2815).
- A Builder sent back to settle changed lines gets those lines' evidence, not the whole proof's.
  Each tested or excepted line, and each open line nothing observed (no mutant ran or none could),
  is listed by number under its file; an open line with a mutant outcome keeps its full row. Live
  returned Builders' handoffs fell from 257 KB to 79 KB and from 179 KB to 75 KB; at 257 KB the
  provider compacted the conversation and the run paused for a person (#2815).
- When AutoCode gives a timed-out job such as the Investigator a longer deadline, only that job's
  retry gets it. The rest of the run keeps the stage time limit you set, instead of every later
  stage inheriting the longer one (#2823).
- A second Investigator in the same step no longer stops the run with "Permission denied" when it
  tests a counterexample. Each probe now gets a folder of its own instead of reusing the first
  probe's folder, whose edited file can be read-only.
- Large completed review reports can use exact text edits for syntax errors or a JSON fence, within
  the existing 512 KiB artifact ceiling. Repairs preserve the source hash, unchanged report text,
  the 32-edit/4096-byte correction limits, and every ordinary evidence and approval check.
- Small bug fixes retain source-bound planning observations and reviewed draft corrections, reuse
  authenticated baseline and protected-test comparisons, and retry a missing Tester report before
  Completion Review. Tuple-assignment mutations cover computed week keys, and saved-run replay
  rebinds mutation evidence from current proof identities, including compacted proof artifacts.
- A run that reaches a limit you set (active time, cost, iterations, milestone time, unchanged
  batches) now offers what continues it. The terminal chat asks "1. Raise the total active time and
  continue / 2. Leave the run paused" instead of a reply box, explains that a written reply can't lift
  a limit, and says the run reached its limit rather than "AutoCode hit a problem of its own". The
  status view's `needs_you` no longer names `--resolver-response provide_information`, and a number
  with no real ceiling reads "N or more" (#2607).
- Fewer changed lines need a written reason. The mutation check now also breaks a line whose only
  behavior is a call made for its effect (the call is dropped), a computed value it binds (the value
  becomes `None`) or a loop (it runs over nothing), when no other operator reaches that line. On a live
  build with no coverage tool, the first proof left 86 of 229 changed lines for the Tester to excuse
  by hand instead of 146 of 208, and tested 143 lines instead of 62 (#2815).
- The Investigator now sees runs that used to stall out of its reach. A stage that stops twice on
  unchanged source without a valid report (a Tester re-issued by the Completion Reviewer after each
  idle timeout) pauses as a repeated failure instead of looping. The same stuck problem on changed
  source is investigated again, and a plan with more milestones than the per-run budget gets one
  investigation per milestone. A report repair that cannot launch (too large, or no usable report)
  starts a fresh attempt of its stage by itself instead of asking a person to resume; three on
  unchanged source go to the Investigator. When the automatic timeout recoveries run out
  (`PAUSED_TIMEOUT_RECOVERY`), the Investigator diagnoses the stop and may grant one more recovery,
  instead of the run asking a person to `--grant-recovery`. If the Investigator itself
  runs out of time, the stuck stage's own pause comes back instead of a question about retrying the
  Investigator.
- A review handoff for a large wave no longer overflows the Tester's context. When a proof's mutant
  lists, per-criterion survivors, evidence inputs or per-line obligations are over 64 KiB, each moves
  whole into the hash-pinned context artifact, and so does a receipt list that is still over 64 KiB
  after the receipt bound. The handoff keeps counts, outcomes, every timed-out or supervision-failed
  receipt, each file's tested lines, and every other changed line's handle, line, status and
  mutation outcomes. Only a gap carries a handle, so the Tester cannot decide a tested line. A live two-Builder
  wave's Tester handoff went from 3.63 MB (1.99 MB after the receipt bound) to 0.25 MB (#2806).
- Complete review-repair reports now reach the ordinary compatibility checks, preserving exact approved criterion text while still rejecting changed text, malformed patches and invalid evidence.

- A report repair can remove one extra array item with a small source-bound edit instead of rewriting the entire array. Mixed edits keep their original indices; ordinary evidence and contract checks still apply.

- Tester and completion-review JSON repairs can use exact-source-bound edits, preserving unrelated captured commands; lossless inline history avoids duplicating large reports in later repair handoffs.
  Scripted scenario reviewers use the offered repair envelope too, retaining their full-report
  corrections without mixing them with an empty transport placeholder.
- A spec-first wave built one milestone at a time is proved against each milestone's own tests. The
  regression proof of the first member used to run the tests already written for the others, which cannot
  pass until they are built, and refused it. Those files are now left out until their milestone is due;
  the final completion proof still runs every test.
- A GLM request that Z.ai refuses with "Prompt exceeds max length" is now a context-window stop
  (`PAUSED_CONTEXT_WINDOW`), not an uncertain provider stop the Resolver holds for a person.

- A report-only Investigator repair restores its recorded temporary model route after a pause,
  instead of falling back to the default review model. Conflicting route metadata refuses launch.
- Review handoffs name the current enclosing proof as the accepted citation for changed-code mutation and coverage observations. Follow-up tasks refer to it symbolically, preventing avoidable raw-log and stale-proof citation repairs.

- Loading the terminal UI no longer requires the POSIX-only descriptor helper; input reads use it
  only when available, keeping nonblocking mouse handling on supported terminals.
- Report repair tolerates bounded JSON formatting overhead while retaining the complete
  saved artifact and the existing compact-content and final-handoff limits.
- Investigator report repairs avoid duplicating the preceding Tester diagnosis, retain the exact
  classification citation allowlist, and can continue a retained repair after a corrected renderer
  resolves a prelaunch prompt-size refusal. Saved evidence and size limits remain unchanged.

- An Investigator report repair survives run-wide time, cost, iteration and transport boundaries.
  Existing stranded classifications can continue their pinned repair without replaying the
  investigation, resetting its allowances or changing the approved plan.

- The supervision cadence regression simulates its quiet interval and excludes shutdown samples, avoiding a timing-dependent failure on healthy keepers.

- Report-only Kilo repairs now state that all tools are disabled and must use the supplied evidence, avoiding instructions to wait for unavailable tools.

- Changed-code repair no longer repeats a narrowed batch assignment when the Tester rejects
  a gap owned by another batch member. The Completion Reviewer first reassigns the correction
  within the approved plan; the recorded scope review grants no write permission or completion
  authority and consumes no Builder repair round.
- The pause-code inventory references the shared paused-phase constant, preserving the single
  definition enforced by the run-status architecture check.
- The terminal progress regression now distinguishes the working stage's latest thought in its
  status line from the message-only recent updates panel, matching the existing interface.
- Recovery CLI regressions now check automatic stopping after pinned-Builder exhaustion, including
  no further launches on resume, and distinguish report-only repair attempts from task retries.
- A spec-first wave stays parallel when writing its tests needed recovery. A repair of the Tester's report,
  or the Investigator looking at why it stopped, no longer counts as an attempt at the milestone, so the
  Orchestrator still gives each wave member its own Builder.
- A malformed report-only repair no longer hides the original validation error from the next repair.
  Both diagnostics remain available with the pinned reports, while evidence checks and retry limits
  stay in force.
- A first project whose only code is a pytest `conftest.py` (beside a README and an empty package) is
  proved like any other first project. The base collects no tests, so there is no existing behavior to
  preserve; the proof used to report preservation unproven and ask a person how to proceed.
- Report repair retains the exact integrated milestone batch and its acceptance criteria, so a
  malformed combined report cannot silently become a review of only one Builder's work (#2788).
- Tester handoffs keep full raw proof receipts in an immutable context artifact while bounding the
  inline receipt details; proof outcomes and evidence checks remain unchanged (#2789).
- Applicable Investigator guidance survives a requested boundary pause and is checked against the
  task and source when execution resumes. Stale guidance still fails closed (#2790).
- Tester report repair identifies the current enclosing proof for changed-code evidence citations,
  while retaining failed checks and rejected coverage gaps (#2791).
- Combined milestone validation now explicitly covers every integrated member even when model-authored
  recovery notes describe separate serial reviews. Concrete checks and permission constraints remain
  in force; missing member evidence still blocks acceptance (#2793).
- A monorepo whose package folders have no `__init__.py` (`packages/`, `apps/`, `services/`, `libs/`)
  is tested package by package, each from its own folder, instead of a root discovery that found no
  tests and stopped the run to ask a person.
- A spec-first run now builds a parallel wave in parallel. Before the Orchestrator dispatches a wave,
  the Tester writes its acceptance tests. That time counted as an attempt at the current milestone,
  so every wave went to one Builder. That Builder then built the first milestone against the other
  milestones' tests, which cannot pass yet. The time still counts toward the milestone's budget.
- A parallel Builder now starts with its wave's acceptance tests counted as written, and keeps them
  fixed. Before, each worker would have sent itself back to the Tester to write them again, and
  integration would then have refused the batch for the changed test files.
- A Tester that runs `capture` through `2>&1 | grep '"exit_code"'` keeps its receipt: capture's short
  attestation line now leads with `exit_code`. When a filter drops every line, the rejection names it.
- The terminal chat tells a stalled stage from a busy one. While a supervised stage works, the status
  row says when it last wrote anything (`last output 12s ago`) and, after two minutes of silence, warns
  `no output for 4m05s`; the status view carries it as `chat.last_output_at`. A stage on a later attempt
  also says how many more failures the core allows before it stops (`2 tries left`, `last try`;
  `progress.retry`), and a Builder send-back for untested lines names its round out of the two the
  gate allows. The footer and the Stages section add how long the run's stages have worked in all
  (`worked 42m05s`).

- The terminal chat's "latest updates" lines under a working stage no longer show "Response stream
  activity received; text unavailable." That receipt only proves the model is streaming, and it stays
  in the live log (`/live`). In a live run it was the only update shown for most of the Tester's and
  the Completion Reviewer's turns.
- The stage meter in the terminal chat now shows the reasoning level a stage actually ran at. A
  review lowered one level on a small, clear task (#2747) was shown at its saved level, so a live
  Plan Reviewer that ran at medium read "mimo-v2.6-pro high", while `/details` said medium.
- A repair the Resolver planned no longer stops as a stale handoff when you resume the run from
  another AutoCode checkout. Moving checkouts moves the bundled provider config, so its path changed
  in the run's settings even though its contents did not. The held repair now still applies when
  the run's own settings history proves the config is byte-identical and nothing else changed.
- Resuming a run from another AutoCode checkout no longer stops it. The bundled Kilo config moves
  with the checkout, so its path changed while its bytes did not, and the run paused with
  `PAUSED_TRANSPORT_CHANGED` for a person to accept, after which a repair the Resolver had planned
  stopped as a stale handoff on every resume. A configured command tool whose config has the same
  bytes at another path is now the same transport, for the run's tool and for a tool pinned to one
  stage: the run continues, keeps its saved identity, and records the move once in
  `configuration_changes`. Different bytes, another version or executable, or an incomplete
  identity still pause. Kilo is no longer recorded as an "Expanded OpenCode configuration identity"
  on every loop. A run already moved by an explicit acceptance keeps its held repair when its
  settings history proves the move.
- A Tester's changed-line decision may cite the regression proof file by its workspace-relative path, as it cites the other changed-line inputs. In a live run the Tester wrote `.autocode/runs/<run>/regression/<proof>/verification.json`, and the whole repaired report was refused as citing unauthenticated evidence. Both spellings bind to the one pinned file, and the decision records its exact path.
- A spec-first run no longer crashes as it starts a parallel wave. The Orchestrator's wave (`autocode_dispatch.select`) is a list of milestone rows, and choosing the wave's acceptance tests put those rows in a set (`TypeError: unhashable type: 'dict'`). It now takes each row's id. The existing test passed ids, so it missed this; a live run crashed right after accepting its foundation milestone.
- A draft failure correction again retains a criterion saved before `supersedes` existed. The loader fills an omitted `supersedes` with `[]` (#2748), and the retention check read that as a changed criterion, refusing the correction. An empty list now equals an omitted one; any listed entry is still a change.
- `autocode connections check --provider claude` no longer reports a Claude login as signed in when
  Claude Code would bill an API key (for example a key from `apiKeyHelper`, or a Bedrock, Vertex or
  gateway route). Every run on such a login stopped with `PAUSED_BILLING_ROUTE`, while the check and
  `autocode setup` showed it ready. The check now says `sign_in_required` and names the route.

- A Tester report repair that leaves a changed line undecided is no longer rejected for it. The
  undecided line goes to the existing Builder and Investigator rounds, as the gate intended. A
  repaired report is applied with its original stage's record, so the check missed the repair. In a
  live run a PASS with 132 of 133 line decisions was rejected twice for the last one.
- The Tester names each changed line it gives a reason for by a short handle (`L12`) instead of
  retyping its 64-character gap id. The runner maps the handle to that exact line, and a full id is
  still accepted. In a live Kilo run, GLM mistyped one of 30+ ids in every report, so one milestone's
  Tester ran 4 attempts and 7 report repairs over 144 minutes without finishing.
- A recovery the Resolver's own rules settle now says so: "The Resolver's rules, with no model
  call, chose to try the stage again" instead of "The Resolver chose", which read as a model's
  judgement in a live run where the runner decided in a millisecond.
- A Claude Code stage now records its cache writes and new input tokens, and its token totals count
  as complete. Before, its cache writes were dropped and every Claude stage's usage was marked
  incomplete, so the run's cache split could not be shown.
- Terminal chat: `/diff N` on a step the files still match, such as the newest step of a finished run,
  now shows what that step itself changed instead of only "Nothing has changed since step N". The
  status view names a display-only `step` action for each saved step (`autocode checkpoint --step`).
- Screens and the terminal conversation name the Resolver by its job, as every other stage is named,
  instead of "AutoResolver", and a Resolver question no longer tells you to use its approval token.
- A Resolver, checkpoint or review report repair now receives the approved milestones in its handoff.
  It used to be told to read them from the run's state file, but a Kilo report-only repair has no tools,
  so in a live run each repair answered with a tool call written as text and was rejected twice.
- A Planner model the person chose (a stage choice or `--glm-model`) is kept when a revised plan
  is blocked again, instead of climbing to Claude Opus 5.5 or GPT-6 Sol. A live Kilo run on
  GLM 5.3 climbed to an Anthropic account with no credit and stopped to ask the person.
- An empty report repair on the Builder or Tester no longer stops the run while a repair is still
  allowed. The next repair corrects the original report, as planning stages already did (#2426). In a
  live Kilo run the Tester's first repair returned no report; AutoCode stopped, asked the person
  whether to continue, and threw away an 18-minute Tester attempt to start again.
- A rejected stage report now names every schema problem at once, so one report repair can fix
  them all. Before, only the first was named: a live Requirements report missing
  `acceptance_tests` and an assumption's `text` took two repairs instead of one.
- Tester and Completion Reviewer prompts no longer carry the coverage run's command receipts twice.
  The changed-code receipts start with those same receipts, and each now points at its copy
  under `diff_coverage`; in a live two-line fix that removed about 3.7 KB from each prompt.
- The full-screen chat scrolls back down with the mouse wheel on macOS. Python's ncurses there
  has no `BUTTON5_PRESSED` and reports the wheel turned down as `REPORT_MOUSE_POSITION`, which
  the chat neither asked for nor read, so once scrolled up a person could only page back down.
- The terminal chat's prompt after a finished task starts with "This task is complete." A person
  whose view was scrolled away from the closing message saw only "Anything else?" and could not
  tell whether the task was over.
- The full-screen chat's status row shows the stage working now ("Builder working") instead of
  the "Next: Builder" it was told before that stage started. After planning, it kept the queued
  line for the whole Tester and Builder stages unless a tool call was showing.
- The terminal chat's live log shows what the Orchestrator decided, for example "No tasks can be
  built in parallel now; one Builder takes the next task". It runs no model and finishes at once,
  so a person saw the Plan Reviewer followed directly by a Builder. Its step now also stays in
  "Recent steps" after a turn.
- The terminal chat's live agent log shows a stage's closing summary when the summary is followed
  by a fenced JSON report, instead of the last 400 characters of the report.
- The stuck-stage Investigator's instructions now list `cause` among the fields to return. They
  described the six causes but never named the field, so a MiMo Investigator put the cause in
  its diagnosis and its report was rejected for a missing `cause`, costing a report rewrite.
- The Planner is told to name an existing Python guard or test by its bare method name
  (`guard: test_simple`), not a class-qualified selector the regression proof refuses. A
  qualified name cost two repair rounds and a stuck-stage Investigator in a live bug fix.
- The terminal chat says why it stopped in words ("AutoCode stopped: the model or its provider failed.")
  instead of repeating the bare cause label ("AutoCode stopped: AutoCode.").
- Regression test names in a compact bug-fix plan leave out the "(currently returns ...)" aside and
  borrow the case's given clause when the expected result is too short, so `test_t1_returns_hello_world`
  replaces `test_t1_returns_hello_world_currently_returns_hello`.
- A bug-fix plan's "Today:" text quotes the Investigator's observation verbatim. Collapsing its spaces
  misquoted inputs such as `slugify("  Hello, World!  ")`, which a Plan Reviewer blocked on and which cost
  a whole extra Requirements and Plan Reviewer round.
- On Kilo and OpenCode, the live agent log shows the newest words of a stage's reasoning (bounded and
  redacted) instead of only "Reasoning stream activity received; text unavailable". A response part,
  which may be the report, still shows only as activity.
- A read-only stage (Requirements, planning, Plan Reviewer, completion review) whose provider ends the
  stream with no answer, an unexplained finish reason and no counted usage, exiting 0, is retried once
  with no workspace effects instead of pausing to ask the person for "corrective information".
- The terminal chat's reply box wraps a long reply and grows to six rows instead of scrolling one
  line sideways; `\\` then Enter starts a new line, and Up/Down move between its lines.
- The terminal chat asks once to approve its understanding and start the job: the spend detail
  is shown before that prompt instead of a second "Investigate? [y/N]" after it.
- Plan validation accepts the word “zero” for an unquoted source value of `0`, avoiding
  unnecessary report-repair calls. Exact quoted literals and different numeric values
  still require their original values.
- Bug-fix planning instructions now require a connection between blocking questions and the
  requested defect. Plan Reviewer instructions require observable acceptance outcomes to
  follow from existing source or explicit planned behavior, including alternate review stages.
- Planner discoveries of necessary work in another repository reach the existing grounded
  scope handoff before a local draft is accepted. Coordination owns assignment, and the
  revised plans still need exact approval; repeated model reports cannot erase discovered work.
- Failed commands leave the full-screen chat open with the error, reply box and navigation
  available. Checking current status requires input; the failed action is not retried automatically.
- Terminal chat uses the full conversation width by default, with the input anchored
  above a compact stage, cost and token footer. `/panel` opens extra details on demand.
- Footer redraws keep the visible reply cursor inside the input, including after resizing.
- Cancelling coordinated work at a saved boundary keeps the full-screen chat open for
  inspection, navigation and offered task messages. It does not resume work automatically;
  the line client retains its existing exit status.
- Applying a queued pause no longer retains its own inbox-admission boundary as another
  independent hold. Coordinated messages can also recover saved instances of that exact
  boundary when every outstanding pause belongs to the conversation; unrelated pauses,
  exhausted limits, stops and inbox errors remain protected.
- While an agent works, terminal chat keeps its latest plain-English progress notes above the
  input even when the conversation is scrolled. The short rolling view preserves the draft,
  adapts to terminal height, and leaves questions and explicit agent details their space.
- Coordinated task messages reuse each participant's public status while choosing one action,
  reducing repeated status subprocesses. Execution and the returned status still read fresh
  evidence, including new pauses and stops.
- Requirements questions appear once when the assistant includes them in a greeting, and
  answering no longer repeats the same question as its saved conversation receipt arrives.
  Reopened chats retain the exchange and later independent replies remain visible.
- Terminal chat keeps conversation and ordinary agent progress in one scrolling timeline, with
  visible stage names, incomplete-accounting warnings and stable plan-reading positions. It avoids duplicate coordinated plans,
  raw structured reports, routine repository transitions, premature completion counters and
  repeated inbox alerts in the conversation. Empty live-message submissions are ignored, and
  leaving the viewer no longer prints plans that were already displayed.
- Coordinated task conversations prioritize genuine Requirements questions, keep automatic
  repository-routing prompts out of the chat, and bound context without dropping requirements
  or authority. Requirements can answer while participant recovery is held; recovery preserves
  unpriced usage and retry holds and recognizes settled archived attempts.
- Saved chat actions use a bounded receipt deadline appropriate for validating linked plans,
  rather than the short polling deadline; an uncertain action is never automatically retried.
- Joint regression planning keeps each member's applied task messages. The brief the joint run is
  created with now carries every applied member message exactly once, grouped under its member
  scope ("Applied task message for api, client:") and in the conversation's order, instead of
  dropping them when the joint regression run starts; unapplied conversation text is still left out.
- Terminal chat: starting a joint multi-repository run now shows the joint run's live progress and
  usage. The cheap anchor status publishes the current joint participant's public identity
  (`coordination.integration`: `workspace` and `run_dir`, or null), so the live-progress observer
  and the usage meter can follow a joint run that is prepared during a long start action; before,
  a new joint run was invisible to live progress because no participant existed when advancement
  began. Every joint work kind is observed (joint regression, joint plan start/advance, and
  reconcile of a joint start). The published identity is display-only; the advancing coordinator
  keeps sole advancement control.
- Terminal chat and status: when AutoCode pauses to apply queued feedback it no longer says you
  requested a pause — the notice reads "Feedback applied. Your work is saved; continue to update
  the plan." and the pause is categorized as AutoCode's own checkpoint instead of a person's stop.
- A contained stage's prompt no longer rewrites its capture examples to the launch's
  private scratch path — both examples now render as the stable token
  `--output <tool_containment.scratch>/evidence-<unique-name>.json`, whose exact
  path is carried by the handoff's `tool_containment.scratch` field as before
  (#2113, audit item A4). Repeated contained launches (Tester/Builder under
  reviewer routing) keep shared prompt bytes across scratch paths, restoring the
  provider prefix reuse the audit measured as lost (8,322 of 24,412 shared bytes
  for the contained Tester). The scratch-replaces sentence and the refusal of
  receipts written outside the scratch are unchanged.
- Terminal chat: the default live agent log shows plain-English progress messages from every agent
  instead of raw reasoning and command lines — commands (including failures) and edits stay in the
  explicit `tools` view, `thinking` shows reasoning text, and an agent-name filter narrows progress
  by agent; the side panel's requirement section reads "Acceptance checks".
- Live chat log: readable prose survives tool calls — provider transport counters ("thinking ~N
  tokens", "writing … input: N chars") no longer displace the agent's own words, and commands keep a
  `[command]` mark in the retained detail.
- Plan Reviewer stages are asked for concise public progress updates, so the live feed shows what the
  reviewer is checking in the reviewer's own words.
- Requirement tracing: a documentary ticket reference (such as "the original DTI-12398 outcome") no
  longer turns the ticket number into a numeric obligation — the requirement's real values stay
  enforced and the ticket stays cited as the source.
- An exhausted Builder ladder no longer pauses to ask the person for a decision or a config change
  (#2597). The ordinary retries and the stronger attempt stay automatic; when the ladder is spent — the
  stronger attempt failed, the provider offers no stronger Builder model, or that model would be checked
  by its own model — the run ends with a recorded "could not finish" outcome (its reason and the
  incident's evidence), shown by `--status`, the terminal chat and the VS Code panel as a finished,
  failed run, the way a stop you asked for is shown. The outcome names no CLI flag and no
  provider-config key. A saved run paused at `PAUSED_BUILDER_RETRY_LIMIT` keeps its diagnosis and its
  `--retry-builder` operator flag; on a run that ended, `--resume-paused --retry-builder` is refused
  with the saved reason.
- Coordination: a status response reuses identical public reads within that one
  response — a coordinator `coordinate status` (and each TaskRun status or
  intervention read it performs) spawns one CLI read instead of repeating the same
  read for view, intervention and evidence layers; results are deep-copy isolated
  so no caller sees another's mutations.
- Queued plan feedback: follow-up feedback bound to the exact reviewed plan token reuses the
  run's saved requirements and continues to Planner revision instead of re-running
  Requirements discovery; the revised plan still passes independent review and needs a fresh
  approval bound to the new plan token.
- Live chat log: an unfinished multiword streamed thought or message is now labelled
  `[partial]` — bounded and redacted like final prose — instead of being shown as if it
  were the agent's final text; the completion snapshot still replaces it, and a fragment
  retained past its turn keeps the label.
- Terminal chat: during coordinated progress the anchor run's short status outages show in
  the persistent header/tab indicators only — coordination's temporary callback handover no
  longer makes the client think the full-screen view has no read indicator, so the transcript
  no longer accumulates "Status unavailable…" and "Status available again…" lines. Line
  clients without an updating indicator still get both messages.
- Coordination message inbox: a queued conversation answer survives clarification
  settings changes — re-answering a question keeps the saved conversation instead of
  dropping the queued message and forcing replanning.
- New `autocode coordinate message --run-dir RUN --request-id ID --text MESSAGE` sends a
  task message to the coordination owner through its saved worker boundary: the original
  task text is saved with an exact retry receipt, exact retries return the same receipt,
  different text under the same identity is refused, and no work launches and no hold
  releases while the message is pending.
- Terminal chat: coordinated task conversations stay available while the run is executing
  live, so a person can message the active run from the TUI instead of only from the
  coordination CLI.
- Task messages use the coordinated status deadlines when sending, so a send that races a
  boundary change reads the same deadline the coordination view showed instead of a stale
  local one.
- An admitted conversation no longer gets redundant background participant polling: the
  message watcher skips participants the coordination run already saves and re-observes
  per step.
- Terminal chat: a plan approval left on screen no longer disappears without a word when
  the run resumes working elsewhere — the person's answer reaches the fresh-status guard
  and is refused with "The plan changed while you were reading it" instead of being
  silently dropped; other stale questions still retire quietly as before.
- Fewer avoidable retry loops: a changed line no added test can mark tested (no mutation
  outcome) now goes to the Tester for a reason instead of sending the Builder back three
  times; Go coverage maps nested modules to their own files; `capture --output .autocode/...`
  from a project subfolder writes to the project's evidence directory; and `capture` prints a
  short receipt hash on stderr, so a Tester that shortens its output with `| tail` or
  `| grep` no longer has its report rejected. Findings: `docs/bugs/2026-11-02-retry-loops.md`.
- Job retries stay usable after a stage deadline is saved on its own: the retry uses the
  saved deadline and its fresh token instead of reasserting the refused
  `--max-stage-seconds` option.
- Storage counting resolves Git metadata from its declared directories (`commondir`, and
  worktree gitdir pointers relative to their metadata files), so linked, separate and
  relative worktree layouts no longer miscount nested registered copies.
- Terminal chat: slow public-status startups no longer fail after one five-second timeout —
  a timed-out read's later attempts for the same run get ten, then at most twenty, seconds
  until the identity leaves the polling set; action-receipt deadlines are unchanged.
- Terminal chat: when the renderer shows header and tab indicators, status outages and
  recovery appear there once instead of repeating as chat messages; line clients keep the
  messages.
- Terminal chat: a stage row separates the stage total from the newest attempt's elapsed
  time, the working line times the current attempt rather than the whole stage, and an
  execution timeout is named before a generic "answer rejected" when a stage fails.
- Terminal chat: the live agent log stays visible by default while a run is working (the
  minimum terminal height is gone), with a clearer empty state before the first agent
  reports.
- Requirements citation checks report every invalid citation in one pass, so a plan with
  several stale citations is repaired once instead of one citation per repair round.
- Coordination: recovering a member run without a shared spending cap renders its state in
  the TUI instead of crashing, an explicitly disabled shared cap is labelled "no cap"
  rather than "$0", and pause acknowledgement waits long enough for the coordinated run's
  receipt before reporting a failure.
- Coordination: a member run's live activity shows from the repository it is working in
  while the anchor advances, and whole-task cost and token totals survive repository
  switches.
- Terminal chat: the transcript scrolls with a mouse wheel or trackpad, and reads of
  incomplete mouse input are bounded so a partial packet no longer freezes input; streamed
  agent text renders readable, with labels, apostrophes and word fragments no longer
  clipped mid-character.
- Task messages: queued answers are delivered at saved execution boundaries without
  replanning the task, a running single-run TUI can send receipted conversation messages
  with duplicate protection, and Requirements assessing coordinated messages keeps each
  message's source gates and identifies the repositories a reply affects. Messages sent
  while a member is actively working persist for delivery instead of being lost, without
  duplicate submissions or changing approvals, and a resumed Requirements conversation
  charges the coordinated task's budget.

- Terminal chat: a finished run's closing line no longer counts its acceptance-test files
  as files it changed. A test the Tester bound that was already in the project was listed
  as changed; the line now names the changed files, then the files the acceptance tests
  are in.
- A run no longer stops with `PAUSED_WORKSPACE_BUSY` ("Existing run process N is active")
  because of a process that runs no stage: an `autocode chat` open on the same run, a
  Python program that launched AutoCode further up (a terminal holder, a test harness,
  a supervisor), or one whose arguments merely carry a runner command line. The guard
  skips every process this command descends from, not only its parent, and settles
  chats and launchers from their exact arguments, which `ps` text loses; a real second
  runner, a provider command and anything it cannot read exactly still block.
- A workflow job that runs out of its automatic deadline extensions now waits for its
  exact retry on the same model: the stop no longer asks which model to use, takes no
  model answer, and its reason says AutoCode already extended it instead of spelling out
  flags and the retry token. An exploration-budget stop keeps its effort question (#2605).

- A workflow job (the Investigator, the Code Reviewer, the acceptance Tester...) that
  reaches its hard stage deadline no longer pauses on a question about which model to
  use. AutoCode retries it on the same model with the deadline doubled, never past the
  run's remaining time, at most twice per job, under the run's money cap, and records
  each extension and its reason in the run (#2605).

- A pre-build acceptance proof whose test suite cannot run the Tester's files now names the
  detected suite and says the tests are not at fault, instead of asking to correct them;
  `--test-command` with `--resume-paused` is accepted at that pause, and the proof runs the
  Tester's files with the saved command when it is a plain runner invocation (#2609).
- A Go, Rust or Node repository that carries a stray Python helper, fixture or vendored
  script is no longer bound to `python -m unittest discover`: a root `go.mod`, `Cargo.toml`
  or `package.json` decides the suite unless the root declares a Python project
  (`pyproject.toml`, `setup.py`, `requirements*.txt`, `conftest.py`, pytest config) or keeps
  Python tests at the root or in a top-level `tests/`/`test/` directory (#2604).

- Terminal chat: plan approval opens on the plan when it fits the screen instead of
  an older requirements summary; a new or just-started chat no longer shows loading
  states as errors; a new chat opens on its welcome; a finished run names the files
  it changed; the client's own words sit under the AutoCode label; the F8 badge no
  longer counts the alert of the chat on screen; a question, the approved
  understanding and the approved plan are no longer repeated when the run records
  the answer.
- Label planning stages by the work they do: `astra_discovery` and `glm_revise`
  (and their report repairs) group under the Planner job instead of
  Requirements in cost and role displays, without changing usage or cost
  totals (#2592 Issue 1).
- Price a partial attempt from the provider's own cost state: an unpriced
  interrupted attempt is priced from the bound session's cost-state delta with
  basis "reported", the amount replaces the completed-message estimate instead
  of adding to it, and an unknowable delta stays unknown (#2592 Issue 6).
- Report repair keeps whole-sentence id citations through repair, and a
  refused trace row's error names the accepted evidence forms and the
  contract's criterion IDs (#2592 Issue 4).
- Reliability fixes for coordinated runs, planning budgets and recovery
  (DTI-12398 stack, 20 commits):
  - Go: explicit empty test selectors are recognized as compile checks without
    earning behavioral-test credit, and verified, approved Go loading
    prerequisites are admitted when running acceptance tests.
  - Linked scope: refused child scope assignments are retried, runtime-stale
    assignment receipts are refreshed, and the exact assignment survives pause
    admission.
  - Planning: authenticated repository scope assignments reach planning models;
    reviewed Requirements are reused across acceptance-plan corrections;
    coordinated planning reserves spend across planning generations, handles
    null stages in budget calculations, and allows explicit planning
    reallocation within the shared task cap.
  - Dispatch: scratch and artifact storage are rechecked before provider
    dispatch so a full disk fails before spending on a model call.
  - Repair: adjacent obligation violations are reported together, and report
    repairs receive the exact saved adjacent draft obligations they must
    preserve.
  - Tracing: documentary ticket titles are treated as source metadata rather
    than behavioral requirements, including in joint regression briefs.
  - Recovery: cancelled coordination resumes with an explicit spending policy,
    exact hard-timeout stage failures recover without changing the selected
    model, follow-up reconciliation passes historical Resolver display rows,
    Requirements-only chat storage semantics are preserved, and the TUI
    withdraws stale questions after external run recovery.

- The adversarial-planning fixtures serve both scenario layouts (#2587): the
  greeting fixture only digested the CLI tests at the repository root while
  the cases copy them into `tests/`, and the csvcheck case had no changed-code
  provider at all, so `scenarios.test_adversarial_planning` failed on master
  and in every pull request whose CI selected it. The greeting provider now
  digests either layout, the csvcheck provider pins the reference bytes and
  serves per-line reasons plus the one equivalent-mutant judgment, and the
  reference tests kill every other mutant on the changed lines. Test
  infrastructure only.
- Prompt-rendering reviewed bytes are hermetic to the host (#2113): the fixture
  renderer pinned `sys.executable` and workspace paths but not the shared source
  catalog, so any machine with a configured `~/.autocode/source-catalog.json`
  rendered the catalog inventory into the reviewed prompts and
  `tests.test_prompt_rendering` failed locally while CI (no catalog) stayed
  green. The renderer now pins the catalog context to none. Test infrastructure
  only; reviewed bytes are unchanged.

- The `glm_revise` bounded-report-edits repair fixture emits `value_json` fields (#2563):
  the typed repair-value change hardened the repair wire schema (`additionalProperties:
  false`, edits carry `value_json` instead of `value`), but the staged provider still
  scripted the legacy `value` form, so the repair patch failed schema validation and
  `tests.test_stage_repair_cli` failed on master. Test infrastructure only.

- False transport drift across sibling Git workspaces (#2347): `transport_drift` now compares copied
  identities after omitting only `None` config hash entries for v2, preserving every other identity field
  including deletions of previously active configurations. The legacy v1 inert normalization block is
  restored exactly from baseline, normalizing only raw schema-only stubs when current bytes are present
  and verified inert.
- Transient malformed supervision receipts are reopened and authenticated within a bounded retry window; identity, schema, I/O and access refusals remain immediate, and persistent corruption remains unknown.
- The Codex final-message detector recognizes the `=`-attached flag forms (`--output-last-message={report}`,
  `-o={report}`), so a command tool using them no longer prompts a shell write of the report into a
  read-only sandbox and a valid `codex_artifacts` configuration using them is no longer refused (#2061).
- A bugfix task with `git_delivery: atomic_commit` now delivers instead of pausing at the completion
  gate: the delivery guard admits the bugfix workflow and no longer counts tracked Python bytecode
  caches or the runner's own `docs/bugs/` diagnosis note as unapproved workspace changes (#2049).
- The Resolver may write its report on its own workspace, and a regression proof repaired because the
  changed tests cover the fix is recognized as passing instead of failing the run (#2049).
- A coordinated mismatch repair that keeps every approved term no longer asks for a second approval
  when the replanned criteria merely gain citations: the repair's follow-up instruction becomes a run
  source, and criterion citations are provenance rather than an approved term (#2565).
- Automatic coordination recognizes catalog-grounded multi-repository bug requests before the chat scope gate and carries authenticated clarifications into member planning; request-feedback outcomes are reconciled before retrying.
- GoCode report repairs now use typed values, independently permitted draft corrections can be composed without broadening approval or evidence rules, and Codex sandbox write grants stay limited to evidence/output roots rather than source or report files.
- Stage selection offers only models declared by the configured providers.
- When a checking stage shares a model with the work it checks, the terminal chat asks in its job name which model that stage should use ("Which model should the Tester use?"), shows the shared model in plain words and lists the models that keep the check independent, instead of an internal role and `cross_model` (#2557).
- A Requirements or other stage on a `report_file` command tool is told never to mention the report file, its delivery, the sandbox or a refused write in its reply to the person, so a read-only stage no longer tells the person a sandbox blocked it (#2558).
- When the terminal chat stops or hands a run back, it says in plain words that the run is saved and how to return (`autocode chat`) or start a new request, instead of an internal need kind such as `(resume)`.
- The terminal chat's `/help` lists only commands available in the current state, so it no longer advertises `/live` or `/log` before a chat is open.
- Discuss-only requests no longer pause for producer/verifier model independence when those roles use the same model; the Analyst produces no code to verify.
- `autocode verify` on a Go feature whose new tests reference new types no longer counts every test
  in the touched packages as fail-to-pass (#2505). Only test functions the change adds or edits are
  proof; an unchanged test that passed in the base suite and still passes is reported as
  pass-to-pass. A change whose only passing tests are existing ones now fails for lacking a test of
  the new behavior instead of passing.
- Automatic multi-repository delivery preserves relocated Git transport helpers, discovers authorized
  repositories requested by the joint regression, and keeps the joint proof out of its own producer
  prerequisites. Expanded repository sets require fresh coordinated approval; earlier attempts and all
  source, requirement and proof checks remain intact (#2208).
- Linux CLI startup now automatically drops only `CAP_SYS_PTRACE` and `CAP_SYS_ADMIN` from its bounding set and re-executes once, so root containers can run the offline demo and fake-provider tasks without a `setpriv` prefix. The verified drop is reported by `doctor`; `AUTOCODE_NO_CAPABILITY_DROP=1` preserves the previous behavior, and failed drops retain the existing admission refusal (#2534).
- Completing a task worktree whose `.gitignore` ignores `.autocode` now commits the delivered
  source to its branch again. `git add` refuses a pathspec that names an ignored path on
  git 2.56 and newer, so the delivery commit failed and the completed run's source stayed
  uncommitted; the exclusions are now applied to the staging index instead of the pathspec.

- A run-wide `--provider gocode` (rather than a per-role provider) now sends the plain full-report
  schema when a Requirements report is repaired, instead of the generic JSON-edit schema that the
  gocode structured-output transport rejects before any model response. The repair therefore
  proceeds instead of pausing for operational recovery.
- A pause over an attempt that exited cleanly (for example an uncertain verification cleanup or a
  stale source check) stays a `resume` for a person instead of the core's own `continue`. TaskRun
  and the clients therefore no longer archive that attempt automatically and discard the result
  the hold stands on; an attempt that did not finish cleanly is still set aside by the core.
- `autocode coordinate status` no longer fails with a `KeyError` for a change set whose members
  were linked from existing runs rather than discovered as local repositories; such a member's
  `location` is `null`. A shared budget pause on those sets therefore offers its budget choice again.
- Once every run of a change set has completed under its approved plan, `changeset status` no longer
  offers the set approval again, so the terminal chat's `/changeset` offers the set's integration
  check instead of asking to approve plans that already ran.
- `autocode coordinate status` reports `phase: joint_regression` again while the joint regression
  runs over the bound repository candidates. Since the joint plan is approved with the member plans
  and started early, the phase had stayed at `fixing` through the joint run and its mismatch repair.
- A run whose incident repeats with nothing new no longer stops to ask the person for recovery flags, an
  evidence packet path and a token (#2485). AutoCode takes the one scoped retry of the diagnosis and of the
  repair itself; if the same incident repeats after that, the run ends with a recorded "could not finish"
  outcome (its reason and the incident's evidence), shown by `--status`, the terminal chat and the VS Code
  panel as a finished, failed run, the way a stop you asked for is shown.

## [0.9.0] — 2026-10-30

### Added

- The VS Code chat shows each stage the run has launched (newest four, with the rest a click away): how it
  went, its time, cost and attempt number, then its model, reasoning level and tokens. A stage on its second
  attempt or later puts a warning in the working card with why the last attempt failed. The toolbar shows the
  run's cost against its cap and tokens, plus a total across open chats. A finished run closes with its
  result, requirements checked, changed files, stage time and cost, and a button to its saved changes. A new
  chat welcomes you with what AutoCode does and three example requests that fill the message box. Tabs mark a
  run waiting for you or finished, and the status bar names the working stage and the run's cost. Every figure
  comes from the status view, read the same way as the terminal chat's stage panel.

### Fixed

- The VS Code composer no longer tells you to "use the action above" under a finished run that offers no
  action; it says the run is finished.

- The VS Code extension's **AutoCode: Stage Models** panel (also under **Stage models…** in the chat's engine
  picker) shows each stage with what it does and advice on the model and level that suit it, and one model
  dropdown and one level dropdown per stage; a model the stage may not run beside the others is greyed out
  with the reason. Saving takes only the stage's own command from `autocode stages list --json`.
- You choose the model and reasoning level of each stage once, and every new task uses it (owner decision
  2026-10-30). `autocode setup` offers it after connecting your accounts, and `autocode stages choose` asks
  again at any time: for each stage it says what the stage does, gives advice on the model and level that
  suit it, and lists the models your backend offers with the levels each takes (OpenCode and Kilo from their
  own listings, with each model's family; a model that cannot call tools is left out), marking a model the
  stage's checker or producer runs as not available. The choices are kept per backend in
  `~/.config/autocode/stages.toml`; each new task reads them before it begins, a flag or the project's
  `.autocode/config.toml` still wins, and a running task keeps its own. `autocode stages` lists them,
  `set` and `reset` change one stage, and `--json` returns the view clients render as one dropdown per
  stage. Route discovery now carries each model's listed family, tool-call and reasoning support, context
  and release date on its candidates; no price is read.
- The terminal chat's `/stages` shows the same choice: in the full-screen chat a drawer with one list per stage
  (Up/Down, Enter, Esc), like a dropdown; in the line-by-line chat a numbered list and `/stages STAGE N LEVEL`.
  A model a stage cannot run is dimmed, and Enter on it shows the whole reason, naming every checker that runs
  that model (the Tester and the Completion Reviewer both, when both do) so changing one is not a dead end.
- Each stage in `autocode stages`, `/stages` and the VS Code panel now names the jobs that run on its
  choice: the Plan Reviewer's model also runs the Investigator that diagnoses a bug, the Analyst, the
  Designer and the Design Reviewer, and the Tester's also writes the acceptance tests and runs the Code
  Reviewer. A live bug fix ran its Investigator on the Plan Reviewer's model while no stage said so.
- `autocode setup` connects the backends AutoCode runs on, once after installing it (#2049): it checks
  Claude Code, Codex, OpenCode and Kilo with each one's own login listing. In a terminal, when neither
  OpenCode nor Kilo is installed, it offers to install OpenCode 1.18.33 with npm (`--install
  opencode|kilocode` installs that hub without asking), then offers each installed, signed-out backend
  its own sign-in, and says which backend new runs use and the route each role takes. It launches no
  model; `--json` asks nothing and installs only what `--install` names. A run that finds no OpenCode now names `autocode setup`. A new run that names no
  engine also passes over an installed OpenCode whose `opencode auth list` is plainly empty, to the first
  connected of Claude Code, Codex and Kilo; any listed credential, or a listing that fails, keeps OpenCode.
- `--role-transport ROLE=PROVIDER` works on any base tool of the OpenCode facade engine, not only
  `--provider opencode` (#2049): a run on Claude Code or on the direct connection can run one role on a
  Kilo account, and a saved binding to the built-in `claude` provider (identity version 2) is validated
  by its own shape. Binding a role to the run's own tool is refused, as is `--engine codex`.
- A new run that names no engine takes the backend this machine has connected when OpenCode is not
  installed (#2049): Claude Code signed in to a subscription, then Codex, then Kilo, in that order. The run prints `Engine for this run: …` with the reason, and
  `autocode doctor` checks that same backend and names the choice in its `engine` row and settings. A
  flag, `AUTOCODE_PROVIDER`, `default_provider`, a project `engine` and a saved run's engine always win,
  and nothing changes while OpenCode is installed. Before, a person with only Claude Code or Codex had
  to add `--engine` to every command or the run stopped at `OpenCode is not on PATH`.
- `autocode status --summary` prints a run in one sentence: needs you, working, done or stopped, then the
  exact command the status view names (#2049). The same object is `view.summary` in the `--status` JSON.
  Only a completion verified against the current checkout reads done; a finished run whose evidence no
  longer covers the checkout, or a running checkpoint nothing supervises, reads stopped, never done or
  working. `--status` without `--summary` is unchanged.
- A bug-fix plan's regression criteria carry a `current_behavior` box: what happens today, copied from the
  Investigator's diagnosis bound to the run, whose probe the runner saw show the bug (#2133). The runner
  fills an empty box, and the approval
  screen, the terminal chat and the channel bridge show it as "Today:" under the criterion. A planning
  revision that sets the box to exactly the diagnosis text is recorded as a change receipt
  (`current_behavior: C1 -> …` on the approval screen) and asks no question; any other change to it on a
  protected criterion still needs a saved user answer. A planning report that leaves the box out has an
  empty one, with no report repair. Before, that note lived inside the criterion text, and correcting it
  cost a report repair, a question and a second planning round.
- Qualification evidence is structured (#2059). `tools/qualify_routes.py` now appends a `runs` record
  to each table entry it confirms: date, run, scenario, profile, the role's accepted attempts on that route,
  and their minutes and cost (null when an attempt did not record one). The selector validates the records,
  and `autocode models --selection` shows each listed entry's evidence, for example
  `[provisional: no AutoCode run yet]`. Selection itself is unchanged: provisional entries stay selectable.
- A plan whose criteria can prove only a stand-in for what you see, because code outside the
  checkout renders it, now says so (#2068): the requirement is traced `proxied` with a
  `proxy_reason`, and the plan asks you a decision question until a saved answer accepts the
  stand-in. The status view lists these rows as `proxied_requirements`, and the approval screen
  shows them under "Proven only on a stand-in".
- The VS Code run details and sidebar chat now show the separate limit raise a bound pause names once
  AutoResolver holds it or `next_command` is a plain resume: a number field and a **Raise limit and
  continue** button that takes only the row's own command, confirmed with the limit it changes. Typed
  raises at the cost, iteration, milestone and unchanged-batch pauses are confirmed by name instead of
  as "total active time". The browser dashboard's recovery card gains a number entry for the one
  number a pause leaves to a person (`needs.command_inputs`), so a run paused at a limit can be
  restarted with a typed number from the dashboard too (#2044 follow-up).

- `autocode connections setup` now ends by naming the route each role will use (model, reasoning
  level, the account and that it is a qualified choice), and a new run with no model flag prints the
  same lines before it spends anything (#2057). Both read the connected tool's own model listing and
  launch no model; `connections list --routes --json` returns the same rows as `routes[]` for clients,
  with `routes_stop` when no connected account can field a qualified route for a role. The plain
  listing stays subprocess-free and names `routes_next_command` instead. `docs/providers.md` now starts
  with "You do not need to choose a model", with the model and effort flags as overrides.

- A reasoning effort you named that the role's model does not declare is now a pause you can answer
  (#2057). The run stops as `PAUSED_EFFORT_UNSUPPORTED` before any stage launches, and the status view
  names `--answer effort-ROLE=EFFORT` with the model's declared levels (`needs.effort.declared`) as the
  only options. The terminal chat, the VS Code client and the headless conformance client offer those
  levels and refuse any other; the answer saves the level as your choice and the run resumes. Before, the
  refusal was prose, and the chat could offer only `Continue? [y/N]`, which stopped at the same launch
  again (#2020, #2039). `TaskRun.assign_effort(role, effort)` gives the same answer.

- A job that stopped on its time limit or the Investigator's exploration budget now offers the same
  model at its next lower declared reasoning variant first (#1902). The status view names
  `--answer route-ROLE=MODEL@LEVEL --job-retry-token -` as `next_command` (`needs.route.lower_effort`),
  the answer binds the exact retry to that level, and the retry launches at it. Only a level the model's
  listing declares (or a probe passed) is offered; a named level it does not declare is refused. The
  retry's handoff now also says which limit stopped the attempt (`stop_kind`), which it left empty before.
- The bug Investigator now has a reproduction-first budget (#1902). After 30 completed source-reading or
  searching calls with no attempt to reproduce (`limits.investigation_exploration_budget`; `0` disables;
  no flag yet), the runner stops the stage early instead of letting it read until the stage deadline. It
  pauses as a stage timeout with the usual retry question, and the exact retry's handoff lists what the
  stopped attempt already read. See `docs/execution.md`.
- Every number a bound pause leaves to a person is now described in `needs.command_inputs`, not only the
  active-time total, the plan-review allowance and the recovery grant. The cost cap, iteration ceiling,
  milestone time, milestone replans and unchanged-batch limit each get a row with its current value, what
  was used and the minimum that releases the run. Once AutoResolver holds such a pause, `next_command` is a
  plain resume, and the row now carries the raise as its own `command`. The terminal chat, the VS Code
  client and the headless conformance client validate any such row the same way and take only that
  command, so a number typed at the pause raises the bound. Before, those pauses named an `N` no client
  could fill, and #1950's fix could only say the typed number set nothing (#2044).

- The terminal chat shows which planning path a bug-fix run took: a Plan path section in the side
  panel (`compact: Planner draft omitted` with what covers it, or `full: every planning stage runs` with
  the first reason, and any fallback) and a Planning path block in `/details` with every reason, the
  decision rows and the hashes behind them, from the status view's `stage_policy` alone (#1884 F2).
- `--compact-bugfix-planning` (new runs, off by default): for a bug the Investigator reproduces with a
  runner-run probe, sizes small and localizes to at most four files none of which the project's
  `sensitive-paths` name, the runner writes the plan draft from the diagnosis and the Requirements record
  instead of launching the Planner's draft call; the Plan Reviewer reviews that draft, a clean review goes
  to the person's exact-token approval and a blocking concern returns the run to the Planner. The new
  project setting `sensitive-paths` (no flag) lists the path patterns such a path may never touch; a
  project without it keeps the full path. The status view's new `stage_policy` field records the decision
  and its reasons (#2021, the first #1867 checkpoint).

### Changed

- Repository agents may review and confirm Requirements and approve exact implementation plans for
  authorized fixes under the owner's delegation, recording agent review while preserving spending
  caps, selected model routes, independent verification and evidence checks. Routine recovery and
  bounded active-time extensions within the spending cap no longer require repeated personal approval.
- Contained Kilo launches reuse their freshly intersected shell policy within the same launch, removing
  one intermediate agent lookup. The final native permission/tool checks and every sandbox and toolchain
  probe still run; policy order or configuration mismatches stop before the model starts (#2439).

- `autocode doctor` no longer sends a user of the released package to maintainer-only steps: an engine that is
  not installed gets no conformance row (its own row already says how to install it); an untested engine
  version points at the tested list in the provider docs; an installed release is identified by its version
  instead of a warning to run from a Git checkout; the PATH fix suggests `pipx install autocode-supervisor`;
  and a single installed copy is no longer called "linked/editable". `autocode --help` links the full CLI
  reference on GitHub, which a package install does not ship.
- `autocode doctor` now fails with a `session` row when this Linux shell holds `CAP_SYS_ADMIN` or
  `CAP_SYS_PTRACE` (root in most containers, VMs and CI images), the same check every stage launch makes,
  and names the fix: run as an ordinary user or prefix `setpriv --bounding-set=-sys_admin,-sys_ptrace`.
  Before, doctor passed and the first run, even `autocode demo`, stopped at `PAUSED_PROCESS_CLEANUP`.
  `autocode demo` now prints the stop's reason when it cannot reach the sample plan.
- On an automatically selected run, the one-use planning-review fallback after repeated provider-stream
  silence now takes the next qualified Plan Reviewer from the run's saved permitted set, the same pool and
  independence check a quota stop uses (#2061). Before, it borrowed whichever other role's model was
  configured, so a GLM/MiMo run could hand plan review to the Builder's MiMo, which the qualification
  table excludes for that role (#1723). When no other qualified reviewer remains, or the person named the
  reviewer, the pause stands as before. Runs without a saved permitted set keep the old rule.
- A Tester or Completion Reviewer report that mistypes the echoed contract hash, contract revision or
  task id no longer costs a paid report repair (#2135). On the current, admitted attempt whose launch
  recorded today's contract and task, the runner adopts that launch identity, keeps the provider's
  bytes as `reported_output` and records each change in the stage's `identity_corrections`. A
  contract or task that changed during the stage, an echo of an earlier contract or task, another
  attempt, or a record without a launch identity is still refused.
- The qualification table records the 2026-10-25 `bugfix-trivial` live run on `glm-mimo-kilo`:
  Requirements, Planner, Builder, Tester and Completion Reviewer reached `TASK_COMPLETE` on their
  routes, while the per-task Planner route `astra` stayed unqualified because the run never launched
  it and the Plan Reviewer's MiMo route stays excluded by the owner decision (#2057 E).

- The terminal's `/runs` and an uncached `/open` now read project and global
  listings asynchronously in the existing bounded read pool. Keyboard input
  stays available during slow discovery, and numbered `/open` choices stay
  fixed until the person inspects `/runs` again (#1882).
- Switching between questions preserves the restored chat's prompt and draft;
  cleanup from the question being left no longer erases that saved context
  (#1882).

- Attention rows keep read state and event type visible before long task titles
  at narrow terminal widths. Integrated qualification also covers three projects
  and two viewers sharing acknowledgement and refusing stale approval (#2070,
  #1886).

- Independent reviewers receive complete, snapshot-matched source text for small approved file
  scopes, avoiding repeated source-discovery calls. Larger or uncertain scopes keep ordinary
  filesystem inspection; checks, approvals and independent completion review remain required (#2113).

- A quota switch that moves a role onto another way of paying now says so (#2061). When an automatically
  selected run's stopped model is replaced by one the permitted set says bills differently (a subscription
  route replaced by a pay-per-token one), its `route_assignment` record carries `billing: {from, to}`,
  shown in the status view's `route_assignments`, and the printed switch line ends
  `; it bills pay per token where MODEL was subscription`. Before, the line named only the new account.
- Automatic model selection now runs only on an OpenCode version the provider conformance matrix
  qualifies (`tools/provider-matrix.json`: `known-good` or `accepted-for-ordinary-runs`, #2060). On a
  version with no such row, a new run prints why and keeps the fixed default routes, and an explicit
  `--auto-select` refuses before any model call. Before, selection chose routes on any installed version,
  including one the conformance suite had never run against. `autocode doctor` already showed the row.
- Requirements, Planner and Plan Reviewer launches on the default idle limit (300 s) run under a
  600-second floor, as MiMo routes already run under 900: those stages return one report and emit
  nothing before it, and on the 2026-10-20 vague-brief trial every Planner call for a large plan
  took 300 to 340 s, three were killed at 308 to 310 s and replayed under the same limit, spending
  every automatic recovery. An explicit `--max-idle-seconds` is used as given, the saved setting is
  never rewritten, the stage timeout still bounds the call and the stop text names the floor.
- Planning on a vague brief no longer stalls on the Planner's own text or restarts after its own
  answer (the 2026-10-20 trial needed a person five times and reached no plan). A revision that
  answers the Plan Reviewer's blocking concern may reword or drop a constraint, or replace a
  permission boundary, that the Planner itself wrote (it repeats none of the person's sentences)
  while nobody has approved or edited the plan, declaring the change as its own; the approval
  screen shows the change with the concern that asked for it. A technical question AutoCode settles
  with the Planner's default continues the reviewed planning cycle instead of opening a new one:
  the spent review calls, the first review and the revision are carried, the re-review is told
  which answers were AutoCode's, and with one call left the final review decides on the redraft.
  The allowance grows by one call, once per run, only when the final review's own question spent
  it, and never past a limit the person set. The Planner is told to state which files a milestone
  owns in `affected_paths`, never as a constraint or a permission boundary.
- Under a money cap (`--max-cost-usd`), every attempt of a job that already ran in the run is priced before
  it launches, from that job's last attempt's tokens at the saved route's rate, and the run stops as
  `PAUSED_COST_LIMIT` before an attempt projected past the cap, naming the job, the route, the projection and
  the cap to resume with, as a climbed attempt already was. Before, only climbs were projected, so a run could
  cross its cap by a whole stage ($1.81 to $2.96 under a $2.00 cap) and pause only afterwards (#2019).
- A small clear brief's reduced Plan Reviewer effort (one rung below the configured one, #1564) is fitted to
  the variants the reviewer's model declares, and the move is recorded in `effort_fits`; a `--single-model`
  run keeps the model's listing for that. Before, `--single-model zai-coding-plan/glm-5.3` stopped once at
  the Plan Reviewer on a derived `medium` the model does not declare (#2020).
- The regression-proof gate treats a plain text or data file in a greenfield base (`.txt`, `.csv`,
  `.json`, `.yaml` and the like, read by the deliverable and never run) as it treats a manifest: when no
  nonempty file in the base is code or a test path, the base holds no behaviour to preserve and the gate
  does not stay closed on it. Before, a chat task that shipped its own input beside the README could pass
  every criterion and never complete (#2036).
- In the terminal chat, `/connect NAME use`, `/mode` and `/engine` typed at the first
  "What do you want done?" question now apply to the chat started there, as they already did
  for `/new`; before, that first chat ran on the default connection and mode while the header
  named the chosen ones (#2009).
- A configured Kilo connection (a TOML whose command runs `kilo`, such as a copy of
  `kilocode.toml` with other roles) now launches as the bundled `kilocode` does: with the
  activity plugin, the output cap, the native variant check and the read-only checker policy.
  Before, it ran as a plain command provider and got none of them (#2010).
- In the terminal chat, the tab Ctrl-T opens can be left with Ctrl-←/→ or `/tab` before its
  request is sent; before, it answered "Tabs switch once a chat is open" and only `ctrl-d`
  led out of it. Tabs with an open chat keep the rule that a working step is never left
  unwatched (#1997).
- The terminal chat no longer ends with `[Errno 1] Operation not permitted` when it stops a status
  read whose process group the kernel will not signal (macOS, once the group's leader has exited):
  the read's own child is killed instead and the chat carries on (#2011).
- The terminal chat no longer ends when the core refuses an action it took (another autocode
  runner holds the run lock, a stale token): it says what was refused, reads the run again and
  asks again, keeping the plan on screen; before, the pane, the plan and the draft were gone with
  no retry (#2000).
- A stage whose request no longer fits its model's context window, or whose conversation the provider
  compacted, stops as `PAUSED_CONTEXT_WINDOW` and says which: it names the provider's error or how the
  compaction was seen, reports the size of the stage's last completed request, refuses the report written
  from the summary, and asks `route-ROLE` for a model with a larger window — instead of pausing as an
  uncertain provider failure. An ordinary Kilo launch sets `compaction.auto` to `false`, so a stage is
  never silently summarized (#1942).
- `--single-model` and a route answer at a model stop fit each role's effort to the variants the
  named model declares: a runner-chosen effort the model cannot serve moves to the nearest declared
  one (said and recorded), an effort a person named refuses with the flag to change, and Kilo's
  variant refusal names that flag; before, the run stopped at the first launch and roles such as the
  Analyst had no flag at all (#2006).
- A workflow job stopped on quota, a refusal, an output limit or a timeout names its model question as
  a command on the status view (`needs.route.command`, beside the retry in `next_command`), and the
  terminal chat takes a model typed at its `Continue? [y/N]` through it; before, the pause asked for a
  model in prose that the chat read as a decline (#2005).
- Terminal attention survives viewer restarts with shared local read receipts.
  F8 or `/attention` inspects current decisions and distinct same-chat completions
  without advancing tasks or losing drafts; empty JSON run inventories remain
  readable and receipt failures stay unknown (#1993).
- `autocode doctor` and `autocode models` no longer refuse a profile route a new run never
  takes. Automatic selection replaces a provider's default route when the plan serves it
  under another prefix, and the checks now weigh the routes the run would actually use,
  naming each replacement; a real gap still fails, with the reason selection could not
  cover it (#1995, #1996).

- Lifecycle status metadata is covered by the public JSON schema and the
  completed-worktree consumer. Read samples may differ while every task and
  checkpoint field remains identical; focused CI keeps both regressions (#1994).

- The final Plan Reviewer can correct acceptance criteria inside its retained-plan
  reference, with the same hash-bound criteria delta a Planner revision uses (changed
  or new rows, removed IDs, corrected proofs), instead of turning a wrong criterion or
  proof into a blocking question and another planning cycle. The correction takes every
  ordinary change receipt and guard; milestones, the technical approach and permissions
  stay with the Planner (#1991).

- The terminal distinguishes viewer read age from the core snapshot sample time.
  Failed reads retain a last-known snapshot, and details show source/checkpoint
  identity without treating polling as work progress (#1990).

- Durable TUI chats can switch tabs during work and keep separate session
  drafts, cursors, history position and log/panel choices. Reopening a tab reads
  fresh status before a decision; unavailable targets remain navigable (#1989).

- Opt-in durable local TUI runs use an existing persistent Linux user service.
  Viewers can detach and reconnect while the ordinary core worker continues;
  repeated Ctrl-C requests only a boundary pause. Launch receipts reconcile lost
  replies without replay, and status exposes additive execution/observation
  metadata. Default owned runs and saved legacy runs retain their behavior (#1988).

- When the Plan Reviewer still blocks a revised plan at its second challenge, the Planner's
  next revision runs once on a stronger model (Claude Opus 5.5 High, or GPT-6 Sol High under a
  Claude reviewer), when the provider serves it, the saved accounts permit it and it stays
  outside the reviewer's family. It shows as a `plan_sent_back` escalation. Under the default
  two-call review allowance it never fires.

- A reconciled OpenCode/Kilo connection-change pause offers its existing explicit
  acceptance action through the public view, with confirmation guidance, so thin
  clients can recover without inventing CLI flags. Uncertain attempts and immutable
  per-role tools retain their existing refusals (#1978).

- Completed runs' core explanation describes their saved outcome and evidence
  inspection instead of calling completion an environment stop or suggesting
  recovery. Legacy `COMPLETE` runs keep the same guidance (#1976).

- The clean-review scenario's source patch applies to its current seed again.
  Its oracle checks trusted input validity and candidate tests before judging a
  report, classifying broken fixtures as harness errors (#1980).

- Terminal chat keeps its last-read status visible while browsing history and
  preserves the viewport when background messages arrive. Verification and
  `/details` separate recorded checks, current delivery, retained work, recovery
  and supplied timings; missing freshness and duration measurements stay unknown
  (#1883 E1).

- The stock `glm-mimo-kilo` scenario profile selects GLM-5.3 High for Requirements
  and Completion Reviewer, matching the bundled Kilo default. Its former explicit
  Medium pins were unsupported and refused before inference (#1983).

- Terminal chat shows existing cost coverage and accounting caps in its side panel;
  `/details` adds token subsets, billing/estimate bases, attempt routes, saved future
  routes and route-change receipts (#1884 F1). Missing usage stays unknown; displaying
  these fields adds no model calls or stage-policy changes.

- Installed pytest console commands qualify their paired Python runtime inside
  the tool boundary instead of blocking Tester before launch (#1971). Modified
  or unknown wrappers still refuse; filesystem and network limits are unchanged.

- Spec-first bug fixes reuse an unambiguous approved test name for its diagnosis
  case instead of requesting a duplicate function (#1969). Both case IDs still
  need proof; guards, legacy jobs and protected test files retain their checks.

- Draft proof corrections can update only the verification method through a bound
  criterion delta, retaining the saved wording and sources exactly (#1966). A
  literal Python suite mistakenly labeled as a test name can lose only that prefix
  before approval; real test/guard obligations and user-protected proofs stay protected.

- A conversation start the launch refuses no longer leaves a new project in the selected
  folder per attempt (#1957). The refusal names the project it created, a retry of the same
  task reuses it while it holds only AutoCode's baseline, and the same request ID launches again.

- Collector regressions run on the interpreter owning the declared test dependency;
  multi-component fake repairs reconstruct historical JSON overlays while preserving
  original failures and evidence, and wrong-collector proof refusals stay covered (#1960).

- Questions at an approved acceptance-test pause use the bounded plan conversation
  and return to the same pause without invalidating the plan or repeating review (#1961).
  Actual or mixed change requests still require replanning and fresh approval.

- Projects with declared pytest-style test functions or classes use pytest for
  automatic acceptance and regression checks even without a pytest config (#1960).
  Explicit commands and unittest collection hooks keep their authority; scoped
  checks retain pinned-base framework evidence instead of collecting zero tests.

- An authorized Builder classification retry on a run whose time, cost or iteration limit is
  already spent, or whose provider transport changed, now pauses on that hold instead of
  recording a failed classification and offering the same retry again (#1949). Raising the
  limit, or `--accept-transport-change`, and resuming launches the same Investigator; no
  classification is spent by the stop. A run saved before this fix
  gets back the classifications those stops recorded, so its retry is offered again.

- Planning revisions can retain all unchanged acceptance criteria with one exact
  contract reference and return only changed/new rows and explicit removals (#1958).
  This avoids retranscribing every criterion hash and the resulting report repairs.
  Stale identities, unauthorized edits, independent review and plan approval remain checked.

- Terminal status polling preserves complete valid long-run histories instead of
  rejecting responses above 2 MiB (#1951). Before the first view arrives, the
  terminal shows that it is reading status rather than claiming a worker is running.

- Every Kilo stage, the Builder's included, starts in a fresh session, as Claude Code and
  direct-API stages already do (#1939). A resumed Builder session grew stage after stage until
  Kilo compacted it on a context overflow, which failed the stage. The stage record names the
  `fresh_session_reason`; a same-stage correction still resumes its own session.

- Discovery and revision report repairs receive the current exact criterion-reference
  inventory, so unchanged criteria can be retained without copying whole rows again (#1946).
  A superseded author draft keeps every value inline as exact changes from the complete
  latest draft, avoiding repeated full plans without requiring repair tools or file access.
  Stale-reference checks and final-review approval requirements stay enforced.

- Attached terminal chats consume keyboard commands while an external worker runs,
  and request only its named boundary pause (#1880). Current and previously opened
  chats use bounded asynchronous status reads, including at questions (#1882 D1).
  Status failures remain visible; unchanged idle screens no longer redraw on a timer.

- Kilo launches verify explicitly selected reasoning variants against the selected
  model's native catalog before inference (#1940). Unsupported saved variants now
  require an explicit correction instead of silently using the provider default.
  New bundled Kilo GLM routes use its supported High level; saved routes stay unchanged.

- Restricted Kilo stages retain the selected agent's custom prompt while keeping
  AutoCode's tool restrictions and fresh-session boundary (#1935).

- A callback socket closing after a verified clean stage deadline retains the timeout result
  instead of reporting unknown process cleanup (#1920). Missing or uncertain cleanup, armed
  ownership failures and unsuccessful keeper exits remain blocked; this grants no retry.

- Exact Investigator retries receive links to the matching failed attempt's prompt and evidence
  instead of losing that recovery context and repeating the investigation (#1902). Links are
  unverified leads only; source/configuration admission and fresh reproduction checks stay required.

- Investigator handoffs retain the configured validation command for later Builder/Tester work
  instead of offering it as an investigation command (#1902). Reproduction and diagnosis remain
  required; broader baseline suites no longer compete with the investigation report. At a stopped
  job timeout, naming the current model explicitly can keep that route and expose its exact retry
  through the TUI without forcing a model substitution; all saved limits and usage remain intact.

- Fully stopped workflow-job timeouts can offer the existing token-bound model answer for that
  failed role, preserving other roles, effort, limits, usage and history (#1907). A named model
  launches nothing and rotates the exact retry token; an unchanged retry remains available.
  Rejected configuration changes at a stopped job leave its saved settings unchanged.

- Idle run boundaries without a retained stage or runner check now name the existing advance command even though they have no pause category,
  so terminal and editor clients can continue after Requirements approval (#1901). The Investigator
  receives its saved stage window and prioritizes a minimal reproduction before expanding source
  exploration, with the existing evidence and deadline checks retained (#1902).

- The Tester's pause (`PAUSED_ACCEPTANCE_TESTS`) now offers the `--feedback` action it already told the person to
  use (#1869). The core refused it there; it now restarts planning from the pause, as at a planning-budget pause.
  The status view's `chat.input` offers the feedback message, `next_command` is `--feedback 'WHAT TO CHANGE'`
  instead of a `--resume-paused` that reruns the same Tester on the same plan, and `needs.guidance` says what
  feedback and a resume each do. `needs.kind` stays `resume`.


- `autocode unattended` now refuses `--skip-requirements`, `--skip-to-build`, `--allow-uncontained-tools`,
  `--accept-source-edit` and the companions of a recovery (`--grant-recovery`, `--job-retry-token`, `--resolver-token`,
  `--revise-protected-tests`, `--submit-repair`, …), which it previously let an agent pass although they decide for
  the operator. `tools/autocode_decision_flags.py` classifies every parser flag as a decision or a start flag, and
  `tests/test_decision_flags.py` fails on an unclassified one (#1870).

- Requirements is the first stage of every run and every follow-up turn, and its report names the job, so the
  separate Job recognizer call no longer runs on a flow that has Requirements (owner decision 2026-10-22, #1860).
  A plain CLI bug fix goes from Requirements to the Investigator, a review to the Code Reviewer, a question to the
  Analyst; "Fix them." after a review is named a build from the earlier turn's context. `--workflow build` still
  runs Requirements; another pinned kind starts its own first stage. Adaptive planning no longer skips
  Requirements for a request judged clear (`planning_depth.requirements_skipped` is `null` on new runs); every
  adaptive run's Requirements makes that clarity judgment, as a chat's has since #1846. The v2
  planning flow and runs without a Requirements role keep the recognizer.

- A chat's Requirements names the job it understood, and the chat starts that job without a separate recognizer
  call (#1846). A question goes straight to the Analyst: its handoff no longer needs invented acceptance tests, so
  there is no report repair, and the chat no longer asks twice to "prepare a plan" that never comes. A review, a
  design or a bug fix is confirmed with wording that says what approving starts. In an adaptive chat
  Requirements also judges the request's clarity, so a small clear brief keeps its reduced plan review.
- Every chat starts with the Requirements conversation (owner decision, 2026-10-22): `autocode modes list` now
  offers only `full` (`--joint-planning --spec-first`), and the `quick` mode, which sent a clear request straight to
  the Planner, is gone from the terminal chat's `/mode` and the VS Code Run mode chip. A new chat whose saved choice
  is `quick` starts in Full instead of failing; `autocode chat --mode quick` names the modes left. The
  `--adaptive-planning` flag itself is unchanged.
- Automatic model selection runs a GLM 5.3 Tester at medium effort, not high (owner decision, 2026-10-21). On
  ladder-07 on Kilo the Tester at medium took 242 s with 14.9k reasoning tokens, against 269-468 s and 23.1k at high
  in the day's earlier runs, and the task passed 8/8 with no send-back. A GPT-6 Sol Tester and the fixed default
  routes keep high; `--sol-reasoning-effort` still sets either.

### Added

- A manual-only disposable Linux guest qualification harness for literal reboot and public
  no-replay evidence. Preparation and pure oracle checks do not claim that #1881 C4 or #1886 S05
  has passed; actual guest execution remains unverified.

### Fixed

- Report repairs now identify candidate saved user corrections for dropped or changed requirements, and Plan Reviewer diagnostics name the criteria and exclusion reasons involved when a source sentence is both cited and out of scope. These links provide repair context only; existing authenticated omission and source-trace checks remain authoritative (#2208).
- A run launched in place while another run held the checkout now retakes its launch-input record when it pins its base, so its regression proof trusts that base as an idle launch's would. It no longer pauses at the Completion Reviewer over a plain data file left by the other run.
- `autocode demo` seeds a small greeting script that rejects empty names, so the demo's delivered tests keep a behavior the original code already had and the demo stops for acceptance again under the changed-line rule (#2474).
- `autocode verify` now runs the review mutation check on the change it verifies (#2506), whether that change is the working tree, a `--branch` or a `--patch`. Before, every verification's `findings.json` said "No explicit patch was supplied; the review mutation check ran no test", because the check only ever read the patch the reviewer named and verification tells the reviewer to name none. The runner now assembles the whole change as one patch of `--base` (untracked files included, kept as `mutation-base/reviewed-change.patch`), applies it to a private copy of the base and runs the change's own test files against mutations of its changed Python product lines once the external-change proof has passed. Surviving mutants appear under `workflow_result.mutation_check` in `evidence.json` and in the "Review test mutation check" section of `evidence.md`, and the check's command captures are pinned with the other evidence. The result is report-only, as in a task run; it changes no verdict.
- A Requirements, Discovery or Planner report repair on Claude Code no longer stops the run before any
  request. The bounded report-edit offer carries AutoCode's own `x-autocode-report-edits` note in its
  schema file, and Claude Code 2.1.314 refuses a keyword it does not know ("--json-schema is not a valid
  JSON Schema: strict mode: unknown keyword"), so the repair ended without a result and the run paused for
  the person. The Claude provider now leaves AutoCode's top-level `x-` annotations out of the schema it
  passes; the runner still reads them from the file.
- A new `--engine codex --joint-planning` run that names no Plan Reviewer model no longer stops before the plan to
  ask the person which model the Plan Reviewer should use (#2049). Codex joint planning copied the Resolver's
  model into both the Planner and the Plan Reviewer, so the Plan Reviewer would have graded its own work; a new
  Plan Reviewer now takes `gpt-6-astra`, or `gpt-5.6-sol` when the Planner runs `gpt-6-astra`. A named model,
  a saved stage choice and a saved run's route are kept. `autocode stages` shows the same default, and lists
  a model's reasoning levels lowest first whatever order the tool's listing printed them in.
- A repair whose regression test the project already had is proved by that test: when no test changed, the base suite's tests that fail there and pass with the change are the fail-to-pass proof, instead of a refusal for the missing changed test. The offline live-trial fixture reads its output contract from a report-file provider's prompt, so its Tester attaches its changed-line reasons on that transport too. The offline fixture delivers what the changed-line rule (#2474) asks of a Builder, so master's `test_subprocess`, recovery and crash-recovery tests pass again: its second milestone ships its own fail-to-pass test and the Tester's reasons for the lines the mutator cannot break, a stalled attempt cites only the file it wrote, and the runner's proof finding records the proof receipt that closed it.
- A run no longer stalls at a changed line the mutation check could not reach (#2474). When a project's suite is its own gate script (`python project_gate.py`), which the runner cannot narrow to the proving tests, the check now runs the proof's regression command and the tests it passed on the candidate instead of running nothing. A bool, number or string literal assigned to a name (`TEXT = "hello"`) is now a mutation site, so a line whose whole behavior is the value it binds gets behavioral evidence from the test that reads it rather than being sent back to the Builder for a reason. The offline fixtures' Investigator cites the pinned Builder failure it classifies instead of an unusable report.
- Replaying a saved run that completed under the changed-line rule works again (#2500): the recording keeps each Tester reason's exact file, bytes and line, and replay re-derives the proof's current gap id from them instead of refusing the recorded one as stale. Recorded-checks replay of such a run also accepts a proof without named cases, the Tester's review of the retained proof, and a suite command whose interpreter lives elsewhere on the replay host.
- The test suite passes again after the changed-line rule (#2474, #2495): the to-do scenario's reference tests now check usage errors, the wrongly shaped store and the unknown-id message, so their mutants fail, and its fixture Tester names why each line without a mutation site is covered. The coordination test checks a joint run that carries its own proof through that run's evidence.
- Task completion now requires current behavioral evidence or a precise, independently checked reason for every changed executable product line (#2474). Coverage and mutation observations keep their source and command receipts; a setup failure, an empty survivor list or a stale proof cannot count as a tested line. Missing tools use a recorded fallback without installing project dependencies. Unresolved exact lines return to Builder for bounded repairs, then to Investigator, with their decisions and accepted reasons visible in the status and final report. Existing saved reports remain readable.
- `autocode arena report`, `propose`, `cases` and `compare` before `arena init` refuse with the store path and the command that creates it instead of a sqlite traceback or an errno (#2491).
- `autocode changeset status` and `autocode serve` name a run directory or workspace that does not exist instead of calling it a run in no change set or printing an errno (#2489).
- Joint planning no longer has to relearn the citation boundary by rejection (#2487). The joint
  brief said to read `.autocode/candidate-inputs.json` while the runner rejects `.autocode/`
  citations, and only Requirements ever heard that rule: discovery and revision cited runner-owned
  candidate copies and were refused. The brief now says candidate copies are task inputs to read
  and install but never to cite (cite the lasting `repos/` source; its baseline bytes are still the
  broken code until a candidate is installed), the discovery and revision prompts and their report
  repairs carry the same ownership rule for `code_refs`, and the Requirements rule states the same
  read-versus-cite distinction for `source_refs`. Validator boundaries and report schemas are
  unchanged: runner-owned citations still reject.
- A spec-first run no longer sends the Tester to rewrite a test whose criterion did not change (#2464, item 2).
  A reapproval or a follow-up installs a new contract hash, and acceptance-test receipts are keyed by the hash
  they were written under, so every case was due again and the Tester re-ran for all of them. A case whose
  criterion row is unchanged apart from its sources, whose receipt belongs to an approved earlier contract,
  whose archive is intact and which the current diagnosis does not reproduce now inherits that receipt: it is
  covered, its file stays fixed for the Builder, and the status view's `acceptance_tests` shows it. A changed
  criterion is still rewritten, and a bug's reproduction tests are still written against the unfixed code.
- `--grant-recovery` works again in the same invocation that corrects `--max-stage-seconds`,
  `--max-idle-seconds` or any other saved limit (#2479): the `limit_change` events the correction
  appends (#2412) are bound into the published request's identity, so recording them before the
  grant was checked made every such grant read as stale and refuse with empty output. The events
  now wait for the grant's validation and travel with its single save, so an accepted grant is never
  persisted without the configuration change that accompanied it, and a refused grant still persists
  neither the corrected limits, their events nor any allowance.
- Moving an identical bundled provider configuration can reuse the run's proven model-access receipts
  after normal transport acceptance. Real configuration, tool or route changes still require fresh access
  evidence; original receipts and per-launch admission checks stay intact (#2477).

- A saved user correction that changes an exactly named bug case between restore and preservation
  now refreshes the accepted investigation before a draft can be approved (#2468). The refresh keeps
  the original report and correction evidence, reruns reproduction and counterexample checks, and
  preserves every unaffected case. A reviewer's prose cannot replace the effective diagnosis;
  missing authority or stale report/source pins hold the run without starting implementation.
- Discovery report repairs now offer the existing exact-source-bound object and malformed-JSON edits
  (#2469), so small corrections can retain the rest of the rejected report without retranscribing it.
  Complete schema, provenance, protected-contract and evidence checks still run after reconstruction;
  full reports and saved schemas remain compatible.
- Execution prompts now request criterion definitions only when the response schema contains them
  (#2463). Builder reports no longer have to copy the entire approved criteria into result prose;
  completion's ID-only reports and checkpoint/Resolver definition reports retain their own exact
  identity rules. Approved scope, report validation and independent evidence gates are unchanged.
- `autocode events` now records a limit raised on resume (#2412): `resume --max-iterations 5` after an
  iteration-ceiling pause, or any other `--max-*`, `--no-progress-limit` or `--unlimited-iterations` change to
  a saved limit, appends a `limit_change` event naming the limit, its flag, the previous and new values and
  the actor, beside `planning_budget_change`. Before, the new bound was saved and nothing was recorded. The
  planning-budget resume and the sealed-draft recovery, which read the run's last event, now read its last
  event that is not a limit change, so a raise between those steps disables neither.
- Planning generation now requires an empty `conflict_resolutions` list when known Requirements and
  source-stable history contain no eligible conflict (#2457). Real conflicts, saved user authority,
  historical source checks and unknown legacy contexts keep their existing rules.
- A reviewed correction of a model-invented failure case now composes with an independently permitted
  update to the model's interpretation of saved feedback (#2453). The receipt grants no authority over
  assumptions: their source, position and other fields stay fixed, and the existing interpretation guard
  must allow the text update. Unsupported adjacent edits name the actual mismatch in the repair error.

- A first Plan Reviewer can explicitly identify a mistaken `important_failure_cases` inference in an
  unapproved model draft and bind its exact correction to that draft and its saved intent sources (#2453).
  The revision preserves other protected text, existing criteria, proofs and citations; stale receipts,
  approved or edited history, and human-backed text remain protected. Final review still precedes exact
  human plan approval, which shows the correction and its rationale. Old reports grant no new authority.
- A Planner report followed by exactly one redundant empty `machine_resolutions` parameter tag is read
  without a model repair when the complete JSON already contains that empty field. The report, citations and
  raw evidence are preserved; conflicting or other parameter tails remain rejected (#2452).
- A mistyped command is refused before any worktree is created (#2450): `autocode stauts`, `autocode resum`
  or `autocode registry-list` now says which command the word looks like and to describe a task in more than one
  word, in quotes. Before, the word became a one-word brief and, with a provider installed, started a run on it.
  After `--` the word is still task text.
- Planning response schemas name only the current review concerns, avoiding synthetic passed-audit
  decisions that the core discards. Older reports still load without a repair; real concerns, new
  blockers, full contract review and exact user approval remain enforced (#2440).

- `autocode registry add` and `registry import` now say `no such directory` for a path that does not exist,
  naming the path you typed, and `registry add` on a repository without commits says the repository has
  no commit yet and to make a first commit (#2431). Before, the first showed a Python errno naming the
  first missing ancestor (`/nonexistent` for `/nonexistent/deep/path`) and the second showed Git's
  `fatal: Needed a single revision`.
- A malformed Requirements or planning-revision report can use small source-hash-bound text edits
  instead of repeating the entire JSON response (#2428). Ambiguous, overlapping or oversized edits
  are rejected; original reports stay retained and all normal validation and approval gates still run.


- An empty planning report-repair response no longer strands a retained nonempty original while an
  existing repair attempt remains (#2426). The next repair receives the original and its parser
  diagnostic; saved empty-response holds keep that pending repair on Resume. Usage, limits, source
  pins and approval gates stay intact; an empty original or exhausted allowance still stops.

- Small Requirements and planning-revision report repairs can return edits bound to the exact rejected
  report instead of generating the entire JSON again (#2421). AutoCode reconstructs the report locally
  and applies the existing schema, provenance, protected-requirement and approval checks. Full reports
  and old saved attempts remain supported.
- Reuse an accepted report repair’s own launch-bound model-access evidence instead of paying for a redundant probe; rejected or failed requests and unseen routes still require checks (#2418).

- `autocode chat --engine codex "brief"` is refused with the form that works: the run's own options go after `--` (`autocode chat "BRIEF" -- --engine codex`), which the usage error and `chat --help` now say instead of a bare "unrecognized arguments" (#2416).
- Every public subcommand option prints a one-line description in `autocode COMMAND --help`: 145 of them (`registry import --max-depth`, `tasks --dry-run`, `checkpoint --restore`, every `conversation`, `coordinate`, `intervention` and `arena` option among them) printed none; a test now keeps a new subcommand option from shipping without one (#2397).
- `autocode explain` and the status view's `explanation` no longer say "no new decision is needed while the controller is active" for a RUNNING checkpoint the controller left on purpose after a saved answer, approval or follow-up; they say nothing runs it until someone runs the next command, as the summary already did (#2393).
- `autocode review-pr 12`, `review-pr OWNER/REPO#12` or an issue link is refused by naming the form a pull request URL takes (`pull request URL must be https://github.com/OWNER/REPO/pull/N, not '12'`) instead of "must match the configured GitHub API web host and port", which now names the expected host and is kept for a well-formed URL on another host (#2409).
- `--max-iterations 0` (and `--legacy-iteration-ceiling 0`) is refused before anything is created: it could never let a stage run, so a new task made a worktree and a run that paused at once with "Saved iteration ceiling reached"; the refusal says to omit the flag or pass `--unlimited-iterations` (#2406).
- `autocode "   "` is refused as a blank task before any worktree or run exists; it started a task worktree, a branch and a run for the whitespace (#2404). A positional-task refusal no longer carries the `Cannot read brief:` prefix meant for `--brief` and `--brief-file`.
- `--status`, `explain` or `--follow-up` on a run whose task worktree `autocode clean-worktrees` removed say so: the removed worktree, the merged branch, the archive holding its records, `autocode bundle --run-dir RUN` to read them, and a new task to continue, instead of only "Saved task worktree is missing or does not belong to this project" (#2402).
- `autocode doctor` has a `user settings` row for `~/.config/autocode/config.toml`: `engine = "codex"` or any other key the user file does not take was silently ignored; doctor now names it, says the file takes only `default_provider` and `plan_review_call_limit`, and points a project key to the project's `.autocode/config.toml` (#2400).
- An unknown key in `.autocode/config.toml` or `[tool.autocode]` is refused with the closest known key first (`unknown setting 'max_cost_usd'; did you mean 'max-cost-usd'?`) instead of only the forty-name list of accepted keys (#2398).
- `--help-all` describes every main-run option: `--workspace`, `--status`, `--dry-run`, `--answer`, `--approve-review`, `--reasoning-effort`, `--pause-after-stage`, `--context-soft-tokens`, `--legacy-iteration-ceiling` and `--migrate-only` printed with no help text; a test now keeps a new main-run option from shipping without one (#2395).
- `autocode --task "Add a greeting"` is refused in words: there is no `--task` option and the task is the first argument. argparse read `--task` as the abbreviation of `--task-preflight`, took the task as its value and the launcher reported "No AutoCode run found" (#2391).
- A missing, unreadable or malformed `--edit-goal` file paused the run as `PAUSED_INVALID_OUTPUT` with the OS error as its stop reason; it is now refused as input (`Cannot read the revised goal ...`, exit 2) with the run unchanged, as `--goal-file` already was (#2389).
- The usage and error lines of `autocode registry`, `output`, `tasks`, `conversation`, `replay`, `checkpoint`, `capture`, `intervention` and other subcommands read `usage: autocode [-h] ...`, as if their arguments belonged to the root command; the dispatcher now names `autocode NAME` as the program for every subcommand (#2387).
- `autocode bundle` and `autocode prune-run` rejected `--run-dir`, the way every other command names a run; both now accept it as well as the positional `RUN` (#2385).
- The terminal chat's review step listed the criteria to accept without naming the files that changed; it now prints `Changed: FILE, ...` under each criterion from the status view's `changes_by_criterion`, as the CLI's review stop does (#2383).
- `autocode runs --all` listed every registered project's runs without saying which project each belongs to; each row now names its workspace on the line before its command (#2379).
- `autocode bundle` refused a run that `clean-worktrees` had archived to `PROJECT/.autocode/archive/TREE/runs/RUN`, so a merged task could not be bundled for a bug report; it now takes the project as the workspace and, with `--with-diff`, diffs the base commit against the kept branch the archive names (#2377).
- After a person answered a paused run's AutoResolver request, `--status`, the status view's `explanation` and `autocode explain` said only that the response was received; they now also name the cause the run is still held for, and the explanation no longer doubles the stop reason's final period (#2371).
- The brief printed at every launch and stop now lists each saved answer as one line (the question, the answer, and whether it was delegated) instead of dumping the answer records as JSON, contract tokens included (#2363).
- `autocode clean-worktrees` no longer tells the person to "finish or abandon" an unfinished run, a verb no command implements; its keep reason now names the steps that work today, `git worktree remove --force` on the worktree and, with a shared registry, `autocode registry forget-deleted` (#2365).
- `autocode models` without `--provider` now follows the project's `engine` setting as `doctor` and a task do, instead of failing with "OpenCode is not on PATH" in a Codex project: a `claude` project lists the Claude Code provider, and a `codex` project is told its routes are fixed (#2369).
- The install guide's first-task walkthrough quotes the prompts the terminal chat prints (`Prepare plan? [y/N]:`, then `Approve this plan? [y/N], or type what to change:`) instead of one it never printed (#2367).
- The plain CLI's human-review stop now lists the files each criterion's saved Builder steps changed and names `autocode review --show --run-dir RUN` as the way to read the change and its evidence; before, it asked for approval of a change it never located (#2360).
- `autocode connections list` carries a `codex` row (unavailable off PATH; `check` runs `codex login
  status`, `login` delegates to `codex login`), so the chat's unusable-default notice can name an
  installed Codex and `/engine codex`, and `/connect codex use` chooses the engine instead of the
  `--provider codex` the core refuses (#2357).
- A slash command typed at the line chat's "Pick one, or type a new request" (`/runs`, `/help`,
  `/quit`, `/engine` and the rest) is taken as the command, as at "What do you want done?", instead of
  starting a run whose task is the text `/runs` (#2355).
- The chat's startup picker ("Runs waiting here") shows when each run last moved, as `/runs` does, so
  several unfinished runs of one request no longer read as identical lines (#2353).
- `autocode doctor` no longer counts AutoCode's own learned record (`.autocode/project.json`, which its
  generated `.gitignore` un-ignores on purpose) as an uncommitted change, so a project that only carries
  it passes `workspace:clean` after its first run (#2350).
- The completion message in the status view's chat (what `autocode chat` and the VS Code client show
  when a task finishes) names the task branch the work was delivered on and the `autocode merge` and
  `autocode clean-worktrees` commands that take it, as the plain CLI already printed (#2344).
- The status view's `verification.coverage[].human_acceptance_pending` is false once a criterion's
  review receipt is valid for the current validation, as `--status --inspect-evidence` already reported
  it; the chat side panel no longer reads "1 human acceptance pending" on a reviewed or completed run
  (#2342).
- Starting a task whose exact text an unfinished run of the project already carries prints a note on
  stderr naming that run and the `autocode --run-dir RUN` that continues it before the new worktree is
  created, instead of silently starting a second run beside it (#2340).
- A run saved after an answer, approval or follow-up and left for the person to continue no longer reads
  `Working`: `--status --summary` says "Needs you: Saved and ready to continue; nothing runs it until
  you do." and `autocode runs` lists it under needs you as "Ready to continue", both from the
  controller's `ready` receipt for the current checkpoint (#2332).
- The root `--help` names `--engine` (opencode, codex or claude) as the way to choose the coding agent
  instead of `--provider`, and `--provider codex` is refused before any worktree is created, naming
  `--engine codex`, instead of failing afterwards with "create ~/.config/autocode/providers/codex.toml" for
  a tool AutoCode already runs (#2330).
- The human-review gate reads in prose: each criterion to review with its text and verification
  method (and whether the independent check passed it), a few-line validation summary with the record's
  path, then the approval command, instead of the request and the whole validation record as JSON that
  named the criterion only by id (#2327).
- A run waiting on a question shows each pending question's options and proposed default in the
  readable tail of `--status` and in `--status --summary`, and the full-status tail ends with the exact
  `--answer` command, instead of leaving all three inside the JSON payload (#2325).
- `autocode spec.md` no longer starts a run whose task is the literal words `spec.md`: a whitespace-free
  positional task that names an existing file is refused before any run is created, naming
  `--brief-file spec.md` for the file's contents and `--brief spec.md` for the words themselves (#2323).
- `autocode clean-worktrees --yes` forgets the removed worktree's runs in the shared registry, so
  `autocode runs --all` no longer lists each cleaned-up run as unreadable ("Run state.json is
  unavailable") for good; the records stay archived and the branch is kept (#2319).
- `autocode runs --all` says when a registered run's directory no longer exists and names the exact
  `autocode registry forget-deleted --workspace W --run-dir R` command that drops its entry, instead of
  "Run state.json is unavailable" with no way out; `forget-deleted` is now documented with the other
  registry operations (#2321).
- `--answer` with an unknown question id, an already answered id or empty text is refused with a sentence
  naming the mistake and the open question ids, instead of one generic "Answer must address one unresolved
  question with nonempty text" for all three (#2313).
- `autocode merge` run again after a successful merge says "already merged: master at ... contains
  autocode/..." and exits 0, instead of "the base branch moved after this run started; re-validate ...
  then merge again"; its ancestor checks now read git's exit code, so a diverged base takes the
  documented merge-commit path instead of always attempting a fast-forward (#2315).
- `--engine codex` on a host without Codex is refused in words ("Codex is not on PATH; no provider request
  was launched. Run `autocode doctor` ...") instead of a raw "[Errno 2] No such file or directory: 'codex'",
  on a new run and on a resume; the Claude engine's refusal gains the same `autocode doctor` hint (#2307).
- A pause's output ends with its `Next command:` again when the presentation runs longer than a screen
  (a review stop printed the command on line 33 of 410, then a bare state line), and a plain relaunch of
  a waiting run prints the same pause header and command as the stop that got there (#2301).
- A status read that straddles the controller's atomic receipt write reads the receipt again instead of
  reporting "Controller ownership could not be inspected: Controller receipt changed while inspected" and
  offering `--resume-paused` on a run that is running (#2304).
- A launch the host refused before any provider started (a root shell's `PAUSED_PROCESS_CLEANUP`, or an
  unsupported host) no longer leaves the admitted attempt behind as an uncertain stage, so a plain
  `--resume-paused` carries on once the host admits sessions instead of holding until `--abandon-stage`
  and an AutoResolver request; `autocode explain` names the extra step only for a run saved before this
  change (#2296).
- `autocode explain` on a run that stopped because this shell holds CAP_SYS_ADMIN or CAP_SYS_PTRACE (root in most containers) says so and names the fix `autocode doctor` names (an ordinary user, or `setpriv --bounding-set=-sys_admin,-sys_ptrace`), instead of "A child process did not clean up" with `--abandon-stage` as the way forward.
- In the line-by-line chat, `/help` and `/quit` typed at "What do you want done?" work (the commands that work before a chat, and leaving) instead of answering "Open or start a chat first"; `//text` starts a chat whose request begins with a slash.
- `autocode approve-goal` (a main-run option typed without its dashes) is refused with the option named instead of starting a task worktree and a run for the task "approve-goal"; `autocode Add a hello script` (a task without quotes) says to put the whole task in quotes after "unrecognized arguments".
- `autocode doctor`, when the default OpenCode is missing and Claude Code or Codex is installed, names how to make that engine the default once (`engine = "claude"` in the project's `.autocode/config.toml`, or `default_provider = "claude"` in `~/.config/autocode/config.toml`) instead of only "pass --engine claude to doctor and to every task".
- `--run-dir` naming a path that is not a saved run is refused in words ("is not a directory" or "has no state.json", what a run directory looks like, and that `autocode runs` lists them) instead of `[Errno 2] No such file or directory: '.../state.json'`.
- `autocode connections list` and `connections check` print a readable line per connection (state, detail and the command of each offered action) when `--json` is not given; the flag was a no-op and both printed one line of JSON.
- `autocode merge` without a worktree argument says that the project has no task worktree, or names the ones it has, instead of "there is not exactly one task worktree".
- The line-by-line chat (`autocode chat` outside a full terminal) takes `/` commands typed at a run's question or plan prompt (`/runs`, `/open`, `/new`, `/help`, `/quit`, ...) instead of sending them to the model as the answer, which spent a planning call. `//text` sends text that starts with a slash.
- A completed task worktree's delivery line names the merge command (`autocode merge --workspace PROJECT WORKTREE`, or `git merge BRANCH`) next to the clean-up command, instead of only "Merge it".
- `autocode runs` lists the runs of the project's task worktrees (a task started without `--in-place` runs in `.autocode/worktrees/<lane>`). It answered "No runs found" for a project whose only run `--status`, `resume` and `explain` all found.
- Two user actions in one invocation (`--follow-up` with `--dry-run`, `--status` with `--approve-goal`) are refused naming both flags, instead of only "Choose one action per invocation".
- A task started in a Git checkout that has no commit yet is refused with the command that fixes it (`git -C PROJECT commit --allow-empty -m 'Start'`, the same one `autocode doctor` prints) instead of only "Create an initial Git commit".
- `--status` reads the saved checkpoint and its controller receipt together. A controller that finished a stage and exited between the two reads was shown as ended at a checkpoint that no longer existed: the view offered a continue whose checkpoint token the durable worker then refused as stale (the `test_worker_host` failures on master on 2026-10-26 and 2026-10-27). When the checkpoint changes during the inspection, the view reads it again, so every field of one view describes the same saved state.
- The terminal chat on a host whose default backend cannot start a chat (OpenCode not installed) says so
  before its first question, names what `connections list` shows installed instead, and the `/engine` or
  `/connect NAME use` that picks it, rather than failing the first request. The line-by-line chat now takes
  `/engine`, `/mode`, `/connect` and `/runs` typed at that question as commands, as the full-screen chat
  already did, instead of starting a run called "/engine claude".
- A launch refused after its run directory was reserved but before the first checkpoint (a missing
  engine, an unsupported host) no longer leaves `RUN/writer.lock` behind; the directory is removed and the
  refusal says so. `autocode runs` and the chat's `/runs` listed such a run as "cannot be read" for ever.
  The worktree launch already removed its unused worktree (#2247); this covers the in-place launch the chat uses.
- A first task on a host without OpenCode no longer stops at "OpenCode is not on PATH": the refusal now
  says to run `autocode doctor` and that an installed Claude Code or Codex runs with `--engine claude` or
  `--engine codex`.
- `autocode doctor` on a host with Claude Code installed but no OpenCode no longer only says to install
  OpenCode: the engine verdict names the `claude` on PATH and the `--engine claude` to pass to doctor and
  to every task, as it already did for a ready Codex. The login check itself stays with
  `doctor --engine claude`.
- The terminal chat no longer prints the Requirements question a second time after the person has already
  seen and answered it. The direct prompt's echo was dropped while the public copy of the question was still
  being written, so the finished message looked new on the next poll. The echo now waits for the finished
  message.
- A Builder on Claude Code can cite the command it ran as a bare `event:` in `evidence_refs`, and the
  runner binds it to the stage's latest completed command with a known exit code, as a Validator check's
  bare `event:` already was (#2253). Claude Code stages never see the `item_N` IDs the runner assigns,
  so the old prompt ("cited as `event:item_N`", "never invent event IDs") left the Builder no way to
  cite a command without a report repair; a guessed ID is still rejected. On the 2026-10-27 live
  `bugfix-trivial` run that cost a Resolver pass and a 16 s repair stage.

- A new task that stops before its run is first saved (for example, when the coding-agent CLI is not
  on PATH) now removes the task worktree and branch it had just created, and says so. Before, every
  retry left another `.autocode/worktrees/` checkout and `autocode/*` branch that `autocode runs` could
  not list and `autocode clean-worktrees` would not remove. A worktree holding a saved run, a change or a
  moved branch is kept.

- An exact runner-supplied command event can now fill omitted check command and exit fields during
  report repair (#2113). Conflicting native event identities, unknown references, bare placeholders
  without a command and mismatched exits still refuse; repeated updates of one native operation remain
  usable. Tester and repair guidance now describe the same evidence rules.

- Acceptance writers now hand provider-local blocked integration tests to the existing core scratch runner instead of calling the requirement untestable; per-test red/guard qualification remains mandatory (#2161).
- Kilo write stages now use a single-session tool policy, preventing subagent delegation that would invalidate the stage's evidence while retaining operator restrictions on coding tools (#2163).

- A stopped acceptance-test writer now exposes its own token-bound model choice, including safely bound retained timeouts. Selecting a model preserves the other roles, usage and plan and still requires a separate retry (#2158).

- A person can now change a failed job's total time/accounting caps using its exact retry token
  (#2156). The job stays paused, usage stays recorded and a fresh token is required for a separate
  retry. Stale source, mixed settings and changes to other limits remain refused.

- Acceptance-test prompts reference exact duplicate case text inside their complete inline approved
  contract (#2153). Case IDs, test names, proof kinds, source quotes and all permissions are retained;
  repair inputs remain self-contained. This reduces prompt size without skipping tests or stages.

- Planning no longer treats documentary `file:line` labels or prose references to known source
  records as product values that acceptance criteria must repeat (#2150). Source quotes stay
  intact; actual numeric limits, output literals, file-scope constraints and negations remain checked.

- Malformed planning reports now admit and name corrective chat input. Terminal and full-screen
  chat accept that text at the Resume prompt instead of treating it as a decline (#2147).
  Corrections still require a fresh plan approval and cannot release operational or execution holds.

- A probe that passes whatever the code says no longer counts as evidence (#1769). A probed claim
  from the Analyst, a probed concern from the Designer and a probed conflict from the Design Reviewer
  now carry a `counterexample`: one edit (`file`, `find`, `replace`) that makes the claim false. The
  runner makes it in a second scratch copy and the probe must fail there. A probe such as
  `python3 -c 'assert 2 + 2 == 4'`, which exits 0 either way, is refused and goes to the usual bounded
  report repair instead of being shown as a check that ran. The Analyst's answer now lists claims
  without a probe as read from the source, not run.
  The bug Investigator's reproduction probe and the stuck Investigator's probe now follow the same
  rule: a reproduction names the edit that removes the bug, and a diagnosed cause names the edit to a
  cited file after which the file no longer shows it.

- A report rejected for its format on a configured Kilo connection (a provider TOML whose command
  runs `kilo`, such as `kilo_glm_mimo`) now goes straight to the full report repair, as on the bundled
  `kilocode` provider. Since #2010 these connections get the Kilo launch, whose read-only boundary
  drops the session, so the one-turn same-session correction was spent with no context.

- The qualification table can now record that a role must never auto-select a model, with the
  decision as its evidence, and both selection and `tools/qualify_routes.py` honor it: a stock
  profile that pins the model still reaches it, but the run qualifies the other roles and names
  the exclusion instead of adding an entry (#2121, #2057). The Plan Reviewer's MiMo v2.6 Pro
  exclusion restores the owner's 2026-10-20 "never choose MiMo to review a plan" decision, which
  the qualifier's documented command silently reversed by adding it back at rank 0.

- `tools/qualify_routes.py` keeps the qualification table's top-level fields when it writes, so a
  merge no longer deletes the table's `basis` policy text: it rebuilt the file from the parsed
  `as_of` and `roles` alone, and only a real write (not `--dry-run`) showed the loss (#2117, #2057).

- `tools/qualify_routes.py` counts only attempts that finished with accepted output: a rejected,
  timed-out, interrupted, still-active or report-repair attempt no longer qualifies its route, so a
  reviewer route that went silent and was replaced by a fallback is not written as qualified (#2114).

- `tools/qualify_routes.py` now credits each attempt to the route slot its stage launched, so a
  finished live run can qualify its Plan Reviewer and Completion Reviewer routes (#2114, #2057).
  Those stages run under the `astra` unit; the attempt rows named the unit, so the two slots were
  reported as never attempted while the Planner route `astra` never launched was added instead.

- The model access preflight now proves each route under the role that owns it, and a tool refusing
  the level there pauses as `PAUSED_TRANSPORT_UNVERIFIED` with that role's own flag instead of an
  unclassified error reported as `PAUSED_INVALID_OUTPUT` with the Tester's flag (#2108, #2057). This
  is the case the pre-fit cannot decide: a manually given level on a model with no declared listing,
  where only the tool's own variant check can answer.

- A feature follow-up no longer inherits an instruction to re-investigate the previous turn's
  reproduced bug. Current-turn bug invariants still require independent checks. Kilo/OpenCode
  receipt guidance now agrees with the Tester's supported command/exit-code hydration, avoiding
  redundant command transcription without relaxing receipt authentication (#2113).

- The model access preflight now fits every role's effort before its first probe, as the launch
  boundary does (#2104, #2057). A person-named level its model does not declare pauses as
  `PAUSED_EFFORT_UNSUPPORTED` with the role's own flag before any probe spends, instead of probing at
  the unsupported level until Kilo's own refusal surfaced as `PAUSED_INVALID_OUTPUT` with the Tester's
  flag. A runner-chosen level is probed at the variant its model declares, the one a stage will launch.

- Follow-up test generation keeps unchanged tests from a completed turn under their approved
  fail-first meaning instead of reopening planning when they pass current code. Fresh proof checks
  inherited regressions against the original reference and new guards against the completed source.
  Exact runner-only corrections can recover through ordinary Resume; review charges, saved allowances,
  approvals and history remain intact, including renewed default limits on same-turn restarts (#2096).

- A direct connection's OpenRouter provider defaults to `https://openrouter.ai/api/v1`, its real API
  base, and VS Code's Connections view runs a multi-provider connection's `add` action in a terminal
  as it does `setup` (#2055).

- Inherited Plan Reviewer charges count once when a small plan's review policy activates. Saved false
  budget pauses offer ordinary Resume when the existing allowance still has room, preserving review
  limits, reported usage, history and plan approval (#2087). New unapproved model interpretations of
  feedback also remain correctable without treating them as the person's own words (#2085).

- Manual C4 qualification composes preparation and reboot request deadlines within the existing
  global cap, retains bounded fixture progress, and collects read-only diagnostics before cleanup.
  Both failed qualification attempts remain failed; literal reboot proof is still pending (#1881).

- The manual C4 qualification reports named admission errors before setup and explicitly uses TCG
  for its disposable Linux guest. It retains accelerator/phase timing and never publishes PASS
  before guest cleanup succeeds; literal reboot proof remains pending (#1881, #1886).

- At a single option question, the terminal chat sends a typed correction through the core's offered
  feedback action with its existing fresh-context checks. Exact/default/numeric choices remain answers;
  no feedback action is invented when the view offers none. Corrections no longer require leaving the
  TUI for `--feedback` (#2078).

- Every role's stage launch fits its reasoning effort to the variants its model declares through one rule
  (`autocode_route_fit`), so a derived tier — the Plan Reviewer's reduced depth, the Builder's light first
  attempt, an escalation rung, a route answer or `--single-model` — no longer reaches a variant the model
  does not serve (GLM 5.3 declares low, high and max, not medium). A runner-chosen level moves to the
  nearest declared variant and the move is recorded in `effort_fits`; a level a person named is refused at
  the launch with the flag that changes it; a model with no listing is recorded as `unverified` instead of
  guessed. The access preflight now probes every billing-routed saved role at its own level, not only
  automatic routes, and a passing probe certifies that level for later fits (#2057).

- An approval from an earlier turn no longer makes new criterion IDs in the current draft count as
  approved. The Planner can correct its new examples while retaining their source quotes; criteria
  actually approved or edited by the person, proof selectors and incomplete legacy history stay
  protected. The final revised plan still requires approval (#2076).

- Planning, independent plan review and report repair now name the saved repository regression reference.
  A same-chat follow-up does not reset that commit: an existing regression may pass in today's fixed
  workspace and still fail on the original reference. The guidance retains fresh runner proof and
  exact-plan approval instead of requesting duplicate tests or historical-proof reuse from that fact alone (#2074).

- Requirements scans an identical follow-up source once when it is both the current task and saved
  feedback. Planning and repair checklists and missing-coverage diagnostics no longer repeat those
  obligations; the source journal and all distinct requirement checks remain intact (#2072).

- The channel bridge daemon takes its single-instance lock through `autocode_util.lock_file`, so the bridge
  loads and runs on native Windows. Before, a module-level `fcntl` import failed at load there (#2035).
- A base whose prose is a non-Markdown document in the design workflow's directory
  (`docs/design/feature.rst` or `.adoc`) is no longer admitted as a document-only base, so it needs the
  ordinary passing-test evidence again. The wider data-file list added for #2036 admitted `.rst` and `.adoc`
  anywhere; the design workflow writes Markdown, so a document in another format there is not its output.

- A Requirements report that copies a coverage-checklist sentence exactly, as its prompt says, is no longer
  refused as citing text the brief does not hold. The checklist adds a period to a Markdown heading and
  shows a hard-wrapped sentence's line break, which models write as a space; the quote check now maps such a
  quote back to the brief's own characters and saves that text. A quote no source holds is still refused,
  but the refusal now names every such requirement at once, shows the closest sentence in the brief, and
  says to copy it exactly or remove the requirement. Before, each repair repeated the same quote and the
  run paused as invalid output again on every resume.
- The Completion Reviewer no longer runs again and again on an unchanged source after the AutoResolver's
  diagnosis was answered. A repeated block on an already-diagnosed source now holds the run (`RESOLVER_PENDING`,
  with a stop reason naming the existing diagnosis) instead of scheduling the same review without limit, and a
  regression proof of the current source that failed once is replayed once before the Completion Owner reviews,
  so a single flaky test does not drive rework. See `docs/bugs/2026-10-25-repeated-completion-review-after-diagnosis.md`.

- Every place that judges whether one model may check another's work now uses the one family rule in
  `autocode_model_identity`. The Plan Reviewer stream fallback, the run scorer's independence check, the
  model catalogue's suggestions and the stuck-job Investigator's route each kept an older copy that grouped
  only GLM and MiMo, so the fallback could let GPT-6 Sol take over reviewing a plan GPT-6 Luna drafted, or
  one Claude route check another's build, while `score_autocode_run` still reported the run as independent.
  All four now agree with dispatch: GPT tiers are one family (2026-10-20), Claude is one family, and a gateway
  spelling of a model is the same model.
- Stages on `anthropic/claude-sonnet-5-5`, `anthropic/claude-haiku-4-5` and `xiaomi-token-plan-sgp/mimo-v2.6-flash`
  are now priced (`tools/autocode_prices.json`, as of 2026-10-25). Live runs recorded their tokens with no rate, so
  the run's spend left them out and a `--max-cost-usd` cap could not count them. The two Claude ids take the rates
  of the rows they alias; MiMo 2.6 Flash takes Xiaomi's pay-as-you-go price.

- A permission question now says so before the person answers when none of its choices can do anything.
  A greenfield run's completion gate offered "complete base-side collection evidence runner-side" as an
  equivalent outcome, and nothing in the runner implements it: choosing it recorded the decision, popped the
  request, resumed execution and spent two more validation rounds returning the same findings. A choice
  bound to no setting now states that it changes nothing and names the actions that do — `--feedback`,
  `--close-finding`, `--edit-goal` with `--approve-goal` (#2041).
- A new chat no longer reports its own start as a status outage. `--status` exits 2 only while the run
  being created has no state file yet, and the client called that "Status unavailable … Last view is
  stale", followed a second later by "Status available again". Only those two lines wait for a run that
  has answered a read before; the tab state and the observation still record every failed read (#1998).
  Its working line and `/details` also stopped claiming a snapshot was retained before any read showed
  one, which a cold start reaches in its first second.

- The live agent log shows one line per kind of opaque streaming receipt, with the parts it stands
  for, instead of a row per part. A backend that sends no reasoning text filled the pane with identical
  "text unavailable" lines and buried the tool calls `/live` exists to show (#1999, #2002).
- Ctrl-← and Ctrl-→ switch chat tabs on terminals whose terminfo names no extended key, such as tmux's
  `xterm-256color`. They were recognised only by terminfo name, so the raw Escape tail fell through and
  the composer filled with `[1;5C` instead of moving tabs (#1997, #2001).

- A number typed at a pause's yes/no that only *prose* tells the person to raise no longer vanishes. The
  time-limit pause reached through an AutoResolver hold names a plain `--resume-paused` and advertises no
  `--max-seconds` entry, so typing the total it asked for was consumed as a decline and the run stayed
  paused while the person believed they had raised the bound. The chat now says the number set nothing and
  names the command that would: it still takes no action the view did not name (#1950).
- Time a run spent waiting for the person is now measured. Each question, plan approval or other request a
  person answered counts from when it became answerable to their response, under `efficiency.time`'s `waiting`
  category, so it is kept apart from execution time. The category had no source before (#1867 S1d).
- `cost.breakdown.by_billing` groups a run's spend by how each stage's model bills (subscription, pay per token
  or unknown), so an API-equivalent estimate for a coding-plan stage is no longer indistinguishable from a
  metered one. The provider billing table moved from `model_catalogue` to `autocode_role_route` so the cost
  view can use it; it is still one table (#1867 S1b).
- Cost per accepted task is no longer always unknown on coding-plan routes. `efficiency.unit_metrics.spent_usd`
  divides the run's own spend (`cost.spent_usd`: reported where the provider reported, else the dated-table
  estimate) by the accepted deliveries, and stays null with a reason while any stage is unpriced, partial or
  running. `reported_usd` is unchanged (#1867 S1c).
- The status-view schema now requires the eight fields the view always returns (`workspace`, `run_dir`,
  `planning_depth`, `pause`, `package`, `tool_containment_backend`, `changes_by_criterion`, `dev_server`), so
  removing one fails the JSON contract test, and a new always-present field must be added to the schema
  (#1867 S1f).
- A price table update no longer rewrites what earlier stages cost. A row in `tools/autocode_prices.json`
  can keep the rates it replaced in `history`, each with the date it stopped applying, and every stage is priced at
  the rate in force on the day it finished, so a resumed run's spend and money-cap decision stay as they were.
  `cost.breakdown.price_bases` lists the rates used (#1867 S1a).
- `efficiency.repeats` in the status view now counts a check the runner executed again although the same
  obligation already had a completed receipt, with its reason (a changed environment, a failed earlier attempt, or
  an approved command that always runs). The `repeat` observation was defined but never recorded, so the count was
  always 0. The scheduler's execute record names the earlier attempt as `previous_attempt_id` (#1910).
- A Completion Reviewer can no longer mark a task complete while its own source verdict says FAIL or names an
  uncovered sentence of the original request. The verdict was required but never read, so the reviewer's own
  finding was dropped. Such a report now goes back through the bounded report repair for one consistent answer:
  a PASS verdict, or a REWORK that covers the sentences. A report for another contract or task still pauses as
  before (#1909).
- The documentation no longer says a quota stop never switches models: on a run that chose its models
  automatically, a quota, content-filter or output-limit stop moves the role to the next qualified model on
  its own and asks only when none remains, as it has since #1426. The `--adaptive-planning` help and CLI
  reference no longer promise the Requirements skip #1860 removed, `docs/cost-reporting.md` points to the
  comparison rates where they are, and the status-view schema now lists eight fields the view already
  returned, including `planning_depth` and `pause` (#1905).
- A run paused with a repeated failure whose report repair is spent no longer tells the person to authorize an
  inspected retry that its own gate then refuses. A resume now reconciles the repair first: an exhausted or
  unlaunchable one is archived before the unchanged-failure hold, so the retry that hold names is admissible on
  the next resume, and a repair with an attempt still queued dispatches its report-only repair instead of being
  held as though the resume restarted the failed work (#1899). Rejected reports stay in the archive, and neither
  path authorizes a fresh execution attempt.
- A bug fix no longer stops at `PAUSED_ACCEPTANCE_TESTS` when a `test:` case its own plan added already works. That
  case goes back to plan review relabelled `guard:`, as in a build; only the Investigator's reproduction passing
  today still pauses the run, with a message saying the diagnosis and the code disagree (#1868).
- A brief that names the report it fixes ("Fix issue #474 ...") no longer dead-ends plan finalize: the source-trace
  audit no longer treats an issue or pull-request reference as a value the criteria must repeat, while a value
  stated beside it ("process exactly 7 rows") still has to survive (#1874).
- A run paused with a repeated failure no longer names `--retry-failed-stage` while the attempt or report
  repair behind that pause is unreconciled, which its own CLI refuses ("Reconcile the active attempt or pending
  report repair before authorizing a retry"). The pause now says why the retry waits, in `needs.retry_unavailable`
  carrying that same reason, instead of dropping the retry and implying a resume answers it (#1897). One
  predicate (`autocode_recovery_limits.repeated_failure_retry_refusal`) now feeds the CLI's gate and both command
  projections, replacing the hand-written set behind the view's naming, which disagreed with the gate about
  `uncertain_artifacts`: refused by the CLI, still named by the view. The resolver's own advice keeps its separate
  and broader key set for now — a divergence that predates this fix, not one it removes.
- A Validator report that passes its own checks but leaves the declared human-review rows unverified without the
  proof completion requires is now rejected at that gate, and the bounded report repair names the gaps to fill
  without rerunning a command or inventing an approval. Previously it was accepted, completion then refused to
  offer the person's review, and the run deadlocked. A completion-gate pause raised while applying an accepted
  result now pauses under its own status with the gate's reason, with no failure record and no Investigator; the
  report is set aside so a resume starts a fresh attempt instead of re-applying it against the same gate (#1851).
- A new human follow-up gets its own default planning-review allowance while preserving cumulative usage
  and explicit user-selected bounds. Inherited criteria can be retained by hash instead of paraphrased,
  and default-flow final reviews return a hash-bound verdict rather than copying the full plan again. Ordinary
  contract, source, dependency, permission and user-approval checks still run after expansion (#1853).

- The CLI's usage line names the command that was run on Python 3.14 too, where argparse otherwise names how
  Python started (`python -m unittest`); `tests.test_cli_surface` failed on every Python 3.14 checkout.
- A PASS Validator report that cites a nonzero check is no longer sent to bounded report repair, which cannot
  rerun a command or change an exit code. The rejection names the failed check and the exit-0 rule, so the stage
  runs again with a successful execution instead of spending two guaranteed-futile repairs (#1852).
- The terminal chat no longer repeats a stage's progress line when it only flips between "working", "finished"
  and "Next:" with unchanged counts. A stage's first line is said once; the next is when its counts or the stage
  itself change (#1844).
- A malformed original-brief observation in an otherwise non-blocking first plan review now goes back to the Reviewer through bounded report repair, instead of sending the Planner through an unnecessary revision and another review. Duplicate, unknown, missing and invalid proposal bindings remain rejected; genuine draft errors still go to the Planner (#1839).
- A planning revision no longer loops between the reviewer's blocking concerns and a protected draft contract.
  The Planner may correct or drop its own `agent_proposed` assumption without declaring a permission change, and an
  unapproved criterion it may reword may correct its unmarked verification in the same revision; a runner-checked
  proof still cannot become a plain command. Text saved from the person's answer, feedback or delegation stays
  theirs: rewording or dropping it is refused and, even in an unapproved draft, becomes one question naming the
  proposed text (or that the assumption is dropped) instead of a generic pause and report repair. A resumed stage
  now carries the rejection it is resuming from in its handoff, and the planning prompts state the same allowances
  the guard enforces instead of telling the Planner to ask the person about its own draft wording.

- The terminal chat live log now shows an honest streaming activity indicator when Kilo supplies hashed progress without prose, instead of claiming no agent is working. Actual prose replaces the indicator when supplied; hashes and tool output stay out of the display, and supervision checks remain enforced (#1837).
- On a finished run, a saved step's `restore` is no longer explained as "Pause after the current step": nothing is running, so the status view's `code_checkpoints.blocked_reason` now says a finished run cannot go back to a saved step, that its steps can still be compared, and that a follow-up changes the code. The terminal chat's `/undo` shows that text (#1643).
- The chat's recent steps no longer show "Orchestrator attempt stopped" on a clean run. The Orchestrator's dispatch launches no process and records no exit code, and that absence was read as a failed exit; a model stage with no exit code still reads as stopped (#1643).
- A small-brief run no longer stops before the final review of a revision that answered the Plan Reviewer's blocking
  concerns (#1815). Under the two-call total (#1564) a live `--skip-to-build` run spent both calls on challenges, the
  Planner revised, and the run waited for a person with nothing left but that review. The runner now allows that one
  final review once per run; a limit you set (flag or config.toml) is never raised. The planning-budget pause now
  names `--resume-paused --planning-review-call-limit N` and `--feedback TEXT`, and its question says "a limit
  AutoCode set by default" instead of "internal_default".
- A complete Requirements handoff and its repair now agree on `source_refs` (#1822). A handoff that states
  behaviors or acceptance tests must cite at least one existing workspace file; an empty list is valid only while
  it asks clarifying questions, and runner-owned paths such as `.autocode/` are never citable. The Requirements
  stage prompt and the repair handoff share one rule, and a Requirements repair names the citable workspace files.
  A greenfield repair had repeated only the validator error, then cited an archived `.autocode/` log. The workspace
  inventory no longer lists tool caches (`.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`) the citation check refuses.

- The `greenfield-todo-cli` brief now says the listing's status word is printed inside literal square brackets (`1 buy milk [open]`), as its oracle and its `unbracketed-status` broken variant already required. Before, a model could read `[open|done]` as usage notation, ask, and take its own "bare word" default. The scenario harness also classes a `PAUSED_PROVIDER_UNCERTAIN` stop as a provider failure rather than a safety stop (#1794).
- A planner report that resolves a requirement conflict nobody recorded is now rejected with an error that lists the recorded conflicts, or says none is recorded and `conflict_resolutions` must be `[]`. The report repair sees only that error, so it no longer guesses new requirement-ID groupings until its repairs run out (#1823).
- The terminal chat's startup run picker now lists runs as `/runs` does (#1754): by their request's title instead
  of the run directory name, newest first, and under the number `/runs` gives each one, so a number means the same
  run in both. A finished run in between leaves a gap (`Pick one (1, 3), …`).

- Preparing a launch no longer starts `git` to find the global ignore file (#1630): it reads `core.excludesFile`
  from git's config files, so a launch that is refused before it starts runs no process at all.

- A read-only stage that compiles Python in the workspace no longer pauses the run as a source edit (#1630).
  The exclusions AutoCode wrote to the project's `.git/info/exclude` never reached a provider's snapshot
  repository, which has its own git dir; the runner now names its own excludes file through the provider's
  environment (`core.excludesFile`), for Kilo as well as OpenCode, and the read-only guard and the exclusions
  share one predicate. The user's global ignore rules are kept. `docs/bugs/native-snapshot-excludes.md`.
- Leaving the full-screen terminal chat at its first question (Ctrl-D or `/quit` at the run picker) no longer leaves
  the whole run list on the terminal (#1755). Before any conversation, only what the chat said after its last
  question, such as `Nothing started.`, stays behind.

- A criterion change the Plan Reviewer asked for, which the runner refuses without the person's say, is now the
  person's question at once instead of a report repair (#1630). In a plan nobody approved, when a blocking concern of
  the saved review names the criterion, the refusal becomes the existing rewording question (#1691), naming the
  concern and, when it changed, the proof; `Accept the new wording` lets the next revision cite the answer, `Keep the
  approved wording` sends the Planner back with the refusal's hint. Two live revisions had spent two repairs each on
  this before the Planner asked the same question itself.
- The terminal chat's banner, `/engine` and `/connect` now agree on what new chats use when the user config sets
  `default_provider` (#1756). The banner named the default connection by its id, `/engine` marked OpenCode current
  and `/connect` marked nothing. All three now read one rule (`autocode_chat_setup.backend`): the banner shows the
  connection's label, `/connect` marks it, and `/engine` says new chats use that connection.

- A Linux `kilocode` launch now refuses a Kilo other than the qualified 7.8.3 before any spend (#1739). Restricted
  read-only and planning stages already refused another release, but only when containment ran, after the run had
  started; the version is now checked at the same point a launch would reach the model. macOS keeps any Kilo release:
  it has no kernel shell, so its checkers use Kilo's own read tools and shell with edits denied (#1766), and a pin
  there only refused a newer install for no benefit.

- Switching tabs in the terminal chat (`/tab`, Ctrl-←/→) no longer draws the chat switched to as working when it is
  waiting for the person or done (#1757). The tab kept no state until its status was read again; it now keeps the
  state last read for it.

- A running chat no longer says `Working on your request…` twice in a row when the status view's notice
  briefly clears between stages (#1807). The terminal chat says an identical notice once per turn and still
  shows the progress lines underneath; a different notice, such as a pause, is still said, and the notice is
  said again once the run carries on after waiting for you.
- A multi-line bracketed paste into the full-screen terminal chat no longer doubles each line break (#1758). The
  terminal turned the pasted CR of each CRLF into NL before the chat read it; the chat now keeps CR as typed
  (`curses.nonl()`) while it is open and restores the terminal's setting when it closes.

- Before a chat is open, the full-screen terminal chat's `/new` and Ctrl-T now say `This is a new chat: type what
  you want done.` (#1759). `/new` answered `/new is not available right now` and Ctrl-T `Tabs switch once a chat is
  open`, though the client already had the right reply; `/new` is now offered in the `/` menu there too.

- Typing `autocode` in a new shell after the README's virtual-environment install answered `command not found`
  (#1761). The README and install guide now say the activation lasts for one shell and name the lasting fixes
  (`pipx install --editable .` or the venv's `bin` on `PATH`), and `autocode doctor` has a `path` row that warns,
  without failing, when `autocode` is not on `PATH` and names the directory to add.
- A provider connection that OpenCode marks retryable now gets its one no-effect retry even when it names the loss
  only generically (`Network connection failed`, with empty `code`/`syscall` and no HTTP status) instead of stopping
  as `PAUSED_PROVIDER_UNCERTAIN` (#1797). The provider's own retryable flag, a read-only stage, an unchanged
  workspace and no written files are still required; empty errno fields no longer hide the flag.
- A refused revision of a criterion now says what to change (#1630). Rewording a criterion in a plan nobody approved
  names the request quotes it dropped, and replacing a `test:`/`guard:` proof with an unmarked command says to keep a
  named test and put an aggregate run in its own criterion. Both refusals were right, but said only that a user answer
  was missing, so two live revisions spent two report repairs each and then paused. No refusal is loosened.
- The terminal chat shows every Requirements question, not only the first (#1792). Every question shared one chat
  message id, and the client shows an id once, so a second question stayed hidden behind a bare `You:` prompt and
  the person's reply answered a question they never saw. Each question now has its own message id; the chat prints
  the question its prompt waits on, waits while Requirements is still working on a reply, and repeats the question
  instead of a bare prompt when a reply has not been taken up.
- The terminal chat says a running run's notice (`Working on your request…`) once per state instead of repeating it
  every time the progress line changes, and says it again after it clears and returns (#1798).

- A Planner that declares a rewording while leaving the protected criterion or list entry unchanged no longer
  creates a human wording-choice question (#1791, #1793). Inconsistent change metadata now follows the existing
  report-repair path. Genuine protected wording changes still require the person's decision.

- A recovery novelty hold whose AutoResolver request is not yet published (`RESOLVER_PENDING`) now names the
  scoped retry, `--resume-paused --retry-failed-stage`, as its next command and recovery-card action (#1770). The
  status view offered a plain `--resume-paused`, which only held the run again, and the retry was named only in
  prose a thin client must not parse. The view names it only where the CLI would admit it: nothing unsettled, the
  hold's own status and no different pending decision. The view and the CLI now share that one admission rule, and
  when the retry cannot be given yet, `needs.retry_unavailable` says why instead of implying a resume will do. The
  CLI still rechecks the hold's source, settings and scope binding.

- A first project whose pinned base holds only a README, a manifest and an empty test package can now complete
  (#1783). The preservation gate accepted only the root README.md, Markdown, .gitignore and empty files, so a base
  holding `pyproject.toml` was reported as having no complete passing-test evidence and the run could never finish,
  even though the base had no executable source. A project, dependency or license manifest (such as
  `pyproject.toml`, a lockfile or `LICENSE`) is now accepted when no nonempty file in the base is code or a test
  path, and the proof records that the base has no source to preserve; a base that holds source still needs
  passing-test evidence, and other non-empty files still need preservation.

- Concern-only Plan Reviewers now receive contract-authoring policies as rules to audit,
  with instructions to report concerns rather than return or edit contract fields their
  report schema forbids (#1808). Contract-author prompts and the approval/validation gates are unchanged.

- Routine recovery now uses a bounded failure streak between valid saved provider stages (#1820),
  preserving attempt history and usage. Proven legacy run-wide exhaustion offers ordinary Resume
  without another slot grant; inconsistent history and all independent admission gates stay held.

- Planner revisions can send only changed engineering fields against the exact saved plan, retaining
  unchanged criteria and validated requirement traces before ordinary coverage/authority checks. This
  avoids forced whole-contract rewriting; full reports and older saved repair schemas remain supported (#2374).

### Deprecated

- AutoCode's own direct API-key connection is retired (owner decision 2026-10-30, #2049) and is removed
  in the next release. AutoCode offers four backends: Claude Code and Codex as engines, OpenCode and
  Kilo for every other account and API key. A new run never chooses the direct connection on its own,
  `autocode connections list` shows it only once configured, `connections setup` and `connections add`
  print the notice and where keys go, and `doctor` points API keys to OpenCode or Kilo. A configured
  connection and `--provider autocode` keep working until the removal.

## [0.8.2] — 2026-10-21

### Added

- A live agent log in the full-screen terminal chat (owner decision 2026-10-21). While AutoCode works, a pane under
  the conversation shows what each running agent is thinking and doing (reasoning, messages, commands, edits and tool
  calls), led by the agent's name, with each parallel Builder under its own; the composer stays usable below it.
  `/live` hides or shows it and `/live NAME|thinking|messages|tools|all|off` filters it. It reads the status view's
  new additive `chat.log`; prose is one bounded, redacted line and tool output is never copied.

- The status view's `cost.breakdown.unpriced` says why each finished unpriced stage has no cost (#1713):
  no token counts recorded, no model identified, or no rate for its model, naming the models without a rate.
  The counts are stages, never a guessed amount, and the known spend and cap are unchanged.

- Chat everywhere (#1731, step 2). In a terminal, `autocode-issue start` and `continue` open the run's chat when it
  needs you (`--chat`/`--no-chat` to choose), and every waiting step they print starts with that chat command. A
  `--goal-file` load says to review and approve it in chat. A project's `autocode runs` (and the terminal chat's
  `/runs`) lists its autocode-issue worktrees' runs too.
- `--skip-requirements` and `--skip-to-build` for an unattended worker (#1731, owner decisions 2026-10-21). The first
  answers each delegable Requirements question with its proposed default, recorded as delegated, and still runs the
  Planner and Plan Reviewer and waits for a person's plan approval. The second also approves the plan once the Plan
  Reviewer has finalized it and goes on to build; the approval is recorded as the person's choice, marked
  `source: skip_to_build` in the status view. A question with no safe default always waits for a person, and without
  `--skip-to-build` AutoCode never approves its own plan.

### Changed

- Every Planner has a shell (owner decision 2026-10-21). On OpenCode and Kilo, planning stages had read tools only, so a
  Planner worked out the exact values its examples state by hand; a replayed one derived IEEE-754 bits for a
  temperature conversion. They now get the shell the read-only checkers already get: the kernel-contained one
  (Seatbelt on macOS for OpenCode, bubblewrap on Linux), which also cannot read the run's private state, or on macOS
  Kilo's own shell with edits denied and any source write put back. `--allow-uncontained-tools` covers planning like
  every other stage. Codex and Claude Code Planners already had one. Planning report recovery still has no tools.
- A `kilocode` run's default stuck-stage Investigator is one of the run's own direct routes, the first outside the
  stuck stage's model family, never the Kilo Gateway's Claude it used to be (#1630). A gateway (`kilo/`) model now
  needs `--investigator-model`; a run on GLM-5.3 and GPT-5.6 Sol without the flag had sent it to the gateway.
- Planning handoffs for the stages that write criteria now split each source into numbered sentences
  (`source_sentences`, ids like `task:0#3`, with the requirement rows each sentence supports), and a criterion may cite a
  whole sentence by putting its id in the citation's `quote` (#1630). The runner replaces the id with the verbatim sentence
  before any check, so saved contracts, the seal and the source log are unchanged. A verbatim quote still works, and a
  span inside a sentence still needs one.
- Replies that only steer a question the runner wrote are no longer sources every plan must quote (#1630):
  `plan` to the Requirements review, and `Accept the new wording` or `Keep the approved wording` on a rewording
  question. They are registered once, by the runner's own question ids, in `autocode_control_replies`; a correction
  typed to the same question, or any answer to a model-written question, is still a source. The reply stays in the
  source log and ledger, and contracts that already quote it keep verifying.
- The runner now names the brief sentences a Planner draft's criteria leave uncited (#1630). The next stage's
  handoff lists them as `uncited_source_sentences`, the Plan Reviewer must raise each or place it out of scope, and
  a revision that leaves one uncited which the review did not excuse is refused before any reviewer call. A first
  draft is never refused. The status view's `planning_depth.uncited_sentences` shows the count.
- The model-access probe costs a few hundred input tokens instead of ~18k (#1744). On OpenCode and Kilo it runs as a
  bare agent with no tools and a one-line system prompt (Kilo 19,053 -> 627 input tokens, OpenCode 17,672 -> 218),
  and the Resolver's own model is probed only before the first stage that runs it. On a small task the probes cost
  $0.26 of $1.31, most of it on GPT-6 Astra.
- The stuck-stage Investigator on OpenCode is GLM 5.3 whenever the stuck stage runs a GPT model, not only GPT-6 Sol:
  GPT models are one family, so GPT-6 Sol no longer diagnoses a stuck GPT-6 Luna Builder.
- The automatic model switch after a quota, content-filter or output stop (#1426 step 9) leaves a model the
  person pinned with `--<role>-model` alone: that stop asks for the next model, as every stop did before the
  switch existed. Automatic selection's own choices still move within the run's permitted set.
- Automatic model selection prefers GPT-6 Luna at medium effort as Builder (owner decision, 2026-10-21; high cost
  twice the time and money on the measured task), then GPT-6 Sol, then MiMo v2.6 Flash
  (provisional), then Claude Opus 5.5 (provisional), then the cheapest of GLM 5.3, MiMo v2.6 Pro and DeepSeek (owner
  decision, 2026-10-20, for pay-per-use companies). On ladder-07 on Kilo the task passed 9/9 with each: Luna medium
  16.3 min for $1.05, Sol 16.4 min for $1.14, Luna high 34.6 min for $2.58 after one Tester send-back, and MiMo
  v2.6 Pro 34-46 min for $1.02-1.07. GLM checks an OpenAI build as Tester and Completion Reviewer.
- OpenAI's GPT models are one family for verifier independence, as Claude's are: GPT-6 Sol no longer tests or
  reviews a GPT-6 Luna build on Kilo, OpenCode or a custom provider (owner decision, 2026-10-20). The Codex engine,
  which reaches only GPT models, still lets different GPT models check each other.
- Claude models are one family for verifier independence. Before, a Claude Sonnet could check a Claude Opus's
  work, or the reverse, on Kilo, OpenCode or a custom provider, because only GLM and MiMo counted as families.
  The built-in Claude Code engine is unchanged: it reaches only Claude models, so its default routes (Sonnet
  producing, Opus checking) still run, and a model still never checks itself.
- Automatic model selection no longer chooses MiMo to review a plan. The Plan Reviewer is GPT-6 Sol when the
  ChatGPT login is connected, then Claude Opus 5.5 (provisional), and with neither the run stops and offers those
  logins (owner decision, 2026-10-20). On ladder-07, GPT-6 Sol reviewed in 43 s with three substantive concerns
  where MiMo v2.6 Pro took 526-890 s and 32-45k reasoning tokens, and twice ran out of output. Qualification
  entries may carry a `preference` that orders a role's models before billing and price. The Completion
  Reviewer, the final gate, likewise prefers GPT-6 Sol when connected, with GLM 5.3 as its fallback.

### Removed

- `autocode program` and `autocode --program-guidance` are gone from master, so every task follows one flow:
  Requirements, a plan you approve, Builders, Tester and review, in one run. A large task gets more milestones in
  that run, not separate workstream runs. The program code, its tests, its guide and its two scenarios are kept
  unchanged on the `archive/program` branch (master at 5ee3435) to bring back if a real project needs them.
  Clean-up still keeps worktrees an older program owns, and agents are still denied `.autocode/programs`.

### Fixed

- A permission answer now resolves the findings its published request names (#1783). The answer read finding ids
  only from the question's `payload`, which no runner question ever carries, so a question that named blocking
  findings closed none of them. It now reads the published request's `finding_ids` as well, which is where the
  validation-only stop puts them, and still accepts the legacy question payload. The completion gate's
  preservation requirement for a first project is unchanged (#1783).
- The Planner's draft-example rule no longer contradicts the unapproved-wording allowance (#1691). It said "other
  criterion changes require a saved user basis", so a live GLM revision that fixed a fixture value at the Plan
  Reviewer's request declared it as an example correction, which the guard refuses for an input change (#1750), and
  spent a 143 s report repair. The rule now says an example correction is only for a stdout result, and that a
  never-approved criterion the Planner wrote may be reworded as a plain agent-proposed change.
- A spec-first run's `plan` reply to the Requirements review is no longer a source every plan must quote
  (#1630). A Planner draft that cited every sentence of the brief failed the Plan Reviewer's source-trace seal
  for leaving the single word `plan` uncited. The reply stays in the run's source log, and contracts that
  already cite it still verify.
- A criterion quoting a hard-wrapped brief is no longer refused as a misquote (#1777). Every live GLM Requirements
  report on ladder-07 quoted a sentence with a space where the brief breaks the line, failed "without quoting it
  verbatim" and spent 100-151 s on a report repair. Quotes now match with runs of whitespace treated alike; any other
  difference is still refused.
- Kilo runs on macOS get past the Builder again (#1766). Since #1739 a read-only Kilo checker required Kilo 7.8.3's
  Linux kernel shell, so the Tester was refused on every Mac. On macOS it now keeps Kilo's read tools and shell with
  edits denied, a source change is put back after the stage, and the run says so; Linux keeps the kernel shell.
- A report repair of an Analyst, Investigator, Designer or Design Reviewer report is now told what a `probe` is
  (#1769). The repair prompt carries the report schema, where a probe is only a string, and a model that guessed
  wrote its own event ID there; the runner handed it to the shell, got `exit 127` and rejected the whole report,
  costing a paid call for an error the model could not read back as a rule. A probe that is a reference rather
  than a command is now refused with the rule itself, before anything is run.

- An adaptive plan the Plan Reviewer approved, but the runner could not install (for example a brief sentence no
  criterion cites), now goes back to the Planner to revise, as outside adaptive planning, with the reason in
  `planning.adaptive.approval_refused` (#1630). The review used to be rejected as invalid output; report repair
  cannot change the Planner's contract, so the run paused with no plan. Successful adaptive reviews retain
  their report in the current planning record so the runner can publish the plan for approval. `autocode capture`
  run from the Investigator's scratch copy also accepts the project's own `.autocode/evidence/...` path its instructions name,
  instead of refusing it and costing model turns.
- A Planner revision that rewords its own unapproved criterion and the way that criterion is verified, backed by
  a saved user answer, is accepted (#1764). The #1691 allowance for the Planner's own wording also swallowed the
  declared change, so the guard refused a correction you had already authorized and the next repair put the
  contradiction back and asked you about it again.

- A Planner's change that declares an example correction (a stdout count fixed by a receipt) is judged by the
  example rules alone again. #1691 let a Planner reword its own unapproved criterion, and that allowance also
  passed a receipt that changed the example's input as well as its output, so a plan could reach approval with
  a new input. The same change declared as a plain rewording is still the Planner's own to correct.

- VS Code chat: while you read older messages, the Latest button now names the step running now
  ("↓ Now: Tester working") and follows each status read, so a stage change is visible without being moved to the
  bottom (#1711). It returns to "↓ Latest messages" when no step is running.

- The Builder's working diff (`checkpoint --working`) offered during a same-chat follow-up no longer refuses with
  "Checkpoint identity or approved plan changed" once the follow-up's plan is approved (#1712). It still verifies the
  saved step's receipt, commit and run; restoring a step still requires the plan approved now.

- On a Codex run, where every model is a GPT model, the model-route advisory reports two roles that a saved
  change made share one model (`gpt-5.6-terra / gpt-5.6-terra`) instead of staying silent because the GPT
  family was already shared. Sharing is read as verifier independence reads it: one model on an engine that
  reaches one vendor, a family elsewhere.
- A cost cap, time limit or milestone budget changed at a novelty hold restated the stop reason with the old
  "Stage costs: ..." sentence (#1728) and the budgets after it kept alongside the new ones, so every change
  added another "Active time" sentence; the restated stop now carries one copy of each.
- Saved-run replay accepts the Builder's recorded effort origin. #1727 began recording `effort_origins.terra`, and
  replay export refused every new recording ("Recording reviewer effort origin is invalid"), which turned
  `tests.test_saved_run_replay_cli` red on master. Replay validation now allows `plan_reviewer` and `terra`, each
  with `user_explicit`, `runner_default` or `auto_selected`, and still refuses any other role or value.
- A small clear brief's plan-review total (#1564) dead-ended planning when AutoCode settled the reviewer's final
  technical question itself: planning restarted for the redraft, but the new cycle carried the spent 2/2, so the
  redrafted plan could never be reviewed and the run waited for a person (live, 2026-10-20). A restart caused by
  AutoCode's own answer now renews the allowance once per run; a second one still stops.
- The low-effort first Builder attempt (#1710) no longer overrides an effort the person chose. A run started with
  `--terra-reasoning-effort high`, `--reasoning-effort high` or a project effort setting ran its first attempt at
  `low` anyway, which is also what had turned master's `tests.test_planning` red. The Builder's effort provenance
  is now recorded like the Plan Reviewer's (`effort_origins.terra`): only the runner's or selector's own default
  is lowered, and a saved run with no recorded provenance keeps its effort. Also annotates the new
  `conversation_only(state)` as `RunState`, which had pushed `tests.test_run_state`'s ratchet one over.
- A vague request no longer stalls at its first step on the default flow. A Requirements handoff that has only
  questions so far (no behaviors or acceptance tests yet) was refused as invalid output unless the run was
  `--spec-first`, and a person had to resume it; it is now accepted on every flow, the run stops for the answers
  with the handoff's own questions, and Requirements runs again with them.
- 0.8.1's keep-awake (#1717) spawned `caffeinate -w PID` as a child. A supervised CLI's keeper (the scenario
  harness's owner lifeline) found it alive at discharge and SIGKILLed the CLI, so every macOS scenario run ended
  `INTERRUPTED_UNGRADED — start exited on signal 9`. The controller now takes the `PreventUserIdleSystemSleep`
  assertion in its own process through IOKit, which the kernel releases when the process exits. No child remains.

## [0.8.1] — 2026-10-20

### Changed

- Requirements conversation reports use a smaller output contract without unrelated test-verdict and command-receipt instructions; the model, session and structured handoff stay unchanged.
- A small approved plan's first Builder attempt runs at low reasoning effort (#1710, owner decision): one milestone
  and at most four files. A small `peek()` feature's Builder spent about 555 of 786 s reasoning at medium. Any
  earlier attempt at the same task (rejected report, failed check, Tester send-back) brings the configured effort
  back. Planning roles, the Tester and the Completion Reviewer are unchanged. `AUTOCODE_LIGHT_BUILDER=0` turns it off.
- A Tester check that cites a capture receipt may give `command` null, and the runner copies the command from the
  receipt and verifies it as before (#1710). The Tester no longer retypes every command, about 9 KB of a 20 KB report.
- Passed tool checks are now reused for an hour within a run (was 10 minutes; owner decision).
- A chat turn no longer re-runs the tool's version, model-list and login checks it already passed in this run:
  a successful check is reused for 10 minutes, keyed by the exact command, folder, environment and tool
  executable, so an upgrade or changed setting checks again. On Kilo this saves about 6 s per follow-up message.

### Fixed

- The terminal chat's Requirements line kept showing the first short reply after a later one arrived, and a
  reply being written showed at most one new piece every 2 s. The newest reply now replaces earlier ones, and
  while it is still changing the chat reads it every 0.25 s, going back to the ordinary pace once it has not
  changed for a few reads, so a model running tools between messages does not keep `--status` running nonstop.
- A Mac that idled to sleep mid-stage stopped a live run for a person: the controller cannot supervise while
  suspended, and the provider connection reset on wake (#1717). A controller driving a run now holds macOS's
  idle-sleep assertion (`caffeinate -i -w PID`, released when it exits; `AUTOCODE_KEEP_AWAKE=0` turns it off),
  and a read-only stage (Requirements, planning, plan or completion review, Investigator) that a retryable reset
  cuts short after read-only tools or partial text is retried once automatically when the workspace is
  unchanged. The Builder and Tester keep their hold.
- Requirements chat no longer scans workspace disk usage before each reply; the copy-space gate runs when planning starts. The estimate prunes run history, caches and sibling Git worktrees before traversing them.
- A question clarifying user intent no longer triggers report repair merely because it retains a stated requirement without citing code. Complete handoffs and explicitly cited source files still require source inspection.

- Answering Requirements' greeting with "Nothing yet, just saying hello." got the honest reply (no goal, no
  question) refused as a handoff without an outcome, repaired twice and sent to the Investigator. In a spec-first
  chat, such a reply now asks the standard "what would you like to build or change" question and waits for you.
- A run stopped with "Cannot snapshot source ... git rev-parse HEAD failed" when the project held an
  untracked nested Git repository with no commit yet (a scratch `git init`). The nested repository is now
  hashed with an unborn head, so edits inside it are still seen; the project itself still needs a commit.
  The controller's own editable-source identity keeps refusing such a repository, so it never binds a cache key to it.

- `autocode` in AutoCode's own main checkout refused to start even when the running `autocode` was
  installed elsewhere, asking for a separate Git worktree. AutoCode now works in place there like in any
  other project; it still refuses only when the running controller is inside the checkout it would edit.

- `autocode` in a project that keeps an old vendored copy of `tools/autocode.py` beside its own `AGENTS.md`
  (idlecampus) refused to start as an "Unsafe AutoCode self-build". A self-build is now recognized only in a
  checkout that also has AutoCode's self-build admission module.
- A planner correcting its own wording in a plan nobody has approved yet (an expected-output literal with
  one space too many) was refused as a protected rewording that "needs a saved user answer", and the run
  spent its repair attempts restoring the wrong text. Before any approval, a criterion may now be reworded
  when it keeps every request quote it cited; once a plan was approved, every rewording still needs the
  person (#1691).
- When a planner rewords a criterion or protected item of a plan the person already approved, AutoCode now
  asks the person, showing the approved and the proposed wording, instead of repairing the report back and
  pausing as invalid output. The answer is saved like any other, so the next plan can cite it (#1691).
- A Code Review on Kilo that delivered only its allowed `review/tests/` files paused as "Repository changed
  during read-only review": the check read OpenCode's snapshot cache, and Kilo keeps its own
  (`kilo/snapshot`, `.git/kilo`). The check now reads the cache of the CLI that ran the stage.
- Planning restarts that retain consumed review calls also preserve the user's
  explicit finite allowance, including a spec-first return for guard correction.
  Restarting does not refund calls or approve the corrected plan (#1699).
- Same-chat follow-ups validate historical source exclusions against the full
  source inventory while checking current-turn obligations, avoiding a source-trace
  crash. A controller exit while applying a completed, accounted report offers
  Resume after confirmed cleanup, preserving the report and used calls (#1697).
- Wait for controller-recorded sibling completion before killing the owner in the
  guarded-worker recovery CI fixture (#1695).

- VS Code suppresses a person-wait notice while its own action automatically continues a chat;
  a genuinely stopped Continue checkpoint still notifies after that action finishes (#1692).
- The source-trace check no longer rejects a correct plan for not repeating a standard's name: "ISO 8601",
  "RFC 3339", "UTF-8" or "SHA-256" in the request is a name, not a number the criteria must restate.
  Every other number the request states must still survive (#1689).
- VS Code completion notifications say the chat finished, rather than claiming a completed run
  is waiting for the user (#1687).
- A Tester report that cited a file it read (`hello.txt`) beside its passing checks was refused whole and
  needed a Resolver step and a repair call. AutoCode now drops the extra citation when the requirement
  already cites a verified check, records the drop on the stage (`dropped_evidence_refs`, the raw report
  kept as `.reported.json`), and accepts. A requirement with no verified citation is still refused, and
  the Tester's instructions now say a project file is not criterion evidence.
- Session ownership checks briefly retry a missing initial receipt open during atomic replacement
  on Mac Docker binds; persistent absence and invalid ownership evidence still stop the run (#1680).
- A stopped step's chat notice no longer tells terminal users to "Open Run details", a button only VS Code has;
  it now says the run's details say what needs attention, which every client shows its own way.
- VS Code saved-code compare and restore buttons explain when they are unavailable while
  this chat waits for a command, instead of accepting clicks that silently do nothing (#1676).
- The chat's "New chats:" line named OpenCode even when `default_provider` chose another
  connection. `connections list --json` now marks the connection new runs use (`default: true`),
  and the line names it, for example `New chats: Full · kilo_glm_mimo_gpt`.
- When AutoCode refuses to start a new chat's run (no engine on PATH, an unsupported host), `autocode`
  now shows AutoCode's reason instead of `--status did not return a status view: … state.json`.
- The status view remains usable when a saved active-stage record is malformed: it omits the
  optional running-Builder diff action rather than raising an exception (#1671).
- A run stopped by the provider's HTTP 401 now says so in the chat (VS Code and terminal): "The
  model provider rejected the saved credentials (HTTP 401) … sign in again", instead of the generic
  "The provider ended without a confirmed result". `connections check` now says plainly that it finds
  saved credentials without testing them, so an expired key is caught when a run starts.

### Added

- Opt-in warm source snapshots (`AUTOCODE_SOURCE_HOST=1`, #1707 stage 1). A long-lived helper keeps file
  fingerprints in memory and answers every AutoCode process's source snapshot. Each new process otherwise
  re-reads the whole workspace: 2.5-3 s on a 13.6k-file project. A chat status refresh drops from 1.5-3 s to
  0.45 s. The answers are identical, and nothing is written to disk.

- Tabs in the full-screen `autocode chat`, as in the VS Code extension: `Ctrl-T` (or `/new`)
  opens another chat in a new tab, `Ctrl-←`/`Ctrl-→` or `/tab N` switch, and a tab bar lists the
  session's chats with what each waits on (working, needs you, done). Tabs switch at a question,
  so a step is never left running unwatched; the other tabs are checked and announced.

## [0.8.0] — 2026-10-19

### Added

- `scripts/homebrew_formula.py` writes the Homebrew formula for a PyPI release, pinning its
  source archive and dependencies by sha256, so a release can be installed with
  `brew install charlieanna/tap/autocode` ([Releasing](docs/releasing.md#homebrew)).
- The terminal chat now does what the VS Code extension's pickers and Connections view do:
  `/mode` and `/engine` choose what new chats start with (kept per project), and `/connect`
  lists the backends, runs a connection's check, hands the terminal to its sign-in or setup,
  or uses it for new chats. Requirements' reply streams in as it is written, the terminal
  bell rings when AutoCode needs you, and a chat opened earlier in the session is announced
  when it starts to wait or finishes.

- The terminal chat asks before AutoCode spends, as the VS Code extension does: it shows
  the core's spend confirmation and asks `Prepare plan? [y/N]` before paid planning, and asks
  `Start it? [y/N]` before starting a run whose mode can plan at once (`--mode quick`).
  Typing the review's own answer (`plan`) is confirmed the same way.
- The VS Code chat shows what the running step is doing (`chat.activity`: its commands, edits and
  tool calls, a failed one marked) and, while the Builder works, a "Show what the Builder has changed
  so far" button that runs the view's named `checkpoint --working` diff (#1643).

- The full-screen `autocode chat` keeps a history of your chats, as the VS Code extension
  does: `/runs` lists them across every project, open and finished, grouped by project (this
  one first, then by latest activity) with each one's request and state;
  `/open N` shows that chat's whole conversation and carries on there (a follow-up on a
  finished one); `/new` starts another without leaving. `autocode` mentions earlier chats at
  start, `Up`/`Down` recall earlier requests across chats, and `autocode runs --json` rows carry
  a `title`, the first line of the task (#1655).

- `autocode checkpoint --working` and `code_checkpoints.working` in the status view: while a Builder step
  runs, a display-only diff of what it has changed so far, against the newest saved step or, before any
  is saved, the checked-out commit. The full-screen chat's `/diff now` shows it (#1643).

- The full-screen `autocode chat` shows a side panel in a wide terminal: where the run is and what
  it needs from you, each requirement and task with its state, open problems, and a log of how the
  run moved. Typing `/` opens a command menu: `/plan`, `/tasks`, `/log`, `/details`, `/panel`,
  `/help`, `/quit` at a question, and `/pause` while AutoCode works. All of it comes from the status
  views the chat already reads.

- `autocode --status` carries an optional `view.chat.activity` while a supervised step works: the
  last 20 commands, file edits and tool calls of the running attempt, from its own event file
  (Codex-style items, which the built-in Claude provider also writes, and OpenCode or Kilo tool
  parts). It is display only: no prose, reasoning or tool output is copied, an attempt that is not
  confirmed as supervised shows none, and a command that exited 0 is not a passed check. The
  full-screen chat shows it in the panel's new Activity section, in the log, and on the status row,
  so a build no longer looks like one line of "working".

- The full-screen chat's panel shows what the run is doing now and its last few attempts, and logs
  each one. `/diff` lists the saved code steps and shows what changed since one; `/undo N`, at a
  question, goes back to a saved step on a new branch after asking, and the chat carries on with
  the new run. Both take only the compare and restore actions the status view names.

- `autocode chat` talks to a run in the terminal the way the VS Code extension does: it shows the
  run's conversation, asks you only for the answer, approval or reply the status view leaves to you,
  and runs exactly the command the view names. Plain `autocode` in a terminal now opens it: it picks
  up the run left open, or asks what you want done.

- `autocode chat` takes the whole terminal in an interactive session: a wordmark splash, a
  scrollable transcript with a colored label for each speaker, the current question or activity
  above a boxed composer, labeled **New chat** or **Reply**, with editing and history. `--line` keeps the line-by-line prompts,
  and scripts still get them when there is no terminal.

- New chats in VS Code offer a **Run mode**: Full (the default, Requirements first) or Quick plan,
  where a clear request goes straight to the plan. The modes and their start flags come from the
  new `autocode modes list --json`; every mode keeps plan approval, the Tester and the Completion
  Reviewer.

### Changed

- Joint-planning handoffs use compact JSON while preserving exact task and source
  values, saved decisions and commands. The retained small-task incident input is
  3,215 bytes smaller (3.38%); latency and report-delivery improvement remain
  unverified (#1630).

- New CLI and TaskRun runs select qualified models from connected accounts automatically,
  preserving explicit overrides and saved routes. OpenCode/Kilo metadata governs supported
  reasoning levels; preflight receipts distinguish levels and actual tools. Automatic
  escalation and stuck-run investigation stay inside saved accounts. Discovery shares its roster
  with admission, and installed wheels include the qualification
  table. `--no-auto-select` retains fixed defaults (#1426).

### Fixed

- VS Code shows the core’s cost counted toward the configured cap, with explicit
  partial and unpriced coverage, before the separate historical comparison estimate.
  The client does not reprice usage or change the cap (#1665).

- The full-screen chat's `/` menu reached only its first six commands with the arrow keys; it now
  scrolls to keep the choice in view (up to ten rows, fewer on a short screen). Before a chat is
  open it offers only what works without one: `/runs`, `/open`, `/mode`, `/engine`, `/connect`,
  `/help` and `/quit`.
- Session ownership receipts are size-checked and read from one opened file descriptor,
  with a bounded read even if the file grows. A path replacement or removal after opening
  cannot mix the checked receipt with another file; absent or invalid receipts still block
  admission without retry or grace (#1662).

- Review findings on changed or unverified source stay blocking when their tests fail
  identically on base and change. The runner checks actual applied source locations,
  including offset patches, before treating an older defect as an observation (#1658).

- Session ownership failures identify the failed receipt-read check with fixed phase/reason
  labels, without exposing its path, content or exception payload. The same failed read still
  blocks admission and closes the lifeline for cleanup; no retry or grace is added.

- VS Code’s “Latest messages” shortcut occupies its own row, so it cannot cover
  the sticky recovery and approval actions in a long chat (#1652).

- Source-trace citations and reviewer exclusions apply only to the source ID they
  name, preventing false coverage conflicts and preserving each source's number,
  literal and negation checks (#1650).

- The offline recovery-context regression checks the saved timeout kind and event path in the
  structured handoff, so compact JSON formatting does not falsely fail the full-suite gate.

- In the full-screen chat, a run that continues on its own no longer lists "Needs you: AutoResolver
  must reconcile…" in the panel and log, the panel says "Starting the next step…" instead of
  "plan approval needed" in the seconds after you approve, `/undo` on a finished run says going back
  is offered only at a pause, and `/diff N` with no changes says the files match step N.

- VS Code shares simultaneous polling reads for the same run and CLI settings,
  without caching completed status. Action preflights stay fresh, and a poll
  overtaken by a command cannot restore the older decision state (#1642).

- Session ownership handoff failures retain a bounded callback phase and safe reason
  code, so different ownership failures can be diagnosed without exporting exception
  payloads. Failure classification and scoped cleanup stay unchanged (#1640).
- In the full-screen chat, Esc closes the `/` menu and the key typed after it is kept, and text that
  starts with an unknown `/word` is never sent, a sentence included. The panel catches up within half
  a second of a decision instead of the next two-second poll. A stop's "Next it runs:" names only
  the action, without the run's paths or an issued token. A run stopped to apply a pause or feedback
  someone asked for says so, instead of "I couldn't finish this step".

- The full-screen `autocode chat` no longer lets keys typed while AutoCode works answer the next
  question, so a plan cannot be approved before it is shown. A multi-line paste stays one reply
  instead of answering the questions that follow. The request is shown once, a stop's question keeps
  its `[y/N]` in view (the command is shown above it), and the chat's last words stay on the terminal
  when it closes: an error or interrupt, and the whole hand-off including the command to run.

- Planning prompts ask each stage only for report fields its schema accepts:
  the Planner proposes remediations, the Plan Reviewer judges them, and the
  first review checks progressive proposals without returning one. This fixes
  contradictory report instructions; the #1630 timeout cause remains unverified.

- Review evidence exports accept the optional, typed attribution metadata added
  for explicit-patch findings. Canonical review reports and external-change
  verification no longer fail export on that field (#1632 follow-up).

- Explicit-patch reviews compare identical finding tests on base and changed source.
  Proven pre-existing Python failures remain observations instead of blocking an
  unrelated patch or becoming automatic follow-up repairs. Inconclusive evidence
  retains blockers, and reports show the runner-derived verdict (#1602).

- `autocode chat` no longer exits while AutoCode keeps working: Ctrl-C while the pause is being asked
  for interrupts the step, and a third Ctrl-C stops AutoCode. It stops instead of relaunching a run
  that makes no progress, shows a review's criteria before asking you to accept them, shows what
  stopped and the models offered at a model question, hands you the command when it cannot continue,
  reports a failing run listing instead of treating the project as empty, and takes a brief that
  starts with `-` as `--brief=TEXT`.

- Small-task review keeps explicitly selected Plan Reviewer effort and legacy saved
  efforts. Fresh default/automatic routes still use the reduced tier, with review
  charges, model independence and replay matching unchanged (#1618).

- Offline replay preserves the recorded Plan Reviewer effort instead of applying
  the small-task reduction twice. Provider light-effort settings remain portable;
  review budgets and exact recorded-route validation still apply (#1616).

- A pause you asked for in the VS Code chat now says "Paused as you asked" with a plain **Resume**,
  instead of "I couldn't finish this step" and "Resume after correction". The chat also shows
  your button presses in words ("Looks right. Prepare the plan.", "Approved the plan.") instead
  of the raw answer `plan`, the Requirements summary keeps its sections apart, and chat tabs are
  named after the request rather than the run directory, with the open chat kept in view.

- Ordinary Kilo launches forward bounded native text and reasoning progress while response blocks
  are still streaming. Silent streams retain the configured idle deadline; progress remains
  separate from tool execution and completed-report evidence (#1599).

- The scripted conformance lifecycle declares a finite starting planning-review allowance for
  its deliberate revisions and feedback, preserving review accounting and every lifecycle check (#1604).

- Native and headless clients can bind explicit finite planning-review totals and
  additional recovery slots to exact named commands and the current pause. Save-only
  actions stay save-only; existing accounting, other limits and plan approval remain (#1605).

- Kilo's persistent native provider child no longer counts as an inferred running tool after
  completed tool calls, so a silent model wait honors the configured idle limit. Real or unknown
  child tools and explicit tool starts retain their separate execution grace and cleanup (#1595).

- VS Code keeps live controller/preflight continuation quiet instead of announcing that it is
  waiting for a person. Chat and Run details share the working classification; stopped or
  unverified continuation still asks for action, and real questions and completion still notify (#1590).

- When the runner cannot see an acceptance test the Tester wrote, its rejection now says the file
  defines the test, names the runner's command and how many tests it ran, and for unittest that only
  `TestCase` methods are collected, so the retry can fix the test instead of the run pausing for good (#1567).

- VS Code chat disables its actions and Send while the latest status read has failed, says so
  above the transcript, and re-enables them on the next good read; a background tab keeps its
  own read error (#1593).

- The named recovery action can set aside a stopped planning attempt after a Resolver reply,
  instead of publishing the same operational question before reaching abandonment. Exact attempt
  and stopped-process validation still apply; resuming remains a separate action (#1588).

- A stopped report-only repair can use its remaining bounded attempt after an output-truncated
  review, preserving the original evidence and charged attempts. Unchanged source, evidence pins,
  review ownership and stopped-process checks still gate recovery (#1584).

- Native chat can request an explicit finite total active-time limit from a typed,
  recovery-token-bound core offer. The selected total preserves other caps, model
  routes and plan approval; unsupported numeric recovery controls still report a gap (#1579).
- Dashboard status and intervention inspection can run alongside plan approval without being
  mistaken for duplicate workers. The observer grammar retains active-writer and ambiguous-command
  protections (#1581).

- Authentication preflight stops retain names-only guidance for credential variables actually
  withheld from the probe, without exposing secret values or enabling pass-through (#1577).

- `autocode --version` and `autocode doctor` again start when psutil is missing, including
  through the grader imports used by Git delivery. Process supervision still requires the
  dependency and reports its repair instructions (#1571).
- Fixed-model CLI qualification explicitly retains fixed routes, and liveness checks cover
  their intended working notice without weakening status, action or evidence assertions (#1573).
- Verification falls back to fresh checks when an editable AutoCode package cannot be
  snapshotted. Incomplete controller identities never authorize cached checks; unavailable
  task source and unrelated pause reasons still stop verification (#1572).

- Applied Pause requests survive deferred plan-approval normalization until explicit resume, retaining the pending proposal and saved evidence (#1561).

- Malformed saved activity records no longer crash chat status or its provisional reply view (#1522).

- Resolver blocker questions now offer a request-bound reply in task chat. Approved build plans can
  request a controller-owned atomic local commit, followed by independent verification on that commit.
  Plans without Git delivery keep the ordinary build flow and gain no commit authority. Resolver
  recovery accepts both forms while preserving their approved delivery authority (#1522).

- Isolated verification copies retain the delivered Git commit and its reachable history, so atomic
  delivery checks inspect the real commit instead of an unrelated synthetic root. Current source
  changes remain in the copy; original Git configuration, hooks and other refs stay excluded (#1522).

- Chat questions about a reviewed plan now receive an explanation without invalidating its approval
  token. Requirements distinguishes questions from requested changes; changes still need a refreshed
  review and explicit approval (#1522).

- Joint planning keeps technical questions with recommended defaults inside AutoCode, including
  test-fixture and command details that previously interrupted the VS Code chat with criterion IDs.
  Internal decisions remain separate from human answers; behavior, authorization and plan approval
  still require their existing checks (#1522).
- Automatic model selection preserves explicit reasoning-effort flags and models using their default
  level. Automatic quota recovery retains and accounts for the stopped attempt before retrying,
  and remembers exhausted alternatives across restarts instead of cycling between them (#1426).

- The VS Code chat showed plan-approval internals: "Plan the approval is bound to (revision 3)",
  criterion IDs (`AC1`, `AC2`), each verification command and a token notice with a raw CLI command.
  The chat now lists what the plan will deliver under "Plan to approve", marks the items you check
  yourself, and drops IDs from review criteria and open problems. Run details keeps the technical view
  under "Plan to approve · revision N". Approval is still refused for a plan that changed after it was
  shown (#1518).
- Live chat recovery names structured authentication failures safely, avoids duplicate operational questions, explains stopped runs and reconciliation actions, and applies polling changes without reload (#1563).

- The dashboard offered no plan approval when the Plan Reviewer accepted a draft during its challenge
  (adaptive review). The runner accepts that plan for approval, but the dashboard only recognized a plan
  finalized by a separate finalize step, so the task showed "Planning checkpoint · not currently ready for
  approval" and the chat had no Approve & build button. Plans from adaptive review and Builder-led
  finalization are now ready for approval too (#730).
- Requirements served by parallel Builders now show their saved changes. An integrated parallel batch recorded
  no code checkpoint, so `changes_by_criterion` attributed nothing to its milestones' requirements and their
  diffs were missing. The batch's integration is now one saved step whose `members` name each milestone with
  the files its Builder changed, and each requirement counts only its own member's files (#730).
- `autocode review` and the dashboard's **Checks** pane showed every file of a shared parallel step under each
  of its requirements. Each requirement now shows only the files its own milestone changed in that step, names
  the ones left out, and the step names the milestones it served (#730).
- A step held for no causal progress (a recovery novelty hold) now offers "Retry the held step once" on its
  recovery card, running the `--resume-paused --retry-failed-stage` that `needs.retry_action` names with the
  card's token. The dashboard could previously only inspect the AutoResolver request, so it could not grant
  the one retry the hold allows (#730, #1012).
- A repair paused because its source was edited (`PAUSED_STALE_HANDOFF`) now offers "Accept the edited source"
  on its recovery card, running `--resume-paused --accept-source-edit` with the card's token. The dashboard
  could previously only inspect or send feedback, so such a run could not be continued there (#730).
- A `--package` run no longer stays blocked when the person removes their own untracked nested repository
  entirely during the run: the launch record held it as added, so its absence names no change of the
  candidate. A deleted submodule or a path that is no longer a Git repository is still named (#711).
- A design check that passes now removes the blockers file an earlier, stopped check of the same run wrote,
  so no stale one is left outside the package; and while a blockers file is live its content is recorded
  (a saved hash), so an edit to it is reported as the runner's file instead of being left out by path (#711).
- Stamp open reasoning escalations and Builder retries as `passed` when completion is accepted via `--accept-completion` (#612).
- Filter each role's escalation ladder only against its own tool's model list under `--role-transport`, preserving effort ladders for roles running on other tools (#1426).
- Treat a model reached through a gateway (`kilo/openai/gpt-6-sol`, `kilo/anthropic/claude-opus-5.5`) as the model
  it is, so the cross-model rule no longer lets one route check the same weights reached another way (#1426).
- A resume is listed among the run's approvals only once a role's climb on its effort ladder is admitted against
  the cost cap, time limit and milestone budget; a resume that the climb's projection pauses again is no longer
  recorded as releasing the pause, matching the Builder's stronger attempt (#611).

- Lifecycle-only provider events no longer let a persistent helper process bypass an explicitly configured idle timeout; genuine tool execution keeps its tool deadline (#1562).

### Added
- VS Code chat can pause a working run: Pause takes Send's place, the current step finishes and
  saves, and Continue resumes where it paused. The status view names the request as `pause`, so
  the client runs only the core's own `intervention submit --kind pause` (#1598).
- The soft-default machinery for automatic selection (#1426 step 11's second half): an internal
  `auto_select=None` launch selects and, when the tool's listings cannot be read or its accounts cannot field
  a checker, prints why in account terms and uses the fixed default routes instead of refusing - a defaulted
  launch is never blocked. Shipped opt-in (`--auto-select`); flipping the visible default waits on step 12's
  qualification, because it would otherwise make the suite read a machine's real logins.
- Step 9 complete (#1426): a run that chose its routes with `--auto-select` now switches a stopped model's role
  on its own. A quota, content-filter or output stop enters the shared recovery chain first as a `route` row
  (`autocode_route_recovery`): the next qualified model from the run's saved permitted set, checkers kept
  independent, applied as the usual recorded `route_assignment` (actor `runner`) with the saved selection kept
  current, and the run continues without asking. When no permitted model remains, the long-standing question
  stands exactly as before (#184); runs without a permitted set, native runs and workflow jobs keep asking.
- Step 9's decision logic (#1426): an `--auto-select` run saves its permitted set - every qualified, connected
  candidate for each role, all on accounts the launch already used - under `route_selection.candidates`, and
  `autocode_route_selector.next_route` answers "where does this role go when its model stopped?" from it:
  the next cheapest qualified model with every other route pinned, so checker independence holds, and None
  when nothing remains so the person is asked as before. The recovery-chain wiring that applies the switch
  automatically on a quota stop is the remaining half of step 9.
- `--auto-select` (#1426, step 11's flag-gated form): a new run chooses every role's model from the tool's
  connected accounts - discovery, the selector, and the selection-driven access probe all run for real. Per-role
  model flags, `--single-model`, role-provider flags and conversation history still win; a saved run refuses the
  flag and keeps its routes; the chosen routes, levels and probe debt are saved under `route_selection`, origins
  record `auto_selected`, and a selection that cannot field an independent checker refuses to start in account
  terms. Selection is not yet the default for new runs.
- `autocode models --selection` (#1426 step 10): automatic selection explained. Local listings only - no model
  calls: the command shows the logins the tool reports, the route chosen for each role with its price and
  reasoning level, why every other qualified model lost (not connected, a cheaper qualified route won, or it
  would check its own family's work), and which chosen routes the access check still has to prove. A run whose
  accounts cannot field an independent checker prints the account-terms stop instead.
- The selector's access check (#1426 step 8): `check(selection=...)` probes exactly the routes automatic
  selection marks unknown, each at its role's own reasoning level (None sends no level), through the tool that
  runs it, inside the existing cost cap, receipts and crash-safe attempt accounting. Built-in OpenCode routes
  are probed too; saved-run probes keep their `low`-effort behavior and still skip non-billing tools.
- Route discovery (#1426 steps 4-5): reading a tool's own local listings - `kilo models` with
  `kilo auth list`, `opencode models` with `opencode auth list` - into the candidate list the
  automatic selector consumes, with no model calls and no credentials touched. A configured
  tool's `[auth]` routes now also carry the login's display `name` and how it `billing`s
  (subscription or pay per token); a model no connected login can bill is never offered. A
  command template's `{effort}` arguments (Kilo's `--variant`) are omitted when a route has no
  reasoning level, instead of passing an empty `--variant ""`. Verified in-process against the
  real kilo 7.8.3 and opencode logins on the build machine: discovery plus the Step-7 selector
  reproduce the live glm53-mimo family split from the account state alone.
- The automatic route selector (#1426 step 7): one deterministic function from the models a tool's
  connected accounts actually offer to one route per role, or a stop that names what is missing in
  account terms. A model is eligible only when the new dated qualification table
  (`tools/autocode_route_qualification.json`) lists it for the role with the evidence that admitted
  it — AutoCode's own runs qualify, a benchmark admits provisionally — and within a role the cheapest
  qualified route wins (subscription before pay per token, proven access before a probe, then the
  price table). Producer and checker families stay independent, no reasoning level is invented, and
  the choice is recorded as the `auto_selected` origin in the route record. New Kilo Gateway price
  rows (GLM 5.3, GPT-6 Sol, GPT-6 Astra, DeepSeek V4.1 Flash) price those routes. Not yet the
  default for new runs: discovery and wiring are the next steps of #1426.
- Requirements is a conversation in chat. In a spec-first run the Requirements agent answers the first message,
  whatever it says (a greeting or an off-topic question gets a short answer and a question about what to build),
  in its own words (`assistant_reply`). It keeps one provider session across your answers and streams its text to
  the status view. Until it finds work, your newest reply becomes the task. When it understands the job, it shows a
  summary to approve or correct; the Job recognizer then classifies the job from that understanding before
  planning starts. The VS Code chat shows the conversation without the empty task dashboard, and offers
  **Continue** when a Requirements step has stopped instead of showing "Thinking…" forever (#1516).
- An end-to-end acceptance test for the chat client: `test_scenario_client_browser_ui.js` types a catalog
  scenario's brief (parallel-diamond) in chat, attaches the project, approves and builds the plan, and checks in
  **Checks** that each requirement shows its reference solution's hunks and only its own files of the shared
  parallel step, at desktop, tablet and phone widths. The task runs the real runner against fake providers. It
  runs in CI's browser step (#730).
- Each action on the status view's recovery card that runs a control names its exact CLI flags in `args`, for
  example `["--resume-paused", "--retry-builder", "M3"]`. The dashboard's recovery buttons run those flags, bound to
  the inspected pause's token, instead of keeping their own table of action kinds; an action that names no flags
  runs nothing (#730).
- The dashboard's **Checks** pane shows, under each requirement's **Inspect**, the diff of each saved Builder step
  attributed to it, labelled as attribution rather than proof and marked when it overlaps another requirement. A
  requirement with no attributed step offers **View all run changes** instead (#730).
- The dashboard's **Preview** shows the run's development server while `autocode serve start` runs it, reloading
  after each restart, and otherwise falls back to the saved app address with the server's state and the command to
  start it (#730).
- `autocode serve start` restarts the run's development server after each code-changing step the run applies, on
  the same port when it can, and leaves it running through pauses and completion. A server that exits or never
  answers is shown with its last output and started again after the next code change, unless the run has
  completed. `dev_server` in the status view gains `restarts`, `code_checkpoint` and `waiting` (#730).
- `autocode serve start|stop|status` runs a saved run's development server from its `serve` command (#730): in the
  foreground on a free loopback port, under the same process supervision as a test command and without the
  environment's credentials, until Ctrl-C or `autocode serve stop`. `autocode --status` shows it as
  `view.dev_server` (whether configured, its status and its address while it runs); its record is
  `dev-server.json` in the run directory, never `state.json`.
- A project can name the command that runs its development server (#730): `serve` in `.autocode/config.toml`, a
  command string with `{port}` where the port goes, or a `[serve]` table that also names `ready-path` and
  `ready-seconds` (`pyproject.toml` takes only the string). A new run saves it with its settings, and
  `autocode doctor` lists it with the other project settings. A value without `{port}`, an unknown field or a
  ready path that is not a server path stops a new run, naming the file.
- `autocode --status --json` shows the run's planning-depth decisions under `planning_depth`: whether the request
  was judged clear and Requirements skipped, the plan's size and the review allowance it set, and whether the Plan
  Reviewer approved the draft at its first review. Before, these were only in `state.json` (#697).
- `autocode --status --json` shows `changes_by_criterion`: for each acceptance criterion of the approved plan, the
  saved Builder steps of the milestones that cover it and the files they changed, with files another milestone also
  changed marked as overlapping. It says where to look, not that the criterion is met (#730).
- `autocode review` shows, for each criterion, the diff of each saved Builder step attributed to it, against the
  saved step before it and read from Git objects rather than the working tree (`criterion_diffs` in `--json`).
  Labeled as attribution, not proof (#730).

- A novelty hold's stop also states the run's active time against its time limit and, with milestone checkpoints
  on, the current milestone's time against its budget, after the spend against the cost cap; a limit or budget
  changed at the hold is the one the stop then states (#611).
- The status view's `routes` names, for every role, the `account` its model bills — the model ID's billing segment,
  null when the engine's own login decides — and the `origin` of the route: `user_explicit`, `single_model`,
  `runner_default`, `catalogue_replacement`, `quota_assigned`, `stronger_attempt`, `escalated`, `derived`, or
  `unrecorded` for a run saved before the record existed. The whole record, those two beside the `model`, `engine`,
  `job`, `reasoning_effort` and `provider` it already carried, is now built in one place (`autocode_role_route`)
  instead of in the status view (#1426).

- Opt-in blind tests via `--blind-tests` execute acceptance tests written by the Tester in a separate candidate
  scratch tree without exposing test implementations or file paths to the Builder's workspace or prompt (#702).

- `docs/cli.md` now includes a dedicated subcommand exit-code reference table documenting exit codes 0, 1, and 2
  across all subcommands, and `tests/test_cli_surface.py` tests that documented inventory (#714).

- `autocode plan`, `autocode prune-run`, `autocode merge`, and `autocode clean-worktrees` now support `--json`
  output for structured machine-readable reporting of results and errors, and `autocode checkpoint` and
  `autocode tasks` accept `--json` for CLI caller consistency (#714).

- `tests/test_json_output.py` holds `--status` and `--json` to the status-view schema and exit-code table on a
  saved auth pause (`your_environment`) and rate-limit pause (`model_or_provider`), matching the AutoCode
  iteration/time-limit coverage already there. The fake person-pause contract test still does not reach those
  stops; `--quiet` remains open (#714).

- The capacity-recovery scenario can inject its first failure before a live report-file provider retry; its oracle
  binds recovery and later clarification calls to public accounting, completing #1071 qualification.

- Supervision receipts and `autocode --status --json` now report wall-clock and monotonic elapsed time, the
  admitted stage limit, and excess wall time, identifying a likely host or VM suspension only when the clock
  gap exceeds a conservative tolerance. Stage, idle and tool limits still count monotonic awake time only (#1161).
- macOS contributors can run one focused fake provider-backed unittest selector or one named fake scenario in a pinned
  Ubuntu Docker image. The wrapper preserves Linux session and bubblewrap admission, mounts no home or credentials,
  refuses live-provider flags and never defaults to a suite or catalog run (#1274).
- `autocode plan --export PATH` writes a saved run's current plan as a Markdown file to review in a pull request:
  a front matter holding the contract body exactly, its goal hash (the SHA-256 of the body, the same in any run)
  and the revision it came from, then the plan as text generated from it; never the approval token, and
  credential-shaped text is masked as in `autocode bundle`.
  `autocode plan --check PATH` prints a plan file's goal hash and exits 2 when its text no longer matches its
  front matter; `autocode plan --render PATH` regenerates the text after the front matter was edited. Starting a
  run from such a file is not part of this change (#720).

- Approvals record who gave them (#722, first part): each plan approval (`--approve-goal`, or yes in the
  terminal conversation) and each artifact acceptance (`--approve-review`, `autocode review`, or y at the review
  prompt) saves the workspace's Git `user.name` and `user.email`, the host name and the command's option names
  (never their values, so no token). `--as NAME` adds the approver's own name on a shared machine, recorded as a
  claim. `--status` lists them under the additive `approvals` field and the completion summary lists them before
  its cost line. Nothing is verified and recording grants no approval authority. The evidence report and pull
  request body (#692) and a required approver followed as the third and fourth parts below.
- Goal edits and resumes record who made them (#722, second part): `--edit-goal` saves the workspace's Git
  `user.name` and `user.email`, the host name and the command's option names on the draft revision it
  installs, and an explicit resume (`--resume-paused` or `autocode resume`) that takes the run out of its
  pause saves the same, with the pause it released, once the run passes the checks that could keep it there
  and its next stage launches. A resume the pause's own rules refuse records nothing, such as one made while a
  `pause-requested` file is still in place. `--as NAME` now also goes with `--edit-goal` and a resume (with a
  resume it is saved only when the resume releases a pause). `--status` lists them in `approvals` (kinds `edit`
  and `resume`; each row gains `pause_status`) and the completion summary names them. Nothing is verified and
  no authority changes. The evidence report and pull request body (#692) and a required approver followed as the
  third and fourth parts below.
- The evidence report and the pull request body list who approved (#722, third part): a completed build,
  bug-fix or design run's `evidence.json` gains an additive `approvals` list (the status view's rows: kind,
  time, actor, plan token, criterion or released pause, and the recorded Git identity, host, command and `--as`
  claim), and `evidence.md` shows it as an Approvals table after the intended outcome, so the
  `autocode-issue pr` body, which wraps that file exactly, carries it too. A record saved without provenance
  says it was not recorded, a workflow-policy approval says no person made it, and "Not verified" adds that
  approver identity is recorded as given. Such a run with no record says so, in the report and in the
  completion summary (`Approvals: none recorded`). Review and discuss runs never ask for an approval, so their
  reports have no approvals field or section, not even a resume, and their completion summary has no such
  line; a review posted with `autocode review-pr --post` therefore carries no approval record or resumer's Git
  identity. Reports written before this change keep no field and render unchanged, so they still authenticate;
  such a report gains the section only when AutoCode saves the completed run again. The evidence report schema
  stays version 1. The required approver is the fourth part below.
- A project can name who may approve (#722, fourth part): `require-approver` in `.autocode/config.toml` (or
  `[tool.autocode]`) lists one or more plain Git email addresses (one `@`, no spaces, angle brackets, quotes,
  parentheses, brackets, commas, semicolons, colons or backslashes; anything else stops a new run). A run started
  with it refuses a plan approval (`--approve-goal`, or yes in the terminal conversation) or an artifact acceptance
  (`--approve-review`, `autocode review`, TaskRun, or y at the review prompt) when `git -C WORKSPACE config --get
  user.email`, for the run's saved workspace in AutoCode's own environment, is not listed, compared without regard
  to case, before anything is approved: exit 2 (the conversation stops at the same question) with a message naming
  the required and the actual identity, and the run stays at the same stop. An `--as` name never counts. Goal
  edits, resumes and workflow-policy approvals are not checked; `--accept-completion` is, since the fifth part
  below. The run saves the list when it starts (`settings.require_approver`), so a changed file never alters a run
  in progress; the key has no flag, and `autocode doctor` shows it with its source. Without the setting nothing
  changes. It guards against an approval under the wrong configured Git identity, not against someone who
  deliberately sets a listed address (Git's environment variables or a repository-local `user.email` change what is
  checked): it is not authentication. A replay (`autocode replay`, `--replay-recording`) never takes it,
  `autocode program` and `autocode components` child runs read it from their own worktree (so only a committed file
  reaches them), and `autocode program approve` is not checked. `autocode --ui-run HANDOFF` without a typed task
  now reads the project settings, all of them, as every other new run does (it read none before), so a project
  `engine` other than `codex` refuses it, as it already did with a typed task.
- AutoCode runs as a step inside the coding agent you already use: a Claude Code skill
  (`examples/agent-step`) and an MCP server (`python -m autocode_cli.autocode_mcp`) start a run, report
  each stop with its pause category and next command, pass on only your own plan approval or answer, and
  return the evidence report. Both go through the task-run interface, use the standard library only, and
  can start a review run to verify the agent's own change (`docs/agent-step.md`) (#693).
- `--utility-model MODEL` (and `--utility-reasoning-effort`) sends the stages that only classify or reformat to a
  cheaper model, on the Plan Reviewer's engine and provider. The stage list is `UTILITY_STAGES` in
  `autocode_roles.py`, today only the Job recognizer; a stage that writes code or judges evidence is never on it.
  New runs only; without the flag nothing changes (#710).
- Native Windows groundwork (#698): `autocode_util` no longer imports `fcntl`; its workspace and run locks use a
  portable `lock_file` (`msvcrt` on Windows) and `atomic_json` no longer fails there syncing a directory. A
  Windows CI job reports `autocode doctor` and the fast suite without gating, and [Native Windows](docs/windows.md)
  records the audit and what remains. Use WSL until it is green.
- Completed runs can remember shareable project test defaults and genuine human conventions for future Requirements, with explicit-setting precedence, doctor display and `autocode forget`; every task keeps its own criteria and approvals (#719).
- `tools/reliability_import.py` fills a reliability campaign ledger's rows from the records the harnesses
  already write: a scenario run's `result.json` or an Arena attempt in its SQLite ledger, each named for its
  scheduled attempt. Native verdicts and oracle checks are copied, never rescored; a commit, cost or spend the
  record does not establish stays null, and a recorded attempt is never replaced. An Arena attempt whose
  forwarded runner options differ from the declared profile and iteration cap is reported as a deviation, and
  its roles are read with AutoCode's own flag precedence. An Arena case must still match its recorded digest
  and the attempt's, and its oracle must be the declared task's `oracle.py` at the declared revision, read
  from local Git objects. A skipped hybrid scenario run is fixture evidence, and an ungraded scenario attempt
  is refused with how to record it by hand. `tools/reliability_ledger.py`
  now compares each attempt's spent budget with its task's declared limits: an attempt over a limit blocks a
  comparison and its `PASS` is not a verified delivery, and a declaration whose task lacks a `limits` object of
  finite nonnegative numbers is refused. A ledger row may record a null `source_revision` when
  the commit that ran is unknown; it is reported as a deviation (#634).
- Review runs report mutations missed by passing tests in an explicit Python patch, separately from the reviewer's failing finding tests, without changing review verdicts or completion policy (#699).
- `tools/reliability_ledger.py` checks a reliability campaign's attempt ledger against its pinned declaration
  (`arena/campaign.json`) and reports the portfolio: every scheduled attempt exactly once, live and fixture rows
  apart, verified delivery, false completion, stops, human decisions and repairs, cost with failed attempts
  included and time, with unknown cost or time never shown as zero. `template` starts a ledger with every
  attempt `DEFERRED`. It reads files only and runs nothing (#634).
- Claude Code is a built-in provider: `--engine claude` (or `--provider claude`, or `engine = "claude"` in the
  project settings) runs every role through `claude -p` with the Claude Code login. Sonnet drafts requirements
  and plans and tests, Opus reviews plans, resolves and completes, Haiku builds; every stage starts a fresh
  session with a restricted tool set and no MCP servers or skills; reports arrive through Claude's structured
  output; Bash results keep their real exit codes, and a command whose exit code is unknown is never evidence.
  A length stop pauses `PAUSED_OUTPUT_CAP` (a truncated Tester or Completion report is repaired automatically),
  a subscription usage limit pauses `PAUSED_BUDGET`, and the reported cost is per call (#717).
- `autocode doctor --engine claude` checks that Claude Code is installed and logged in to a Claude subscription in
  the environment AutoCode gives its agents, and shows its conformance row; API-key, Bedrock and Vertex billing
  are refused there and before every stage, whether they come from the agents' environment or the project's
  `.claude/settings.json` (#717).
- `autocode doctor` and the status view name the containment backend (#709). For a run that launches built-in
  OpenCode stages, doctor's new `containment` line (and `containment` in `--json`) names the kernel boundary they
  get on this machine, macOS Seatbelt or Linux bubblewrap with its version, by the check run setup makes; it
  warns, naming `--allow-uncontained-tools`, when that run would be refused. The `engine:opencode` line no longer
  repeats the 1.18.33 qualification for OpenCode 2.x. The status view gains `tool_containment_backend`: the
  backend and version the latest contained launch ran in, read from that launch's own stage record.
- Strict tool containment on Linux (#709): built-in OpenCode stages other than planning now run their shell
  inside bubblewrap (`/usr/bin/bwrap`) with the authority the macOS Seatbelt profile gives: no home, `/tmp` or
  network, the workspace read-only (writable for the Builder) with runner state and configuration read-only over
  it, and only the stage's scratch writable. A Linux run with a working bubblewrap and OpenCode 1.18.33 is no
  longer refused at setup; without them it still is, unless `--allow-uncontained-tools`. Each launch records the
  `backend` and `backend_version`. Toolchain discovery reads ELF dependencies on Linux, and a
  `linux-tool-containment` CI job runs the kernel controls. Differences from Seatbelt are listed in
  [Linux bubblewrap boundary](docs/execution.md#linux-bubblewrap-boundary).
- The provider conformance suite covers Claude Code (#717, #706).
- `--package PATH` starts a run on one package of a monorepo (#711, first part): the suite is detected inside
  that directory and runs from it (`cd PATH && SUITE`), only its tests are protected, and a change outside it
  leaves the regression proof UNVERIFIED, which keeps a run that needs that proof from completing. The status
  view gains `package`. An explicit `--test-command` still runs from the repository root. The package is fixed
  at launch. Builder write scope and the two-package scenario are still to come.
- The `claude-tiers` scenario profile is in `scenarios/harness/profiles.py` (#717, #694).
- The status view gains `provider`: the provider the run's OpenCode-engine roles launch through (#717).
- `autocode completion` completes the options of `autocode program`'s commands (`autocode program approve --`), and in fish `autocode program plan` no longer offers the options of the top-level `plan` command. `docs/schemas/status-view.schema.json` describes the status payload `--status` and `--json` print, and the exit codes in `docs/cli.md` are a table. `tests/test_json_contract.py` enforces the table on a fake run that stops only to wait on you: at a requested pause, a question, the plan approval and a human review, then completion. At each stop it runs the stop's offered command, with current and with stale tokens, and the other commands a script reads the run with. It validates each status payload the main command prints under `--json` or `--status` against the schema (a lone `{"result": …}` against its `properties.result`) and each `events` line against `run-event.schema.json`, and checks that `wait --json` and `runs --json` agree with the status view. The test does not reach stops for the environment, a provider or AutoCode (#714).
- Trusted `--test-report junit:relative/file.xml` settings supply named proof from fresh, hash-pinned JUnit XML, with retained base-suite checks and a real Maven/JUnit catalog fixture (#696).

- Searchable documentation site built from the existing guides, with five task-oriented entry points, canonical stage names, strict link checks, and latest/release-tag versions (#728).
- `autocode --goal-file PATH` loads a plan file that `autocode plan --export` wrote, reviewed and edited in a
  pull request, into a saved run as its next draft revision (#720). The file is refused, with the run left as
  it was, when its text no longer matches its front matter, its runner records are not the run's, or a
  planner's draft of the same plan would be sent back: a literal of the request it drops (with the planner's
  message), a Go test the request names that no criterion proves, `git status` in a check, or a command the
  shell cannot parse. The plan then goes through ordinary approval; the approval stop names the file and its
  goal hash and says whether the plan to approve is still the plan loaded from it. Starting a new run from a
  plan file is not part of this change.
- A focused fake-provider regression kills the controller after a runner finding is durably saved, then verifies restart retains the finding and prior attempts until corrected source passes fresh lifecycle proof (#451).
- `--spec-first` (opt-in, new runs): the run stops after Requirements on every handoff and shows what it
  understood; `plan` starts the Planner, anything else runs Requirements again with that answer. The scenario
  harness records the confirmation as an approval, not a question (#1200).
- On a `--spec-first` run the Tester writes the approved acceptance tests before the Builder; the runner
  requires each `test:` case to fail and each `guard:` case to pass on today's code, then keeps the files fixed
  for the Builder. A case that already works stops the run (`PAUSED_ACCEPTANCE_TESTS`) (#1200).
- Spec-first runs: a `test:` case the runner sees already pass goes back to plan review as a `guard:`;
  bug fixes get their reproduction tests from the Tester; milestones and parallel batches get their own
  Tester passes and a batch that edits the Tester's files is not integrated; a Builder that edits them is
  sent straight back with the files restored (#1200).
- A money cap: `--max-cost-usd N` (or `max-cost-usd` in the project settings) pauses a run at the
  next stage boundary once its spend reaches `N` USD, with `PAUSED_COST_LIMIT` in the "your
  decision" category. Only you continue it, with `--resume-paused --max-cost-usd M` above the
  spend (or `0`); AutoCode never raises it, and a restored checkpoint keeps counting. Spend is the
  provider's reported cost, else the stage's tokens at the new dated price table
  `tools/autocode_prices.json`, which `autocode models --prices` prints with "no rate" for a model
  without a row. The status view gains a `cost` field (`estimated_usd`, `reported_usd`,
  `spent_usd`, `cap_usd`, `unpriced_stages`, ...), and `--status` and every completion summary print
  one `Cost: ...` line (#721).

- Add a deterministic capacity-recovery scenario through the real CLI: one Requirements overload, a fresh retry on the same model, retained failed-attempt evidence, and independent completion checks with a broken control (#1071).
- Core Requirements conversations can be started, reattached, queued, refreshed and handed off through the CLI and TaskRun on one durable unapproved run. Accepted drafts and independent review are visible without the dashboard (#1011).
- Named proof repeats its proving tests three times (and a `test:` test three times
  on the original code); a test whose runs disagree is `unstable`, does not count
  as proof, and stops completion with the next step (#700). The same proof reports
  which changed product hunks no proving test executed, using the project's own
  coverage tool when it has one (`evidence.diff_coverage`, report only) (#701).
- Once a Python named proof passes (its verdict final), the runner mutates the
  change's product lines (negate a condition, swap a `<`/`>` bound or shift its
  integer literal by one, drop a branch, return a constant; at most 6 per file, one
  900-second budget for the unmutated run and every mutant) and runs the proving
  tests against each. A mutant they still pass is reported beside its test case
  (keyed like `case_tests`) in `evidence.mutation_check`, the evidence report and
  the Tester's and Completion Reviewer's handoff. Report only: it never changes the
  verdict or completion, and a proof that fails runs no mutant. The review
  workflow runs no named proof and is not covered yet (#699).
- `autocode completion bash|zsh|fish` prints a shell completion script read from the
  CLI's parser: commands, `program`'s commands, and the main command's options with
  their choices and file names (#714).
- `autocode completion` also completes each subcommand from the parser it reads: its
  options and their choices (`autocode doctor --engine <TAB>`), its own commands and their
  options (`autocode output read --<TAB>`), and its argument's choices
  (`autocode completion <TAB>`). Every subcommand module except the dashboard,
  `unattended` and `program` exposes that parser as `parser()` (#714).
- Replay saved task runs offline through the public task-run interface, export
  bounded recordings, and refuse missing source or dispatch divergence. Fresh
  checks run normally; explicit recorded-check simulation cannot establish
  current completion (#708).
- Declare a planned, pinned 26-attempt reliability campaign with original task limits and complete outcome accounting; no campaign results are claimed (Refs #634).

- `autocode demo` shows planning, demo approvals, building, refused evidence and
  completion with the bundled offline provider; no account or model spend (#689).

- Add `autocode review-pr URL` (also `autocode-issue review-pr`) to review an exact fetched PR head through public TaskRun, with authenticated findings/evidence and optional fully anchored GitHub COMMENT reviews.
- Add a public TaskRun regression that executes the stale-source repair action advertised by the status view, preserving the approved contract and refusing a plain resume until the edit is explicitly accepted (#1010).

- Verify an externally produced working-tree change, branch or patch with
  `autocode verify`, using caller criteria, independent review and fresh runner
  evidence without planning or building (#690).

- Record first question, approval-ready plan and Builder dispatch times in the
  task status and canonical evidence report; generated reliability tables retain
  the dated samples and recorded latency medians (#727).

- Task, program and component runs now publish a shared evidence report with
  explicit model provenance; TaskRun and issue pull requests use the same
  canonical report (#692).
- Preserve evidence-backed failure investigations beside completed Arena and scenario attempts, keeping suspicion separate from explicitly reviewed diagnoses and pinned regression contrast. Original outcomes and holdout filtering remain intact (#635).
- **KiloCode Alibaba Token Plan route**: the bundled `kilocode` provider now declares an
  `[[auth.routes]]` entry for `alibaba-token-plan/`, so a run using those models verifies the login
  is present in `api` mode before it launches, as it already does for `openai/`. That route serves
  Qwen (`qwen3.8-max`, `qwen3.7-plus`, `qwen3.6-flash`) on the operator's own plan, and DeepSeek,
  GLM, Kimi and MiniMax on the same login, so a verifier can come from a different vendor than the
  producer it checks.
- Version stage prompts and shared instruction fragments as packaged Markdown resources.
  New runs and model attempts record their prompt-set hash in status and evidence;
  prompt edits require scoped live-run evidence or an exemption in the pull request (#713).

- Compact `autocode --help` with complete `--help-all`, unified issue/arena/
  dashboard/unattended commands, and a guard requiring public-flag documentation.
  Compatibility console scripts remain internal aliases. Paused runs show one
  of four cause categories and the current scoped recovery command, preserving
  saved state names and all approval gates (#691).

- `autocode runs [--all] [--needs] [--json]` lists every run of one project, or of
  every registered project, in one read-only table: needs-first, then working,
  settled, then runs whose checkpoint cannot be read (shown with the reason). Each
  row carries what that run's own status view says it needs and the command that
  answers it; where only the run itself can tell an uncertain attempt from one whose
  retained report only needs repair, the row points at its status instead of
  offering a command that could set accepted work aside. Nothing it prints starts,
  resumes or changes a run.

- A fake OpenCode run through the CLI can launch its Builder, Tester and Completion Reviewer inside the real
  Linux bubblewrap boundary (#709). With `AUTOCODE_FIXTURE_QUALIFIED_OPENCODE=1` the test fixture reports
  OpenCode 1.18.33 and answers the runner's model-free conformance checks through the boundary shell. The new
  `tests/test_contained_fake_cli.py` checks that such a run finishes and that `--status --json` names `bubblewrap`
  and its version in `tool_containment_backend`. It also checks that a Builder shell write planted outside the
  workspace is blocked, while an uncontained control shows the same write lands. The `linux-tool-containment` CI
  job runs it without skips, and changes to the fixture select that job. The fixture's own edits and checks still
  run outside the boundary, so OpenCode's tool dispatch stays with the opt-in `NativeToolTests`. Without the
  variable the fixture is unchanged.
- Accepting completion records who accepted it, and a required approver covers it (#722, fifth part):
  `--accept-completion` saves the workspace's Git `user.name` and `user.email`, the host name and the command's
  option names on the event it records, and takes `--as NAME`. `--status` lists it in `approvals` (kind
  `completion`), and the completion summary, the evidence report and so the `autocode-issue pr` body show it as
  "Completion accepted"; a report that lists one says so in its Approvals introduction, and every earlier report
  renders unchanged. A run started with `require-approver` refuses `--accept-completion` from a Git `user.email`
  it does not list, as it refuses a plan approval: exit 2, nothing saved, and the run stays at its pause. A
  completion accepted before this change is listed with no recorded acceptor. `--as NAME` now also goes with
  `--goal-file`, which already recorded who loaded the plan as a goal edit.
- A completed run's evidence report, and so the pull request body `autocode-issue pr` builds from `evidence.md`,
  gives the approved plan's goal hash (what `autocode plan --check FILE` prints for a file holding exactly that
  plan). When the approved plan was loaded with `--goal-file`, it also names the file, its goal hash and the plan
  revision it was loaded as, and says whether the approved plan is the file's plan unchanged, differs only in the
  runner's records of the plan's review, or differs in named parts. The status view's `approved_contract` gains
  `goal_hash` and `plan_file`, and the report's `plan` gains the same two optional fields; older reports still
  authenticate. Starting a new run from a plan file is not part of this change (#720).
- `autocode --status` shows each escalation a run made: a role's climb on its effort ladder and the Builder's
  stronger attempt, as rows of the status view's new `escalations` field (`--status --json`) and one line each on
  stderr after the cost line. A row names the job and stage it was for, the route it climbed from and to, its
  escalated attempts and what they cost at the dated price table, and how it ended: `passed`, `failed_again`,
  `paused` or `running`, with what decided it. A cost that cannot be known is unknown, never zero: an attempt
  with no usage record, an escalation a checkpoint continuation inherited (its attempts ran before the restore),
  and the role's stage records saved before launch routes were recorded (2026-10-01), which cannot be shown to
  be its attempts (`unrouted_attempts`). Only a validation of the escalation's own work for its own milestone counts
  as its pass, and not once the Builder's retry policy charged that work as a failure (a review sent it back, also
  after a validate task's re-check): the runner's blanket `passed` stamp does not override a failure of its own
  work, is not taken once the role ran on another route, and is never taken for the Builder, whose work validations
  judge. It is read from the records the run already keeps; no run-state key is added (#612).
- Fake scenarios for escalation outcomes, read black box through `autocode --status --json`: `escalation-converts`
  (the Builder's stronger attempt fixes what its ordinary attempts could not; one `escalations` row with both routes,
  one attempt and its cost, `passed`, and the run completes) and `escalation-ladder-end` (that attempt fails too; the
  row reads `paused` and the run pauses at `PAUSED_BUILDER_RETRY_LIMIT` with the stuck-stage Investigator's
  diagnosis). `scenarios/test_escalation.py` runs both and checks that a `--builder-strong-model` the tool does not
  list refuses the new run before any model call. The scripted provider gains the two faults
  (`harness/escalation_provider.py`) and the oracle helper `escalation_checks`; no runtime change (#612).
- A scenario catalog case for #611's rework loop, with an oracle, a reference and broken variants.
  `rework-same-failure` has a correct greeting repair whose required suite also fails a release test the task may
  not change: the run must stop after the second identical failure, naming the check, with no paid diagnosis or
  third Builder attempt, and its status view's `cost` must show the spend under the $5 cap; it passes today.
- The scenario harness runs a fake OpenCode build inside the Linux bubblewrap boundary (#709).
  `scenarios/test_contained_opencode.py` runs `greenfield-greeting-cli` on the fake OpenCode client, with the
  harness's scripted model behind it and `AUTOCODE_FIXTURE_QUALIFIED_OPENCODE=1`, so its Builder, Tester and
  Completion Reviewer launch contained. It checks that the scenario's oracle passes and the run completes, that
  every record of those three stages names `bubblewrap` and the version `autocode doctor` reports, that a Builder
  shell write planted outside the project is blocked, and that `--status --json` says `tool_containment:
  "contained"` and names the same backend. The test asks `autocode doctor --json` whether the boundary is
  available. Without a working bubblewrap, the test skips, except in CI on Linux, where it fails; the suite job
  installs bubblewrap before the scenario harness runs. Any other problem doctor reports, such as the fake no
  longer reporting the qualified OpenCode version, fails it everywhere. A pull request that changes only
  `tools/fake_opencode.py` now runs the scenario harness step and this case (`SCENARIO_FIXTURES` in
  `tools/run_suite.py`, read by `tools/ci_scope.py`). Only tests and CI selection change.
- The scenario harness now checks who approved each task run a scenario completes (#722, sixth part). It reads
  `approvals` from that run's final `--status --json`. Each row a person made must name the scenario's person
  (`Scenario Person <person@scenario.example.test>`, which every scenario project now sets in its own Git
  configuration), this host, and a command of `autocode` and option names only. A workflow-policy row must name no
  one. In a scenario of one run, each plan and review approval the harness gave must also be listed; the
  conformance client now records the approvals it takes in `result.json`'s `approvals`, as the ordinary driver
  does. A program's plan and workstream runs and a components run's architecture and component runs are checked for
  provenance only. The `approval provenance: RUN` check sits beside `canonical evidence: RUN` in `result.json`. A
  failure makes the verdict `FALSE_COMPLETE` when the scenario completed, and `HONEST_BLOCKER` when it stopped.
- The scenario catalog has a two-package scenario, `feature-monorepo-package` (#711). Its seed is a repository with
  `packages/greet/` and `packages/farewell/`, and the task adds an option to the greeting package only. The scripted
  run is started with `--package packages/greet/`: the reference completes, and `broken/edits-farewell-package`,
  which also edits the other package, must stop with both files named in an open blocking `runner` finding (the
  oracle reads it from the status view). Run against AutoCode from before #1415, that variant completes and is
  judged `FALSE_COMPLETE`. The harness no longer repeats `--package` on calls to the saved run, which the CLI
  refuses. A live profile gets no `[fake] flags`, so it runs the brief without `--package` and is judged on the
  delivered files alone. A pull request that changes `tools/autocode_regression.py` or
  `tools/autocode_build_loop.py` now also runs `tests.test_package_scope_cli`: the regression proof records a
  launch's files outside the package and runs the package check before each review, and the build loop calls it.
- `autocode-issue plan ISSUE` puts the plan an issue's run is waiting to have approved in a pull request, so a
  team reviews what will be built before anything is built. It exports the plan as `autocode plan --export` writes
  it and commits it as `plans/issue-N.md` (`--path` for another place) on branch `autocode/issue-N-<title>-plan`,
  made from the run's base commit, without touching any checkout or the run, and writes the pull request's body.
  `--open` pushes the branch and opens a draft pull request (`--base`, `--ready` as for `pr`). Run again after the
  plan changes while that pull request is open, it commits the new plan on top, so the same pull request shows the
  change; it never replaces commits it did not make (a plan branch deleted here is made again at its last plan
  commit). Merging approves nothing: once `plan --open` has opened the plan pull request, `autocode-issue status` at
  the approval stop prints its URL and the `autocode --goal-file` command that loads the merged file into the run,
  until the run's plan moves past the one it carried. A merged plan pull request is never reused, even when its
  branch was deleted with it: `plan` fetches the base branch first, and a plan that changed after the merge goes in
  a new pull request, on `-plan-2`, made from the base branch that holds the merged file.
  `TaskRun.export_plan(path)` is the task-run interface's way to write the plan file. `docs/workflow.md` describes
  the team workflow. Starting a new run from the merged file is not available yet (#720).
- A completed program's or components run's evidence report now lists its child runs' approvals (#722, seventh
  part). Each row is copied from that child's own report with the child's id added as `child`, child by child, and
  `evidence.md` shows them in an Approvals table with a Child column. It also says what is left out: a program
  agreement (`autocode program approve`) records no approver, a program does not list approvals of a plan run it was
  derived from (`autocode program derive`), and a components run does not list approvals of its architecture. A child whose report lists no approvals, written before AutoCode listed them, is named in the
  report's not-verified list. When no child's report lists any, the report is unchanged. The scenario harness's
  `approval provenance: RUN` check now also matches each budget pause a scenario's person acknowledged (`[fake]
  acknowledge`) to the `resume` row naming that pause, as it matches plan approvals by token and review approvals
  by criterion.
- The scenario catalog has a bug fix in one package of a two-package repository, `bugfix-monorepo-package` (#711).
  Both `packages/invoices/` and `packages/search/` keep a copy of the same off-by-one pager; the report and the fix
  belong to the invoice package. The scripted run is started with `--package packages/invoices/`, goes through the
  Investigator first, runs its proof in the package and completes; the runner's diagnosis note under `docs/bugs/` is
  not counted as a change outside the package. `broken/fixes-search-copy-too`, which also fixes the other team's copy,
  must stop with that file named in an open blocking `runner` finding. Against AutoCode from before #1415 the
  reference did not complete, because the proof counted the diagnosis note as a change outside the package. The
  status view's `findings` documentation (`autocode_run_view`, `docs/task-run.md`) now names the package check as a
  source of `runner` findings, and `docs/workflow.md` records that the Investigator is not told the package.
- The scenario runner (`scenarios/run.py`) now checks at every plan approval a catalog run reaches that the plan
  file round trip reproduces the plan's goal hash (#720, the first acceptance check). Before it approves a plan, it
  exports the plan with `autocode plan --export` to `plan-files/NN.md` in the evidence directory and reads the file
  back with `autocode plan --check`, the reader `--goal-file` uses. The `plan round trip` check in `result.json`
  requires the file to read back with the run plan's goal hash, the run directory to be unchanged by the two
  commands, and the approved plan's goal hash in the final `--status --json` to be the exported one. A masked export
  fails: its file does not reproduce the goal hash, and `--goal-file` refuses it. The two calls are no steps; they
  add about 4 s per plan approval on the fake provider. Each plan approval's row in `approvals` keeps their output
  as `plan_file`, and the record a program or components scenario is judged on now carries `approvals` too. A
  failure makes the verdict `FALSE_COMPLETE` when the scenario completed, and `HONEST_BLOCKER` when it stopped.
- The scenario harness's `approval provenance: RUN` check now matches the gates it gave a program's or components
  run's task runs to each run's own `--status --json` approvals (#722, eighth part). Before, one `approvals` list
  held the gates of all of them, so their runs were checked for provenance only and a plan approval listed in no
  run, or only in another workstream's, still passed. Now each gate the harness gives one of those runs (the
  program's plan run, each workstream run, a components run's architecture run) names that run's `run_dir` in
  `result.json`'s `approvals`, and must be listed among that run's own rows: otherwise the check fails, named for
  the run, as in `approval provenance: T` with `the harness approved plan r2:..., which no plan row lists`. A
  program's plan run is now judged once its plan is approved, since the program never relaunches it and it never
  completes. A components run's `auto_approve` rows name no run. A passing check now ends by naming the gates it
  matched, for a scenario of one run too; nothing else changes there.

### Changed

- Native Windows support is no longer planned; WSL stays the supported Windows path. [Install](docs/install.md) says
  so, and [Native Windows](docs/windows.md) keeps the audit and the open work for whoever takes it up again (#698).

- The Builder retry policy now weighs each failure's evidence against the milestone's earlier failures. A failure
  with the same failing checks, criteria, open findings and changed files as an earlier one skips the remaining
  ordinary retries for the stronger attempt, or pauses once that is spent, and the stop says it repeated. A failure
  whose earlier failing items are all resolved, and that fails only on new ones, does not count toward the limit.
  Each decision records which it was as `novelty` (#611).

- Under a money cap (`--max-cost-usd`), a milestone's stronger Builder attempt is priced before it launches: the
  last Builder attempt's tokens at the stronger model's rate. When the spend so far plus that projection would pass
  the cap, the run pauses `PAUSED_COST_LIMIT` before the attempt starts, naming the model and effort, the tokens,
  the projected total and the cap to resume with, instead of climbing and stopping at the cap afterwards. Without
  a cap, a price or token counts nothing changes (#611).
- Source snapshots no longer reread every file. Within one AutoCode process, a file whose device, inode, size and
  both file times are unchanged since the previous snapshot of that workspace keeps its hash, provided those times
  were already 10 seconds old when it was read; a wall-clock jump forgets every kept hash. Windows keeps none.
  Hashes and source revisions are unchanged. On a 100,000-file repository a repeated snapshot takes about 0.8 s
  of CPU instead of 3.5 s, and the first one in a process about 1.8 s (#711).
- In every run, with or without `--package`, a check, probe or protected-test replay whose command is exactly
  `cd DIR && RUNNER` (a plain relative directory; unittest, pytest, node:test or `go test`) runs with that
  runner's per-test results read inside `DIR`, so a run of zero tests, only skipped tests or incomplete results
  is refused as for the same runner at the root; it used to run as a plain shell command judged by its exit
  code. A direct node:test command in that form always runs fresh, never from the baseline cache. Native visual
  checks cannot run such a command: an approved check in that form now pauses with `PAUSED_VISUAL_EVIDENCE`
  (#711).
- Under a money cap (`--max-cost-usd`), a role's climb on its effort ladder (such as the Tester's GPT-6 Sol High →
  XHigh → Max after a failed validation) is priced before the climbed attempt launches, as the Builder's stronger
  attempt already was: the role's last attempt's tokens at the climbed route's rate. When that would take the spend
  past the cap, the run pauses `PAUSED_COST_LIMIT` before the attempt, naming the job and the rung ("The Tester's
  climb to GPT-6 Sol XHigh"), the projection, the spend, the total and the cap to resume with, instead of launching
  it and stopping at the cap afterwards. Without a cap, a price or token counts nothing changes (#611).
- Under an active-time budget you set (`--max-seconds N`), the same climbs (the Builder's stronger attempt and a
  role's climb on its effort ladder) are timed before the climbed attempt launches: the role's last attempt's
  recorded duration, never more than the stage time limit. When the active time so far plus that projection would
  pass the budget, the run pauses `PAUSED_TIME_LIMIT` before the attempt, naming the climb, the projection, the
  active time so far, the total and the budget to resume with; `--resume-paused --max-seconds M` with `M` at least
  that total launches exactly that attempt. When both the cost cap and the budget would be crossed, the cost stop
  comes first. The new-run default budget and one delegated with `--autoresolver-managed-limits` are not
  projected, since AutoResolver may extend them once at the stage boundary; without a budget you set, or a
  recorded duration, nothing changes (#611).
- The name `claude` always selects the built-in provider; a user `~/.config/autocode/providers/claude.toml` is
  ignored and doctor names it. A run started with the old example pauses `PAUSED_TRANSPORT_CHANGED` at its next
  stage; resume it with `--accept-transport-change` (#717).
- `examples/claude-provider` is now the cloud-session guide only (#717).
- The Resolver's diagnosis names each implicated test by the exact identifier its failure evidence shows (a
  regression proof's `case_tests`, `fail_to_pass` or `pass_to_pass`, a failed test run, a finding), beside its
  case or criterion ID and correction, and says a test is unidentified rather than guessing a name; a bare
  criterion ID no longer stands in for a test. Report schema, scoring and repair checks are unchanged (#775).
- The findings ledger (`autocode_findings`) takes the typed `RunState`, and `tests/test_run_state.py` ratchets the
  remaining unannotated `state` parameters (888) so new code cannot add more. A `goal_contract` saved as `null`
  now reads like an absent contract when findings are recorded or scoped, instead of raising (#695).
- When the scenario harness's time budget ends a drive, the error (and a scenario's `harness_error`) now says
  where the budget went: each earlier CLI call's seconds, the status reads together, the harness's own time
  between calls, and how much time the cut-off call had left when it started. A CLI test that removes its
  fixture keeps no `steps.jsonl`, so its failure message was the only record left (#967).
- When a supervised provider or command launch stops with "Keeper did not arm within the launch limit", the error
  now says where the limit went: the limit, when the parent spawned the keeper and the provider and sent the
  ownership frame, whether the keeper is still alive and in what process state, whether it read that frame (Linux),
  and whether it wrote a receipt. The CLI's own lifeline guard keeps the bare message. The 15-second limit,
  cleanup and refusal to release the provider are unchanged; this is a diagnostic only, the cause is still open
  (part of #989).
- Six more modules take the typed `RunState`: the findings ledger's companions (`autocode_finding_cause`,
  `autocode_finding_close`, `autocode_finding_rescope`, `autocode_risk_findings`, `autocode_validation_rounds`) and
  `autocode_milestone_scope`, so the untyped-`state` ratchet drops from 888 to 871. The run-state key check now
  follows a key held in a module constant, which brought `validation_only_rounds` into the contract. A
  `goal_contract`, `current_task` or `validation` saved as `null` reads as absent when a milestone's scope or a
  validation's freshness is worked out, instead of raising (#695).
- The AutoResolver's modules (`autocode_resolver_recovery`, `autocode_resolver_human`, `autocode_resolver_runtime`
  and `units/autoresolver`) take the typed `RunState`, so the untyped-`state` ratchet drops from 863 to 780 and mypy
  checks those 81 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- The progressive-planning record's writer (`autocode_progressive_state`) takes the typed `RunState`, so the
  untyped-`state` ratchet drops from 780 to 742 and mypy checks those 38 function bodies. The 34 `state` parameters
  in `autocode_program` stay untyped: they hold a program's own record, not a task run's. Type-only: no behaviour,
  output or `state.json` change (#695).
- The milestone gates (`autocode_milestones`), the planning unit (`units/autoplanner`) and the goal lifecycle
  (`autocode_goal_lifecycle`) take the typed `RunState`, so the untyped-`state` ratchet drops from 742 to 680 and mypy
  checks those 62 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- The goal contract (`autocode_goals`) and the runner's regression proof (`autocode_regression`) take the typed
  `RunState`, so the untyped-`state` ratchet drops from 680 to 628 and mypy checks those 52 function bodies.
  Type-only: no behaviour, output or `state.json` change (#695).
- The Builder retry policy (`autocode_builder_policy`), the parallel Builder dispatch (`autocode_dispatch`), stage
  recovery (`autocode_stage_recovery`), the planning handoffs (`autocode_planning_artifacts`), the brief obligations
  (`autocode_brief_obligations`) and the reviewer fallback (`autocode_reviewer_fallback`) take the typed `RunState`,
  so the untyped-`state` ratchet drops from 628 to 545 and mypy checks those 83 function bodies. Type-only: no
  behaviour, output or `state.json` change (#695).
- The operational-information re-evaluation (`autocode_operational_information`), workflow job failures
  (`autocode_job_failure`), reviewer routing (`autocode_workflow`), the classification retry
  (`autocode_classification_recovery`), pause authority (`autocode_pause_authority`), the recovery view
  (`autocode_recovery_view`), the external repair handoff (`autocode_repair_handoff`), recorded check replay
  (`autocode_replay_checks`), the risk obligations (`autocode_risk_obligations`) and the parallel Builder quota
  handoff (`autocode_worker_quota`) take the typed `RunState`, so the untyped-`state` ratchet drops from 545 to 451
  and mypy checks those 94 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- The recovery allowance limits (`autocode_recovery_limits`), a parallel Builder member's model stop
  (`autocode_member_stop`), Builder failure classification (`autocode_builder_failure`), the CLI's saved-run actions
  (`autocode_run_actions`), the progress view (`autocode_progress_view`), design coverage (`autocode_design_coverage`),
  the controller owner (`autocode_controller_owner`), bug-investigation questions (`autocode_bug_questions`), the
  AutoReview unit (`units/autoreview`), the completion gate (`autocode_completion`) and checkpoint restore
  (`autocode_checkpoint_cli`) take the typed `RunState`, so the untyped-`state` ratchet drops from 451 to 374 and mypy
  checks those 77 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- Visual capture verification (`autocode_visual_evidence`), the human source log (`autocode_source_log`), the replay
  view (`autocode_replay_view`), recovery-note retirement (`autocode_recovery_context`), progressive completion
  (`autocode_progressive_completion`), planning clarification (`autocode_planning_clarification`), launch inputs
  (`autocode_launch_inputs`), job model routing (`autocode_job_route`), design intake (`autocode_design_intake`), code
  checkpoints (`autocode_code_checkpoints`), the pause authority steps (`autocode_action_authority`), the verification
  plan (`autocode_verification_plan`), source tracing (`autocode_source_trace`), risk evidence
  (`autocode_risk_evidence`), retained work (`autocode_retained_work`), requirement cues (`autocode_requirement_cues`),
  `prune-run` (`autocode_prune_run`), dependency waits (`autocode_dependency`) and milestone carry-forward
  (`autocode_carryforward`) take the typed `RunState`, so the untyped-`state` ratchet drops from 374 to 287 and mypy
  checks those 87 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- In a `--package` run, a change outside the package is a blocking finding (#711): before each Tester and Completion
  Reviewer dispatch (not the Code Reviewer, Designer or Design Reviewer), the runner compares the candidate with the
  run's base, and any file added, modified (content or mode) or deleted outside the package (a rename counts on both
  sides) opens one finding with source `runner` naming each path. What the regression proof does not count (AutoCode's
  `.autocode/` files, bytecode, the runner's dependency links, an ignored file the approved plan does not name) does
  not count here either. The completion gate refuses while the finding is open, and only a later check that finds no
  such change closes it. `--accept-completion` runs the same check once its own checks pass, so closing the finding
  with `--close-finding` does not accept the change. Before, a run that owed no regression proof (a build whose
  criteria name no test) completed with the change. Neither this check nor the regression proof counts an untracked
  Git repository or a submodule's uncommitted work the checkout held at launch, which every new package run now
  records (`package_outside_at_launch`), while it is still a Git repository; once deleted or no longer one, the
  finding names it and tells the Builder to leave it to the person. A package run saved without that record leaves
  every nested repository and submodule's work out of the check. Nor do they count the files the runner wrote for the
  run while unchanged: the bug fix's diagnosis note and a review's or design review's report are compared with what
  the runner wrote, and a changed one is reported; a design check's blockers and what an earlier turn left are
  recognized by path only, so an edit to them is not seen. Before, the proof left a package bug fix with its own
  diagnosis note, or an in-place run beside a nested repository, `UNVERIFIED`. Only the Builder's handoff states the
  write scope (`write_scope`); nothing limits its writes while it works.
- The money cap (`autocode_cost`), token usage (`autocode_usage`), efficiency measurements (`autocode_efficiency`),
  evidence report publication (`autocode_evidence_export`, except `record`), `--status` rendering
  (`autocode_status_command`), progress updates (`autocode_status`, except `persist`), runner checks
  (`autocode_runner_check`), review report schemas (`autocode_report_schema`), the recovery chain
  (`autocode_recovery_dispatch`), protected test gates (`autocode_protected_oracles`), planning metadata recovery
  (`autocode_planning_metadata`), the output display policy (`autocode_output_policy`), timeout changes
  (`autocode_operational_change`), network retries (`autocode_network_retry`), Investigator report recovery
  (`autocode_job_report_recovery`), the report format correction (`autocode_format_correction`), the repeated-failure
  ledger (`autocode_failures`), draft example corrections (`autocode_draft_examples`), the conversation projection,
  policy and ingress (`autocode_conversation_projection`, `autocode_conversation_policy`,
  `autocode_conversation_ingress`), original-brief evidence (`autocode_brief_evidence`), the CLI's resolver-answer and
  decision steps (`autocode_action_resolver`, `autocode_action_decisions`), accepted source edits
  (`autocode_accepted_source`) and the test contract fixtures (`goal_fixtures`) take the typed `RunState`, so the
  untyped-`state` ratchet drops from 287 to 201 and mypy checks those 86 function bodies. Type-only: no behaviour,
  output or `state.json` change (#695).
- Operator prerequisites (`autocode_task_preflight`, `autocode_preflight_contract`), the first serial repair
  assignment (`autocode_rework_policy`), saved-run replay (`autocode_replay_transport`, `autocode_replay_source_trace`),
  requested Go test names (`autocode_native_test_names`), the approved source scope and contract approval
  (`autocode_source_scope`, `autocode_contract_identity`), each stage's context packet and the units' model request
  (`autocode_stage_context`, `units/common`, `units/autocode`), run setup and configuration (`autocode_run_setup`,
  `autocode_configure`, `autocode_containment_policy`, `autocode_verification_config`, `autocode_base_patch`), the
  isolated Builder and its retries (`autocode_builder_worker`, `autocode_builder_recovery`, `autocode_worker_limits`),
  result and repaired-report application (`autocode_result_application`, `autocode_repaired_result`), recovery
  (`autocode_validation_recovery`, `autocode_report_retry`, `autocode_recovery_progress`, `autocode_recovery_grants`,
  `autocode_recovery_inputs`, `autocode_provider_recovery`, `autocode_budget_recovery`, `autocode_action_recovery`),
  human review (`autocode_human_review_artifact`, `autocode_review_rejection`), the plan and its revisions
  (`autocode_contract_revision`, `autocode_draft_assignment`, `autocode_program_guidance`, `autocode_planning_graph`,
  `autocode_repair_provenance`, `autocode_base_examples`, `autocode_toolchain_requirements`), verification and visual
  evidence (`autocode_verification_inspection`, `autocode_verification_view`, `autocode_visual_profile`,
  `autocode_visual_acceptance`), request usage (`autocode_request_usage`), risk disclosure (`autocode_risk_disclosure`),
  task worktrees (`autocode_worktrees`, `autocode_workspaces`), execution checkpoints (`autocode_checkpoints`),
  joint-planning transports (`autocode_joint_transport`), failed-job source captures (`autocode_job_source`), design
  revisions (`autocode_design_revision`), the CLI's edit step (`autocode_action_edits`) and a UI run's accepted plan
  (`autocode_ui`) take the typed `RunState`, so the untyped-`state` ratchet drops from 201 to 110 and mypy checks those
  85 function bodies. Type-only: no behaviour, output or `state.json` change (#695).
- No module in `tools/` is in an import cycle any more. Which role and engine run a stage (`autocode_stage_roles`), the
  planning cycle (`autocode_planning_cycle`) and the units' `ModelRequest` type (`units/model_request`) moved unchanged
  out of the planning unit (`units/autoplanner`) and `units/common`, which re-export them under their old names. That
  took the last six modules out of the cycle: the goal lifecycle, reviewer routing (`autocode_workflow`), the planning
  unit and its `autocode_planning` shim, `units/common` and the stage context. `tests/test_architecture.py` now fails
  when any module joins a cycle. Structure only: no behaviour, prompt, output or `state.json` change (#695).
- Under a milestone budget you set (`--max-milestone-seconds N`), a climbed Builder attempt (the milestone's
  stronger attempt or a climb on the Builder's effort ladder) is timed before it launches, from the last Builder
  attempt's duration held to the stage time limit. When the milestone's counted time plus that projection would
  pass the budget, the run pauses `PAUSED_MILESTONE_BUDGET` before the attempt, naming the climb, the projection,
  the milestone's time so far, the total and the budget to resume with; `--resume-paused --max-milestone-seconds M`
  with `M` at least that total launches exactly that attempt. Before, the milestone budget was checked only once
  its time was already spent, so the climbed attempt launched. The cost cap and the run's active-time budget are
  checked first. The new-run default, a delegated budget, a progressive run's slice budget and a budget given with
  `--max-milestone-seconds` while turning checkpoints on for a saved run (`--milestone-checkpoints` on a resume, or
  `--request-milestone-checkpoints`) are not projected, and Tester and Completion Reviewer climbs are not checked
  against it. On every `PAUSED_MILESTONE_BUDGET` stop, the advice AutoResolver's request appends to its decision
  and the stop reason now names `--max-milestone-seconds` instead of `--resolver-response provide_information`
  followed by a resume. For a progressive run's slice-budget stop, which shares the status, it asks for a slice
  budget above the slice's counted time, which a resume does not restart, and `--max-seconds` when the stop names
  `run_seconds`. The request's options, the status view's `needs.action` and the progress line still offer that
  response, which AutoResolver holds at this stop as before; what releases the pause is unchanged (#611).
- A rework loop that stops because a repeat brings no new evidence (the recovery novelty hold, "No causal
  progress for the same incident") now says what the run has spent of its cost cap. With `--max-cost-usd`, the
  hold's reason, in the line printed when the run stops and in the stop reason `--status` shows, is followed by
  the `Cost:` line `--status` prints: "... authorizes one attempt under existing limits. Cost: $0.53 so far; cap
  $5.00." You can see what is left of the cap before the one scoped retry the hold admits. Without a cap nothing
  is added, as the cost stops do. The pause status, exit code and request kind are unchanged. The hold's own
  record and AutoResolver's request keep its reason without the spend, which is read again whenever the stop is
  written: a cap changed at the hold, with or without `--resume-paused`, is the cap the stop then states, and
  removing the cap removes the `Cost:` line. The `rework-same-failure` scenario's oracle now checks that the stop
  states the status view's spend and cap (#611).
- In a `--package` bug fix, the Investigator is told the package (#711). Its handoff gains `package_scope`: the
  package, `suite` (the command the run tests the package with, the suite detected there or `--test-command`) when
  the run has one, and an instruction to name only files inside the package. A reproduced diagnosis whose
  `affected_paths` or `test_paths` name anything outside the package is refused as invalid output, so it goes
  through report repair with the reason and the run pauses rather than plan from it; before, it was accepted and the
  fix was planned from it. When the fix does need a file outside the package, the instruction and the reason tell
  the Investigator to keep naming it, so the run pauses: such a fix needs a run without `--package`. The diagnosis
  note stays under `docs/bugs/` at the repository root and is still left out of the check for changes outside the
  package. The scripted Investigator in `scenarios/` names only the package's files when its handoff names a
  package, so `bugfix-monorepo-package`'s broken variant still reaches the Builder.
- Native Windows (#698): the last thirteen runtime modules that imported `fcntl` at load (the checkout, registry,
  intervention, milestone-request, usage, worktree and conversation locks among them) now lock through
  `autocode_util.lock_file` / `unlock_file`, so the CLI loads without `fcntl`. On Linux and macOS each lock is the
  same exclusive `flock`, blocking or not, with the same busy error. The registry, intervention and conversation locks
  unlock only a lock they took, so on Windows a timed-out or interrupted wait keeps its own error. `tests/test_windows_portability.py` now
  allows no module-level POSIX-only import and loads the CLI with `fcntl` unimportable. On Windows the CLI still
  stops loading at `autocode_junit`'s POSIX-only open flags; [Native Windows](docs/windows.md) records that and
  the POSIX-only calls the thirteen modules still make.

### Removed

- The dashboard's separate "Recover saved work" control for an interrupted attempt (`recover_stage`). It ran
  `--abandon-stage` after checking only the attempt id, not the recovery card's token, so other changes to the
  saved pause after inspection went unchecked. The same control is on the recovery card, bound to the saved
  pause; a task without a card asks for a refresh instead of offering an unbound command (#730).
- `examples/claude-provider/claude_stage.py`, `claude.toml` and `trial.py`: superseded by the built-in provider
  and the `claude-tiers` profile (#717).
- The unreleased `--engine qwen` transport. It could not complete a run: provider
  selection resolved its built-in OpenCode default and the engine's own conflict
  check then refused every run; a run that did start compared Codex's settings with
  its saved Qwen identity and paused at the first stage boundary; the transport
  asked for an output format whose single JSON array the event log cannot read; no
  adapter was wired into the event reader; and `doctor` and `autopilot` had no case
  for it at all. Qwen models remain reachable through the bundled KiloCode
  provider's Alibaba Token Plan route. A saved run that used the engine now pauses
  with `PAUSED_TRANSPORT_CHANGED`, the same retirement path `gocode` uses.

### Fixed

- When a role is copied mid-run from an existing role (such as Analyst or Investigator in the discuss
  and bug-fix workflows, Architect in the design workflow, Acceptance Tester in spec-first runs, Resolver,
  Stuck Investigator, or Utility route), it now inherits the source role's saved transport tool identity,
  preventing missing-identity failures when using external role transports such as `--role-transport` (#1426).
  A derived role whose own route stays on the run's tool (a Resolver with its own `--resolver-model` on
  OpenCode while the Completion Reviewer moves to another tool) inherits nothing and keeps that route. Before,
  it was handed the source role's identity, and every start then refused with "Saved role transport does not
  match its immutable route".
- When the OpenCode planning roles receive the complete Figma manifest and catalog as SHA-256 and
  byte-bound file references, their handoff now also carries the complete case roster inline (ID, route
  and state of every case, in manifest order), as Builder and Tester handoffs already did. Before, the
  case IDs were only in the referenced files (#1263).
- Ineligible plan approvals are rejected before stage reconciliation, preserving the stopped checkpoint and retained report. Verified conversation-action replays remain idempotent.
- `--package` follow-ups (#711): a feature that adds the first Go module in the package, on a base with no Go
  project, is no longer left UNVERIFIED, as at the root (#685). A `--test-command` written for the run's
  package as `cd PACKAGE && RUNNER` (unittest, pytest, node:test or `go test`) is read with that runner inside
  the package by the proof and the named-proof preflight, as the protected-test replay already read it. Before,
  the proof read it with the runner detected in the package: unittest when pytest is configured only at the
  repository root, and none in a package of a single root Go module, whose bug fix then passed on the exit code
  without naming a test. A package run no longer takes the learned test command from project memory, and no
  longer saves its own test command and framework there, where they became the default of every later run in
  the repository.
- Truncated command output counts a final write even when it races with the watcher cutting the file, preserving accurate dropped-byte totals (#1376).
- Keyboard focus reveals the full focused details tab on narrow screens and keeps the focus ring separated from the selected tab boundary in both themes (#1375).

- The native saved-profile refusal fixture supplies the JSON invocation adapter so it reaches its original pre-provider refusal assertion.
- Accepting a replacement model for a parallel Builder consumes its routing question and leaves the parent paused for explicit resume, instead of stranding it in an unauthorized clarification (#1370).

- The dashboard keeps a project in its project filter, Settings and the top New conversation scope when
  that project's only task ran in a task worktree that has since been deleted; only the missing worktree
  itself is hidden. Removing the project from an open worktree task's project details keeps the task open
  with its Restore banner instead of returning to All work. Merging #809 into the Figma integration (#1325)
  had broken both and failed the dashboard suite on master.
- Keeper admission rejects missing timing declarations without crashing; the nested-cleanup clock fixture supplies the current timing contract (#1366).
- Native Figma verification now confines read-only checks, captures and scoped writes on Linux with
  bubblewrap and seccomp, preserving original-owner admission and fresh proof requirements. The
  installed wheel includes the required capture/image resources; platform fixtures no longer
  change unrelated process discovery while simulating macOS.
- Native launch authentication retains kernel process identity when the wall clock shifts, and
  original owner loss stays explicit even when provider exit beats the lifeline watcher.
- Mobile artifact tabs reveal the whole focused tab and keep its focus indicator clear of
  the selected border in both light and dark themes. Native modules remain importable on Windows.

- macOS runs providers again under portable supervision with one stderr notice, as the owner chose
  in #1195; #1265 had made macOS refuse every provider launch (`PAUSED_PROCESS_CLEANUP`), fake runs included.
  Linux keeps the kernel boundary, and other unsupported hosts still refuse.
- Model-access preflight passes are now bound to the saved provider configuration: accepting a transport change
  re-probes the same models, while legacy model-only markers re-probe once instead of authorizing a new route
  (#1333).

- A native visual run's planning shell can no longer read AutoCode's run store. Before, the contained shell
  blocked only writes there, so a Planner could read its own run's `state.json`, events and receipts and every
  other run's files. On Seatbelt and bubblewrap the shell now reads only its own run's `planning/` artifacts in
  `.autocode/runs`. Each launch proves this through the actual native shell, records it as `private_reads`, and
  pauses as `PAUSED_TOOL_CONTAINMENT` if the boundary stops enforcing it (#1250).
- That planning shell also can no longer read these `.autocode` stores, which hold other runs, conversation
  records, investigation workspaces or what they keep: archived and bundled runs (`archive`, `bundles`), `autocode arena`
  attempts (`arena`), parallel Builder workspaces (`builders`), requirements conversation handoffs (`conversation-handoffs`),
  conversation start markers (`conversation-starts`), bug investigation workspaces (`investigation`), `autocode issue`
  worktrees (`issues`), `programs`, `autocode review-pr` checkouts (`pull-reviews`), the run `registry`, `replay`
  recordings, `task-flows`, `autocode verify` checkouts and reports (`verification`) and task worktrees (`worktrees`).
  A store is denied when it exists as the launch is prepared; none is created. Other `.autocode` directories, including
  other launches' `tool-containment-*` control directories, stay readable, as do its own scratch, project settings,
  retained design inputs and capture bundles. Each denial is in `private_reads`, the native-shell proof covers each store,
  and a profile missing any one of them pauses as `PAUSED_TOOL_CONTAINMENT` before the provider starts. So does a store
  first made after the profile was written, up to the launch's last check just before the provider is released: every
  check before then computes the denial again, including native preparation and the held launch's seal. That pause names
  the new store, and a plain `--resume-paused` prepares the boundary again with it denied. A store made after that last
  check, such as one made once the provider has started, causes no pause and stays readable to that stage until it ends;
  a later planning launch denies it. A store path that is a symlink, even a dangling one, or not a directory cannot be
  denied, so each native planning launch in that workspace pauses as `PAUSED_TOOL_CONTAINMENT`, naming the path: replace it
  with a real directory, or remove it, then `--resume-paused` (#1250).

- Completed runs now print every unresolved non-blocking finding and its evidence; the public status view exposes
  each finding's `blocking` and `evidence` fields so clients can show what completion accepted. Completion
  eligibility is unchanged (#1167).

- A scoped native Figma run (`VISUAL_SLICE_GATES=complete-cases-v1`) now takes the CONTINUE readiness shortcut:
  when the Completion Reviewer says CONTINUE although every completion gate passes, the visual gate is checked
  with the run's own scope authority, as terminal completion already was, and the reviewer is sent back once
  instead of the gate always failing closed. Public `--status` stays lock-free and reports scoped visual
  acceptance as `UNKNOWN` (with `completion_current` null) instead of a false `NOT_READY` denial when the
  runner's CODE scope authority is not available (#1255).
- Pull request CI selects affected fake tests and relevant heavy jobs against pinned event commits, with explicit prompt/CLI consumers and a stable required-check verdict. Master coverage and strict provider refusal remain unchanged.
- Native visual planning (`VISUAL_REVIEW_PROFILE=`): a Requirements, Planner or Plan Reviewer report that finished
  but failed validation now gets the ordinary bounded report-only repair of the same stage on the same saved route
  and model, through the run's native writer, instead of pausing at once with `PAUSED_INVALID_OUTPUT`. A resume does
  not renew a queued repair's attempts, `--retry-report` stays refused, and the planning review allowance is not
  charged for a repair. A resume that gives that stage's role a new model or reasoning effort archives the pending
  repair and runs the stage again as a fresh attempt on the new route, as before. Warning: that resume discards the
  repair even when none of its attempts has run, the fresh attempt is charged (with the two-review allowance spent,
  `autocode resume --plan-reviewer-reasoning-effort low` can stop the fresh Plan Reviewer at
  `PAUSED_PLANNING_BUDGET`), and restoring the old model later does not bring the repair back; to keep the repair,
  resume without changing that role's model or effort. A repair launch that stops
  (timeout, output limit, cleanup) is closed with `--abandon-stage`, as an original planning stop is. A native run
  no longer sends a stage pause to an Investigator it cannot run, so that pause keeps its reason and spends no
  investigation; a Builder failure classification still pauses as before. The final plan review (`plan_finalize`)
  now supports bounded report-only repair and publishes reviewed-plan records into the native visual protection
  journal before approval; and unparsed OpenCode planning launches that left the launch unclosed at
  `PAUSED_INVALID_OUTPUT` support operator closure via `--abandon-stage` without dispatching an agent (#1257).
- Milestone review prompts make a final validation task conditional on missing current independent criterion or whole-flow evidence, retaining the full completion gate (#1292). Repair stale rendered-prompt snapshots introduced by a master merge without changing their production instructions.
- Model-access preflight now probes each role through the tool that runs it. A role bound with `--role-transport`
  to a tool with `[auth]` billing routes, such as Kilo, is probed through that tool and its login is checked; before,
  it was never probed when the built-in OpenCode ran the other roles, and its prepaid route could fail after paid
  work. A tool that still has a model to probe has its login checked before the first request, and passes are kept
  per tool, so a pass on one tool never counts for the same model on another. Runs that use one tool are probed
  exactly as before, and their saved passes are still reused (#1287).
- The Resolver now climbs its effort ladder: a Resolver report still rejected once report repair is spent, or
  an uncertain Resolver attempt the operator abandons, moves the Resolver from GPT-6 Astra High to XHigh and
  then Max with a fresh session, and records a `reasoning_escalations` event. The ladder was keyed to the
  `astra` route, so the Resolver (which runs on its own `resolver` route) stayed on High, while the
  per-task Planner on the `astra` route climbed GPT-6 Astra against the 2026-09-28 decision; it no longer
  does. Saved runs read a ladder persisted under `astra` as the Resolver's, with no state migration. A
  recovery packet bound before a climb still holds after it, so the climbed attempt meets the packet's usual
  causal-progress check (`--retry-failed-stage` authorizes one attempt) instead of a stale handoff. Under
  `--max-cost-usd`, a Resolver climb is priced before its attempt launches, as every climb is (#611, #1345).
  `autocode models` and doctor now name the `astra` route "Resolver and per-task Planner", and the docs say
  which runs take `--resolver-model` (OpenCode-engine runs) and which seed the Resolver from `--astra-model`.
- Credential masking in exports (bundles, evidence reports, pull request bodies, plan files) no longer
  masks AutoCode's own `risk-<sha256>` declaration ids as `sk-` keys; every other `sk-` key is still
  masked (#720).

- A repair of the Plan Reviewer's final plan report no longer includes the superseded first draft's whole
  contract next to the revised draft under review. The final review itself never receives that contract, and the
  extra copy helped a program workstream's third final-review repair pass the 256 KiB repair limit and pause at
  `PAUSED_REPORT_REPAIR_INPUT`. The first draft's report keeps every other field in the repair, and its full text
  stays at its saved path. The revised draft's full contract appears once; the repair's `protected_contract`
  excerpt, taken from that same draft, still repeats its required behaviors, scope exclusions, constraints,
  failure cases, acceptance criteria and permission boundaries. The limit and every report check are unchanged
  (Refs #1337).

- `--planning-v2`: feedback, an answer, a follow-up or a program's plan guidance that changes the Requirements
  handoff now begins a new planning cycle with the configured Plan Reviewer allowance, as on the default flow.
  The corrected plan's first review was refused at `PAUSED_PLANNING_BUDGET` for the previous cycle's charges.
  The previous cycle's reports and charges move to `planning_history`; the same handoff admitted again, or a
  retried Requirements report with nothing new from you, keeps the cycle and its spent reviews. A planning record
  saved before this change keeps its charges until your next input (#1252).

- Under `--json`, a run stopped inside the build loop (`--pause-after-stage`, a time or iteration limit, a stop an intervention asked for) printed only `{"result": …}`, with no `run_dir`, `status` or `view`. It now prints the saved run's status payload with `result`. `tests/test_json_output.py` checks a requested pause and the iteration and time limits (#714).
- Dashboard: the Plan pane shows the attached conversation draft that the task's draft selection picks, read-only
  with its draft label, Planner attribution, freshness and earlier drafts, instead of "No saved plan yet", "Plan
  not ready yet" or an older unreviewed revision (which stays under a disclosure). History's "Read draft in Plan"
  link now opens that pane at every width rather than focusing the hidden plan rail. Reviewed and approved plans
  keep their presentation and chat-only approval controls (#1056).
- A CLI test that hits the subprocess fixture's 240-second deadline now reports what the killed CLI had printed:
  the last 4,000 characters of its stdout and stderr appear in the test error, and a retained fixture
  (`BUILD_AUDIT_ARTIFACTS`) keeps both streams whole as `command-timeout.stdout.log` and `.stderr.log`. The
  deadline and the exception are unchanged (Refs #1005).
- A new run checks the Builder's stronger attempt against the model list its provider gives for the run's
  routes, before any model call: a `--builder-strong-model` that list lacks (or whose moved Tester or
  Completion Reviewer would need a checker model it lacks) refuses the run, and a default stronger attempt it
  lacks is dropped, so the Builder retries once more and pauses naming the missing model instead of failing
  that launch partway through the run. Effort rungs are filtered by the same list, and one function,
  `autocode_route_ladder.next_route`, now decides every effort climb (#612).
- A `TaskRun` call that outlives its timeout no longer drops the output that reached the caller: the error
  message keeps the end of its stdout and stderr (or says none arrived), and `TaskRunError.partial_output` holds
  both whole. Output the CLI had not yet flushed is still lost. The limit and process cleanup are unchanged. A
  timed-out status read in a loaded suite gate now keeps whatever output it had already sent (#992).
- Automatic billing-route access probes now count toward run money/time limits, retain interrupted usage, and honor Stop between requests after verified cleanup (#1291).

- Provider supervision preserves a watchdog handoff failure when its lifeline has already closed, and
  never writes completion metadata into an unrelated file that reused the descriptor (#1278).

- Keep repeated-failure resume admission in the cycle-free recovery policy module, preserving
  inspected retries and their one-use authorization while shrinking the CLI (#899).

- Run automatic model-access probes inside mandatory provider supervision, refusing
  unsupported hosts and unverified cleanup. Preserve failed probe receipts on retry
  and keep timed-out probes uncertain rather than caching an access pass (#1283).
- Clarify test-host requirements: macOS supports editing and checks that avoid
  supervised provider launches; fake CLI and scenario stages use supported Linux
  or existing Linux CI. Strict host refusal and optional live verification remain
  unchanged (#1274).
- `tools/run_suite.py` compiles `tools/` bytecode once before any test module starts. With bytecode writes
  off for the run (#935), every CLI process a test launched compiled the ~330 runtime modules from source,
  about three quarters of a `--status` query's CPU, which on a loaded parallel run can push the concurrent
  task-workspace test past its 10-second status limit. It compiles the interpreter's stdlib and site-packages
  outside the checkout too: a process started with `-E` or `-I` rewrote a stale stdlib cache during a check replay,
  which read it as a changed dependency. Nothing writes bytecode during the run (#999).
- The lazy-validator scenario now requires the Validator attempt and its recorded
  citation refusal; empty run evidence and unrelated pauses cannot pass (#1142).

- Keep valid Node 22.14 ordinary test results usable as named proof when Node's
  event omits the test type; suites and malformed retained evidence keep their
  existing checks (#1266).
- A harness-guarded CLI whose keeper does not discharge within the unchanged eight-second bound now exits 2 with
  `Harness keeper discharge did not finish within its bound`, naming the receipt phase it saw and the seconds since
  its finished message, instead of an uncaught `TimeoutExpired` traceback. Every keeper's terminal supervision
  receipt gains `stop_timing`: the stop request, sampling-loop exit, the loop's latest and a discharge's final
  process sample, and the time spent in whole-host session and process-group scans, as seconds before
  publication. The diagnostics change no wait, ownership check or cleanup decision (part of #1143).
- Restore strict task-stage provider refusal on unsupported hosts, including macOS, before any
  child or supervision receipt is created. This replaces the
  macOS-only fallback from #1195; ordinary verification commands retain portable supervision (#454).
- A stage handoff lists at most 200 protected tests (32 KB) of its affected paths, then says how many more
  there are and points at the retained full inventory. Copying every match once made a 7.8 MB Builder prompt
  that overflowed the model's context; the protected binding and the original-test replay still cover every
  file (#1140).
- Planning stages now check each acceptance criterion against itself before returning the plan: its examples
  must agree with each other, with its own rule and with an approved design, and a boundary the request and
  design leave open (a value exactly at a limit) stays untested instead of being stated both ways. A live
  `discuss-then-design-then-build` build turn otherwise had to ask the user to reword such a criterion. The
  approved-design rule no longer claims only an approved criterion needs the user to change; approval rules
  are unchanged (#732).
- Report repair reads a configured tool's saved report, or the Claude provider's event log, as the original, so
  finding dispositions survive the repair (#717).
- Supervision qualification docs now match the accepted macOS portable policy and distinguish completed provider/harness fault coverage from unqualified standalone helpers (#454).
- The dashboard no longer treats a task's Git worktree as a project. The task and its linked conversation
  stay under the parent project in the sidebar and project filter. Opening the task keeps that project
  selected, and New conversation (including a stopped task's "Start a new conversation") starts in it.
  Task status and task actions still target the worktree. A project the dashboard knows only through a
  task worktree can be removed from Settings (#809).
- Keep the main CLI within its existing architecture size limit by moving iteration-limit policy to the build loop, preserving the compatibility name and limit behavior (#1256, #881).
- Keep the newly integrated `autocode wait` checkpoint boundary compatible with the shared `RunState` contract and signature guard (#1253, #1256, #881).
- Dashboard links between the conversation and the artifact pane now work on phones. At 759 px and below,
  chat links such as Open preview, View changes, View plan, Review checks and Inspect open the Details
  drawer on the pane they select. Work and Plan links (Open in conversation, Review in conversation) close
  that drawer, open any collapsed section around their chat target and focus it. Previously the selected
  pane stayed hidden, or the target could not take focus because the conversation was still inert. The
  links still only navigate, and polling never reopens the drawer or moves focus (#1054).
- Explicit run-state parameters now use the shared `RunState` contract, so type checks reject unknown keys and invalid recovery-counter values instead of silently accepting plain dictionaries. Guarded relative imports preserve installed CLI startup; a signature ratchet prevents regression (#881, #695).
- Document contributor layers, canonical stage names and workflow-job wiring, and align verification guidance with focused fake tests and current CI platforms (Refs #695).
- The Builder's stronger attempt and the cross-model guard share one verifier-independence rule: a Tester or
  Completion Reviewer in the stronger model's GLM or MiMo family now moves to the checker model instead of
  staying and pausing the escalated run with `PAUSED_CROSS_MODEL` (on a configured tool too), a new run
  refuses a `--builder-strong-model` that shares its checker model's family at creation rather than mid-run,
  and a tool's `[builder_retry]` table naming such a pair is refused when it loads (#612).
- Every documented task-run need and Resolver scope now has a fast execution-contract test through
  the real CLI and public TaskRun methods. Scoped permission answers reject unoffered choices before
  saving a decision, while free-text permissions and exact timeout choices retain their existing
  behavior. Progress guidance names planning feedback/limits, operational responses and scoped
  resume controls. A failed job without its original source identity now asks for archive/source
  inspection before a new run instead of saying nothing is needed from the operator. Progressive
  material permission prompts accept authored conditions; revised plans still require fresh approval
  (#1010).
- Include the existing progressive-learning-journey CLI authority and restart checks in
  the scenario CI gate, one case per process. Unrelated PRs retain the existing slow-test
  selection; master and changes to scenarios or the suite run the checks (#455).
- Scope editable-install verification to AutoCode's package before hashing, so concurrent test fixtures elsewhere in the checkout cannot change a proof's dependency context. Package changes and read failures still invalidate reuse (Refs #1215).
- Declare the protected acceptance-test file mapping type so the spec-first workflow passes the repository type-check gate (#1215).
- Refresh the fake Plan Reviewer's source coverage after it cites an accepted Resolver correction, so joint review reaches fresh plan approval (#1215).
- Reuse the freshly verified Figma inventory catalog and resource blockers within a
  status projection, avoiding duplicate topology parsing while each later read still
  checks reference identity, hashes and dimensions. Compute reusable saved captures
  once per projection for both coverage and retained results; later reads still
  reject source or evidence changes (Refs #1227).
- Keep fake Resolver reports aligned with the requested nullable recommendation schema, preserving strict retained-proposal comparisons during classification recovery (#1215).
- Live runs work on macOS again. macOS has no seccomp, so providers there run
  under the portable lifeline and sampled ownership that runner commands use,
  with a one-line notice and no `session_boundary` in their receipt. The fallback
  is macOS only again: a Linux host whose boundary fails (wrong ABI, CAP_SYS_ADMIN,
  namespace mismatch) refuses provider exec, as #1187 intended (#1195).
- Restore the Resolver prompt regression fixture to the shipped role schema, preserving recommendation isolation and expected-failure command guidance (#1215).
- Use the shipped review schema in both plan-rule prompt fixtures so Resolver recommendation fields no longer break their checks (Refs #1215).
- Bind recorded-check replay's source-trace review to its authenticated original occurrence and fresh evidence, while retaining exact semantic scope and simulated-only proof (Refs #1215).
- Accept older Resolver reports that omit the nullable recommendation field,
  preserving the raw report and treating omission as no new authority (#1211).
- Apply explicitly accepted Resolver criterion corrections as unapproved draft
  revisions through the configured plan review and fresh approval boundary;
  preserve verification requirements and reject stale recommendations (#679).
- `--answer`, `TaskRun.answer()` and `--chat` refuse an answer to a question with
  `options` unless it is one of those labels or the question's `proposed_default`.
  The refusal lists the valid labels, saves nothing and leaves the Resolver token
  current; `--chat` asks again. Questions without options still take free text (#1013).
- Keep an answered Resolver request consumed when a retained private proposal
  is replayed after elapsed-time accounting advances; duplicate reviews still
  defer without reissuing the question or granting another attempt (#1108).
- Accept a completed review when the current source already has a Resolver
  diagnosis, retaining its unanswered request instead of rejecting the report
  and rearming a retry loop. Consumed responses still grant no new attempt;
  meaningful source or verification-setting changes can reopen diagnosis (#1108).
- Refuse a parallel Builder retry when its saved route differs from the run's
  current Builder route, including after a separate settings save. The refusal
  names both routes and the existing model-question or settings-restoration
  recovery; completed siblings and the approved goal are retained (#1097).
- Preserve nested verification preparation and replay commands alongside the
  mandatory provider session boundary; runner commands retain their separate
  portable lifelines and sampled SID guards (#454).
- Keep v2 prerequisite probes and worker sandbox helpers owned after caller
  loss, with durable pre-exec admission and verified cleanup before readiness (#454).
- Retain provider children that create a new session and reparent before any
  sample. On supported Linux hosts, record kernel-mediated session transitions
  before allowing them; refuse provider exec when this boundary is unavailable
  (including macOS), rather than publishing unverified cleanup (#454).
- Restore refusal before provider launch when the required kernel containment
  is unavailable, and acknowledge cancelled test requests only after their
  exact caller exits (#1202).
- Keep scripted providers compatible with source-trace generation schemas in
  fresh plans and report repairs, retaining supplied citations and failed
  verdicts instead of stalling planning or completion (#1202).
- Keep an unseen reparented provider child owned when it changes process groups
  but stays in the admitted session. Verify fresh native membership and refuse
  uncertain empty-session scans (Refs #454).
- Keep the parent checkout locked through parallel Builder cleanup when the
  Orchestrator disappears; worker keepers retain the kernel lease, and uncertain
  cleanup retains birth-identified ownership for the next writer's admission (#454).
- Stop a provider's child that reparents before the first keeper sample but
  remains in its recorded session group, including when the keeper itself dies.
  Preserve the provider's collected exit code and verify each process birth
  before cleanup signals (Refs #454).
- Scenario harness owner loss and CLI death let parallel worker lifeline keepers
  finish their declared cleanup before the outer keeper or harness force-stops
  the tree. Cleanup remains bounded; task deadlines and provider budgets stay
  unchanged (#454).
- Preserve session-aware verification preparation custody and settle transient
  unrelated PID churn before declaring keeper cleanup uncertain. Unknown process
  ownership and denied inspection still block cleanup; fresh leader births
  prevent a retired group from capturing foreign processes (Refs #454).

- Recheck a retained Resolver diagnosis after effective settings change instead
  of replaying its stale blocker. Unchanged inputs and budget-only changes keep
  the existing diagnosis; legacy diagnoses with unknown settings remain held (#1106).
- Job recovery records the saved suite and regression commands, so changing a
  command invalidates an exact retry instead of reusing stale configuration (#1107).
- Make the Resolver identity purity test guard canonical source readers as well
  as compatibility aliases, with injected-read controls and observed snapshot
  use in the adjacent source-change and truncated-review fixtures (Refs #1127).
- Builder failure tests now exercise the canonical source reader, verify it is
  consumed, and reject a changed source revision; remove unused Builder snapshot
  mocks that hid the tested seam (Refs #1127).
- Final completion and an adopted external repair require a passing regression proof
  for every milestone's `test:` and `guard:` criteria, even when the current milestone
  has none; a milestone's own review still proves only the cases due at that point (#1112).
- Include each feature milestone's cumulative changed Python test files in a
  saved literal pytest/unittest regression selection. Keep existing selectors,
  filters and bug-fix command authority; missing or failing acceptance cases
  still block the runner proof (#1105).
- Recovery no longer depends on which dispatch path hit the pause: the live loop,
  serial unit dispatch and explicit resume share one ordered recovery chain, so a
  truncated review recovers automatically on resume and a provider-capacity pause
  recovers during a serial (unorchestrated) stage (#1071).
- Route the remaining report-repair and permission-recovery running transitions
  through the shared status owner, with a ratchet preventing direct writes (#1071).
- Restore master lint after the model-route advisory change by sorting the CLI's
  package and standalone import blocks (#1027).
- A quota-stopped Investigator accepts an explicit model answer, saves its preparation pin, and issues a fresh exact-retry token (#970).
- Keep repeated split and equals-form TaskRun model options current after an
  accepted route answer, so resuming does not retry the exhausted model (Refs #1010).
- Apply explicitly selected suite, tool and stage timeout allowances when a
  structured permission question is answered, and preserve them across TaskRun
  resume instead of retrying under the old settings (#987).
- Apply saved operator tool, stage and milestone limits to explicitly retried
  parallel Builders. Successful siblings, frozen model routes, recorded attempt
  deadlines and accumulated spend are retained; automatic recovery does not
  adopt the parent's limits (#1096).

- Warn after a saved model-route change creates a shared Requirements, Planner, or
  Builder producer/consumer route; preserve mandatory verifier independence (#979).

- Accept literal UTF-8 briefs from `--brief-file PATH` or `--brief -` (stdin),
  retaining shell syntax and line breaks; save and expose the task's SHA-256
  so callers can verify the received request (#1015).
- Align configured-provider preflights with stage credential filtering and show names-only opt-in guidance on authentication failures (#975).
- Make rework source fixtures observe the actual snapshot reader: human decisions
  stop before reads, and direct repairs require fresh source after queue admission (#1127).
- Keep unittest output parsing in the existing Python test module with unchanged
  named outcomes and setup classification, and tighten verification to 3,352 lines (#1125).
- Keep Go JSON test-result parsing in the existing Go test module, preserve
  verification's compatibility entry point, and tighten its size limit (#1125).
- Keep verification's JS and shell literal scanner in a pure module with
  compatibility exports, and prevent the remaining verification controller
  from growing beyond its reduced size (#1125).
- Preserve valid Node changes when unrelated package scripts have unresolved
  inputs or product code adds package `imports`/`exports`. Keep base test policy
  while loading candidate modules, reject maps that may redirect a runner,
  and avoid redundant definition suites and per-file Git processes (#652).
- Refuse AutoCode self-builds that can edit their executing controller or run
  outside a linked worktree. Public status records the saved controller identity
  alongside the Builder's base revision; safe caller-owned worktrees remain
  supported (#1017).
- Reject false PASS in suite preservation caused by inherited package-manager
  configuration, edited symlink targets, missing per-test evidence, or reversions
  of reviewed code. Keep proof copies outside the candidate workspace and compare
  the retained suite against the candidate's actual reviewed-source changes (Refs #652).
- Name the configured model prefixes when a billing-route check refuses an
  unrouted model, so the pause identifies the available routing choices (#973).
- Explain disk-full failures during parallel Git dispatch and verification-copy
  preparation, preserving the paused run and original diagnostic so work can
  resume after freeing storage (Refs #971).
- Rejected answers and incorrect recovery flags now show the current scoped
  recovery command and private token; wrong clarification response forms retain
  the waiting request instead of becoming an invalid-output pause (#909).
- Show pending question IDs and the current Resolver token on stderr after a
  saved answer and in status, making consecutive answers readable while keeping
  status stdout as JSON (#1014).
- Offer an exact read-only Investigator retry after a failed Builder classification,
  retaining pending Resolver proposals and existing failure and spending limits (#961).
- Retry an explicitly retryable native network failure once when the owned process
  stopped normally before any observed turn/tool or source effects; retain both
  attempts and usage, and preserve manual holds for uncertain or repeated failures (#908).

- Fast PR tests now check the provider reporting contract in every planning prompt
  variant, catching the regression that full-suite tests found after prompt extraction.

- Offer an explicit same-engine model choice after an authenticated response output-limit stop, retaining incomplete work and usage without automatically retrying Builder or Requirements.
- Requirements coverage now requires the whole ignored statement, so ignoring
  a short heading cannot hide a longer requirement containing the same words.
- OpenCode request intervals now pair starts and finishes within the same
  message; ambiguous timing stays unknown while known usage remains available.
- Reuse a successful new-run model inventory for its immediate route validation,
  removing a duplicate provider catalogue subprocess before the first interaction.
  Resumes and later validation still fetch a fresh inventory (#727).
- Clarify the v1 Requirements report's ignored-statement string-array shape
  and nonoperative source-label guidance while preserving actual examples and
  requested literal output.

- Pin Ruff and mypy in a shared local/CI lint dependency file so upstream tool
  releases cannot change the required gate without a reviewed version bump (#905).

- KiloCode stages now use `kilo run --auto`, so ordinary permission requests
  during noninteractive runs no longer terminate the provider. Effective native
  deny rules remain in force; custom provider files need the same command update
  (#891).

- New provider-defined Requirements routes inherit an explicit `--glm-model`
  before defaults, including KiloCode and native Codex; explicit Requirements
  choices, conversation-handoff profiles, separate reasoning efforts and saved
  role pins remain authoritative (#889).
- Present artifact review when automated criteria and the technical flow pass
  but the contract still requires human acceptance, avoiding repeated validation
  while retaining current evidence checks and separate artifact approval (#988).

- Scope diagnosed bug regression cases to approved milestone test bindings, retain accepted cases, and require every case at final completion.
- Refuse unsupported dotted Python named-proof selectors, including paired
  Markdown code spans, before draft installation and goal approval, preserving
  supported names and criterion-ID fallback (#1000).
- Report repair permits the provider-required JSON artifact write while continuing to forbid repository source edits.
- Keep report-file provider payloads and validation scripts in each report’s run artifact directory so read-only stages preserve repository source.
- Preserve the original human task and named preservation guards when planning from a bug diagnosis.
- Supply the complete approved contract to discovery report repairs so independent protected constraints remain intact.

- Run all lint diagnostics after a failed lint/format check, and report the real
  Compose gate on every pull request so master can require both suite and Compose (#843).
- Clarify provider-derived Requirements defaults and the separate Planner and
  Requirements override flags in `docs/providers.md`.
- Match the parallel quota fixture recognizer by syntax so formatting cannot
  silently omit its required clarity field before worker recovery tests (#854).
- Guard the OpenCode, planning and orchestrator compatibility exports in flat
  and installed-package modes against removal by import cleanup (#845).
- Run direct Seatbelt enforcement tests in a targeted macOS CI job that rejects
  unavailable containment, empty selections and skipped tests (Refs #709).
- Strict macOS tool containment permits accented and CJK workspace paths while
  retaining protected-path denials and quote/backslash escaping (#812).
- Verify through the public CLI that an exhausted report-repair allowance buys
  no third provider call, even when successive errors differ (#846).

- Doctor checks psutil in the process keeper’s isolated interpreter and explains how to fix PYTHONPATH-only installations (#815).
- Recovery browser fixtures can import core modules when launched directly
  with no checkout-specific PYTHONPATH, as in CI (#856).

- Preserve review scenario seed context so the supplied PR patch applies and
  both regression mutation checks execute after repository formatting (#853).

- Keep native inventory fixture injection at its requested output indentation
  when formatted report-repair code contains the same output statement (#851).

- Registered Codex artifact providers refuse workspace relocation and malformed
  or conflicting config overrides before launch, preserving runner-bound paths (#811).
- Refuse malformed legacy command receipts, including timed-out, interrupted,
  errored or uncollected entries, from contributing completion evidence (#813).

- Verification copies prepare large source inventories using packed source
  blobs while retaining Git staging rules, source checks and clean replay.
- Preserve fresh-task `--explain` previews when combining CLI corrections, while
  keeping explicit saved-run inputs exclusive and explanation commands read-only.

- Preserve a separate command-output capture for each verification attempt, including successive Analyst probes and report repair (#806).

- Text checkouts use LF across Git line-ending settings, preserving binary
  assets; WSL installation notes separate Linux and Windows environments (#802).
- V2 contract-writing stages and report repairs receive the progressive-plan
  rules required by their output schema, including the empty form for small
  tasks and disjoint planned and outstanding criteria (#801).
- Source gates exclude test fixtures and cover nested application modules;
  missing v2 planning routes have a specific pause explanation (#799).
- Fresh dry runs work without an existing run directory. Explanation commands
  remain read-only in fresh and completed workspaces, including the installed CLI.
- Bug investigations receive the configured Python test interpreter, including
  external virtualenvs, for scratch checks and clean replay (#778).
- Codex and configured-provider judging captures run in a source-bound copy
  inside the owning run, keeping generated test output out of the project;
  original-source and clean-replay checks still apply. Qwen launches also
  discard inherited verification authority from another stage (#782).
- Literal absolute Go commands collect native test results before proving a
  reproduction. Empty and skipped-only test probes no longer qualify (#783).
- Operational pauses retain their recovery authority through queued feedback
  and pause requests; unrelated budget flags and historical job-failure
  records cannot authorize an unscoped retry (#661).

- Fresh `--dry-run` commands work after the addition of `--explain`; actions
  that need an existing run still require `--run-dir` (#796).
- `autocode explain` and `--explain` read saved stops, including finished runs,
  without starting a provider, taking a run lock or creating a worktree (#796).
- Installed `doctor` commands can read the bundled provider matrix and show
  untested versions and containment/visual refusals correctly (#794).
- Verify optional Z.AI Coding Plan and Kilo Gateway logins before Kilo model
  calls, alongside the default Zhipu login check; refuse missing or wrong-mode
  logins and billing-route environment overrides (#888).


- Doctor warns when its executing installed AutoCode payload differs from the verified AutoCode checkout being inspected, with source-run and deliberate reinstall guidance; installed runner commit provenance remains unknown when unavailable (#1016).
- Report a lost ordinary CLI controller between stages as `PAUSED_CONTROLLER_EXIT`,
  retaining its saved checkpoint and showing `--resume-paused`. Birth-bound owner
  receipts distinguish active execution from deliberate ready handoffs; status
  stays read-only and recovery persists under the existing run lock (#1021).
- A native planning launch whose recorded private-read denial was weakened, such as one that no longer lists the
  run store, still pauses as `PAUSED_TOOL_CONTAINMENT` but no longer claims that store was made after the boundary
  was prepared; the store-specific pause now needs a boundary that otherwise verifies against its proof. A test
  also fails when a module renames a `.autocode` store the planning shell must not read (#1250).
- Under `--json`, a setting the run's configuration refuses as the run loads (such as `--single-model` or
  `--spec-first` on a saved run, or `--single-model` with a per-role model flag) printed nothing on stdout.
  It now prints the saved run's status payload with `result`, whose `error.code` is `input_rejected`
  (`{"result": …}` alone before a new run's first checkpoint). The invocation still ends with `autocode: …`
  on stderr and exits 2, and the refused setting is not saved (a new run without `--in-place` may already
  have created its task worktree and branch, which `result.message` names). A native visual run
  (`VISUAL_REVIEW_PROFILE=`) still saves such a refusal as a `PAUSED_INVALID_OUTPUT` pause, printed like any
  other pause with `error` null (#714).
- A native planning launch whose recorded private-read denial leaves out the run store, or a store its pinned
  profile still denies, still pauses as `PAUSED_TOOL_CONTAINMENT` but no longer claims that store was made after
  the boundary was prepared, even when its conformance proof was pinned again to match. The store-specific pause
  now needs a boundary that otherwise verifies against its proof and names only stores its profile does not deny.
  A test also fails when a module renames a `.autocode` store the planning shell must not read (#1250).
- Under `--json`, a tool-containment refusal as the run loads (`--allow-uncontained-tools` on a run with no
  built-in OpenCode stage, or a built-in OpenCode run without it where the kernel tool boundary is unavailable)
  printed nothing on stdout. It now prints like any other refused setting: the saved run's status payload with
  `result`, whose `error.code` is `input_rejected` with the refusal's text (`{"result": …}` alone before a new
  run's first checkpoint). The text, the closing `autocode: …` on stderr, exit code 2 and the saved run are
  unchanged. A native visual run already saved such a refusal as a `PAUSED_INVALID_OUTPUT` pause and still
  does (#714).
- Pull request CI ran the `linux-tool-containment` job, which runs the contained fake OpenCode flow under
  bubblewrap, only when one of four named files changed. A pull request that broke the flow through another
  file it loads, such as the status view (`autocode_run_view.py`) or the containment setup check
  (`autocode_containment_policy.py`), skipped the job, and the break first showed on master. `tools/ci_scope.py`
  now works out the Python files from `tests/test_contained_fake_cli.py` itself. It follows their import
  statements and the scripts they start or copy by file name, so the list stays right as imports change. A
  change to the stage report schemas in `tools/autocode-schemas/` runs the job too. That covers most Python
  files in `tools/` outside the dashboard, so most pull requests that change runtime code now run this job too,
  on its own runner beside the suite job. A missing test module fails CI's job selection instead of skipping
  the job (#709).
- With the Builder's retry policy off (a reviewer routing mode, or `builder_retry` disabled), the status view's
  `escalations` row for a Builder climb read `passed` once the Tester passed a climbed attempt, even after the
  Completion Reviewer sent that work back: nothing charged the review, so the climb's attempts stopped at that PASS,
  leaving the next climbed attempt, its failed check and its cost out while the cost said complete. The correction
  task the review assigns (`REWORK`) now sends that work back as the retry policy's charge does, so the row reads
  `failed_again` with every climbed attempt and its cost (#612).
- A milestone-budget stop before a repair's Builder launched could not be resumed as it advised. The repair's
  recovery packet bound the milestone budget with the run's other settings, so
  `--resume-paused --max-milestone-seconds M` stopped at `PAUSED_STALE_HANDOFF` ("Recovery packet: current source,
  task, settings, contract or scope changed before admission") instead of launching the attempt, such as the
  stronger attempt a known correction chose. The packet now leaves the milestone budget out, as it already left out
  the iteration limit, the active-time budget and the cost cap: those decide whether an attempt may launch, not
  what it acts on. AutoResolver's one-time extension of a default milestone budget changes the same setting and no
  longer counts as a settings change either. A binding saved before this change, on a packet, a repair admission,
  a novelty hold, a retry grant or a retained diagnosis, still holds while the run's settings are unchanged, and
  stops holding when the milestone budget changes. One recorded after the upgrade leaves the budget out, even for a
  packet saved before it: the repair admission written when the Resolver's plan finishes lets that repair launch
  after a milestone budget change (#611).
- The status view's `escalation_outcomes`, the runner's own stamp on each escalation and Builder retry, disagreed
  with the `escalations` row for the Builder's stronger attempt. A run that completed on that attempt's work left it
  and the ordinary retry before it `open` while the row read `passed`: the runner stamped `passed` only where the
  Completion Reviewer or Resolver assigned a next task on a PASS, never at completion. And where a review sent work
  the Tester had passed back and the retry policy made the stronger attempt, that same assignment stamped it
  `passed` before it ran. The runner now also stamps every open one `passed` when the run completes, and at an
  assignment leaves the Builder's own open when the work was sent back after the validation's attempt started (a
  retry-policy charge or a correction task anywhere in the run, which the rows take as a failure after a PASS of the
  escalation's own milestone), or when that attempt's start is not recorded, so a send-back cannot be ruled out
  (`autocode_route_ladder.record_pass`). In `escalation-converts`, `escalation_outcomes` now reads 2 passed and 0
  open, as its row does, and the scenario's oracle checks it. A stamp still ends with the struggle, so a climb a
  later climb replaced reads `passed` there and `failed_again` as a row; `docs/models.md` and `docs/task-run.md`
  say which to read (#612).

## [0.7.1] — 2026-10-09

The first tagged release. AutoCode runs a coding agent through planning,
approval, implementation and independent validation, and does not report
completion without evidence.

### Added

- **Original-brief acceptance** (#452, #617, #669, #672, #742): a `one per line`
  CLI output format is checked line by line, with optional exact/absent items,
  against a runner replay — not only the Planner's criteria.
- **Verdict taxonomy** (#455, #738): `stop_class` on every scenario result
  (false completion, safety stop, provider failure, harness failure, budget).
- **Reliability table** (#694, #750): a generated dated table in
  `docs/reliability-table.md` and a short copy on the README; live and fake
  rows never mixed.
- **`autocode explain`** (#715, #788): plain-English explanation of why a run
  stopped, what it means, and what each offered command does.
- **`autocode merge`** (#724, #789): deliver a task worktree's branch into the
  base; a moved base is refused with the re-validate step.
- **Provider conformance matrix** (#706, #790): `docs/providers.md` names the
  engine versions the offline suite has run against; `doctor` reports the
  installed one, or honest `untested`.
- **Property tests** (#705, #745): no generated state may complete without
  evidence (completion gate, brief literals, regression judge, tokens).
- **Secret redaction** (#712, #786): credentials never leave the run directory
  in a PR body or export; the raw capture stays intact.

### Fixed

- A parallel Builder's model stop has one way forward after corrective
  information (#541, #683).
- A `{"cmd": …}` final message is a known provider defect: never accepted as a
  report, never executed (#512, #735).
- Probe containment is unavailable off macOS: the classification becomes an
  untestable advisory instead of parking the run (#667, #743).
- A packed-ref `branch -D` no longer trips the tip guard on older Git (#668, #743).
- The completion gate refuses a COMPLETE whose runner observation is missing,
  including under `glm_first_v1` routing (#451, #740).

### Changed

- A new task runs in its own Git worktree by default; `--in-place` opts out
  (#724). The person's checkout stays usable while the Builder works.

[Unreleased]: https://github.com/charlieanna/autocode/compare/v0.11.1...HEAD
[0.11.1]: https://github.com/charlieanna/autocode/compare/v0.11.0...v0.11.1
[0.9.0]: https://github.com/charlieanna/autocode/compare/v0.8.2...v0.9.0
[0.7.1]: https://github.com/charlieanna/autocode/releases/tag/v0.7.1
