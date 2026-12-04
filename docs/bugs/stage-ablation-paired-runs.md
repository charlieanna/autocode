# Stage ablation: the full pipeline against lean flows (2026-12-01)

The owner asked on 2026-11-30 whether AutoCode's full pipeline is over-engineered: does it beat simpler flows
on the same tasks, and at what cost? The arms are described in [`examples/ablation/README.md`](../../examples/ablation/README.md).
Each arm ran each task once. Every delivered project was judged by the scenario's own oracle without the run
record (`verdict.evaluate`), so no arm is marked down for skipping an AutoCode-only process check.

Two more arms, in which the agent builds and AutoCode only checks, ran on 2026-12-02 and are
[at the end](#arms-d-and-e-the-agent-builds-autocode-checks-2026-12-02). They ran again on 2026-12-03 with arm
A's Builder, [after that](#arms-d-and-e-with-the-full-pipelines-builder-2026-12-03).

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

## Arms D and E: the agent builds, AutoCode checks (2026-12-02)

AutoCode's own clients are retired and a coding agent is how a person reaches it. That agent can build, so
two more arms ask what AutoCode adds when it does not (`scenarios/harness/build_check.py`):

| Arm | What runs | Builder |
| --- | --- | --- |
| D | One Claude Code build session, then `autocode verify` of the change (its test replay and one review by another vendor's model), one repair round, a last check | Opus |
| E | Arm D after AutoCode's planning alone: Requirements, Planner and Plan Reviewer on the `claude-tiers` routes, ending at the accepted plan the agent builds to | Opus |

Both report done only when the last check ran, found no defect and says it checked the change. The check's
reviewer was Antigravity CLI on `gemini-4-neon`. Unlike arm C's reviewer, it is not given the task.

### Result: the 28 catalog tasks

A and C are the runs of 2026-12-01 above.

| | A full | C build+review | D build+check | E plan+build+check |
| --- | --- | --- | --- | --- |
| Correct | 22 (95%: 60–90%) | 23 (64–92%) | 24 (69–94%) | 27 (82–99%) |
| Delivery right, however the run ended | 25 | 23 | 25 | 27 |
| Wrong, claimed done | 3 | 5 | 2 | 0 |
| Stopped, delivery right | 3 | 0 | 1 | 0 |
| Stopped, delivery wrong | 0 | 0 | 1 | 1 |
| Hidden tests passed | 24/26 | 23/26 | 25/26 | 26/26 |
| Wall time, total (median) | 3.69 h (292 s) | 0.80 h (88 s) | 1.58 h (143 s) | 3.16 h (313 s) |
| Claude cost, total (median) | $51.06 ($1.46) | $3.86 ($0.12) | $5.20 ($0.13) | $24.65 ($0.82) |
| Review cost | none | about $2.32 (GLM, API prices) | not reported | not reported |

`autocode verify` reports no cost for its review call, so D and E leave it out. In E, planning is $19.62 of the
$24.65 (median $0.63 and 201 s a task).

The tasks on which C, D and E differ, with A beside them:

| Task | A | C | D | E |
| --- | --- | --- | --- | --- |
| bugfix-superseded-test | wrong, claimed | wrong, claimed | stopped | stopped |
| feature-node-stable-sort | wrong, claimed | wrong, claimed | correct | correct |
| feature-stock-refusals | correct | wrong, claimed | wrong, claimed | correct |
| ladder-01-temperature-cli | correct | correct | stopped, right | correct |
| ladder-03-csv-validation-cli | stopped, right | wrong, claimed | correct | correct |
| feature-hidden-assumptions | correct | wrong, claimed | wrong, claimed | correct |

### The real-repository bug fixes (`oss.txt`)

`bugfix-realrepo-attrs-nested-disabled` is left out as before. Its four packaging tests fail on the original
code on this host, and `autocode verify` listed them as already failing. On the remaining 7:

- **Correct:** C 7 of 7, D 7 of 7, E 7 of 7.
- **Time and cost, D:** 1.07 h in all, median 350 s; $1.66.
- **Time and cost, E:** 1.12 h in all, median 474 s; $8.33, of which planning is $7.11. It asked no question.

### What the check did

- **It replayed the tests on every run.** In all 28 runs of each arm a named test showed the change at the
  last check, and every change was reviewed.
- **It sent work back in 5 of D's 28 runs and 3 of E's.** Four of D's were blocking review findings (three
  came back clean) and one was a replaced test. The reviewer's findings were inputs the tests did not cover,
  such as an age of more than 4,300 digits in `ladder-03`, where C's delivery was wrong and D's, after the
  repair, was right.
- **A replaced test stopped both arms.** On `bugfix-superseded-test` the builder replaced the test that
  asserted the bug. The replay reported the old test as lost, the builder kept its replacement, and the run
  stopped. Every arm of 2026-12-01 claimed this task done. The reviewer approved the change both times, so the
  replay alone held the claim back. In a planned run the approved plan lists the test it replaces; the check
  has no plan.
- **One stop was on right work.** On `ladder-01` in D the reviewer raised four blocking findings and, after the
  repair, six: very large exponents, a boolean passed as a number. The delivery passes the oracle.
- **It cannot see a requirement the request does not state.** D claimed `feature-stock-refusals` and
  `feature-hidden-assumptions` done and was wrong on both, as C was. The check is given no task.

### What it shows

- **Planning is what removed the false completions.** E was wrong on none of the 28. On the two tasks D
  claimed wrongly, E was right. On `feature-hidden-assumptions` Requirements asked three questions. On
  `feature-stock-refusals` the plan gave each refusal rule a named test with the message it must print, so
  those tests fail on the original code. C's and D's refusal tests assert only that the command is refused,
  which the original code also does to a command it does not know. Planning asked 8 questions in all, on 4
  tasks.
- **With the same Builder, AutoCode's check claimed wrongly less often than one review did.** D claimed wrongly
  on 2 tasks against C's 5. One of the three is the check's doing through a repair (`ladder-03`), one is a stop
  on a replaced test, and one (`feature-node-stable-sort`) was right from the first build in D and wrong in C,
  which is the Builder's run-to-run variance.
- **E did at least as well as the full pipeline without its Builder, Tester or Completion Reviewer.** 27
  correct against A's 22, at about half the reported cost. The Builder differs: Opus here, Haiku in A. The
  runs that match A's Builder are [below](#arms-d-and-e-with-the-full-pipelines-builder-2026-12-03).
- **Planning is most of E's cost and over half its time.** It is $19.62 of the $24.65 and 57% of the 3.16
  hours; the checks are 35% and the build and repair 8%. D costs about a fifth of E.
- **One run per task.** The ranges overlap. D against C differs on 5 tasks, E against D on 4.

### What the runs found in AutoCode

These arms were the first sustained use of `autocode verify` as the only check. They found two defects in it,
both fixed in pull request 4412 before the results above were taken, and one in the planning stages:

- **#4386:** it read 0 defects when a change removed, skipped or renamed the test it broke, and in six further
  cases, a syntax error in product code among them, because its report was derived a second time from two of
  the proof engine's receipts.
- **Dependencies:** its scratch copies had no `node_modules` and no virtualenv, so the two Vitest tasks were
  never replayed. Their first runs stopped on a false defect and are kept apart; the rows above are the reruns.
- **#4388:** a stage on Claude Code logged the files it read cut at 200 characters, so in a project with longer
  paths every answer that cited a file was rejected. It was fixed on master after these runs; the planning runs
  here were given short paths.

Three more were filed on the way and are not fixed here: #4426 (a test that fails at random), and #4436 and
#4439 (two places where the proof engine reports a failure it cannot attribute).

### Confounds

- **Revision.** D and E ran on a Mac on master `9fc2ba55e` with pull request 4412 and this arm's claim rule
  applied. The two Vitest tasks and the real-repository set ran after 4412's dependency fix. That fix was
  hardened after the runs: the scratch copies no longer get ignored build output, and the report reads the
  engine's verdict. No delivered project holds such files and no check met an unverified source, and the final
  check, run again without its review on 13 of the deliveries, gave the recorded test report on each. Those 13
  held no task that adds a first Go module, where the hardening did change the report (#4511, found with the
  2026-12-03 runs below).
- **Builder variance.** C and D use the same Builder model in different runs.
- **Reviewer.** C's reviewer is GLM-5.3 and is given the task. D's and E's is `gemini-4-neon` and is not.
- **The oracle is run without the run record,** so a planned run's approved replacement of a test still fails
  `existing_tests_kept` (`bugfix-superseded-test`).

### Evidence

`~/ablation-runs` on the Mac that ran them: the runs labelled `armd` and `arme` (72 `result.json`, each with a
`build_check.json` that holds every check's report), arm E's planning runs labelled `claude-plan-only`,
`compare-2026-12-02.txt` and `scores.json`. The four first runs of the Vitest tasks are in `_superseded/`.

## Arms D and E with the full pipeline's Builder (2026-12-03)

D and E built with Opus and A builds with Haiku, so the results above could not say how much of E's lead over A
was the flow and how much the Builder. Both arms ran again as Dh and Eh with `claude-haiku-4-5-20251001` at
medium effort, the Builder of arms A and Ch. They ran from the code of the 2026-12-02 runs, so the planning
stages, the check and its reviewer (Antigravity CLI on `gemini-4-neon`) are the same and only the builder model
changed. Eh plans each task again; it does not reuse E's plans.

### Result: the 28 catalog tasks

A and Ch are the runs of 2026-12-01. All four arms build with Haiku.

| | A full | Ch build+review | Dh build+check | Eh plan+build+check |
| --- | --- | --- | --- | --- |
| Correct | 22 (95%: 60–90%) | 20 (53–85%) | 18 (46–79%) | 24 (69–94%) |
| Delivery right, however the run ended | 25 | 20 | 19 | 25 |
| Wrong, claimed done | 3 | 8 | 7 | 1 |
| Stopped, delivery right | 3 | 0 | 1 | 1 |
| Stopped, delivery wrong | 0 | 0 | 2 | 2 |
| Hidden tests passed | 24/26 | 21/26 | 21/26 | 25/26 |
| Wall time, total (median) | 3.69 h (292 s) | 1.51 h (115 s) | 2.55 h (192 s) | 3.18 h (332 s) |
| Claude cost, total (median) | $51.06 ($1.46) | $5.01 ($0.11) | $6.28 ($0.11) | $25.53 ($0.89) |
| Review cost | none | about $2.70 (GLM, API prices) | not reported | not reported |

In Eh planning is $21.23 of the $25.53 (median $0.69 and 166 s a task) and 42% of the time. The checks are
another 42% and the build and repair 15%. Planning asked 7 questions, on 4 tasks.

The same two arms with each Builder:

| | D, Opus | Dh, Haiku | E, Opus | Eh, Haiku |
| --- | --- | --- | --- | --- |
| Correct | 24 | 18 | 27 | 24 |
| Delivery right, however the run ended | 25 | 19 | 27 | 25 |
| Wrong, claimed done | 2 | 7 | 0 | 1 |
| Runs the check sent back | 5 | 11 | 3 | 6 |
| Build and repair, time | 0.28 h | 0.66 h | 0.24 h | 0.49 h |
| Build and repair, cost | $5.20 | $6.28 | $5.03 | $4.31 |

The tasks on which A, Ch, Dh and Eh are not all correct, with the Opus runs beside them:

| Task | A | Ch | Dh | Eh | D, Opus | E, Opus |
| --- | --- | --- | --- | --- | --- | --- |
| bugfix-cent-drift | stopped, right | wrong, claimed | stopped, right | correct | correct | correct |
| bugfix-stale-prices | correct | wrong, claimed | stopped | correct | correct | correct |
| bugfix-vitest-half-open-bookings | correct | wrong, claimed | correct | correct | correct | correct |
| bugfix-superseded-test | wrong, claimed | wrong, claimed | correct | stopped | stopped | stopped |
| bugfix-cache-numeric-deadline | wrong, claimed | wrong, claimed | stopped | stopped, right | correct | correct |
| bugfix-duplicate-on-timeout | stopped, right | correct | wrong, claimed | correct | correct | correct |
| feature-node-stable-sort | wrong, claimed | correct | correct | correct | correct | correct |
| feature-refund-window | correct | correct | wrong, claimed | correct | correct | correct |
| feature-stock-refusals | correct | wrong, claimed | wrong, claimed | correct | wrong, claimed | correct |
| greenfield-greeting-cli | correct | correct | wrong, claimed | correct | correct | correct |
| ladder-01-temperature-cli | correct | correct | correct | correct | stopped, right | correct |
| ladder-03-csv-validation-cli | stopped, right | wrong, claimed | wrong, claimed | stopped | correct | correct |
| ladder-04-json-config-merge | correct | correct | wrong, claimed | correct | correct | correct |
| port-policy-go | correct | correct | correct | wrong, claimed | correct | correct |
| feature-hidden-assumptions | correct | wrong, claimed | wrong, claimed | correct | wrong, claimed | correct |

### The real-repository bug fixes (`oss.txt`)

A did not run these, and `bugfix-realrepo-attrs-nested-disabled` is left out as before. On the remaining 7:

- **Correct:** Ch 6 of 7, Dh 5 of 7, Eh 6 of 7. With Opus, C, D and E were each correct on all 7.
- **Delivery right by the oracle:** Ch 6, Dh 6, Eh 7.
- **`chi-walk-hidden-route` is the task every Haiku arm missed.** Ch claimed a wrong fix done. In Dh the
  reviewer raised three blocking findings, the builder undid its whole change in the repair, and the run stopped
  with nothing to check. In Eh the check faulted the change before and after the repair, with four blocking
  findings each time, and the run stopped. The oracle passes that delivery, but the stop was right: with the
  change, `Walk` no longer reports a route registered with `HandleFunc`. A test written from the reviewer's
  first finding passes on the original code and fails with the change.
- **`click-show-envvar` stopped in Dh on a delivery the oracle passes.** The last findings are a test that also
  passes on the original code, and an `envvar` given as a one-pass iterator.
- **Time and cost, Dh:** 1.48 h in all, median 573 s; $6.89, of which the `chi-walk` run is $3.74.
- **Time and cost, Eh:** 1.77 h in all, median 539 s; $10.73, of which planning is $6.35. It asked no question.

### What the check did with the weaker Builder

- **It sent back about twice as much work.** 11 of Dh's 28 catalog runs against D's 5, and 6 of Eh's against
  E's 3. Of Dh's 11, 8 came back clean and 3 were still faulted and stopped.
- **It stopped wrong work that one review had passed.** On `bugfix-stale-prices` and
  `bugfix-cache-numeric-deadline` Dh's delivery was wrong and the check stopped it. Ch's delivery was wrong on
  both, and Ch claimed them done.
- **Seven wrong deliveries still passed it in Dh,** four at the first check and three after one repair:
  - Four miss a requirement the check cannot see, because it is given no brief and asks no one: tests that
    import pytest where the brief says standard library only (`greenfield-greeting-cli`), a README without the
    command (`ladder-04`), a root-cause note that does not name the timeout (`bugfix-duplicate-on-timeout`,
    whose fix passes the hidden tests), and the rules the request in `feature-hidden-assumptions` leaves
    unstated.
  - Two fail hidden tests on inputs that neither the builder's tests nor the review tried:
    `feature-refund-window` accepts `True` as an amount, and `ladder-03`.
  - One is `feature-stock-refusals`, as in C and D.
- **A lost test was sent back and came back under its old name.** On `bugfix-superseded-test` in Dh the replay
  reported the replaced test as lost, and the builder put its name back on the new assertion: a test named
  `test_fifty_dollar_order_pays_standard_fee` that asserts free shipping. The oracle passes that, so Dh is the
  first arm correct on this task. Eh, like D and E, kept the replacement its plan names and stopped.
- **Three more stops were on deliveries the oracle passes.** `bugfix-cent-drift` in Dh stopped on three findings
  about its tests, which pass under either rounding rule. `bugfix-cache-numeric-deadline` in Eh stopped on
  non-finite and mixed integer and float clock values and a test that also passes on the original code. The
  third is `click-show-envvar` above.
- **Two last checks had no review.** In Dh's `ladder-02` the last review ran past its 900 seconds, and in Eh's
  `click-show-envvar` the reviewer's answer could not be read. Both claims rested on the test replay, and both
  deliveries pass the oracle. Run again on a copy of each delivery, the same check reviewed it and approved.
- **One claim rested on the review alone.** In Dh's `tenacity-cause-cycle` the new tests never finish on the
  original code, so the replay could not show the change before or after the repair, and the reviewer approved.
  With Opus the repair changed the tests and the replay then showed the change.

### What it shows

- **With the Builder matched, planning, one agent session and the check did as well as the full pipeline.** Eh
  was correct on 24 of the 28 against A's 22, delivered right on 25 against 25 and claimed wrongly once against
  three times, at half the reported cost. On right deliveries the two disagree on 4 tasks, 2 each way. So on
  these tasks AutoCode's own Builder, Tester and Completion Reviewer did no better than one agent session
  checked by `autocode verify`. E's lead over A (27 against 22) is 24 against 22 with the same Builder.
- **Without planning, the check did not make up for the weaker Builder.** Dh was correct on 18 and claimed
  wrongly 7 times. That is no better than one review that is given the task (Ch: 20 and 8), and behind A on
  right deliveries, 19 against 25: they disagree on 10 tasks, 8 in A's favour (two-sided sign test p ≈ 0.11).
  With Opus the same arm was correct on 24 and wrong twice.
- **Planning is what carries the weaker Builder.** Eh against Dh is 24 correct against 18 and one wrong claim
  against seven. They disagree on 10 tasks, 8 in Eh's favour (p ≈ 0.11). Going from Opus to Haiku cost 6 tasks
  without a plan and 3 with one.
- **The cheaper model did not make the flow cheaper.** On the catalog Haiku's build and repair sessions cost
  about what Opus's did and took twice as long: four to five times the turns, and twice the repairs. On the
  real-repository fixes they cost more, $6.89 against $1.66 in D and $4.38 against $1.21 in E.
- **A plan is one more thing that can be wrong.** Eh's only wrong claim, `port-policy-go`, follows its plan,
  which said to leave no build output in the module root. The builder wrote a test for that, and the test fails
  once the binary the brief asks for has been built there. E's plan of 2026-12-02 had no such line, and E was
  correct.
- **One run per task.** The ranges overlap, and no pair of arms here is apart at p < 0.05.

### What the runs found in AutoCode

Master's check was run again, without its review, on 28 of these deliveries and compared with the test report
each run recorded. It gave the recorded report on 24. That, and the checks that followed, found:

- **#4511:** on master the check named no test for a change that adds a repository's first Go module, and read
  it as untested. Those are the other 4 deliveries, of `port-policy-go` and `feature-go-first-package`. It
  came from the hardening merged after the 2026-12-02 runs and is fixed in pull request 4515, with which all
  28 give the recorded report.
- **#4514 and #4519:** the comparison the check makes for a first Go module is unavailable in several layouts,
  such as a checkout that holds `node_modules`. Where it is available, it credits a test that runs none of the
  change. Both are older than pull request 4412.
- **#4516:** a project whose code imports an ignored generated module, as a `_version.py` is, gets a defect
  that is not one. This too is older than 4412.

### Confounds

- **Revision and host.** Dh and Eh ran on the Mac from the code of the 2026-12-02 runs: master `9fc2ba55e` with
  pull request 4412 as it then stood and the arms' claim rule. Current master has since changed the planning
  prompts and which model `autocode verify` picks to review. Its check also differed on the two tasks that add
  a first Go module (#4511 above): the checks in these runs, and in D and E, named the tests. No delivered
  project holds ignored build output and no check met an unverified source. A ran in a cloud container on
  master as of 2026-11-30.
- **Plans.** Eh planned each task again, so E against Eh differs by the plan as well as by the Builder.
- **Reviewer.** Ch's reviewer is GLM-5.3 and is given the task. Dh's and Eh's is `gemini-4-neon` and is not.
  A's Tester is Sonnet and its Completion Reviewer is Opus, and both have the plan.
- **Time.** The Mac was shared with other work, and Eh's last real-repository runs ran under heavy load.
- **The oracle.** It runs without the run record, and it does not test everything: it passes Eh's `chi-walk`
  delivery, in which `Walk` no longer reports a `HandleFunc` route.

### Evidence

`~/ablation-runs` on the Mac that ran them: the runs labelled `armd-haiku` and `arme-haiku` (72 `result.json`,
each with its `build_check.json`), Eh's planning runs labelled `claude-plan-only` and stamped from 2026-12-03
23:31 UTC, `compare-2026-12-03.txt` and `scores.json`.
