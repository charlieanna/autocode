"""`autocode verify`: the clean test replay of a change the person already made (autocode_change_check)."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_change_check as change_check
import autocode_subcommands as subcommands

CALC = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
TESTS = (
    "import unittest\n\nfrom calc import add, sub\n\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
    "    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n"
)
MUL_TEST = (
    "\n\nclass M(unittest.TestCase):\n"
    "    def test_mul(self):\n        from calc import mul\n\n        self.assertEqual(mul(2, 3), 6)\n"
)


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


class ChangeCheckCliTests(unittest.TestCase):
    """Real unittest projects in real Git checkouts, each changed the way a person leaves their work."""

    def setUp(self):
        # CI runs the venv's interpreter without activating it; the detected suite runs `python3` by name.
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc.py").write_text(CALC, encoding="utf-8")
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "test_calc.py").write_text(TESTS, encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")

    def edit(self, path, old, new):
        target = self.root / path
        target.write_text(target.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = change_check.cli(["--workspace", str(self.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_change_that_breaks_a_passing_test_is_a_defect(self):
        self.edit("calc.py", "return a - b", "return b - a")
        code, out, _ = self.run_cli("--json")
        report = json.loads(out)
        self.assertEqual(1, code)
        self.assertEqual(["tests.test_calc.T.test_sub"], report["regressions"])
        self.assertEqual(1, report["defects"])
        self.assertEqual("defects", report["outcome"])
        self.assertTrue(report["untested"])
        self.assertEqual(report, json.loads(Path(report["evidence"], change_check.REPORT).read_text()))

    def test_a_new_test_that_fails_with_the_change_is_a_defect(self):
        self.edit("calc.py", CALC, CALC + "\n\ndef mul(a, b):\n    return a + b\n")
        self.edit("tests/test_calc.py", TESTS, TESTS + MUL_TEST)
        code, out, _ = self.run_cli()
        self.assertEqual(1, code)
        self.assertIn("Changed tests that fail: tests.test_calc.M.test_mul", out)
        self.assertNotIn("Broken by the change", out)

    def test_a_tested_feature_passes_and_names_the_test_that_shows_it(self):
        self.edit("calc.py", CALC, CALC + "\n\ndef mul(a, b):\n    return a * b\n")
        self.edit("tests/test_calc.py", TESTS, TESTS + MUL_TEST)
        code, out, _ = self.run_cli("--json")
        report = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["tests.test_calc.M.test_mul"], report["proven_by"])
        self.assertEqual(
            (0, [], [], False),
            (report["defects"], report["regressions"], report["failing_changed_tests"], report["untested"]),
        )
        self.assertEqual("no_defects", report["outcome"])  # the test that shows it checked it, with no review

    def test_an_untracked_file_is_part_of_the_change_and_the_checkout_is_left_alone(self):
        (self.root / "tests" / "test_extra.py").write_text(
            "import unittest\n\nfrom calc import add\n\n\nclass E(unittest.TestCase):\n"
            "    def test_wrong(self):\n        self.assertEqual(add(1, 1), 3)\n",
            encoding="utf-8",
        )
        before = subprocess.run(
            ["git", "-C", str(self.root), "status", "--porcelain", "--", ".", ":(exclude).autocode"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        code, out, _ = self.run_cli("--json")
        self.assertEqual(1, code)
        self.assertEqual(["tests.test_extra.E.test_wrong"], json.loads(out)["failing_changed_tests"])
        after = subprocess.run(
            ["git", "-C", str(self.root), "status", "--porcelain", "--", ".", ":(exclude).autocode"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(before, after)

    def test_a_checkout_that_matches_the_base_has_nothing_to_check(self):
        code, out, _ = self.run_cli()
        self.assertEqual(0, code)
        self.assertIn("Nothing to check", out)

    def test_a_given_test_command_that_names_no_tests_is_judged_by_its_exit_codes(self):
        (self.root / "check.sh").write_text('test "$(cat v.txt)" = 1\n', encoding="utf-8")
        (self.root / "v.txt").write_text("1\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "script")
        (self.root / "v.txt").write_text("2\n", encoding="utf-8")
        code, out, _ = self.run_cli("--test-command", "sh check.sh", "--json")
        report = json.loads(out)
        self.assertEqual(1, code)
        self.assertEqual(("sh check.sh", "--test-command"), (report["test_command"], report["test_command_source"]))
        self.assertEqual(1, len(report["regressions"]))
        self.assertIn("runner names no tests", report["regressions"][0])

    def test_the_projects_own_test_command_is_used(self):
        config = self.root / ".autocode" / "config.toml"
        config.parent.mkdir()
        config.write_text('test-command = "python3 -m unittest tests.test_calc"\n', encoding="utf-8")
        self.edit("calc.py", "return a - b", "return b - a")
        code, out, _ = self.run_cli("--json")
        report = json.loads(out)
        self.assertEqual(1, code)
        self.assertEqual("python3 -m unittest tests.test_calc", report["test_command"])
        self.assertEqual(str(config), report["test_command_source"])

    def test_without_a_test_command_nothing_is_claimed(self):
        for path in ("tests/test_calc.py", "tests/__init__.py"):
            git(self.root, "rm", "-q", path)
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "no tests")
        self.edit("calc.py", "return a - b", "return b - a")
        code, out, _ = self.run_cli()
        self.assertEqual(0, code)
        self.assertIn("Not established: No project test command was found", out)
        self.assertIn("Not checked: no tests ran, and no model reviewed the change.", out)
        self.assertNotIn("No defects found", out)

    def test_a_folder_outside_git_and_an_unknown_base_are_refused(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(2, change_check.cli(["--workspace", str(outside)]))
        self.assertIn("is not in a Git checkout", err.getvalue())
        code, out, _ = self.run_cli("--base", "no-such-ref", "--json")
        self.assertEqual(2, code)
        self.assertIn("no-such-ref is not a commit", json.loads(out)["error"])

    def test_it_is_the_verify_subcommand(self):
        self.assertEqual("autocode_change_check", subcommands.SUBCOMMANDS["verify"])


class SummarizeTests(unittest.TestCase):
    def test_a_test_failing_on_base_too_is_not_blamed_on_the_change(self):
        base = {"receipt": {"exit_code": 1, "results": {"passed": ["a"], "failed": ["old"]}}}
        result = {
            "base": "b",
            "checks": {"suite_on_candidate": {"exit_code": 1, "results": {"passed": ["a"], "failed": ["old"]}}},
            "stats": {"source_files": 1},
            "fail_to_pass": ["new"],
        }
        report = change_check.summarize(base, result)
        self.assertEqual(
            ([], ["old"], 0, False),
            (report["regressions"], report["already_failing"], report["defects"], report["untested"]),
        )

    def test_exit_codes_decide_only_when_neither_run_names_tests(self):
        base = {"receipt": {"exit_code": 0, "results": None}}
        named = {"exit_code": 1, "results": {"passed": [], "failed": []}}
        unnamed = {"exit_code": 1, "results": None}
        self.assertEqual(0, change_check.summarize(base, {"checks": {"suite_on_candidate": named}})["defects"])
        self.assertEqual(1, change_check.summarize(base, {"checks": {"suite_on_candidate": unnamed}})["defects"])
        passing_base = {"receipt": {"exit_code": 1, "results": None}}
        self.assertEqual(
            0, change_check.summarize(passing_base, {"checks": {"suite_on_candidate": unnamed}})["defects"]
        )


if __name__ == "__main__":
    unittest.main()
