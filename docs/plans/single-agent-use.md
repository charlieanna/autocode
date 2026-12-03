# AutoCode as the agent's planner

**Status: proposal, 2026-12-02, written to the owner's direction of the same day.** The owner wrote: "instead
of offering all 7 stages, we should combine stages, like plan to autocode. so autocode just takes the
requirements from agent and only calls plan stage and plan reviewer and hands it back to agent." This document
works out that flow: what exists for it already, what is new, what it gives up and how to measure it. The
owner's other decision of the same day stands: a full AutoCode run still takes the slow lane by default.

## Why

AutoCode was built to be the whole developer experience. Its clients (the browser dashboard, the macOS app,
the VS Code extension) were thin viewers, so AutoCode did every job itself: Requirements, Planner, Plan
Reviewer, Builder, Tester, Completion Reviewer. Those clients are retired (2026-11-11 and 2026-11-30). A
person now reaches AutoCode through Claude Code, Codex or Cursor, and that agent runs one strong model that
already talks to the person, reads the repository, edits it and runs its tests.

So the agent and AutoCode now do the same jobs twice. The agent asks the person what they want, then AutoCode's
Requirements asks again. The agent could build in minutes, but it waits hours while AutoCode's Builder, Tester
and Completion Reviewer take turns.

**The stage ablation** ([stage-ablation-paired-runs.md](../bugs/stage-ablation-paired-runs.md), 28 catalog
tasks, one run each) says where the stages pay:

| | A: full pipeline, Haiku builder | C: one build + one cross-vendor review, Opus builder | Ch: as C, Haiku builder |
| --- | --- | --- | --- |
| Correct (reported done and right) | 22 | 23 | 20 |
| Wrong but reported done | 3 | 5 | 8 |
| Wall time, total | 3.69 h | 0.80 h | 1.51 h |
| Claude cost, total | $51.06 | $3.86 (+ about $2.32 review) | $5.01 (+ about $2.70) |

- With a strong builder, one build and one review by another vendor matched the full pipeline, at about an
  eighth of the cost and a fifth of the time. The build itself does not need AutoCode's stages.
- With a weak builder, the stages caught mistakes (25 right against 20, 3 false completions against 8).
- Where a request hid requirements, the arms that ran Requirements were right and the others were wrong.
  Thinking the task through before building is what paid.

**Today's dogfood runs** (the project's `dogfood/runs.md`) show where the time goes on real work in this
repository. A stage-guard task ran about 8 hours and never reached the Builder. A plan went through 5
revisions in 3 hours. A small probe took 81 minutes, of which the Builder took 62 seconds. Most of the time
went to plan-review rounds, repeated regression proofs, stage time limits and pauses about AutoCode's own
machinery.

## The flow

```
person ⇄ agent             agent → AutoCode              AutoCode → agent → person       agent
───────────────────        ──────────────────────        ─────────────────────────       ──────────────
gathers requirements  ──▶  Planner drafts the plan  ──▶  plan shown, person accepts ──▶  builds to the plan
in the conversation        Plan Reviewer (another                                         (optional: verify
                           vendor) reviews it                                              against the plan)
```

1. **The agent gathers the requirements.** It is already in the conversation, so it asks the person what
   AutoCode's Requirements stage would ask: the readings it sees, as short scenarios with the likeliest one
   recommended, each with its outcome on one concrete input, and the forks it leaves open
   (`tools/prompts/requirements-gather.md` and the question policy are the guide the skill carries). The agent
   writes the result as a requirements handoff (below).
2. **AutoCode plans.** `agent-step plan` starts a run that begins at the Planner, with the handoff in place of
   the Requirements report. The Planner drafts the plan: what it delivers, each criterion and the test that
   proves it, the files, the milestones, what it leaves out.
3. **AutoCode reviews the plan.** The Plan Reviewer, on another vendor's model when one is signed in
   (`autocode_second_vendor`), checks the plan against the repository and the handoff, and the Planner revises
   it while the review allowance lasts.
4. **The agent shows the plan to the person**, who accepts it or says what to change. A change goes back to the
   Planner, as feedback on a shown plan does today. Acceptance binds to the exact plan token, as now.
5. **The agent builds to the accepted plan.** It gets the plan as text and as the canonical JSON that
   `autocode plan --export` writes, follows its criteria and writes the tests the plan names.

Nothing in AutoCode runs after step 4. The run ends `TASK_COMPLETE` at "Plan accepted", the way a Plan only run
ends today.

### What exists and what is new

| Piece | Today | New |
| --- | --- | --- |
| A run that ends at the accepted plan | `--plan-only` (the `plan` run mode). It starts with Requirements, and spec-first. | Nothing: reused as it is. |
| Planner without a Requirements stage | The Planner's rule for "no Requirements stage ran" (`fragments/adaptive-planning/no-requirements-rule.md`) still exists, unused since every run starts with Requirements (#1860). | A run that starts at the Planner from a requirements handoff the agent wrote. |
| The requirements handoff | Requirements writes one (outcome, behaviors, acceptance examples, constraints, what is left out, assumptions), and `autocode report-check` validates its shape. | `--requirements-file PATH`: the agent's handoff in the same shape, validated by the same check before the run starts, with each decision the person made quoted in their words. Recorded as gathered by the agent, never as AutoCode's Requirements. |
| Any run from the agent's handoff | Every run starts with Requirements, even when the agent already settled the requirements with the person and passes that conversation (`--conversation`): one more model call, and often the same questions again. | `--requirements-file` works in every run mode, not only plan runs: a full run (slow lane included) also starts at the Planner from the agent's handoff. Requirements runs only when the agent hands over no handoff. |
| The agent step | `agent-step start --mode plan` | `agent-step plan --requirements-file PATH`: start the plan run, return at `approve_plan`. After acceptance, `agent-step plan --export` gives the agent the plan to build from. |
| Plan acceptance | Token-bound, "Accept plan". | Unchanged. |
| Exported plan | `autocode plan --export` (Markdown with canonical JSON). | Unchanged. |

