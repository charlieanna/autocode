"""Report a route that shares its path with a subrouter in chi's Walk and Routes (go-chi/chi#1148)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/go-chi/chi.git
at 29164f023bf9319e74d5961a21a712653bb98c83 (pull request #1148).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/go-chi/chi.git"
FIX_COMMIT = "29164f023bf9319e74d5961a21a712653bb98c83"
TEST = "go test ./..."
HOLDOUT = "go test . -run '^(TestWalkRouteWithHandlerAndSubrouter|TestRoutesHidesMountStub|TestWalkMiddlewaresAcrossGroupAndRoute)$'"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
