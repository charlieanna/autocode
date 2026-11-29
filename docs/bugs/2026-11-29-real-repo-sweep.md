# Weekly real-repo sweep, 2026-11-29

AutoCode master `91577cd`, the pinned `starter` set, three runs per case
([real-repo sweep](../real-repo-sweep.md)). Route `claude-tiers`: Sonnet 5.5 for Requirements, the Planner and
the Tester; Opus 5.5 for the Plan Reviewer, Task Planner, Completion Reviewer and Investigator; Haiku 4.5 for the
Builder; medium effort. No Fable. No cost cap. Cost is Claude Code's reported API-equivalent `cost_usd`.

| Case | Harness | Passed | Oracle | Minutes | Cost (USD) |
| --- | --- | ---: | --- | --- | --- |
| bugfix-realrepo-docutils-number-lines | scenario | 3/3 | 14/14 each | 17.4, 11.3, 11.7 | 7.37, 2.94, 3.33 |
| boltons-indexedset-update | Arena | 3/3 | 5/5 each | 3.3, 3.2, 4.1 | 1.10, 1.11, 1.54 |
| humanize-intcomma-large | Arena | 1/3 | 5/5 each | 5.3, 8.3, 6.7 | 1.17, 2.03, 2.14 |
| more-itertools-custom-exceptions | Arena | 3/3 | 6/6 each | 12.0, 10.8, 11.2 | 1.48, 2.12, 2.24 |

Totals: 12 runs, 10 passed, **0 false completions**, median 9.6 minutes, $28.56 reported (about $36 expected).

## Humanize runs 1 and 2: AutoCode defect, correct code

Both stopped `PAUSED_BUILDER_OPERATIONAL` with a correct fix (oracle 5/5, every planned test passing on the
candidate). Classified as an AutoCode defect, not a model error or the environment alone.

1. **Run 1.** In its first round the Haiku Builder ran `pip install -e . -q`. The `pip` it reached belongs to
   the interpreter the case's test command names (`/home/user/autocode/.venv/bin/python`, the runner's own venv,
   outside the workspace), so the install wrote `_editable_impl_humanize.pth` there, pointing at the live
   workspace's `src/`. The regression proof's source-resolution detector (#4152 phase 1) then found `humanize`
   "resolved into the live workspace" in the base and candidate copies and held the proof unverified, which is
   right. After the Builder's direct round the Investigator diagnosed it as environment ("No change the Builder
   makes to the code or tests can fix it") and recommended a pause, and the run stopped with a "Decision needed"
   alert for a person.
2. **Run 2** never installed the package itself, but the `.pth` from run 1 was still in the shared venv, so its
   proof found `humanize` "resolved outside its owning copy", into **run 1's** workspace, and stopped the same
   way. Its second Builder round then ran `pip install freezegun`, also into the runner venv.
3. **Run 3** started after the operator moved the stray installs (`_editable_impl_humanize.pth`,
   `humanize-0.1.dev1.dist-info`, `freezegun`, `python-dateutil`, `tzdata`) out of the venv; it passed. Nothing a
   stage installed was found in the venv after any later run.

What is AutoCode's here:

- **A Builder can install into an interpreter outside the workspace**, and the install outlives the run. The
  #4152 custody phase refuses a `.pth` inside the workspace's own environment; this one was in the test
  interpreter's environment, which every proof copy and every later run on the host shares. One run poisoned the
  next.
- **The detector's hold has no recovery.** The cause is visible in the proof's own evidence (a `.pth` naming
  the workspace), yet the run neither neutralized it nor sent the Builder back to undo its install; it paused for
  a person. A pause that asks a person about the proof's environment is a machinery question
  ([AGENTS.md](../../AGENTS.md#what-a-person-is-asked)).
- The container has no `/usr/bin/bwrap`, so the kernel read boundary (#4152 phase 3) was not available; with it
  the copies could not have read the live tree, but the install into a shared venv would still persist.

Not fixed here, as the sweep reports rather than fixes. Evidence: run 1's
`iterations/001/builder-01.jsonl` (`pip install -e . -q`, exit 0), its `regression/proof-02-*/verification.json`
(`unverified`) and `stuck-investigation-01.response.txt` (`cause: environment`, `recommendation: pause`).

## Other observations

- Docutils run 1 cost $7.37 against $2.94 and $3.33 for the other two; it passed, so it is not classified.
