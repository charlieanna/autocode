"""Count bytes once in chi's wrapped writer ReadFrom with a Tee (go-chi/chi#1085)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/go-chi/chi.git
at 4ef87eaf2cfb27d3126d48194e1a84806acc1aed (pull request #1085).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/go-chi/chi.git"
FIX_COMMIT = "4ef87eaf2cfb27d3126d48194e1a84806acc1aed"
TEST = "go test ./..."
HOLDOUT = "go test ./middleware -run '^(TestHttpFancyWriterReadFromByteCountWithTee)$'"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
