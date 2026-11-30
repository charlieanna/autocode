"""Stop tenacity hanging on a cyclic exception cause chain (jd/tenacity#660)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/jd/tenacity.git
at b3c5a9f9212187aaf96353378daa9a9ebd800742 (pull request #660).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/jd/tenacity.git"
FIX_COMMIT = "b3c5a9f9212187aaf96353378daa9a9ebd800742"
TEST = "python3 -m pytest -q"
HOLDOUT = "python3 -m pytest -q tests/test_tenacity.py"
TIMEOUT = 60


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
