# A triage model after Requirements: paired live runs

Measured 2026-11-29 for #4251, on the owner's question whether one model, run once right after
Requirements, should pick the model and level of every later stage (Planner, Plan Reviewer, Builder,
Tester, Completion Reviewer, Resolver, Investigator). The owner's rule is to change what stages run only on
concrete proof, so this was measured before anything in AutoCode chose models this way.

**Result: no. Triage-picked routes did worse than the fixed routes on every measure.** Nothing in AutoCode
picks models this way; the harness step that measured it stays (`scenarios/harness/triage.py`).

## Setup

- 28 catalog tasks (bug fixes, features, the ladder, one greenfield CLI), one run each per arm, on Claude Code.
- **Fixed routes** (`claude-tiers`, slow lane, run 2026-11-28): Requirements, Planner and Tester on Sonnet 5.5,
  Plan Reviewer, Task Planner and Completion Reviewer on Opus 5.5, Builder on Haiku 4.5, all at medium.
- **Triage** (`claude-tiers-triage-requirements`, run 2026-11-29): the same routes until Requirements finished;
  then Sonnet 5.5 (`claude -p`, no tools) read the request and Requirements' understanding and picked each later
  stage's model (Haiku 4.5, Sonnet 5.5 or Opus 5.5) and level (low, medium or high). Its answer had to keep
  AutoCode's rule that a checker runs a stronger model than what it checks. The harness applied the picks with
  `--stage-model` and the Investigator flag. Every answer kept the rules; none was refused.
- Product correctness is the scenario's product checks (hidden tests, required cases, project tests and the
  like) on a run that delivered; process checks about stage order (`plan_reviewed`, `requirements_first`,
  `job_starts_after_requirements`) are left out, and a run that stopped counts as not delivered.

## Results

| | Fixed routes | Triage |
| --- | --- | --- |
| Delivered and correct | 20/28 (71%, 95% range 53 to 85%) | 13/28 (46%, 30 to 64%) |
| Hidden tests pass | 24/28 | 22/28 |
| Completed while wrong | 7 | 4 |
| Stopped before finishing | 0 | 10 |
| Wall time, all 28 | 2.8 h | 8.3 h |
| Model cost, all 28 | $46.57 | $72.95 (triage calls $0.50 of it) |

**What the triage model picked.** It moved the Planner down to Haiku in 22 of 28 runs (low effort in 9), and
with it the Plan Reviewer to Sonnet. In 9 runs it set the Planner and most other stages to low effort. In 5 runs it
left planning alone and moved the Builder up to Sonnet, with an Opus Tester.

**Where it lost.** Every one of the 10 stopped runs had a Haiku Planner: two ran out of the 20 planning calls,
two were left with a question for the person, three paused for intervention, and one each on invalid output, the
completion gate and the stale-handoff bug below. With a Haiku
Planner, 9 of 22 runs were correct; with the Planner left on Sonnet, 4 of 6. The weaker Planner also made runs
slower and dearer, since its drafts took more review rounds. The 5 runs with a stronger Builder did well
(three correct, two of them tasks the fixed routes completed wrongly); that is too few runs to act on.

## Caveats

- The arms ran a day apart on different AutoCode revisions (master moved between them) and at four runs at
  once on the same host. The gap is far larger than either explains, and both arms were the slow lane.
- One triage run (bugfix-iso-weeks) stopped on an AutoCode bug that a Task Planner model change triggered: a held
  recovery's binding went stale when the Resolver first launched (PAUSED_STALE_HANDOFF). It is fixed in #4276.
  Counting that run as correct still leaves triage at 14/28.
- One run per task per arm; the ranges above overlap only at their edges.

## Evidence

Evidence directories: `/tmp/live/paired/*-claude-tiers-*` (fixed routes) and
`/tmp/live/triage/*-claude-tiers-triage-requirements-*` (triage), each with `result.json`, `steps.jsonl` and, for
triage, `triage.json` (prompt size, answer, cost, what was applied).
