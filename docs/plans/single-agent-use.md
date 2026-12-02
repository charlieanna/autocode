# AutoCode under one coding agent: who builds, what AutoCode adds

**Status: proposal, 2026-12-02.** Nothing here is decided. The owner asked for a rethink of how AutoCode is
used now that its own clients are retired and a coding agent is the way a person reaches it. The owner's
decision of the same day stands: the slow lane is the default for a new run, and this proposal does not
change it. The decisions it asks for are listed at the end.

## Why the question changed

AutoCode was built to be the whole developer experience. Its clients (the browser dashboard, the macOS app,
the VS Code extension) were thin viewers, so AutoCode had to do every job itself: gather requirements, plan,
build, test, review and report. Those clients are retired (2026-11-11 and 2026-11-30). A person now reaches
AutoCode through Claude Code, Codex or Cursor, and that agent runs one strong model that can already read
the repository, edit it, run the tests and talk to the person.

So two builders now sit in the same conversation. The agent is the stronger one, it has the person's
context, and it answers in seconds. When AutoCode takes the whole task, the agent sits idle for hours while
AutoCode plans and builds the same thing with its own stages.

## What the evidence says

**The stage ablation** ([stage-ablation-paired-runs.md](../bugs/stage-ablation-paired-runs.md), 28 catalog
tasks, one run each):

| | A: full pipeline, Haiku builder | C: one build + one cross-vendor review, Opus builder | Ch: as C, Haiku builder |
| --- | --- | --- | --- |
| Correct (reported done and right) | 22 | 23 | 20 |
| Wrong but reported done | 3 | 5 | 8 |
| Wall time, total | 3.69 h | 0.80 h | 1.51 h |
| Claude cost, total | $51.06 | $3.86 (+ about $2.32 review) | $5.01 (+ about $2.70) |

Four things follow, within the limits of one run per task:

1. **With a strong builder, one build and one review by another vendor matched the full pipeline**, at about
   an eighth of the cost and a fifth of the time.
2. **The stages pay for themselves when the builder is weak.** With the same Haiku builder, the full pipeline
   delivered 25 right against 20 and claimed done wrongly 3 times against 8.
3. **Requirements is where the stages win outright.** On the tasks whose request hides requirements
   (`feature-hidden-assumptions`, `feature-stock-refusals`, `ladder-03`), the arms that ran Requirements
   were right and the build-and-review arms claimed done and were wrong.
4. **False completion is the risk left in every arm**, including the full pipeline (3 of 28). Whatever flow
   we choose, the number to drive down is "reported done, but wrong".

**Today's dogfood runs** (the project's dogfood log, `dogfood/runs.md` in its shared files) show where the slow lane's time goes on
real work in this repository:

