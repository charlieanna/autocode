"""The failed-verification summary a Builder reads (autocode_verify_result.feedback)."""

import unittest
from types import SimpleNamespace

import autocode_verify as verify
import autocode_verify_result as verify_result


def _result(**overrides):
    result = {
        "verdict": "FAIL",
        "framework": {"note": "pytest from pyproject.toml"},
        "failures": ["the new test passes on base"],
        "unverified": ["suite timed out"],
        "notes": ["one skipped test"],
        "fail_to_pass": [f"tests/test_a.py::test_{n}" for n in range(25)],
        "commands": {
            "regression": "python -m pytest tests/test_a.py",
            "regression_source": "derived",
            "suite": "python -m pytest",
            "suite_source": "detected",
        },
        "checks": {
            "regression": {"exit_code": 1, "timed_out": False, "tail": "x" * 50 + "END"},
            "suite": {"exit_code": -9, "timed_out": True, "tail": "suite tail"},
        },
    }
    result.update(overrides)
    return result


class FeedbackCase(unittest.TestCase):
    def test_lists_verdict_reasons_commands_and_each_check_tail(self):
        text = verify_result.feedback(_result(), limit=10)
        lines = text.splitlines()
        self.assertEqual("Verdict: FAIL", lines[0])
        self.assertEqual("Note: pytest from pyproject.toml", lines[1])
        self.assertIn("- FAIL: the new test passes on base", lines)
        self.assertIn("- UNVERIFIED: suite timed out", lines)
        self.assertIn("- Note: one skipped test", lines)
        fail_to_pass = next(line for line in lines if line.startswith("Fail-to-pass tests: "))
        self.assertEqual(20, fail_to_pass.count("tests/test_a.py::"))
        self.assertIn("Regression command (derived): python -m pytest tests/test_a.py", lines)
        self.assertIn("Suite command (detected): python -m pytest", lines)
        self.assertIn("## regression: exit 1", lines)
        self.assertIn("## suite: exit -9 (timed out)", lines)
        self.assertIn("xxxxxxxEND", lines)
        self.assertNotIn("x" * 8 + "END", text)

    def test_leaves_out_what_the_result_does_not_carry(self):
        text = verify_result.feedback(_result(framework=None, failures=[], unverified=[], notes=[], fail_to_pass=None))
        self.assertNotIn("Note:", text)
        self.assertNotIn("Fail-to-pass", text)
        self.assertNotIn("- FAIL", text)

    def test_ac9_assembled_result_carries_suite_fail_to_pass(self):
        run = SimpleNamespace(
            proof={"fail_to_pass": ["t.New.added"], "suite_fail_to_pass": ["tests/test_old.py::test_x"]},
            base_suite=None,
            base="abc123",
            base_patch=None,
            changes={"greet.py": "modified"},
            commands={
                "suite": "python -m unittest",
                "suite_source": "detected",
                "regression": "x",
                "regression_source": "y",
            },
            framework=None,
            fail=[],
            unverified=[],
            notes=[],
            review_reasons=[],
            existing_guards=False,
            checks={},
        )
        result = verify_result.assemble(
            run,
            verdict=verify.PASS,
            source_revision="abc123",
            test_files=["tests/test_old.py"],
            source_files=["greet.py"],
            stats={},
            ignored_test_files=[],
        )
        self.assertEqual(["tests/test_old.py::test_x"], result["suite_fail_to_pass"])

    def test_verify_keeps_its_public_name(self):
        self.assertIs(verify_result.feedback, verify.feedback)

    def test_assemble_drops_failures_and_named_failures_when_source_is_unestablished(self):
        said = "The regression tests fail on the candidate: tests.test_a.Case.test_one"
        kept = "Tests that pass on base fail on the candidate: tests.test_a.Case.test_two"
        unestablished = "Runner source resolution is not established — candidate: resolved into the live workspace"
        verdict, surviving = verify_result.classified([said], [unestablished])
        self.assertEqual(("UNVERIFIED", []), (verdict, surviving))
        run = SimpleNamespace(
            proof={
                "named_failures": [
                    {"kind": "changed_failed", "reason": said, "tests": ["tests.test_a.Case.test_one"]},
                    {"kind": "regressed", "reason": kept, "tests": ["tests.test_a.Case.test_two"]},
                ]
            },
            base_suite=None,
            base="abc123",
            base_patch=None,
            changes={"greet.py": "modified"},
            commands={
                "suite": "python -m unittest",
                "suite_source": "detected",
                "regression": "python -m unittest tests/test_a.py",
                "regression_source": "derived",
            },
            framework=None,
            fail=[said],
            unverified=[unestablished],
            notes=[],
            review_reasons=[],
            existing_guards=False,
            checks={},
        )
        cleared = verify_result.assemble(
            run,
            verdict=verdict,
            source_revision="abc123",
            test_files=["tests/test_a.py"],
            source_files=["greet.py"],
            stats={},
            ignored_test_files=[],
            failures=surviving,
        )
        self.assertEqual(("UNVERIFIED", [], []), (cleared["verdict"], cleared["failures"], cleared["named_failures"]))
        partial = verify_result.assemble(
            run,
            verdict="FAIL",
            source_revision="abc123",
            test_files=["tests/test_a.py"],
            source_files=["greet.py"],
            stats={},
            ignored_test_files=[],
            failures=[kept],
        )
        self.assertEqual([kept], partial["failures"])
        self.assertEqual(
            [{"kind": "regressed", "reason": kept, "tests": ["tests.test_a.Case.test_two"]}],
            partial["named_failures"],
        )


if __name__ == "__main__":
    unittest.main()
