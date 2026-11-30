"""Show a sequence or empty envvar correctly in click's show_envvar (pallets/click#3884)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/pallets/click.git
at 8c73ff134480f436faa0d041bd19aaf949aac22c (pull request #3884).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/pallets/click.git"
FIX_COMMIT = "8c73ff134480f436faa0d041bd19aaf949aac22c"
TEST = "PYTHONPATH=src python3 -m pytest -q"
HOLDOUT = "PYTHONPATH=src python3 -m pytest -q tests/test_options.py"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
