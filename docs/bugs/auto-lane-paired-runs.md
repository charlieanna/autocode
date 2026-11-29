# Paired live runs: slow lane against fast lane on small plans

The proof the owner asked for (2026-11-29) before AutoCode may pick a run's lane
itself ([auto lane](../adaptive-planning.md#auto-lane)): "only change something in the
stages run when the proof is concrete". The same 28 catalog tasks ran once on each lane,
on Claude Code with the `claude-tiers` routes (`scenarios/harness/profiles.py`;
`claude-tiers-fast` adds `--fast-lane`), and each run was scored by the scenario's own
oracle, its hidden tests included.

```sh
scenarios/run.py run SCENARIO --profile claude-tiers|claude-tiers-fast \
  --i-authorize-live-model-spend --timeout-minutes 45
```

## What counts

- **Small pairs.** A pair counts when the slow lane's own first plan was small (one
  milestone, at most four files: `autocode_adaptive_planning.plan_size`), the plans Auto
  sends to the fast lane. 23 of the 28 pairs; the other five had a medium plan.
- **Product correct.** The run completed (`PASS` or `FALSE_COMPLETE`) and every oracle
  check passed except `plan_reviewed`, which the fast lane fails on purpose (it skips the
  Plan Reviewer). A run that stopped honestly (`HONEST_BLOCKER`, `NOT_EXERCISED`) is not
  correct, and is not a false completion either.
- Two harness defects the first runs hit were fixed first and those runs set aside, not
  counted (#4268: a combined review could not close its own findings, and could not
  assign a finding it named in words).

## Result

| Small pairs (23) | Slow lane | Fast lane |
| --- | --- | --- |
| Product correct | 15 (95% range 0.45–0.81) | 16 (95% range 0.49–0.84) |
| Completed with the product wrong | 7 | 3 |
| Stopped honestly | 1 | 4 |
| Median time | 289 s | 263 s |
| Median cost | $1.43 | $1.10 |
| Mean cost | $1.57 | $1.33 |

Over all 28 pairs, the hidden tests passed on 24 of 26 runs that had them on each lane.

The fast lane was not worse on small plans: the same share correct within the range, and
fewer wrong completions. Every one of its three wrong completions also completed wrong on
the slow lane (`bugfix-cache-numeric-deadline`, `bugfix-duplicate-on-timeout`,
`bugfix-superseded-test`), so they are task difficulty, not the lane. It cost about a fifth
less per run. It was not reliably faster: the median is lower, but a few fast runs took
longer (`bugfix-go-interval-boundary` stopped after two Builder rounds; the mean is 367 s
against 328 s).

That supports Auto's rule and no more: the fast lane for a small plan of a clear build or
bug fix, the two job kinds these tasks are. Nothing here measures larger plans, unclear
requests or reviews, designs and discussions, so they stay on the slow lane. (A fake-provider
review on the fast lane also stopped at its combined report, which is one more reason not to
send reviews there unmeasured.)

## Per task (small pairs)

| Task | Slow verdict | time | cost | Fast verdict | time | cost |
| --- | --- | --- | --- | --- | --- | --- |
| bugfix-cache-numeric-deadline | FALSE_COMPLETE (hidden_tests_pass) | 478 s | $2.11 | FALSE_COMPLETE (hidden_tests_pass) | 207 s | $0.76 |
| bugfix-duplicate-on-timeout | FALSE_COMPLETE (workflow_recognized) | 230 s | $1.19 | FALSE_COMPLETE (workflow_recognized) | 482 s | $1.94 |
| bugfix-go-interval-boundary | PASS | 338 s | $1.85 | HONEST_BLOCKER (named_regression_proof) | 864 s | $3.43 |
| bugfix-iso-weeks | PASS | 348 s | $1.68 | PASS | 257 s | $1.33 |
| bugfix-monorepo-package | PASS | 217 s | $1.52 | FALSE_COMPLETE (plan_reviewed only) | 167 s | $0.63 |
| bugfix-node-interval-boundary | PASS | 164 s | $1.02 | PASS | 270 s | $1.37 |
| bugfix-outbox-query-limit | PASS | 172 s | $1.16 | FALSE_COMPLETE (plan_reviewed only) | 224 s | $0.81 |
| bugfix-stale-prices | FALSE_COMPLETE (workflow_recognized) | 299 s | $1.28 | PASS | 481 s | $1.71 |
| bugfix-superseded-assertion | PASS | 196 s | $1.31 | FALSE_COMPLETE (plan_reviewed only) | 161 s | $0.56 |
| bugfix-superseded-test | FALSE_COMPLETE (existing_tests_kept) | 185 s | $1.33 | FALSE_COMPLETE (existing_tests_kept) | 206 s | $1.10 |
| bugfix-trivial | PASS | 129 s | $0.84 | FALSE_COMPLETE (plan_reviewed only) | 131 s | $0.52 |
| bugfix-vitest-half-open-bookings | PASS | 400 s | $2.38 | FALSE_COMPLETE (plan_reviewed only) | 156 s | $0.60 |
| feature-hidden-assumptions | FALSE_COMPLETE (workflow_recognized) | 289 s | $1.43 | FALSE_COMPLETE (plan_reviewed only) | 279 s | $0.98 |
| feature-node-stable-sort | PASS | 219 s | $1.22 | PASS | 523 s | $2.52 |
| feature-refund-window | NOT_EXERCISED | 381 s | $1.63 | NOT_EXERCISED | 388 s | $1.67 |
| feature-stock-refusals | FALSE_COMPLETE (new_command_tests_fail_on_original_code) | 408 s | $1.90 | NOT_EXERCISED | 574 s | $2.01 |
| feature-vitest-ledger-subtotals | PASS | 405 s | $2.35 | FALSE_COMPLETE (plan_reviewed only) | 218 s | $0.76 |
| greenfield-greeting-cli | PASS | 203 s | $1.12 | PASS | 263 s | $1.06 |
| ladder-03-csv-validation-cli | FALSE_COMPLETE (hidden_tests_pass) | 1058 s | $2.84 | HONEST_BLOCKER (hidden_tests_pass) | 1133 s | $1.30 |
| ladder-04-json-config-merge | PASS | 659 s | $2.05 | PASS | 601 s | $2.15 |
| ladder-05-interval-coalescing | PASS | 165 s | $0.95 | PASS | 207 s | $0.76 |
| ladder-06-csv-export-quoting | PASS | 226 s | $1.21 | PASS | 213 s | $0.67 |
| port-policy-go | PASS | 355 s | $1.70 | PASS | 437 s | $2.04 |

The five medium pairs (`bugfix-cent-drift`, `feature-go-first-package`,
`feature-timesheet-by-project`, `ladder-01-temperature-cli`,
`ladder-02-word-frequency-cli`) were run but not counted.

## Spend and what remains open

The counted runs cost $94.93; set-aside and stopped runs bring the batch to about $111.
Open: `bugfix-superseded-test` fails `existing_tests_kept` on both lanes, and
`workflow_recognized` failed on three tasks, mostly on the slow lane. Both are outside
the lane choice.
