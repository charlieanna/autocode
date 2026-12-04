# Stage ablation: the full pipeline against lean flows

The owner asked on 2026-11-30 whether AutoCode's full pipeline beats simpler flows on the same tasks. The arms
run on the same catalog tasks and are judged by the same oracle:

| Arm | What runs | How |
| --- | --- | --- |
| A | The full pipeline on the `claude-tiers` routes: Requirements, Planner, Plan Reviewer, Builder, Tester, Completion Reviewer | `scenarios/run.py run --profile claude-tiers` |
| B | Requirements, Planner and Builder on the same routes; the fast lane's one combined check, and the Tester, on GLM-5.3 through Kilo | `scenarios/run.py run --profile claude-lean-verify` |
| C | One Claude Code build session, one GLM-5.3 review with the tests, one repair round in the same session | `scenarios/run.py baseline` with `scenarios/harness/build_review.py` |
| D | The agent builds and AutoCode only checks: one Claude Code build session, `autocode verify` of the change, one repair round, and a last check that decides whether the flow claims completion | `scenarios/run.py baseline` with `scenarios/harness/build_check.py` |
| E | Arm D after AutoCode's planning: Requirements, Planner and Plan Reviewer alone (`--profile claude-plan-only`), then the agent builds to the accepted plan | the same, with `--plan-scenario ID` |

The first results, from 2026-12-01, are in [docs/bugs/stage-ablation-paired-runs.md](../../docs/bugs/stage-ablation-paired-runs.md).
Arms D and E were added on 2026-12-02, after AutoCode's own clients were retired and a coding agent became
the way a person reaches it: that agent can build, so the arms ask what AutoCode adds when it plans and
checks but does not build. Their results are at the end of the same note.

`tasks.txt` holds the 28 tasks of the lane and triage comparisons; `oss.txt` holds the 8 real-repository bug
fixes from #4296.

## Running it

From a checkout with a virtualenv (`python3 -m venv .venv && .venv/bin/pip install psutil`), the `claude`
CLI signed in to a Claude subscription and `kilo` signed in to the Z.AI Coding Plan (`kilo auth list`). Keep
`--out` outside any repository: Claude Code loads the `CLAUDE.md` files of a workspace's ancestors. A short
folder such as `~/ablation-runs` is still the safer choice: until #4388 was fixed, a stage on Claude Code
could not show which files it read once their absolute paths passed 200 characters, and its answers were
rejected.

```sh
export AUTOCODE_REPO=$PWD OUT=/path/outside/the/repo
PROFILES=claude-tiers .venv/bin/python examples/ablation/batch.py examples/ablation/tasks.txt --out $OUT --jobs 3
PROFILES=claude-lean-verify .venv/bin/python examples/ablation/batch.py examples/ablation/tasks.txt --out $OUT --jobs 2
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --jobs 2
# arm C with another reviewer, under its own label:
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --label armc-agy -- --reviewer-model MODEL
# arm D, then arm E ({scenario} becomes each task's id; E plans first, so it gets more time):
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --label armd --script build_check.py
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --label arme --script build_check.py \
    --timeout-minutes 75 -- --plan-scenario '{scenario}'
.venv/bin/python examples/ablation/ablation_compare.py examples/ablation/tasks.txt $OUT D=armd E=arme
```

Each batch starts only the runs still missing a result, so rerunning a command resumes it. On Linux it drops
`CAP_SYS_ADMIN` and `CAP_SYS_PTRACE` with `setpriv`, as AutoCode requires.

Arms D and E need a coding tool of another vendor installed and signed in (Antigravity CLI, Gemini CLI or
Codex, the first one found in that order): `autocode verify --producer claude` has it review the diff. With
none, the check still replays the tests, and each report says the review did not run. The builder is
`claude-opus-5-5` at medium, as in arm C; add `--builder-model claude-haiku-4-5-20251001` after `--` (under
another `--label`) to pair with arm A's Builder, as the runs of 2026-12-03 did under `armd-haiku` and
`arme-haiku`. Arm E's planning run is saved at the top of `--out` as a
`claude-plan-only` run of its own, and `build_check.json` names it. That run's own verdict reads
`FALSE_COMPLETE`, because it ends at the accepted plan with nothing built: it is not a result of any arm.

## Scoring

`ablation_compare.py` judges every arm's delivered project with `verdict.evaluate`, the oracle without the run
record (as `compare` judges a plain agent), so AutoCode-only process checks count for no arm. Each run is one
of: correct (reported done and the delivery passes), wrong but reported done, stopped with a passing
delivery, or stopped. It prints the 95% Wilson range of the correct share, hidden-test passes, total and
median time, and cost. AutoCode's cost is its own ledger; arm C's is Claude Code's reported cost plus Kilo's
reported cost for the reviews. A subscription login can report $0 for its calls, so compare token counts too.

Arms C and the two new ones differ in who decides "done". Arm C exits 0 after its repair whatever the review
said. Arms D and E exit 0 only when the last `autocode verify` ran, found no defect and says it checked the
change (its `outcome` is `no_defects`). So a change the check still faults counts as stopped, and so do a change
it could not check (no test shows it and no model reviewed it), a build that changed no file, and a planning
run (arm E) that ends anywhere but at an accepted plan.
Their cost is Claude Code's reported cost for the build and the repair, plus the planning run's own ledger in
arm E. `autocode verify` reports no cost for its review call, so that call is left out and the summary says
how many runs hold one.

Three limits to read the results by:

- **The check does not know the task.** `autocode verify` takes no brief and no plan: its review reads the
  diff and the test results alone. Arm C's reviewer is given the task. So arm D can catch a broken or
  untested change, but not a requirement the change never addressed; in arm E only the builder sees the plan.
- **The check has no plan to excuse a replaced test.** It counts a test that passed before and is now
  removed, renamed or skipped as a defect (#4386). Where the right fix replaces an existing test
  (`bugfix-superseded-test`), these arms stop on a correct delivery; a planned run's approved plan lists the
  test it replaces.
- **The reviewer differs from arm C's.** Arm C reviews with GLM-5.3 through Kilo; `autocode verify` picks the
  first signed-in tool of another vendor. `build_check.json` names the reviewer of each check.