### How the agent and AutoCode talk

- **Waiting.** Planning takes minutes, not hours, so the bounded `status --wait` the skill uses today is enough.
  The MCP route sends progress lines while it waits ("Plan Reviewer, round 1").
- **Fewer review rounds.** Plans reached revision 5 and revision 7 in today's runs, most of those rounds
  between the Planner and the Plan Reviewer. Proposed: after two rounds the plan goes to the person with the
  reviewer's open concerns listed beside it, and the person decides.
- **Ambiguities still get looked for, without a separate call.** The agent's handoff says what was settled; it
  cannot say what nobody noticed, and that gap is where Requirements won in the ablation. So the Planner's first
  job on a handoff is a gap check: it reads the handoff against the repository, re-asks nothing the handoff
  settled, and raises only a choice the plan cannot be written without, as options with the outcome of each on one
  concrete input. The Plan Reviewer, on another vendor's model, then checks that the plan covers every requirement
  and flags any it finds unstated. That keeps a second look at the requirements for no extra model call.
- **A question goes through the agent.** The run stops at `answer` as today, and the agent shows the person the
  question and its options as written. The agent may not answer it itself. A separate way for the person to talk
  to AutoCode directly is not proposed: that is the client surface retired on 2026-11-30, and the terminal chat
  (`autocode chat`) remains for anyone who wants it.
- **Approval in the same session.** The person types "accept" to the agent that runs the step, so the agent's own
  permission check has nothing to object to. The refusals in today's dogfood runs came from approvals relayed
  from another place.
- **Resume.** A plan run is short, but a session can still end while a plan waits. `agent-step status` with no
  run named should pick the one run in this workspace waiting for the person (it is refused today when there is
  more than one).

## What this gives up, and what covers it

- **Requirements by a separate model.** It won outright in the ablation. The agent now does that job, so the
  skill has to carry the question policy, and the Plan Reviewer checks that every requirement in the handoff is
  covered. Whether an agent asks as well as AutoCode's Requirements does is the first thing to measure.
- **An independent check of the build.** The agent grades its own work, and false completion was the risk left
  in every ablation arm. `autocode verify` already runs the project's tests on the base and on the change and
  has another vendor review the diff, in minutes, with no plan or approval. Proposed: `verify --plan RUN`, which
  also checks the change against the accepted plan's criteria and runs the tests the plan names. The skill would
  offer it when the agent finishes building. This is outside the owner's flow above, so it is listed as a
  decision.
- **Unattended work.** A plan run needs the agent to build, so nobody can walk away. Full AutoCode runs stay for
  that (the slow lane by default), and so do Review only and the issue queue.

## What changes in the recorded decisions

The flow departs from three recorded owner decisions, which the owner's direction would update in AGENTS.md
when it is built:

- **Requirements is the first stage of every run** (2026-10-22, #1860). A plan run from the agent's handoff
  starts at the Planner.
- **Every task goes through the same path** (#3010). The agent-planner flow ends at the accepted plan, as Plan
  only already does.
- **The skill describes AutoCode as planning, building and checking**, and the agent never builds. Under this
  flow the agent builds to AutoCode's accepted plan, in the person's folder or its own branch.

## How to measure it

Add an ablation arm F on the same 28 tasks: the agent (Opus) gathers requirements from the task text and
writes the handoff, AutoCode runs the Planner and the Plan Reviewer, the agent builds to the plan, and an F+
variant adds `verify --plan`. Score it with `ablation_compare.py` beside A (full pipeline) and C (build and
review). Arm E (AutoCode's own Requirements, Planner and Plan Reviewer, then the agent builds) is the nearest
arm already queued, and comparing E with F shows what moving Requirements to the agent costs. The numbers to
watch are correct deliveries, "reported done, but wrong", and time to an accepted plan.

## Order of work

Each step is a code change, so it goes through AutoCode on the owner's Mac, per this project's rules.

1. `--requirements-file`: a new run starts at the Planner from a validated handoff, with the run's evidence
   saying who gathered the requirements.
2. `agent-step plan` and `plan --export` through the agent step and MCP, and the skill's new default flow
   (gather, plan, show, accept, build).
3. The two-round cap before the person sees a plan.
4. Arm F, and arm E's results, before the skill makes this the default for every task.
5. If the owner chooses it: `verify --plan RUN` and the skill's offer to run it after the build.

## Decisions for the owner

1. **Make this the skill's default** for a task the person hands to AutoCode, with a full run kept for work
   nobody will watch? Recommended: yes, after arm F shows it is no worse than arm C.
2. **Check the agent's build with `verify --plan`?** Recommended: yes, offered by the agent after every build,
   since false completion is the largest risk left and the check takes minutes.
3. **A pull request for an agent-built change.** `autocode pr` publishes only a run AutoCode validated. Either
   the agent opens the pull request itself with the accepted plan in its body, or `autocode pr` learns to publish
   a plan run's branch after `verify --plan` passes. Recommended: the second, so the record stays in one place.
