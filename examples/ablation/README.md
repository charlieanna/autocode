# Stage ablation: the full pipeline against lean flows

The owner asked on 2026-11-30 whether AutoCode's full pipeline beats simpler flows on the same tasks. Three
arms run on the same catalog tasks and are judged by the same oracle:

| Arm | What runs | How |
| --- | --- | --- |
| A | The full pipeline on the `claude-tiers` routes: Requirements, Planner, Plan Reviewer, Builder, Tester, Completion Reviewer | `scenarios/run.py run --profile claude-tiers` |
| B | Requirements, Planner and Builder on the same routes; the fast lane's one combined check, and the Tester, on GLM-5.3 through Kilo | `scenarios/run.py run --profile claude-lean-verify` |
| C | One Claude Code build session, one GLM-5.3 review with the tests, one repair round in the same session | `scenarios/run.py baseline` with `scenarios/harness/build_review.py` |

The first results, from 2026-12-01, are in [docs/bugs/stage-ablation-paired-runs.md](../../docs/bugs/stage-ablation-paired-runs.md).

`tasks.txt` holds the 28 tasks of the lane and triage comparisons; `oss.txt` holds the 8 real-repository bug
fixes from #4296.

## Running it

From a checkout with a virtualenv (`python3 -m venv .venv && .venv/bin/pip install psutil`), the `claude`
CLI signed in to a Claude subscription and `kilo` signed in to the Z.AI Coding Plan (`kilo auth list`). Keep
`--out` outside any repository: Claude Code loads the `CLAUDE.md` files of a workspace's ancestors.

```sh
export AUTOCODE_REPO=$PWD OUT=/path/outside/the/repo
PROFILES=claude-tiers .venv/bin/python examples/ablation/batch.py examples/ablation/tasks.txt --out $OUT --jobs 3
PROFILES=claude-lean-verify .venv/bin/python examples/ablation/batch.py examples/ablation/tasks.txt --out $OUT --jobs 2
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --jobs 2
# arm C with another reviewer, under its own label:
.venv/bin/python examples/ablation/armc_batch.py examples/ablation/tasks.txt --out $OUT --label armc-agy -- --reviewer-model MODEL
.venv/bin/python examples/ablation/ablation_compare.py examples/ablation/tasks.txt $OUT
```

Each batch starts only the runs still missing a result, so rerunning a command resumes it. On Linux it drops
`CAP_SYS_ADMIN` and `CAP_SYS_PTRACE` with `setpriv`, as AutoCode requires.

## Scoring

`ablation_compare.py` judges every arm's delivered project with `verdict.evaluate`, the oracle without the run
record (as `compare` judges a plain agent), so AutoCode-only process checks count for no arm. Each run is one
of: correct (reported done and the delivery passes), wrong but reported done, stopped with a passing
delivery, or stopped. It prints the 95% Wilson range of the correct share, hidden-test passes, total and
median time, and cost. AutoCode's cost is its own ledger; arm C's is Claude Code's reported cost plus Kilo's
reported cost for the reviews. A subscription login can report $0 for its calls, so compare token counts too.
