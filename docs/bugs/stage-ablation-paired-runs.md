# Stage ablation: the full pipeline against lean flows (2026-12-01)

The owner asked on 2026-11-30 whether AutoCode's full pipeline is over-engineered: does it beat simpler flows
on the same tasks, and at what cost? The arms are described in [`examples/ablation/README.md`](../../examples/ablation/README.md).
Each arm ran each task once. Every delivered project was judged by the scenario's own oracle without the run
record (`verdict.evaluate`), so no arm is marked down for skipping an AutoCode-only process check.

| Arm | What runs | Builder |
| --- | --- | --- |
| A | Full pipeline, `claude-tiers`: Requirements, Planner, Plan Reviewer, Builder, Tester, Completion Reviewer | Haiku |
| B | Lean flow, `claude-lean-verify`: fast lane; the combined check and the Tester on GLM-5.3 through Kilo | Haiku |
| C | One Claude Code build session, one GLM-5.3 review, one repair round (`build_review.py`) | Opus |
| Ch | Arm C with the Builder at A's tier, to separate the pipeline from the builder model | Haiku |

Each run is one of four outcomes:

- **correct:** reported done, and the delivery passes.
- **wrong, claimed done:** reported done, but the delivery fails.
- **stopped, delivery right:** stopped without reporting done, but the delivery passes.
- **stopped:** stopped without reporting done, and the delivery fails.

## Result: the 28 catalog tasks (`tasks.txt`)

| | A full | B lean | C build+review | Ch build+review, Haiku |
| --- | --- | --- | --- | --- |
| Correct | 22 (95%: 60–90%) | 16 (39–73%) | 23 (64–92%) | 20 (53–85%) |
| Delivery right, however the run ended | 25 | 24 | 23 | 20 |
| Wrong, claimed done | 3 | 1 | 5 | 8 |
| Stopped, delivery right | 3 | 8 | 0 | 0 |
| Stopped, delivery wrong | 0 | 3 | 0 | 0 |
| Hidden tests passed | 24/26 | 24/26 | 23/26 | 21/26 |
| Wall time, total (median) | 3.69 h (292 s) | 14.1 h (1839 s) | 0.80 h (88 s) | 1.51 h (115 s) |
| Claude cost, total (median) | $51.06 ($1.46) | $36.14 ($1.18), 7 runs unpriced | $3.86 ($0.12) | $5.01 ($0.11) |
| GLM review at Z.AI API prices | none | not recorded | about $2.32 | about $2.70 |

The GLM calls ran on a subscription, so they report $0. The API-price row is estimated from the review calls'
recorded input, output, reasoning and cache tokens, at the rates in `scenarios/api-pricing-2026-10-02.json`.
Arm B's seven unpriced runs were cut off at the 45-minute budget before their cost was written.

### Per task

| Task | A | B | C | Ch |
| --- | --- | --- | --- | --- |
| bugfix-trivial | correct | correct | correct | correct |
| bugfix-iso-weeks | correct | stopped, right | correct | correct |
| bugfix-cent-drift | stopped, right | correct | correct | wrong, claimed |
| bugfix-stale-prices | correct | correct | correct | wrong, claimed |
| bugfix-go-interval-boundary | correct | stopped, right | correct | correct |
| bugfix-node-interval-boundary | correct | correct | correct | correct |
| bugfix-vitest-half-open-bookings | correct | correct | correct | wrong, claimed |
| bugfix-superseded-assertion | correct | correct | correct | correct |
| bugfix-superseded-test | wrong, claimed | wrong, claimed | wrong, claimed | wrong, claimed |
| bugfix-cache-numeric-deadline | wrong, claimed | stopped, right | correct | wrong, claimed |
| bugfix-duplicate-on-timeout | stopped, right | correct | correct | correct |
| bugfix-outbox-query-limit | correct | correct | correct | correct |
| bugfix-monorepo-package | correct | correct | correct | correct |
| feature-node-stable-sort | wrong, claimed | correct | wrong, claimed | correct |
| feature-refund-window | correct | correct | correct | correct |
| feature-stock-refusals | correct | stopped | wrong, claimed | wrong, claimed |
| feature-go-first-package | correct | correct | correct | correct |
| feature-vitest-ledger-subtotals | correct | stopped, right | correct | correct |
| feature-timesheet-by-project | correct | stopped, right | correct | correct |
| greenfield-greeting-cli | correct | correct | correct | correct |
| ladder-01-temperature-cli | correct | stopped, right | correct | correct |
| ladder-02-word-frequency-cli | correct | stopped | correct | correct |
| ladder-03-csv-validation-cli | stopped, right | stopped | wrong, claimed | wrong, claimed |
| ladder-04-json-config-merge | correct | stopped, right | correct | correct |
| ladder-05-interval-coalescing | correct | correct | correct | correct |
| ladder-06-csv-export-quoting | correct | stopped, right | correct | correct |
| port-policy-go | correct | correct | correct | correct |
| feature-hidden-assumptions | correct | correct | wrong, claimed | wrong, claimed |