- The stage-guard task (#4382) ran about 8 hours (6.3 hours of active model time), reached plan revision 7
  and never reached the Builder.
- The Go plan-scope task spent 10,852 seconds (3 hours) in planning over 5 plan revisions.
- The close-handler probe took 81 minutes: planning 33 minutes, Tester stages 32 minutes, Builder 62 seconds.
- The notification task needed four interventions: a report-repair pause (#4393), two approvals or resumes
  refused by the Mac's permission check because the approval was relayed, and a tool-containment pause
  (#4424) that only the raw CLI could resume.

Most of that time is plan-review rounds, repeated regression proofs, stage time limits that end in a pause
and repeat the same hour (#4422), and pauses about AutoCode's own machinery. Very little of it is building.

**The conclusion this proposal works from:** the agent should usually build. AutoCode should own what one
model cannot give itself: a second opinion from another vendor, a mechanical gate that no model can talk
past, structured requirements when the request is vague, a run that outlives the agent's session, and a
record a reviewer can read.

## Who does which job

| Job | The agent alone | What AutoCode adds |
| --- | --- | --- |
| Understand the request | It is in the conversation and can ask. It tends to assume instead. | Requirements: the readings it sees, as short scenarios with the likeliest recommended, and the forks it leaves open. This is the one stage that won outright in the ablation. |
| Plan | It can plan, and usually plans silently. | A plan the person approves by exact token, with each criterion tied to the test that proves it, reviewed by another vendor. |
| Build | The strongest model, interactive, with the person's context. | Its own Builder, when nobody is there to watch, when the work is long, or when the person wants a cheaper builder model. |
| Prove it works | It runs the tests, then grades its own work. | Base against change in scratch copies: a test that fails before and passes after, every existing test kept, a mutation check on changed lines. Mechanical, so no model can argue past it. |
| Review | Self-review, with the same blind spots it built with. | A model of another vendor reads the change (`autocode_second_vendor`). |
| Keep going | The session ends when the person closes it. | A durable run with saved stops, resume and notifications. |
| Report | A chat summary. | Evidence: each criterion, how it was checked, what was not verified, and the pull request body. |

## When the agent does the task itself

No AutoCode at all for:

- a typo, a comment, a doc change, a config value or a dependency pin;
- a rename or a one-line fix inside one file whose test is obvious;
- a question about the code, or an investigation that changes nothing;
- anything the person is iterating on with the agent live and wants back in seconds;
- anything the person says to just do.

The skill's current rule stays: the agent never starts a run the person did not ask for, because a run takes
time and uses the person's model account.

## Three ways to call AutoCode

The proposal arranges what exists into three tiers by how much of the job AutoCode takes. The person picks
the tier, in words, as they pick a run mode today. The agent may recommend one in a sentence with its reason.

### 1. Check: the agent builds, AutoCode checks

This exists as `autocode verify` (`agent-step verify`, MCP `autocode_verify`): no plan, no approval, it changes
no file. It runs the project's tests on the base and on the change, then has another vendor's model review the
diff. It takes seconds to minutes.

It is the right tier for most clear, bounded tasks that are not tiny. Its gap is that it does not know the
task: the review reads the diff and the test results alone, so it can catch a broken or untested change but
not a requirement the change never addressed (the ablation README names this limit for arm D). Proposed:

- **`verify` takes the request.** The agent passes the person's request and the conversation, the same way
  `agent-step start` does (`--conversation`), and the review judges the change against it.
- **`verify` proves the claim.** The agent names the test that shows the change (`--proves TEST`, repeatable).
  The check runs it on the base, where it must fail, and on the change, where it must pass, which is the
  regression proof without a plan. With no named test, the report says plainly that nothing proves the
  change.
- **`verify` runs the mutation check on the changed lines** that already backs a run's completion gate, so a
  test that executes the code without asserting anything does not count.

### 2. Contract: AutoCode writes the spec, the agent builds to it

AutoCode runs Requirements, the Planner and the Plan Reviewer, the person approves the plan, and the run ends
there (Plan only, `--mode plan`, exists). The agent then builds to the accepted plan, and `verify --plan RUN`
checks the change against that plan's criteria and runs its acceptance tests. `--plan` is new.

This keeps the stage that won outright (Requirements) and the independent check, and gives the build to the
strongest model in the conversation. It is the tier for vague requests, behavior with decisions in it,
security-sensitive code and changes across several modules. Arm E of the ablation measures exactly this flow
(`examples/ablation/README.md`); its results should decide whether this tier is offered.

### 3. Delegate: AutoCode does the whole task

The run modes that exist today (Slow lane, the default; Fast lane; Auto). This is the tier for work nobody will
watch: the person leaves for the day, the task is long or has milestones, many issues run from the queue
(`autocode issue queue`), or the person wants a cheaper builder model. The slow lane stays its default, per the
owner. When the lean-lane rerun on current master and arms D and E report, the owner can revisit which lane a
delegated run takes by default.

Review only stays as it is, for reviewing someone else's pull request or branch.

### Which tier, at a glance

| The task | Tier |
| --- | --- |
| Tiny, or a question | None: the agent does it |
| Clear and bounded, the agent is here | Check |
| Vague, hides requirements, risky, or spans modules | Contract |
| Long, unattended, many issues, or a cheaper builder wanted | Delegate |

## How the agent and AutoCode talk

### Plan approval

What works today: the plan arrives as the person-facing `plan` text, and approval binds to the exact token
(`agent-step approve TOKEN`). What to change:

- **Fewer rounds before the person sees a plan.** Plans reached revision 5 and revision 7 in today's runs,
  most of those rounds between the Planner and the Plan Reviewer. Proposed:
  after two Plan Reviewer rounds the plan goes to the person with the reviewer's open concerns listed beside
  it, and the person decides. The reviewer still reviews every revision the person asks for.
- **One screen.** The agent shows what the plan delivers, each criterion with the test that proves it, and
  what it leaves out; the full plan stays one step away (`status --full`). A plan with eleven or more criteria
  is a scope question for the person, not more text to read.
- **The approval is the person's words in the same session.** When the person types "approve" to the agent
  that runs the step, the agent's own permission check has nothing to object to. The refusals in the dogfood
  runs came from approvals relayed from another place. A relay (a project thread, a GitHub issue) should take
  the approval through its own channel, as the channel bridge does, not through the agent.

### Progress and waiting

What works today: `agent-step status --wait SECONDS`, and MCP `notifications/progress` while a call waits.
A sibling thread is building richer progress for the agent. Its design should follow two rules:

- **The agent must not hold its turn for hours.** A delegated run takes long enough that the agent should
  start it, say so, and end its turn. Claude Code can run a command in the background and wake the agent
  when it exits, so a blocking `agent-step wait` (no time cap; it returns at the run's next stop and prints
  the summary) fits that feature directly. Codex and Cursor keep the bounded wait.
- **Progress lines say what is happening, not that something is.** "Plan Reviewer, round 2 of at most 2" and
  "Tester: proof on base, 4 of 9 test files" tell the person whether to wait.

### Notifications

A sibling thread is adding a notification when a run stops for the person or finishes, once per stop and
with no tokens in it. Under an agent, the notification should send the person back to where they act:
"AutoCode needs your approval of the plan for *Fix slugify*. Open your agent and say *continue the AutoCode
run*." The person should never be sent to a terminal command.

### Resume in a new session

Agent sessions end; runs do not. When the person says "continue the AutoCode run" in a new session, the
agent should find it without a run directory: `agent-step status` with no run named picks the one run in
this workspace that needs the person, or lists them when there are several (it is refused today when there
is more than one). MCP `autocode_runs` already lists every project's runs.

A Mac that sleeps with its lid closed still stops a run (`autocode_keep_awake` covers only idle sleep).
Resuming after wake should be AutoCode's own step, never the person's.

### Every decision is a named step

In one dogfood run, a pause could be resumed only with the raw controller CLI (`--resume-paused`), which the
skill rightly forbids the agent to run on its own judgment. Every stop that needs the person must be an
`agent-step` action, and every stop that does not need the person must not stop. That is the existing rule in
AGENTS.md ("What a person is asked"); the agent makes its gaps visible faster than the old clients did.

## What to measure

The sibling thread on time and cost per verified delivery gives the measure: time and cost to a delivery the
oracle passes, and the rate of "reported done, but wrong". Each tier should be judged on the same catalog
tasks, as the ablation does. Targets worth stating, so a regression is visible: a Check under 5 minutes, a
Contract's planning under 20 minutes, a delegated small task under an hour.

## Order of work

1. **Now.** Slow lane default (separate thread). The skill is unchanged.
2. **Check tier.** `verify` takes the request and a named proving test, and runs the mutation check on changed
   lines. This is small, has no approval step to get wrong, and fixes the limit arm D was built to expose.
3. **Contract tier.** `verify --plan RUN`, and the skill's flow for "plan it with AutoCode, I'll build",
   decided on arm E's results.
4. **Interaction.** A blocking `agent-step wait` for background use, finding the run without a run directory,
   a cap of two Plan Reviewer rounds before the person sees the plan, and notifications that send the person
   back to the agent.
5. **Delegate default.** The owner revisits the delegated default lane after the lean-lane rerun and arms D
   and E report.

## Decisions for the owner

1. **May the agent offer a Check unprompted?** Recommended: yes, once, at the point it would commit or open a
   pull request, for a change beyond the tiny list. It still never starts a run the person did not ask for.
   Today the skill says never to suggest AutoCode.
2. **Add the Contract tier** (the agent builds to AutoCode's accepted plan)? Recommended: yes, if arm E holds up
   against arm A.
3. **Which lane a delegated run takes by default**, after the reruns. The slow lane stays until then.
4. **May a project save a standing choice** (for example "check every change the agent makes before a pull
   request"), so the agent applies it without asking each time? Recommended: yes, kept with the stage choices.

## Risks

- **The agent writes weak tests for its own change.** The fail-on-base proof and the mutation check catch a
  test that proves nothing; the other vendor's review catches a test that proves the wrong thing.
- **The agent calls AutoCode too rarely.** A standing project choice (decision 4) covers it without asking the
  person every time.
- **Two writers in one folder.** The skill already forbids the agent to edit a workspace while a run works in
  it, and a delegated run builds in its own worktree. The Contract tier has one writer, the agent.
- **Approval authority does not move.** Plans are still approved by exact token on the person's words, and
  nothing merges automatically.
