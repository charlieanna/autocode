# Measuring the cost of issue solving

## Every task, continuously

Each run keeps its token and cost totals current while it works. Nothing needs to be
switched on and no model is called.

- **Status view.** `usage` in the view (`autocode --run-dir RUN --status`, [Task run](task-run.md))
  holds the run's totals so far: stages, tokens, `cost_usd` (`reported`, `estimated`, `complete`),
  `unknown_stages`, and the same by the route that ran each stage (`by_role`) and by the job it did
  (`by_job`, the names on screen: one route can run several jobs). `cost` holds the spend at current list prices against the
  run's money cap, and `--status` prints it as one `Cost: ...` line on stderr (below).
  `escalations` prices each escalation's attempts the same way and says how it ended, so a run shows
  what each climb cost and whether it helped ([status view](task-run.md#status-view)).
- **Project ledger.** `PROJECT/.autocode/usage.jsonl` has one row per run, rewritten at every
  checkpoint save, so it is right during a task and after it pauses, completes or is killed. It
  is under `.autocode/`, which Git ignores.
- **Outcome and latency fields.** Alongside stage time and cost, each ledger row records
  additive summary metrics (`schema: 2`): stage outcomes split into `accepted`, `rejected` (when
  an attempt's output or decision was rejected), and `report_repair`; rejection classes and
  routes (`stage_wall`, `provider_timeout`, `not_a_report`, `schema`, `contract_rule`,
  `evidence_not_authenticated`, `other`); first-interaction latency with `human_wait` separated;
  stage prompt byte splits (`instruction_bytes`, `stable_handoff_bytes`, `changing_handoff_bytes`),
  largest and budgeted handoff field names (`top_handoff_fields`, `budgeted_fields`), and
  first-request cache read/write counts (including Claude first-message stream usage) with the input
  they belong to (`first_request_input_tokens`, and the whole attempt's `session_input_tokens` and
  `session_cached_input_tokens`); and run
  outcome/plan size without recording prompt text, model output, raw rejection prose, or credentials. A launch AutoCode
  stopped itself is classed by what stopped it: `provider_timeout` when the provider went quiet or
  a tool call ran past its limit, `stage_wall` when a stage limit or the Requirements reply budget
  ended a stage that was still working, and `other` when you stopped it.
- **Cross-run report.** `autocode usage report [--workspace PATH] [--since DATE] [--all] [--json]`
  (or `autocode usage list` for raw rows, and backward-compatible
  `python3 tools/autocode_usage.py [PROJECT] [--json]`) aggregates only `usage.jsonl` ledgers —
  never `state.json` — keeping `live` and `fake` evidence separate, summarizing stage prompt
  byte splits, two cache shares and `field_budget_overages`, and comparing against
  [efficiency-targets.json](efficiency-targets.json). Unrecorded legacy fields stay `null` and
  legacy rows without outcome/latency fields are counted under `not_recorded`.
- **Arena cohorts and paired benchmark runs.** `autocode arena` retains each attempt's public
  status `spend` (`reported_usd`, `estimated_usd`, `unlabelled_usd`, `complete`) and
  `delivery_timing` across progress checkpoints, timeouts and idempotent `arena reconcile`
  reads, reports cohort cost and wall time per verified delivery in `arena scorecard` (marked a
  lower bound when any attempt is partial or unpriced, and undefined at zero deliveries), and
  summarizes baseline vs candidate cohorts with sample size `n` and comparability checks in
  `arena paired` ([Arena](arena.md)).
  Each cache share is cached input over the whole input of the same requests, counted only where the
  provider reports both: `first_request_cache_hit_share` for each attempt's first request, and
  `session_cache_read_share` over every request of the attempt. Expect the first to be low: a new stage
  has its own tools and instructions, so little of its first request can come from another stage's cache.
  The second is where the cache pays, in the attempt's own later requests. A provider that reports no
  cached input, and a row saved before these counts were recorded, have no share rather than zero.

Cost has three bases, always kept apart: **reported** is the provider's own `cost_usd` (the built-in
claude provider writes each call's share of Claude Code's cumulative session cost; a provider that
reports none, or only a zero for a subscription plan, has none); **estimated** is tokens at the
frozen comparison rates in `autocode_usage.REFERENCE_PRICES`, and only for the models listed there
(today GLM-5.3 on the Z.AI coding plan and MiMo v2.6 Pro on the Xiaomi token plan); anything else is
**unknown, not zero**. `complete` is false while a stage has no cost or is still running, so a total
is then a floor. Stages the runner executes itself (the regression proof, the orchestrator) cost
nothing, and so does a model access probe the provider refused outright (no credits, a rejected
login) before answering any request. Any other model, such as an OpenAI route, has no comparison
estimate until a rate is added there; the status view's `cost` field prices it from the dated table below instead.

Parallel Builders are counted once, in their parent. A worker run keeps no ledger of its own: when a
batch finishes, the parent copies each worker's finished stages, cost included, into its own record
(`autocode_dispatch.account_workers`), so the parent's row holds them. While a batch is still running its
workers' spend is not yet in the parent's row; it appears when the batch is accounted. The money cap does
not wait for that: it compares the whole run's spend, the running workers' included
([Money cap](execution.md#money-cap)).

### Requirements acceptance and repairs

`autocode usage report` shows how often the first Requirements attempt in each run was
accepted, overall and by its provider/model/reasoning route. The ledger records this as
`requirements_first_pass`; the report exposes it under each provenance cohort's
`requirements.first_pass`, with accepted/rejected run counts, `acceptance_rate` and
`not_recorded_runs`. A timeout or rejected answer counts as a failed first attempt even
when a later repair succeeds. Later interview rounds do not change that first result.
A still-running or not-yet-admitted attempt, a repair without its original attempt, and
older ledgers without this observation do not enter the acceptance denominator.

`requirements.report_repair` reuses the ledger's existing Requirements repair bucket:
all report-only attempts, successful or rejected, and their summed recorded stage seconds.
This is model-stage time, not time waiting for the person or end-to-end repair latency.
Older ledgers can still supply repair time even when first-pass acceptance is unknown.
Missing timing is marked incomplete (the displayed seconds are a lower bound); missing
records are counted explicitly, never interpreted as zero-time repairs. Fake and live
runs remain separate, and route comparisons do not control routing or acceptance gates.

Requirements reports still pass schema and read-authenticated citation checks before
acceptance. When a compound shell call fails after printing file contents, verified
whole-file text, excerpts or numbered matches remain usable evidence for report repair;
error messages that merely name a file do not count as reads (#4236).

### Current prices and the money cap

`tools/autocode_prices.json` is the dated price table: per model, the input, output and (where
published) cached-input price in USD per million tokens, the provider page it was read from and the
date. Rows change by pull request; `autocode models --prices` prints it with the rate each default
route is priced at, or "no rate". A bare model id (the Codex engine's) is priced as `openai/<id>`,
and an OpenCode 2.x `#effort` suffix is ignored. A subscription or coding-plan route's row is the
metered API price of the same model, so its spend is an API-equivalent figure, not the plan's bill.

A row keeps the rates it replaced in `history`, each with `until`, the UTC date from which it no
longer applies. A stage is priced at the rate in force on the UTC day it finished, so a tariff
update never rewrites what an earlier stage cost or whether a resumed run is over its cap. Change a
rate by moving the old one into `history` with `until` set to the new rate's first day; editing a
rate in place reprices every earlier stage. A stage with no finish time is priced at today's rate.

The status view's `cost` field and the `Cost: ...` line use this table: each finished stage counts
its reported cost, else its tokens at the table's rates (cache reads at the cached rate when their
count is known), else it is unpriced and not counted. The money cap (`--max-cost-usd`,
[Money cap](execution.md#money-cap)) compares that spend at every stage boundary. The frozen
comparison rates above stay separate: evidence reports and campaign comparisons are bound to them,
so a price update never changes a published report's binding. That is why `usage.cost_usd.estimated`
and `cost.estimated_usd` can differ.

## Outcome-linked status

The public status view also exposes `usage.accounting` and `efficiency`. These are
additive measurement projections, not new acceptance gates or model calls.

- Accounting keeps individual failed, interrupted, active and report-repair attempts.
  Native requests are deduplicated by session and part identity. Missing finishes,
  conflicting duplicates and absent token components remain explicitly incomplete;
  a known subtotal is not a complete total, even when another component is priced.
- Observed execution intervals, summed execution durations and provider-request
  intervals are separate. Parallel overlap is not added to wall time twice.
  Unobserved waiting, setup or visual-inspection time is not inferred from gaps.
  Time waiting for the person is measured from each request a person answered: from
  when it became answerable to their response (`efficiency.time`, category `waiting`).
  A request superseded or still pending adds nothing.
  Fresh runner observations time request assembly, source/launcher preparation,
  prompt preparation/write, after-snapshot and report loading as exclusive
  `deterministic_setup` leaves, including scopes that refuse or raise. Stage and
  attempt links are provenance only; provider attempt timestamps keep their
  existing meaning. Monotonic leaf durations are retained alongside wall endpoints.
  A fresh regression execution records its actual start on the runner-owned
  stage only; historical missing starts are not reconstructed. Acceptance, other uncovered gaps and crash-interrupted
  scopes remain unmeasured. These additions establish no speed improvement.
  OpenCode request starts are paired within the same session and message. Multiple
  pending starts for one message leave its timing unknown and coverage explicitly
  uncertain; known finish-token receipts are retained. Message-free events use
  legacy FIFO only in entirely message-free sessions, and cannot consume another
  message's start. Conflicting message bindings in a replay invalidate timing for
  both affected messages without duplicating usage.
- Runner check observations distinguish execution, repeated execution, reuse and
  suppression, with reasons and original receipt provenance. A required independent
  or canonical execution is not classified as wasted merely because it repeats a command.
  Recovery after a checkpoint crash imports a retained check's original duration
  once; reusing that receipt does not execute or charge those seconds again.
- `autocode_efficiency.aggregate` consumes supplied public task-run views, not other
  runs' private state. It keeps root deliveries distinct from worker completions,
  deduplicates imported request identities, and reports missing worker coverage.
- Accepted-task unit metrics require the current checkout's full completion gate,
  not just a historical `TASK_COMPLETE`. A stale checkout contributes no current
  delivery; a state-only view without a fresh gate result keeps acceptance unknown.
  Unit metrics remain undefined without an accepted root outcome or complete usage.
  `unit_metrics.reported_usd` divides only provider-reported cost; `unit_metrics.spent_usd`
  divides the status view's `cost.spent_usd` (reported, else the dated-table estimate), so a
  coding-plan run gets a figure too, and only while `cost.complete` is true.
  Experiment reports must additionally apply their external
  delivery oracle; the status projection cannot establish untested product quality.

Visual acceptance remains a separate, stronger requirement. A manifest case,
produced screenshot, model assertion or green functional suite does not establish
that an independent reviewer inspected the reference and current candidate images.
Until the runner supplies authoritative current-bound visual acceptance receipts,
accepted-frame/state counts, first-acceptance times and visual unit costs are
`null` with an explanation. Do not substitute zero, count mapped criteria as
accepted screens, or advertise visual savings from a generic `TASK_COMPLETE`.

Failed ledger writes emit a visible warning without changing the task outcome.
That warning is a measurement gap, not evidence that the missing usage was free.

The sections below describe the scorer and sampler, which inspect a saved run after the fact.

The existing scorer and live sampler can inspect a saved run without launching
providers or changing its state:

```sh
python3 tools/score_autocode_run.py --run-dir /path/to/run \
  --out /tmp/run-score.md --json-out /tmp/run-score.json
python3 tools/live_token_sampler.py --run-dir /path/to/run \
  --json-out /tmp/run-steps.json
```

Both also work as Python modules (`python3 -m tools.score_autocode_run` and
`python3 -m tools.live_token_sampler`) from the repository root.

## Where plan quota went

On a Claude or ChatGPT plan the limit is a pool of quota that every stage on that tool draws
on, not a bill. `autocode usage quota [--workspace PATH] [--since DATE] [--all] [--json]` reads
the same `usage.jsonl` ledgers as `report` and groups every stage that could draw quota by the pool
it ran on (`claude`, `codex`, or `other` for an API key or any other route), then by role, model and
level. For each pool it shows the burn, the burn that was **wasted** (a rejected, timed-out or
interrupted stage) and the burn over the last 5 hours and 7 days, the two windows the plans limit by.

- **The unit is a weight, not a bill.** Neither plan publishes its quota in dollars, so each stage is
  the provider's reported cost, else its recorded tokens at the price table (see below). The figures
  compare models and stages with each other. The report states no plan capacity and no share of one.
- **Unknown is never zero.** A stage whose usage was never recorded is counted as unknown, and a pool
  that has one prints its burn as a floor (`*`).
- **Fake-provider runs are left out** and counted: they use no plan quota. Runner-owned stages are
  left out too, since they call no model.
- It reads only ledgers, launches nothing and changes no route. It shows where quota went so a person
  or a later change can choose cheaper routes; it grants no completion authority.

### Cheaper routes the ledger proves

Under each `claude` and `codex` pool the report adds a **what-if**: for a role that ran on several
routes (a model at a level) in the same pool, the cheapest route that would have cost less for the same
stages, and what that would have saved. A route is named only when the ledger itself shows that:

- the same pool and role ran it at least 5 times with a recorded price (`min_attempts` in the JSON);
- its accept rate (stages the runner took, not stages later judged well done) is at least that of the
  route it replaces; and
- its price per attempt is lower, from the stages that have a price. The saving is the price gap times
  the replaced route's priced attempts, so unknown usage never adds to it.

A route is also dropped when it would put a checker on the same model as the work it checks
(`autocode_verifier_independence`), judged against every route of the pairing's other role in the
ledger. Nothing comes from a model table, so a model the ledger never ran for that role is never
named. The `other` pool is not analysed. This is arithmetic over past runs: tasks differ, an accepted
stage is not a verified one, and AutoCode changes no route because of it. Where no route qualifies the
pool says so.

## How each model did at each job

`autocode usage scoreboard [--workspace PATH] [--since DATE] [--all] [--json]` reads the same
`usage.jsonl` ledgers and counts, for each backend, job, model and level, how much of its work
survived (#4251). It is the first step of restarting automatic model choice from measured outcomes
(#2049): it suggests nothing and changes no route.

- **Only live runs that completed count.** A run's row must be live evidence and its run must have
  passed the completion gate. Fake, mixed and undeclared runs and runs that paused are left out and
  counted by reason. Runner-owned stages, a saved run's speculative pass and a running stage are left
  out too. A ledger row is rewritten as its run moves on, so a run that stops being complete stops
  counting.
- **Sent back is read from the order of the run's attempts.** A Builder attempt is sent back when a
  later Builder attempt works on the same task, whatever returned it (the regression proof, the
  Tester, the Completion Reviewer or a stronger Builder). A Planner attempt is sent back when another
  Planner attempt follows it before any Builder starts, so a plan the Plan Reviewer or the person
  returned counts and a follow-up request after building does not.
- **Other jobs are judged only on whether the runner took the answer.** Whether a review was right
  is not visible in the ledger, so their `back` column is `-`.
- **First time right** is an attempt that was accepted and not sent back. Its rate is over the
  attempts that were not report repairs (a repair is counted apart; the attempt it repaired is
  already rejected), with a 95% Wilson range so a few attempts show how little they prove. Each
  route's counts are split by plan size, because a model given harder tasks looks worse on the
  same rate.
- `$/run` is the route's API-equivalent burn, every attempt included, over the counted runs it
  took part in, a floor (`*`) when some usage was not recorded.

## What the checks caught

`autocode usage stats [--workspace PATH] [--since DATE] [--all] [--json]` reads the same `usage.jsonl`
ledgers and counts what AutoCode's own checks caught across live runs (`tools/autocode_catches.py`):

```text
What AutoCode's checks caught in 69 live runs (51 completed)

  Problems found and fixed before done                  22
    by the Tester                                        8
    by the Completion Reviewer                           9
    by the runner's own checks                           5
  Plans sent back before any code                       22
  Builder sent back to fix a finding                     9
  Unproven changes refused (failed proofs)              18
  Answers citing checks that never ran                   2
  Findings later withdrawn (false alarms)                0
  Findings still open (run stopped, or not blocking)    56

  A review ran on a model other than the Builder's in 69 of 69 runs, on another backend in 0.
```

- **Found and fixed** is a finding in the run's findings ledger that its reviewer closed as resolved with
  evidence; one the reviewer retracted is shown as a false alarm, and one still open as open.
- **Plans sent back** follows the scoreboard's rule: another Planner attempt before any Builder.
- **Builder sent back** is a task the runner assigned to fix a finding.
- **Unproven changes refused** counts the source revisions whose regression proof failed; a proof run again
  on the same source counts once.
- **Answers citing checks that never ran** are answers rejected as `evidence_not_authenticated`.

Each run's row carries a `catches` field, counts only, saved with the rest of the row at every checkpoint.
A row saved before that field existed is counted only in the sent-back and refused-answer lines, and the
output says how many. Fake and fixture runs are left out and counted by kind. The scorecard estimates no
time or money saved.

## Cost coverage by run, stage and model

A total is only as good as the share of stages behind it that were priced. Each model stage's
row in the ledger (`accounting.attempts`) now keeps what the provider itself said about it, next
to the tokens and cost it already had:

- `provider_request_ids`: the request or message ids the provider named (the claude stream's
  message ids, OpenCode's native request identities). `null` when it named none; a row written
  before this field existed has no key at all.
- `resolved_models`: the model names the provider reported serving, which can differ from the
  route's alias. `null` when it reported none, and a request named with two different models
  counts as neither.
- `usage_truncated`: `true` when the stage's usage stream was cut or a request never finished, so
  its tokens and cost are a lower bound.

Codex and Gemini name no request ids today, so their rows keep `null`; nothing is inferred in
their place, and runner-owned stages have none.

`autocode usage report` adds `cost_coverage` to each provenance cohort (`live`, `fake`, ...), and
the text report prints it under `Cost coverage`. It reads only the ledger:

- `usd` (and the same object for each run, stage and model) keeps three amounts apart:
  `reported_usd` (provider-reported charges), `estimated_usd` (API-equivalent estimates from the
  rate tables, never a charge) and `unknown_attempts` (stages with no amount, **not zero**).
  `known_usd` is reported plus estimated; `total_usd` is set only when every model stage was
  priced from a complete completion event with no accounting issue, otherwise it is `null` and
  the text prints the known amount as a floor (`>=$x (incomplete)`).
- `runs` counts runs as `complete`, `partial`, `unknown` (no amount at all), `no_model_attempts`
  or `not_recorded` (an older row without accounting).
- `completion_events` counts stages whose final usage event arrived (`complete`), was cut
  (`truncated`), never arrived (`missing`) or is still `running`. `uncertain_attempts` counts
  completed events whose row still records an accounting issue; they are not counted as covered.
- `terminal_status` counts how each stage ended (`completed`, `failed`, `timed_out`,
  `interrupted`, `rejected`, `running`, `unknown`), and `receipts` counts stages with request ids
  `recorded`, `none_named` or `not_recorded` (older rows), and those with a `resolved_model`.
- `by_run`, `by_stage` and `by_model` repeat these per run (with its workflow, outcome state,
  plan size and elapsed time), per stage and per model.
- `delivered` gives, per kind of run, the delivered (completed) runs, their cost and elapsed time
  (median and p90) from the runs whose every model stage was priced, with the excluded runs
  counted, and `usd_per_delivery`: everything the kind spent, failed runs included, divided by
  its deliveries. That last figure is `null` while any run of the kind is not fully priced.
- `matched_workloads` compares models that ran the same stage on runs of the same plan size,
  with attempts, completed and priced attempts, cost per priced attempt and seconds per attempt.
  The inputs are similar, not identical: it shows where to look, not which model is better.

Runner-owned stages call no model and are left out. Like the quota report, this changes no route
and grants no completion authority.

## How to interpret the numbers

The scorer's `token_usage.estimated_api_equivalent_usd` uses the existing
historical comparison rates, recorded in `pricing_basis`. These are **not
verified current prices or actual charges**. The calculation prices inclusive
input and output once at flat rates, without a cache discount. Subscription
fees, exhausted quotas, and human time require separate accounting.

- Runner-normalized input already includes cached tokens; output includes
  reasoning. The scorer does not add either subset again.
- Raw OpenCode steps report separate input, cache reads, cache writes, visible
  output, and reasoning. All five buckets contribute once.
- Unknown models have no fallback price. Missing or invalid usage is unknown,
  not zero. Explicit zero remains zero.
- A missing cost in any recorded stage makes the complete estimate `null`.
  `known_estimated_api_equivalent_usd` remains available as a subtotal, with
  `unpriced_stages` reporting its coverage gap. An active stage also prevents
  a complete estimate, even if it has partial usage.
- Failed, timed-out, and abandoned stages remain in the accounting. A valid
  runner-owned transition has no inference cost.
- Historical models come from the saved launch command, falling back to a
  model explicitly saved on the attempt. Today's role configuration cannot
  establish which model ran yesterday.

The sampler reads only event paths recorded in that run's state and located
inside its directory. It ignores unregistered copies and deduplicates repeated
updates by session and part ID within each log. Records without IDs cannot be
deduplicated reliably. Conflicting model identities for one log remain unknown.
Only OpenCode step events are sampled; normalized provider usage still appears
in the scorer's stage table for other transports.

Sampler totals always describe **observed steps only**. They do not establish
complete coverage: a crashed request, missing log, or unfinished call may consume
additional tokens. Do not add step totals to stage totals; they describe
overlapping usage. JSON consumers must accept nullable counts and estimates.
The sampler now exposes `models` per stage because retries can change models.

## Evaluation milestone

Use this accounting to establish a baseline before changing orchestration or
model selection. The next issue-evaluation work should record:

1. A frozen repository revision, issue requirements, and reproducible setup.
2. Every attempt, including setup and provider failures, with stable identities.
3. Independent candidate-bound checks and patch review; a runner completion
   claim or this scorer's heuristic dimension scores are not an acceptance oracle.
4. Assisted versus unassisted delivery, elapsed time, and human intervention time.
5. Total campaign cost divided by independently verified fixes, including failed
   attempts in the numerator. With missing cost data, publish a known subtotal
   and coverage gap instead of a complete cost-per-fix claim.

Start with a small development set and keep separate held-out issues. Compare
against a single-agent baseline with the same models, tools, and budget. Expand
only after the common failure causes are understood. This baseline and model
effectiveness comparison have not yet been established by the accounting tests.

## Regression checks

```sh
.venv/bin/python -m unittest tests.test_cost_reporting tests.test_efficiency \
  tests.test_usage tests.test_autocode_request_usage tests.test_opencode tests.test_opencode_length \
  tests.test_prices tests.test_cost tests.test_cost_cap tests.test_cost_coverage -q
```

These checks use synthetic provider events and local fixture executables. They
cover cost arithmetic against the actual provider normalizer, missing data,
retry model identity, repeated events, failed attempts, and both CLI entry paths.
They make no live model calls. The subprocess fixture needs local process-table
access for its process-supervision checks.

### Where a run spent money

`cost.breakdown` in `--status --json` attributes the money-cap ledger by stage
and process outcome. Repeated stages and failed/interrupted attempts also appear
in the `Cost:` line, with their known subtotal and unpriced count. Reported and
estimated amounts stay separate in JSON. A process that exits successfully may
still reject a plan; a failed check can be useful. This breakdown measures where
money went, without labelling those attempts productive or wasted. Restored
checkpoint spend remains separately identified as `inherited_usd`. See the
[status contract](task-run.md) for completeness and rounding semantics.
