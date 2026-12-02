import unittest

from ci_runner_retry import MAX_ATTEMPT, decide

STEP = {"name": "Run the tests", "conclusion": "success"}


def job(name, conclusion, runner="GitHub Actions 1000071232", steps=(STEP,)):
    return {"name": name, "conclusion": conclusion, "runner_name": runner, "steps": list(steps)}


# The shape of master run 46696953192 (#4353): the macOS job waited 15 minutes, got no runner
# and was cancelled with no step; every other selected job passed and ci-required failed on it.
NO_MACOS_RUNNER = [
    job("scope", "success"),
    job("suite (ubuntu-latest, 1/8)", "success"),
    job("lint", "success"),
    job("macos-tool-containment", "cancelled", runner="", steps=()),
    job("windows-fast-suite", "skipped", runner="", steps=()),
    job("ci-required", "failure"),
]


class Decide(unittest.TestCase):
    def test_reruns_a_run_whose_only_unpassed_job_never_got_a_runner(self):
        retry, reason = decide({"conclusion": "failure", "run_attempt": 1}, NO_MACOS_RUNNER)
        self.assertTrue(retry)
        self.assertIn("no runner picked up macos-tool-containment", reason)

    def test_a_job_that_ran_and_failed_is_left_for_a_person(self):
        jobs = [*NO_MACOS_RUNNER, job("suite (ubuntu-latest, 4/8)", "failure")]
        retry, reason = decide({"conclusion": "failure", "run_attempt": 1}, jobs)
        self.assertFalse(retry)
        self.assertIn("suite (ubuntu-latest, 4/8)", reason)

    def test_a_job_cancelled_after_its_runner_started_is_a_real_failure(self):
        # A timeout while the tests ran has a runner and steps: re-running would hide a hang.
        jobs = [job("macos-tool-containment", "cancelled"), job("ci-required", "failure")]
        self.assertFalse(decide({"conclusion": "failure", "run_attempt": 1}, jobs)[0])

    def test_stops_at_the_last_attempt(self):
        retry, reason = decide({"conclusion": "failure", "run_attempt": MAX_ATTEMPT}, NO_MACOS_RUNNER)
        self.assertFalse(retry)
        self.assertIn("last one", reason)
        self.assertTrue(decide({"conclusion": "failure", "run_attempt": MAX_ATTEMPT - 1}, NO_MACOS_RUNNER)[0])

    def test_a_superseded_run_is_not_rerun(self):
        # A pull request's newer push cancels the whole run; its jobs have no runner either.
        self.assertFalse(decide({"conclusion": "cancelled", "run_attempt": 1}, NO_MACOS_RUNNER)[0])

    def test_a_gate_failure_alone_is_not_a_missing_runner(self):
        jobs = [job("scope", "success"), job("ci-required", "failure")]
        retry, reason = decide({"conclusion": "failure", "run_attempt": 1}, jobs)
        self.assertFalse(retry)
        self.assertIn("no job other than the gate", reason)


if __name__ == "__main__":
    unittest.main()
