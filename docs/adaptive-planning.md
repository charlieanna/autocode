# Adaptive planning

The fixed AutoPlanner sequence sends every build request through the same stages,
whatever its size:

```
requirements → plan → review → revise → final review → your approval
```

A one-line change pays for five model calls before you see a plan. A plan the
Plan Reviewer has no objection to is still revised and reviewed again. A hard
plan gets exactly one revision, and whatever the Reviewer still objects to comes
back to you as questions.

Adaptive planning lets the evidence decide how much planning a request gets
instead. It is **on by default** for new runs that use joint planning on the
default planning flow (since 2026-10-02, after the two live comparisons below
found fewer model calls and questions with the same plan quality).
`--no-adaptive-planning` keeps the fixed sequence for a new run, and
`--adaptive-planning` insists on adaptive planning, refusing a run that cannot
use it. A saved run keeps the planning flow it was started with. It does not
predict the job's size up front. Each decision is made by the first stage that
has the evidence for it:

| Decision | Made by | Evidence | Effect |
| --- | --- | --- | --- |
| Is the plan finished? | Plan Reviewer | Its own concerns, each marked blocking or not | No blocking concern: an ordinary Planner draft goes to you, with the non-blocking concerns as notes. Otherwise the Planner revises. Progressive delegations keep revision and final independent review, which supply their approval authority. |
| How many review rounds? | The runner | The draft's declared milestones and the files they touch (`plan_size`) | Every plan gets the 2-call review allowance (`review_plan` then `finalize_plan`), while `plan_size` (`small`, `medium`, `large`) is recorded in `planning_depth`; a cold third review invented blockers on untouched criteria (2026-12-03). |
| Does feedback on a plan need requirements gathering? | The runner, then the Planner | The run's status: a complete plan waiting for your approval | The Planner revises the plan you were shown, then the Plan Reviewer reviews it. The Planner can send feedback that changes what is being built back to Requirements. See [below](#feedback-on-a-plan-you-were-shown). |

Under the [two-review policy](../AGENTS.md), a review that returns a report counts even if the report
is rejected. When AutoCode confirms controller loss, verifies cleanup and archives an interrupted review
without a result, it reconciles the charge once. The attempt, usage and overall planning-call charge
stay recorded. A saved run at this stop can continue through the same checks under its existing limits.

For this to work, the Planner's draft includes its `initial_task` (the first
Builder task). In the fixed sequence only the final review writes one.

What does not change:

- You approve every build plan. Adaptive planning removes model calls, never
  your approval.
