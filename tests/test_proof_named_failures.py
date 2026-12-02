"""What the two proof judgments record beside their failures (autocode_verify_judgment, #4386).

`autocode verify` reports every reason the proof engine fails a change. It itemizes the tests behind the
failures that name tests from the engine's own record (``found``), and it has the engine take a change no
test shows as a note (``unshown``), which is not a defect there.
"""

import unittest

import autocode_verify_judgment as judgment


def receipt(passed=(), failed=(), skipped=(), exit_code=0):
    """A completed run that named its tests."""
    results = {
        "passed": sorted(passed),
        "failed": sorted(failed),
        "skipped": sorted(skipped),
        "collection_errors": [],
        "uncollected": [],
        "total": len(passed) + len(failed) + len(skipped),
        "complete": True,
    }
    return {
        "exit_code": exit_code,
        "timed_out": False,
        "interrupted": False,
        "error": "",
        "results_expected": True,
        "results": results,
    }


def unnamed(exit_code):
    """A completed run of a runner that names no test."""
    return {"exit_code": exit_code, "timed_out": False, "interrupted": False, "error": "", "results": None}


class NamedSuiteFailureTests(unittest.TestCase):
    def judge(self, candidate, base):
        fail: list = []
        found: list = []
        judgment.judge_suite(candidate, {"receipt": base, "health": "passing"}, fail, [], [], found=found)
        return fail, found

    def test_every_lost_test_is_recorded_though_the_reason_lists_twenty(self):
        names = [f"t.T.test_{number:02}" for number in range(30)]
        fail, found = self.judge(receipt(passed=["t.T.kept"]), receipt(passed=["t.T.kept", *names]))
        [reason] = fail
        self.assertIn("did not pass on the candidate", reason)
        self.assertEqual(20, reason.count("t.T.test_"))
        self.assertEqual([{"kind": judgment.LOST, "reason": reason, "tests": names}], found)

    def test_a_skipped_test_is_lost_like_a_removed_one(self):
        base = receipt(passed=["a", "b"])
        _, found = self.judge(receipt(passed=["a"], skipped=["b"]), base)
        self.assertEqual([(judgment.LOST, ["b"])], [(row["kind"], row["tests"]) for row in found])

    def test_a_test_that_fails_and_one_that_is_gone_are_recorded_apart(self):
        fail, found = self.judge(receipt(passed=["a"], failed=["b"], exit_code=1), receipt(passed=["a", "b", "c"]))
        self.assertEqual(
            [(judgment.REGRESSED, ["b"]), (judgment.LOST, ["c"])], [(row["kind"], row["tests"]) for row in found]
        )
        self.assertEqual(fail, [row["reason"] for row in found])

    def test_a_failing_suite_that_names_no_test_is_recorded_without_tests(self):
        fail, found = self.judge(unnamed(1), unnamed(0))
        self.assertEqual(["The project suite passes on base but fails on the candidate"], fail)
        self.assertEqual([{"kind": judgment.SUITE_FAILED, "reason": fail[0], "tests": []}], found)

    def test_a_failure_recorded_before_the_suite_timed_out_is_recorded_too(self):
        candidate = receipt(failed=["b"], exit_code=1) | {"timed_out": True}
        fail, found = self.judge(candidate, receipt(passed=["a", "b"]))
        self.assertEqual([(judgment.REGRESSED, ["b"])], [(row["kind"], row["tests"]) for row in found])
        self.assertEqual(fail, [row["reason"] for row in found])

    def test_the_failures_are_the_same_with_no_record_asked_for(self):
        candidate, base = receipt(passed=["a"], failed=["b"], exit_code=1), receipt(passed=["a", "b", "c"])
        plain: list = []
        judgment.judge_suite(candidate, {"receipt": base, "health": "passing"}, plain, [], [])
        self.assertEqual(plain, self.judge(candidate, base)[0])


class UnshownChangeTests(unittest.TestCase):
    """The reasons that say only that no test shows the change are failures by default, as they were."""

    def judge(self, candidate, base, **options):
        fail: list = []
        found: list = []
        judgment.judge_regression(
            candidate, base, fail, [], [], {}, [], known_failures=set, new_behavior=True, found=found, **options
        )
        return fail, found

    def test_a_test_that_passes_without_the_change_shows_nothing(self):
        both = receipt(passed=["t.new"])
        fail, _ = self.judge(both, both)
        self.assertEqual(1, len(fail), fail)
        self.assertIn("do not show the new behavior", fail[0])
        noted: list = []
        self.assertEqual([], self.judge(both, both, unshown=noted)[0])
        self.assertEqual(fail, noted)

    def test_changed_tests_that_none_pass_show_nothing(self):
        skipped = receipt(skipped=["t.new"])
        fail, _ = self.judge(skipped, skipped)
        self.assertIn("The regression command ran no passing tests", fail)
        noted: list = []
        self.assertEqual([], self.judge(skipped, skipped, unshown=noted)[0])
        self.assertIn("The regression command ran no passing tests", noted)

    def test_a_run_that_reported_no_result_is_recorded_as_a_failure_of_the_whole_run(self):
        candidate = unnamed(1) | {"results_expected": True}
        fail, found = self.judge(candidate, None)
        self.assertEqual(["The regression tests fail on the candidate (no test results were reported)"], fail)
        self.assertEqual([{"kind": judgment.CHANGED_RUN_FAILED, "reason": fail[0], "tests": []}], found)

    def test_a_changed_test_that_fails_is_a_failure_wherever_the_note_goes(self):
        candidate = receipt(passed=["t.old"], failed=["t.new"], exit_code=1)
        noted: list = []
        fail, found = self.judge(candidate, receipt(passed=["t.old"]), unshown=noted)
        self.assertEqual(["The regression tests fail on the candidate: t.new"], fail)
        self.assertEqual([{"kind": judgment.CHANGED_FAILED, "reason": fail[0], "tests": ["t.new"]}], found)
        self.assertEqual(1, len(noted), noted)  # and no test shows the change


if __name__ == "__main__":
    unittest.main()
