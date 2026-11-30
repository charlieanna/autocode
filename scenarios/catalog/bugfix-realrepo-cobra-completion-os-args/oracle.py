"""Stop cobra's shell completion from changing os.Args (spf13/cobra#2356)

A replayed upstream fix (scenarios/oss_replay.py): https://github.com/spf13/cobra.git
at 746ef07158728502482cea9f880a6f4b21ef29a9 (pull request #2356).

The seed is that commit's first parent; hidden/ holds the maintainer's test files at the fix, laid over the
delivery at their own paths. The checks are replay_checks': the project's suite passes as delivered, the
maintainer's tests pass, and no test file of the seed was deleted.
"""

from harness.oracle import replay_checks

UPSTREAM = "https://github.com/spf13/cobra.git"
FIX_COMMIT = "746ef07158728502482cea9f880a6f4b21ef29a9"
TEST = "go test ./... -skip TestFailGenFishCompletionFile"
HOLDOUT = "go test . -run '^(TestCompletionDoesNotMutateOsArgs)$'"
TIMEOUT = 600


def check(project, scenario, run=None):
    return replay_checks(project, scenario, test=TEST, holdout=HOLDOUT, timeout=TIMEOUT)
