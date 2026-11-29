# Paired live runs: grill-me style Requirements against today's

Ankur asked (2026-11-29) whether a "/grill-me" style interview would make Requirements better.
In that style the agent asks one question at a time, gives its recommended answer, and walks every
branch of the decision tree until nothing is left open. He wanted it measured before anything ships.

## Setup

- **Tasks.** Nine catalog tasks, each rewritten as a short request (`scenarios/catalog/vague-*`). The
  person holds the original brief as `[person] spec` and answers from it (`harness.person_model`,
  Sonnet 5.5 through `claude -p` with no tools). It answers only what is asked, picks an offered
  option when one matches, and takes the recommendation where the spec does not decide. It approves
  Requirements' confirmation unless a sentence contradicts the spec, and never adds a detail that
  nobody asked about. Each task's hidden tests score the delivered code.
- **Arms.** A is today's `requirements-gather.md`: every fork in one round, at most five questions.
  B is the same prompt with a grill-me paragraph: exactly one question per round, the decision others
  depend on first, a recommended answer for each, the codebase read instead of asking where it can
  answer, and no limit on rounds. The rules that batch questions are switched off for Requirements.
  The patch is kept outside the branch.
- **Runs.** `scenarios/run.py run TASK --profile claude-tiers-chat` (the claude-tiers models with
  `--spec-first`, as a chat starts a run), once per task and arm, 2026-11-29, `--timeout-minutes 45`.

## Result

| Task | A hidden tests | B hidden tests | A questions / Req. calls | B questions / Req. calls | A Req. $ | B Req. $ | A run $ | B run $ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| configmerge | 1 failure | 1 failure (same test) | 4 / 2 | 5 / 6 | 0.28 | 0.63 | 2.30 | 5.29 |
| csvcheck | completed, 12 failures | paused in Requirements after 12 questions | 6 / 3 | 12 / 12 | 0.44 | 1.80 | 3.65 | 1.80 (no build) |
| csvexport | pass | pass | 0 / 1 | 0 / 1 | 0.10 | 0.08 | 1.12 | 1.05 |
| dates | pass | pass (1 correction) | 4 / 2 | 3 / 5 | 0.30 | 0.57 | 2.42 | 3.57 |
| envfile | pass | pass | 2 / 2 | 2 / 3 | 0.39 | 0.35 | 2.17 | 3.31 |
| intervals | pass | pass | 0 / 1 | 0 / 1 | 0.08 | 0.08 | 0.91 | 1.33 |
| temperature | pass | pass | 4 / 2 | 6 / 7 | 0.28 | 0.74 | 2.31 | 2.44 |
| timesheet | pass | pass (1 correction) | 4 / 2 | 2 / 4 | 0.29 | 0.45 | 2.10 | 1.88 |
| wordfreq | pass | pass | 4 / 2 | 6 / 7 | 0.25 | 0.70 | 2.12 | 2.95 |
| **Total** | 7 of 9 pass | 7 of 9 pass | 28 / 17 | 36 / 46 | 2.41 | 5.40 | 19.09 | 23.61 |

Grill-me did not deliver better code. The hidden tests came out the same on eight tasks. On
csvcheck it never reached a plan: after 12 one-question rounds, the 13th Requirements call was
refused (below), while today's Requirements asked 6 questions and the run completed. On configmerge
both arms missed the same rule (`test_root_validation`). Neither arm needed a correction at the
confirmation except grill-me twice. On dates it assumed `inclusive_dates` takes date objects, and on
timesheet it assumed a two-space label. In both cases it stopped asking before reaching the fork,
and the person had to correct the summary.

It cost more. Requirements made 2.7 times as many calls and cost 2.2 times as much. The person
waited for a full Requirements call between every question, so the runs took 31% longer in total
(5641 s against 4300 s, with B's csvcheck stopping early).

One run per task cannot show a small difference. It does show that today's one-round interview
already recovers what these hidden tests check on seven of nine short requests, and that the extra
rounds did not recover the rest.

## Found on the way: long Requirements conversations stop on context

Every Requirements round of a run resumes the same Claude Code session, and each round's prompt
carries the full handoff again (about 90 KB on csvcheck), so the session grows by about 30k tokens a
round. At the 13th round it reached Claude Code's auto-compact threshold (384,080 tokens before
compaction). AutoCode rightly refused an answer produced from a summary, but then paused
`WAITING_FOR_USER` and asked the person to abandon the stage or pick a larger model. That is a
question about AutoCode's own machinery. Any long Requirements chat reaches it, in either style.