- Requirements always runs. It is the first stage of every run and follow-up turn
  and names the job (owner decision 2026-10-22, #1846, #1860). Until then a build
  request the Job recognizer judged `clear` went straight to the Planner; that skip
  is gone. While it names the job, Requirements also judges clarity by the
  recognizer's rule. Clarity then skips nothing in planning: every plan, however short the
  request, gets the Plan Reviewer at its saved level and a review allowance per planning cycle
  (owner decision 2026-11-11). Until then a small clear brief shared one allowance across cycles
  at a reduced Plan Reviewer level (#1564); a run saved with that total keeps it. A build named with
  `--workflow build` still runs Requirements, and nobody judges its clarity.
- The setting applies only to new runs. A saved run keeps the planning flow it
  was started with: resuming with `--adaptive-planning` a run that lacks it, or
  with `--no-adaptive-planning` an adaptive one, is refused. Repeating the run's
  own choice, or passing no flag, is fine.
- Questions work as before. On the fast path the Planner asks them itself.
- The Tester and Completion Reviewer still judge the work, and bug-fix, review,
  design and discuss workflows are unaffected.
- A plan that the Reviewer does block on takes today's path: revise, then a final
  review that settles every concern.

Where it lives: `tools/autocode_adaptive_planning.py` holds the decisions as pure
functions. `units/autoplanner.py` (`schema_for`, `after_challenge`,
`after_revise`, `rerun_requirements`), `autocode_workflows.apply` and
`autocode_goals.feedback` apply them. State: `workflow.clarity`,
`workflow.requirements_skipped` (only on runs saved before #1860), `planning.adaptive` (`size`, `signals`,
`review_limit`, `challenges`, `approved_at`, `final_stage`), and `revises_plan`
on a feedback event. `autocode --status --json` shows the decisions under
`planning_depth` ([task-run interface](task-run.md)): the clarity, whether
an older run skipped Requirements, the plan's size, the review allowance and whether the
Plan Reviewer approved the draft early.

## Feedback on a plan you were shown

Without adaptive planning, feedback on a plan (`--feedback`, or typing a change
in chat) restarts planning from the top, however small the change:

```
your feedback → requirements → plan → review → revise → final review → your approval
```

In an adaptive run, feedback sent while a complete plan waits for your approval
goes to the Planner, which revises the plan you saw:

```
your feedback → plan (revises the plan you saw) → review → your approval
```

The review works as for any adaptive draft: with no blocking concern the plan
comes back to you; otherwise it is revised and reviewed again. Feedback at any
other point (while questions are open, or queued during a build) still restarts
from Requirements.

Requirements is skipped because its job was done for the request you already
planned; your feedback changes that plan. Three checks keep the shortcut safe:

1. **The runner checks the revision delivers your feedback.** Your feedback
   becomes a requirement the Planner must trace, like the ones the Requirements
   stage writes: covered by an acceptance criterion or required behavior of the
   new plan, or the draft is rejected. This needs no model call. It stays a
   traced requirement until a Requirements report takes it in.
2. **The Planner can send it back.** If your feedback changes what is being built
   (a different product, user or outcome, not an added or changed behavior), the
   Planner says so instead of revising (`requirements_rerun`), and the runner
   discards that draft and runs the Requirements stage. "Make it a web page
   instead of a command-line tool" is the example in the comparison corpus.
3. **The Plan Reviewer still reviews the revision**, and is told to check that
   your feedback is applied as you said it and that nothing you asked for earlier
   was lost. The runner's existing guard already refuses a revision that drops or
   rewords a protected item (a criterion, behavior or exclusion) without citing
   your feedback.

You still approve the revised plan.

Your change is a new review round. Every planning cycle gets its own allowance. In a run
saved while a small clear brief shared one allowance across its cycles (#1564, removed
2026-11-11), before #3094 a revision you asked for inherited the spent allowance and paused
for a raise before anyone reviewed it. In such a run the first cycle after your feedback gets
a fresh allowance on top of the calls already charged, and records `feedback_renewal` (the
feedback, the calls used and the allowance before and after) on the planning record.
Usage is never erased. It happens once per piece of feedback; a restart inside the
same revision carries the allowance as before. A total you chose with
`--planning-review-call-limit` stays a total, and a correction to a plan you already
approved keeps its own bounded review round.

## Fast lane

`--fast-lane` (new runs only, owner request 2026-11-23) removes the two model calls a small task gains least
from, and no gate. The person picks it: the agent integration and terminal chat offer it as the **Fast lane** run mode
beside the **Slow lane** (the default, `full`), and AutoCode does not size the plan to second-guess the choice
(owner decision 2026-11-26).

- **One combined review.** The run uses `--review-routing combined`: the Completion Reviewer independently
  tests the Builder's work and judges completion in one call (`review_checkpoint`) instead of a Tester and
  then a Completion Reviewer. The policy is written into the plan you approve.
- **No Plan Reviewer.** The Planner's first draft goes straight to your exact-token approval, whatever its
  size, however clear Requirements judged the request and whatever `sensitive-paths` names. A draft is still
  reviewed only when it cannot be approved without a review, read from the run and never asked of a model: it
  cannot go to you as written (an open question, no executable first task); the brief holds an exact-output
  or API risk declaration whose observations only the Plan Reviewer may seal; criteria cite the request but
  fail the strictest source trace (every criterion cites, every sentence is covered, nothing excused), which
  only a Plan Reviewer may loosen; or the plan is progressive or design-backed.

Such a draft takes the ordinary path, and the decision and its reason are saved with the plan
(`planning.fast_lane`), with the plan's size and the request's clarity for the record. Feedback
on a shown plan is revised by the Planner and reviewed as usual. The status view's `stage_decisions` shows the
three skipped planning reviews with the reason, covered by the draft and your approval
(`tools/autocode_fast_lane.py`).

After approval nothing changes: the Builder, the regression proof, the changed-code evidence (diff coverage,
mutation check and per-line reasons, checked by the combined review), claim evidence and the completion gate
decide whether the run may finish.

**Measured, 2026-11-23**, under the earlier rule that also required a small plan, a clear request and no
`sensitive-paths` match. On the offline fixture task (`tests/test_fast_lane.py`) the run completes with four
model launches (Requirements, Planner, Builder, combined review) instead of six. Replaying the qualification
over 149 completed live runs from the task survey (Claude Code, small real tasks in eleven languages), 112
(75%) would have taken the fast lane; the 37 others were not small (18), needed the Plan Reviewer's
observations (12) or touched sensitive paths (7). On those 112 the removed stages were 30% of model-stage
time (median 146 s to an estimated 103 s) and 35% of model calls, and held 27 of the 60 rejected answers.
The estimate assumes the combined review takes as long as the Completion Reviewer alone.

**Live, 2026-11-24.** One small bug fix (`page_count` rounded down; round up and add a regression test), run
twice on Claude Code with `--single-model claude-sonnet-5-5`, the same brief and the same one-file project,
started together, each plan read and approved by the operating agent, both finishing `TASK_COMPLETE` with the
Tester's verdict PASS:

| | Without `--fast-lane` | With `--fast-lane` |
| --- | --- | --- |
| Model calls (repairs included) | 9: Requirements, Planner, Plan Reviewer, revision + repair, final review, Builder, Tester, Completion Reviewer | 5: Requirements, Planner, Builder, combined review + repair |
| Request to plan shown | 75 s | 31 s |
| Approval to done | 42 s | 42 s |
| Total wall time | 117 s | 73 s (−38%) |
| Cost | $1.07 | $0.54 (−50%) |

The fast lane skipped the Plan Reviewer as designed and
the plans were equivalent: the same two files and the same cases (31 → 4, 0 → 0, 1 → 1, 30 → 3, a zero page
size refused). After approval the two runs took the same time: the combined review (15 s, plus a 7 s repair
because a cited check matched no executed event) cost what the Tester and the Completion Reviewer (12 s and
9 s) cost together, so on this task the saving came from planning. One run per side, so the numbers show the
size of the effect, not its spread.

## Auto lane

`--auto-lane` (new runs only, owner decision 2026-11-29) lets AutoCode pick the lane, so a person who does not
know or care how small the task is never has to. The agent integration and terminal chat offer it as the **Auto** run mode,
the default, and a new run from the command line takes it too unless it names its own lane, review routing,
milestone checkpoints, Plan only, Review only or a conversation session, whose handoff needs the Plan Reviewer (owner request 2026-11-29); `--no-auto-lane` keeps the slow lane.
The **Slow lane** and **Fast lane** stay exactly as above when the person picks one.

The Planner's first complete draft decides, once per run, from facts read from the run and never asked of a
model (`tools/autocode_auto_lane.py`):

- Requirements judged the request clear;
- the job is a build or a bug fix, the kinds the paired runs measured (a review, design or discussion keeps the
  slow lane);
- the plan is small: one milestone at most and four files at most (`plan_size`);
- it touches no file the run's `sensitive-paths` names;
- no explicit milestone time budget asks for the separate checkpoint reviews.

When all hold, the run takes the fast lane: the combined review policy is written into the plan you approve, and
the draft goes to your approval without a Plan Reviewer call unless the fast lane itself would review it. Any
other plan takes the slow lane: the Plan Reviewer, then a Tester and a Completion Reviewer. A first draft that
still asks you a question decides nothing; a plan approved before a complete draft decided keeps the slow lane.
The decision, its reasons, the plan's size and the request's clarity are saved as `settings.auto_lane`, and
`stage_decisions` shows the skipped planning reviews with "auto lane: the plan is small and clear". A follow-up
keeps the run's lane; on a fast-lane run its draft skips the Plan Reviewer only when it qualifies too.

The owner made the measured proof the condition for AutoCode choosing a lane: the same small catalog tasks run on
both lanes, scored by their hidden tests ([paired runs](bugs/auto-lane-paired-runs.md)).

## Comparing it with today's pipeline

`scenarios/run.py plan-compare` plans each request in `scenarios/planning.toml`
twice, once with today's pipeline and once with `--adaptive-planning`. Each run
starts in a fresh copy of the request's seed and stops when AutoCode shows the
plan for approval. A request with `feedback` then sends that feedback instead of
approving, and stops at the next plan shown for approval; the feedback round is
reported in its own columns. Nothing is built. The driver answers questions with
AutoCode's proposed default, the same way for both variants.

```sh
PY=.venv/bin/python
$PY scenarios/run.py plan-compare --fake                      # plumbing: every adaptive path, scripted, seconds
$PY scenarios/run.py plan-compare --profile default --jobs 3 --i-authorize-live-model-spend
```

The evidence directory holds `comparison.md` (stages, review calls and blocking
concerns, questions, tokens, model time and plan shape per request and variant),
`records.json`, each run's `state.json`, and `blind/`. `blind/` has each
request's two final plans side by side as Plan A and Plan B, with the key in
`blind/key.json`, so plan quality can be judged without knowing which variant
wrote which.

## Results: live comparison with feedback, 2026-10-02

Each of the 11 requests in `planning.toml` was planned once per pipeline on the
default routes (Requirements and Planner on GLM 5.3, Plan Reviewer on GPT-6 Sol).
After the first plan, each run got the request's `feedback` instead of an approval
and went on to the next plan shown for approval. The code under test was the
feedback path above plus the re-review context for answered questions
(`feat/rereview-after-answers`). Evidence:
`.scenario-runs/20261002T091307Z-plan-compare-default-ac6a8qs0` (not committed;
`blind/verdicts-before-key.md` holds the verdicts written before the key was opened).

| | Today | Adaptive | Change |
| --- | --- | --- | --- |
| **First plan:** plans reached | 11/11 | 11/11 | |
| model calls | 112 | 95 | −15% |
| questions to the user | 26 | 16 | −38% |
| **Feedback round:** new plans reached | 9/11 | 9/11 | |
| model calls | 85 | 50 | −41% |
| plan-review calls | 26 | 15 | −42% |
| tokens in / out | 5.45M / 1.05M | 4.50M / 0.63M | −17% / −40% |
| model time | 267 min | 157 min | −41% |

The first-plan numbers repeat the 2026-09-30 comparison (−15% calls, −37%
questions). Four adaptive feedback rounds took two calls: the Planner revised the
plan and the Plan Reviewer approved it at once.

**Plan quality after the feedback was the same.** Judged blind on whether the
feedback was applied as stated and the rest of the plan kept: adaptive better in
3 pairs (deployment-planner, tenant-http-api, transactional-outbox), today's
pipeline in 3 (small-json-flag, vague-reading-list, vague-timesheet-useful), 5
ties. Both pipelines sometimes added criteria nobody asked for.

**Where the adaptive path fell short:**

- `vague-reading-list` ("make it a web page instead of a command-line tool"):
  the Planner produced no output for 300 seconds three times and the run stopped
  for a person, so the send-back to Requirements was never exercised live. A large
  change can exceed the idle limit before the Planner writes anything.
- `vague-timesheet-useful`: the revision appended a section to the default report
  although the feedback said to keep that output exactly as it is, and the Plan
  Reviewer did not object.
- Planner slips on the feedback path, each costing a report repair: a
  `conflict_resolutions` entry for a feedback-versus-plan conflict (2 runs; the
  Planner rule now says to use `contract_changes` instead), a blank feedback
  `answer_id` on an assumption (2 runs), and contract changes named by list
  instead of by item.

Today's pipeline missed a new plan twice: `deployment-planner` (both pipelines
stopped for a person) and `transactional-outbox` (an Resolver blocker,
"Planning recovery scope or inputs changed").

Earlier attempts at this comparison, stopped and restarted, found four Planner
slips, each fixed on this branch or an accompanying one: a trace row without its
`requirement_id` (now named by the runner when only one requirement can be meant;
this branch), `example_correction: null` refused by the schema
(`fix/example-correction-null`), a declared change whose item was wrapped in its
list name (`fix/contract-change-item-refs`), and report fields written inside the
contract (`feat/rereview-after-answers`).

## Results: live comparison, 2026-09-30

Each of the 11 requests in `planning.toml` was planned once with each pipeline
on the default routes: Requirements and Planner on GLM 5.3, Plan Reviewer on
GPT-6 Sol. That is one sample per request, and the same request can swing by
several calls from run to run, so read per-request differences as noisy. The
evidence is under `.scenario-runs/20260930T180620Z-plan-compare-default-*`
(not committed).

| | Today | Adaptive | Change |
| --- | --- | --- | --- |
| Plans reached (no errors) | 11/11 | 11/11 | |
| Model calls | 92 | 78 | −15% |
| Clear requests (8) | 64 calls, 7 questions | 52 calls, 1 question | −19% calls |
| Vague requests (3) | 28 calls, 9 questions | 26 calls, 9 questions | about even |
| Plan-review calls | 27 | 27 | same |
| Questions to the user | 16 | 10 | −37% |
| Model time | 160 min | 128 min | −20% |
| Tokens in / out | 3.58M / 734k | 2.93M / 566k | −18% / −23% |

**Plan quality was about the same.** Each pair was judged blind (Plan A and
Plan B, key opened after every verdict was written) against the request and,
where the request came from the catalog, against the hidden oracle tests.
Adaptive was better in 3 pairs, today's pipeline in 2, and 6 were ties.

- *Adaptive better:*
  - `parallel-diamond`: today's plan invented "raise ValueError for an
    unknown node", which a faithful build would fail on two oracle checks.
  - `transactional-outbox`: only the adaptive plan tested concurrency across
    separate `Store` instances, which is what the hidden test does.
  - `feature-by-project`.
- *Today better:*
  - `vague-timesheet-useful`: the adaptive plan changed the default report
    output despite the answer "keep existing behavior intact".
  - `tenant-http-api`, slightly.

In each lopsided pair, the weaker plan had been through the same full
review-revise-final cycle. So these look like model variance, not an effect of
the pipeline.

**Where the savings came from:**

- **Skipping Requirements for clear requests.** Nearly all of the
  question savings are here (7 questions → 1 on clear requests). The owner
  removed this skip on 2026-10-22 (#1860): Requirements now runs first on every
  run and names the job, in place of the recognizer's call.
- **Fewer planning restarts:** 3 today, 1 adaptive. Most began when a revision
  renamed a protected contract item; the guard then asks the user, and
  planning starts over. Since 2026-10-25 a revision may apply the reviewer's
  blocking request to the Planner's own constraint or permission line in a plan
  nobody approved, and a redraft after AutoCode's own technical answer continues
  the reviewed cycle instead of starting over ([workflow](workflow.md)).

The live recognizer judged every request correctly: 8 clear, 3 vague.

**What did not pay off as designed:**

- **Early approval rarely fires.** The Reviewer blocked on the first draft in
  21 of 22 runs, usually on real test gaps. Adaptive approved early only
  twice: once at the first review (`tiny-greeting`), once at a re-review
  (`deployment-planner`).
- **The size rule over-fires.** "10+ acceptance criteria" made 6 of 11 plans
  large, 3 of them single-milestone changes, which gave them a third review
  call. Those extra rounds did find real gaps (for example in
  `extend-record-query`), but they are why review calls came out even. Fixed
  after the run: size now comes from milestones and files only, which would
  have made only `parallel-diamond` large.
- **More bad citations.** Planner revisions cited the Reviewer's own report
  under `.autocode/` as evidence, and the report was rejected and repaired.
  This happened 3 times, all on the adaptive side, and 2 of them followed a
  second review. Since fixed for both pipelines by #192's SOURCE CITATIONS
  rule (merged after this run), which every planning stage after Requirements
  receives.

**Found in both pipelines:**

- The protected-item guard turns test-name renames into user questions and
  full planning restarts. #192 (merged after this run) now tells the Planner
  to keep existing test names; its effect is not measured yet.
- Planning restarts after a deferred approval are unbounded
  (`docs/bugs/2026-09-30-unbounded-planning-restart.md`).

## Compact planning for bug fixes

New implementation tasks, including bug fixes, use Requirements, Planner and Plan Reviewer before exact-plan approval. The separate initial Investigator route and compact Planner shortcut are retired for new runs. `--compact-bugfix-planning` cannot enable either shortcut for a new run. Saved runs and exported recordings retain their original sequence, approvals and accounting. New related-repository tasks use the standard sequence even when their parent predates this change.

The following describes the retained behavior of older saved runs. A reproduced, localized bug can
skip one paid planning call. On the historical bug-fix path Requirements runs, the Investigator
reproduces the bug (`investigate_bug`), the Planner writes the plan draft (`draft_plan`), the
Plan Reviewer reviews it and you approve the displayed plan. On the compact path the runner
writes that draft itself, deterministically, from two records it already holds: the
Investigator's diagnosis (its root cause, invariant, regression cases, affected and test paths)
and the Requirements record (every requirement row becomes a required behaviour, and the
requirement trace is checked as a Planner's would be). The Plan Reviewer reviews the runner's
draft exactly as it reviews a Planner's; a clean review goes to your exact-token approval, as an
adaptive run's early approval does, and a blocking concern returns the run to the full path, where
the Planner drafts with the review in its packet; the compact draft's review call is refunded, so the
full path keeps the plan-review allowance it would have had. The draft is never approved by a policy.
Everything after approval is unchanged: acceptance tests when configured, the Builder, the
regression proof (each restore case fails on the original code and passes after the fix), the
Tester and a separate Completion Reviewer by default. A new run may independently select
`--review-routing combined` to combine testing and completion on the configured Completion Reviewer
route. That explicit choice replaces separate enforced milestone-checkpoint routing; it is included
in the displayed plan and binds to its exact approval. The independent regression and changed-code
evidence gates still apply, and existing model/effort choices are retained.

The path is taken only when every trusted signal admits it; a model's word can keep the full
path but never grant the compact one:

- the run has compact planning enabled and plans adaptively, with joint planning;
- Requirements named the bug-fix job (a pinned `--workflow bugfix` has no Requirements record);
- the request does not prescribe test identifiers such as `test_positive` or `TestPositive`;
  those need the Planner's explicit acceptance bindings before review;
- the Investigator reproduced the bug with a probe the runner ran, sized the fix `small`, and named
  a root cause, an invariant and at least one regression case;
- the fix touches at most four files (affected and test paths together), and none of them, nor the
  diagnosis note, matches the project's declared `sensitive-paths`
  ([project settings](cli.md#project-settings)); without a declaration new runs save shipped conservative
  patterns for authentication, security, payments, billing, migrations, credentials, CI/build files and
  dependency manifests/locks. A project may replace these patterns, including an explicit empty list;
- the contract validators accept the runner's draft; a refused draft keeps the full path, with the
  refusal recorded.

The decision, its reasons and the hashes it rests on are recorded once per job and shown by the
status view as `stage_policy` ([task-run interface](task-run.md#status-view)). Existing runs keep
their saved behaviour; a saved run refuses a changed flag.
