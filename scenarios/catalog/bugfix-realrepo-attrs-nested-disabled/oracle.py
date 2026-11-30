"""Let attrs' validators.disabled() nest (python-attrs/attrs#1513)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/python-attrs/attrs.git
at af9c510912ce604a94896cc35c27368d5baf6ae6 (pull request #1513).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/python-attrs/attrs.git"
FIX_COMMIT = "af9c510912ce604a94896cc35c27368d5baf6ae6"
TEST = "PYTHONPATH=src python3 -m pytest -q --ignore=tests/test_pyright.py"
HOLDOUT = "PYTHONPATH=src python3 -m pytest -q tests/test_validators.py"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
