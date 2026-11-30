"""Keep a flag value that matches the subcommand's name in cobra's Find (spf13/cobra#1781)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/spf13/cobra.git
at 6b0bd3076cfafd1c108264ed1e4aa0c0fe3f8537 (pull request #1781).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/spf13/cobra.git"
FIX_COMMIT = "6b0bd3076cfafd1c108264ed1e4aa0c0fe3f8537"
TEST = "go test ./... -skip TestFailGenFishCompletionFile"
HOLDOUT = "go test . -run '^(TestFind)$'"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
