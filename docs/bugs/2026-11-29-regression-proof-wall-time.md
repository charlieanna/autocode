# The regression proof's time is the mutation check's source probe

**Seen:** 2026-11-29, in the live 9-criterion FastAPI re-run of 2026-11-28 (master `bd2261f`), where the
regression proof took about 11 of the 20 build minutes with no model involved.

## Where the time went

Each full proof took about 3.5 minutes. Its seven test runs (base, candidate, four stability runs and the
suite) took about 20 seconds together. The rest was the mutation check on changed lines: 61 mutants, run one
after another, each about 3 seconds. Read from the command receipts of the last proof:

| per mutation check | seconds |
| --- | --- |
| 62 test runs (unmutated and 61 mutants) | 68 |
| 62 source-resolution probes, one after each run | 114 |
| launch gaps between commands | 12 |
| wall | 190 |

The base-suite baseline that ran serially behind the Builder (2026-11-11 note, #3348) is no longer a cost:
each baseline was written a second or two before its proof started.

## Why the probe was slow

The probe (`autocode_source_probe.py`) resolves each module the tests import with `importlib.util.find_spec`,
which imports a dotted name's parent package to read its `__path__`. Every resolution started again from the
probe's own modules, so `fastapi` was imported again for `fastapi.testclient`, `fastapi.responses`, and so on:
1.3 to 1.9 seconds a probe where importing everything once takes 0.4.

## The fix

A resolution under an import path an earlier one used starts from the modules the earlier one left
(`imported_by_path`). A different path never sees them, and an import that failed or moved `sys.path` leaves
nothing behind, so every answer is the one a fresh import under that path gives. The same probe follows every
Python proof, guard and stability run, not only mutants.

## Measured

The run's delivered code, with the production mutation check (`collect_selected_tests` over `verify.run_suite`,
so each command is supervised and probed as in a proof), the run's own proof command and selected tests, on one
host, two rounds each, alternating:

| | master `b966ef2` | with the fix |
| --- | --- | --- |
| mutation check wall, 61 mutants | 134.3 s, 132.3 s | 84.7 s, 83.4 s |
| outcomes | 55 killed, 6 survived | 55 killed, 6 survived |

Each of the 61 sites has the same outcome in all four rounds and in the live run's own record, and the 62
probe captures are byte-identical before and after. One probe on the run's own request: 1.34 s to 0.62 s.
This measures the mutation check alone, not a whole live run; the live host was slower (190 s).

## Left open

- Running mutants in parallel, each in its own copy of the tree, would cut the rest. A project's tests can
  share a port or a file outside the tree, and a collision would count as a kill, so it changes what passes
  and is the owner's decision.
- A send-back that adds a test changes the selected tests, so no mutant outcome is retained and the next
  proof runs every mutant again (#4217 retains only on an identical test set).
