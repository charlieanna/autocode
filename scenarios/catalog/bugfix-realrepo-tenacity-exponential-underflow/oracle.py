"""Return max instead of raising in tenacity's wait_exponential (jd/tenacity#656)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/jd/tenacity.git
at c650fb45204635f07910948d5fc59a8c551ffdda (pull request #656).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/jd/tenacity.git"
FIX_COMMIT = "c650fb45204635f07910948d5fc59a8c551ffdda"
TEST = "python3 -m pytest -q"
HOLDOUT = "python3 -m pytest -q tests/test_tenacity.py"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
