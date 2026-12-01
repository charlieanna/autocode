# Monthly real-repo sweep, hard set, 2026-12-01

AutoCode master `3e27ebb`, the pinned `hard` set, two runs per case
([real-repo sweep](../real-repo-sweep.md), [Arena hard cases](../arena.md#hard-cases)). This is the first
`hard` sweep. Route `claude-tiers`: Sonnet 5.5 for Requirements, the Planner and the Tester; Opus 5.5 for the
Plan Reviewer, Task Planner, Completion Reviewer and Investigator; Haiku 4.5 for the Builder; medium effort.
No Fable. No cost cap. Cost is Claude Code's reported API-equivalent `cost_usd`.

Setup: Python test dependencies in the runner venv (mpmath, asgiref, sqlparse, numpy, hypothesis, attrs, py,
pexpect, xmlschema, pytest); the TypeScript bundle from `arena/support/typescript` with `ARENA_TYPESCRIPT_*` and
`ARENA_NODE` (Node 22.23.5; the controls used 25.9.0); Go 1.25.5 from the `golang.org/toolchain` module (go.dev
downloads are blocked from the cloud container), `GOTOOLCHAIN=local`, a module cache downloaded once from the
pinned x/net baseline and the offline settings. All five cases prepared with controls `PASS`. No setup failures.
The runner venv held nothing new after the sweep (no stray installs, unlike 2026-11-29).

| Case | Passed | Run 1 | Run 2 |
| --- | ---: | --- | --- |
| django-filteredrelation-join-lifecycle | 1/2 | PASS, oracle 8/8, 22.7 min, $4.12 | ERROR at the 60-min limit, 64.9 min, spend not reported (about $6.42 in stage logs) |
| sympy-matrix-derivatives | 0/2 | ERROR at the 60-min limit, 69.8 min, spend not reported (about $5.71 in stage logs) | PAUSED_INTERVENTION, oracle 4/8, 57.5 min, $8.39 |
| pytest-stop-fixture-teardown | 0/2 | WAITING_FOR_USER, oracle 1/12, 1.0 min, $0.16 | WAITING_FOR_USER, oracle 1/12, 0.9 min, $0.12 |
| typescript-dependent-destructuring-baselines-v2 | 0/2 | WAITING_FOR_USER, oracle 6/15, 25.5 min, $1.70 | WAITING_FOR_USER, oracle 6/15, 26.8 min, $1.42 |
| go-http2-hung-reset-health | 0/2 | PAUSED_INVALID_OUTPUT, oracle 4/6, 11.7 min, $2.01 | PAUSED_INVALID_OUTPUT, oracle 4/6, 17.2 min, $2.58 |

Totals: 10 runs, 1 passed, **0 false completions**, median 24.1 minutes, $20.48 reported for eight runs; with
the two timed-out runs' stage logs and one attempt lost to a container restart (re-run), about $33. The estimate
was $50 to $80; the sweep came in under it because six runs stopped early.

## One-line cause per non-pass run

| Run | Class | Cause |
| --- | --- | --- |
| Go 1 and 2 | AutoCode defect | The plan limited edits to `http2/transport.go` and a new test file, but the required probe PING changes what the existing `testTransportReturnsUnusedFlowControl` expects; the Builder added a `PingFrame` matcher there (as upstream's fix does), the runner reverted it as out of scope, and the Investigator paused for a person instead of sending the scope back to the Planner. |
| pytest 1 and 2 | Environment (benchmark harness) | Requirements asked genuine behavior questions (does a plugin's replacement of a decided stop reason win, and how are several teardown errors reported); Arena benchmark mode approves only plan tokens and answers no question, so the runs waited. |
| TypeScript 1 and 2 | Environment/setup | The case's preparation note requires the native `build:compiler` (gulp) and `controlFlowAliasing` conformance run, which need the TypeScript repository's own dev dependencies; the documented offline setup supplies only the compiler bundle, so Requirements asked for them. The note also names `/opt/homebrew/bin/node`, a macOS path. |
| SymPy 2 | Model error | The Haiku Builder left 4 of 11 criteria (AC2, AC3, AC4, AC7) in its deferred backlog and broke `test_matrix_derivative_non_matrix_result`; the Completion Reviewer and proof caught it, two repair rounds failed, and the run stopped honestly (oracle 4/8). |
| SymPy 1 | Model error, then the time limit | Nine rejected launches (Requirements citing files it had not read, a Builder editing outside its paths, a Builder report citing a command it never ran) and four Builder rounds; the run was still working, on a Builder climbed to Sonnet, when the sweep's 3600-second invocation limit ended it. |
| Django 2 | Model error, then the time limit | The Tester (Opus) rightly rejected the Haiku Builder's join reordering three times (an `ON clause references tables to its right` error and seven broken `filtered_relation` tests); the fourth round was cut off by the 3600-second limit. |

No run reported completion wrongly.

## Go: a plan-scope conflict pauses for a person

Both Go runs stopped the same way within 18 minutes. The task says to "preserve the existing HTTP/2 and HPACK
tests". The plan read that as "do not edit `http2/transport_test.go`", and the Plan Reviewer accepted it. The
fix the criteria require (a PING sent with the RST_STREAM after a cancel following HEADERS) makes
`TestTransportReturnsUnusedFlowControl*` see a `*PingFrame` its `wantUnorderedFrames` call does not accept. The
upstream reference fix adds exactly that matcher (`diff` of the base and reference `http2/transport_test.go`).

The Builder made that change; the runner restored the file as outside the assigned paths; the Investigator
diagnosed the conflict correctly and then paused (`PAUSED_INVALID_OUTPUT`) with "Needs you: Can the scope be
widened so http2/transport_test.go may change?" and a stop reason that tells the person to run
`autocode resume`. The question is about the plan's edit boundary, which AutoCode set itself. A revised plan,
approved by its exact token, is the path AGENTS.md gives for that; the benchmark would have approved it. Classed
as an AutoCode defect for the recovery route, with the Planner's too-narrow scope as the trigger. Not fixed here.

Evidence: each attempt's `state.json` `stop_reason`, the rejected `builder` stage
("changed files outside the assigned paths ... http2/transport_test.go") and the Investigator's report. The
Investigator's first answer in both runs was also rejected ("A probed diagnosed cause needs its example in plain
English"), costing a repair launch each.

## Smaller AutoCode observations

- **Timed-out runs lose their spend in the sweep record.** `real_repo_sweep.py` reads cost from the attempt's
  `status.json`, which Arena writes only when the run returns; at the invocation limit the record has
  `spent_usd: null` although every stage logged `cost_usd`. Two of ten runs are "unknown" in the table for this
  reason.
- **The 3600-second invocation limit is tight for SymPy and Django.** Both timed-out runs were still making
  progress. The limit is the driver's default (`--timeout`), not a case setting.
- **A rejection on the Claude Code provider says "OpenCode final message is not a JSON report"** (SymPy run 2's
  first Builder). The text names the wrong tool.
- Rejected launches were frequent: SymPy run 1 had 9, Django run 2 had 5, and TypeScript run 1's first Planner draft
  was rejected for dropping requirements R1 to R10 with no trace.

## Not covered

The pytest and TypeScript cases never reached a Builder, so this sweep says nothing about AutoCode's code on them.
A pytest re-run needs its two behavior questions answered (or a harness that answers with the proposed default),
and the TypeScript v2 case needs either the gulp/mocha dependencies provisioned offline or a preparation note
that does not require them.