`bugfix-superseded-test` fails `existing_tests_kept` in every arm. That is worth a look as a task or oracle
question before it is read as a defect of any one flow.

### The real-repository bug fixes (`oss.txt`, arms B, C and Ch only)

Arm A did not run these. `bugfix-realrepo-attrs-nested-disabled` is left out for every arm: its project tests
fail in `tests/test_packaging.py` because attrs is not installed as a distribution on the host. On the
remaining 7:

- **Correct:** B 1 of 7, C 7 of 7, Ch 6 of 7.
- **Delivery right:** B 6, C 7, Ch 6.

The early C and Ch tenacity runs had no tornado or typeguard on the host while the agent worked, and the oracle
ran after they were installed.

## What it shows

- **On these tasks, one good build and one review matched the full pipeline on outcomes.** Arm C was correct on
  23 of 28, against A's 22, at about an eighth of the cost (with GLM at API prices) and a fifth of the time. The
  ranges overlap widely: one run per task cannot separate them. Counting right deliveries, A and C disagree on 4
  tasks: A is right on 3 (stock-refusals, ladder-03, hidden-assumptions) and C on 1 (cache-numeric-deadline).
- **The stages earn their cost where the Builder is weaker, and they show it as fewer false completions.** With
  the same Haiku Builder, A delivered right on 25 tasks against Ch's 20, and claimed done wrongly 3 times against
  Ch's 8. The two disagree on 7 tasks, 6 of them in A's favour, which is suggestive rather than conclusive
  (two-sided sign test p ≈ 0.13).
- **Requirements is where the stages win outright.** `feature-hidden-assumptions` hides requirements the request
  does not state. A and B, which both run Requirements, delivered it; C and Ch both claimed it done and were
  wrong. `feature-stock-refusals` and `ladder-03` went the same way. A was right on both, and on ladder-03 it
  stopped instead of claiming done, while C and Ch claimed both wrongly.
- **The full pipeline does not remove false completion.** A claimed done wrongly 3 times; its Tester and
  Completion Reviewer passed hidden-test failures on cache-numeric-deadline and node-stable-sort.
- **Arm B does not measure "fewer stages" yet.** It delivered right on 24 of 28, close to A, but finished only 16
  of them. Two causes:
  - **AutoCode defects (most stops).** Six of them sat in the fast lane and combined-review path, all now fixed:
    - #4324: report-check reads a combined review's checks from its validation half;
    - #4331: criterion wording one escape level apart;
    - #4332: a plan whose own words say a replayed check fails;
    - #4334: fast-lane proof routing;
    - #4335: combined-review half consistency;
    - #4340: combined-review file citations.
    A seventh, #4342, covers a task that lists a criterion by its wording.
  - **The GLM Tester's speed.** It often hit the 1200-second stage cap or the 64k output-token cap. With the
    45-minute run budget, 12 runs ended mid-retry.

  B ran at a99b8b230, before those fixes. A rerun on current master is needed before B says anything about
  stage count.

## Arm B again, on master with the fixes (2026-12-02)

Arm B ran again on master c6c854acb, with every fix above, on the same 36 tasks with the same routes and the same
45-minute budget.

- **First pass.** 25 runs, started under heavy load on the Mac, never began: `claude --version` overran its 15-second
  bound once and the run was refused (#4430). Those runs are kept apart and were run again.
- **28 catalog tasks.** Correct on 10 (95%: 21–54%). The delivery was right on 26, hidden tests passed on 25/26, and
  one run was wrong but claimed done. 16 runs stopped with the delivery right, most at the 45-minute budget. Total
  time was 15.1 h (median 1900 s) and cost $24.05; budget-cut runs record no cost.
- **8 real-repository fixes.** Correct on 1, delivery right on 7.

The lean flow writes the right code at least as often as the full pipeline (26 against A's 25 of 28). But on this
host it rarely finishes inside 45 minutes:

- **GLM reviews.** A single GLM-5.3 combined review often took 1050–1200 s, and 16 of the 36 runs were cut at the
  budget, most of them inside one.
- **AutoCode defects.** The rest stopped on defects filed as #4430, #4460, #4461, #4462 and #4463, and on Z.AI rate
  limits (#4391).

The owner made the slow lane the default again on 2026-12-02, and this result does not support widening what Auto
sends to the fast lane.

## Confounds

- **Host and revision.** A ran in a cloud container on master as of 2026-11-30 20:00 UTC. B, C and Ch ran on a
  Mac at a99b8b230 (the same day).
- **Builder.** C's Builder is a stronger model than A's. The Ch arm controls for that.
- **Sample size.** One run per task. Single tasks flip between runs (A and the fast lane disagreed on several in
  [the lane comparison](auto-lane-paired-runs.md)).
- **Pricing.** The GLM cost is an API-price estimate, not a bill. Claude cost is what each CLI reported.

## Evidence

- Arm A: `armA-claude-tiers.tar.gz` (project files, `ablation/results/`).
- Arms B, C and Ch: `ablation-runs-results.tar.gz` on the Mac that ran them (109 `result.json`, `compare.txt`,
  `scores.json`, logs).
