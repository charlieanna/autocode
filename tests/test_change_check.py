"""`autocode verify`: the clean test replay of a change the person already made (autocode_change_check)."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_step as agent_step
import autocode_change_check as change_check
import autocode_change_review as change_review
import autocode_mcp as mcp
import autocode_subcommands as subcommands

from tests import verify_discount as discount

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
SUB_TEST = "    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n"
ADD, SUB = "tests.test_calc.T.test_add", "tests.test_calc.T.test_sub"
# A runner that names no test: two checks, one per function.
CHECKS = (
    'python3 -c "import calc; assert calc.add(2, 3) == 5"\n',
    'python3 -c "import calc; assert calc.sub(5, 3) == 2"\n',
)


# A Go module that a repository without Go code gets from a change.
GO_MOD = "module retention\n\ngo 1.21\n"
GO_CODE = 'package retention\n\nfunc Days(tld string) int {\n\tif tld == "de" {\n\t\treturn 7\n\t}\n\treturn 30\n}\n'
GO_TEST = (
    'package retention\n\nimport "testing"\n\nfunc TestGermanDomainsAreKeptSevenDays(t *testing.T) {\n'
    '\tif Days("de") != 7 {\n\t\tt.Fatal(Days("de"))\n\t}\n}\n'
)


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def run_cli(root, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = change_check.cli(["--workspace", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


class CalcProject(unittest.TestCase):
    """A real unittest project in a real Git checkout, for a test to change the way a person leaves their work."""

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
        return run_cli(self.root, *argv)


class ChangeCheckCliTests(CalcProject):
    def test_nonpositive_timeout_is_refused_before_any_check_runs(self):
        # A zero or negative budget cannot run a suite; accepting it reported an instant
        # "suite timed out" with exit 0 instead of naming the invalid input.
        for value in ("0", "-5"):
            with self.subTest(timeout=value):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
                    change_check.parser().parse_args(["--timeout", value])
                self.assertEqual(2, raised.exception.code)
                self.assertIn("--timeout", err.getvalue())
        self.assertEqual(30, change_check.parser().parse_args(["--timeout", "30"]).timeout)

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
        code, out, _ = self.run_cli("--no-review", "--json")
        report = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["tests.test_calc.M.test_mul"], report["proven_by"])
        self.assertEqual(
            (0, [], [], False),
            (report["defects"], report["regressions"], report["failing_changed_tests"], report["untested"]),
        )
        self.assertEqual("no_defects_tests_only", report["outcome"])  # tests show it, but no model reviewed it (#4409)
        self.assertFalse(report["review_ran"])
        self.assertEqual(discount.gap_verdict(discount.SKIPPED_GAP), discount.last_line(report))

    def test_verify_excludes_autocode_in_main_repo_and_linked_worktree(self):
        # #4410: verify must add /.autocode/ to local info/exclude (including linked worktrees) so
        # git status stays clean and doctor does not tell the user to commit verify's own evidence.
        self.edit("calc.py", "return a - b", "return b - a")
        code, _, _ = self.run_cli("--no-review", "--json")
        self.assertEqual(1, code)
        porcelain = subprocess.run(
            ["git", "-C", str(self.root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        self.assertEqual([" M calc.py"], porcelain)
        # Linked worktree: strip /.autocode/ first to prove linked worktree writes common info/exclude.
        exclude_path = Path(
            subprocess.run(
                ["git", "-C", str(self.root), "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
        exclude_path.write_text("", encoding="utf-8")
        git(self.root, "checkout", "--", "calc.py")
        wt = self.root.parent / "linked-wt"
        git(self.root, "worktree", "add", "-q", "-b", "wt-verify", str(wt), "HEAD")
        (wt / "calc.py").write_text(CALC.replace("return a - b", "return b - a"), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            wt_code = change_check.cli(["--workspace", str(wt), "--no-review", "--json"])
        self.assertEqual(1, wt_code, err.getvalue())
        wt_porcelain = subprocess.run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        self.assertEqual([" M calc.py"], wt_porcelain)
        self.assertIn("/.autocode/", exclude_path.read_text(encoding="utf-8").splitlines())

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

        # Symlinked workspace spelling (such as /var -> /private/var on macOS) is preserved (#4518).
        alias_holder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        alias = alias_holder / "linked-project"
        alias.symlink_to(self.root)
        self.assertEqual(alias, change_check._toplevel(alias / "tests"))

    def test_without_a_test_command_nothing_is_claimed(self):
        for path in ("tests/test_calc.py", "tests/__init__.py"):
            git(self.root, "rm", "-q", path)
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "no tests")
        self.edit("calc.py", "return a - b", "return b - a")
        code, out, _ = self.run_cli("--no-review")
        self.assertEqual(0, code)
        self.assertIn("Not established: No project test command was found", out)
        self.assertTrue(
            out.splitlines()[-1].startswith(
                f"Not checked: {discount.NO_TEST_GAP}; {discount.SKIPPED_GAP}; No project test command was found"
            )
        )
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

    def _scripted_reviewer(self):
        launches = []
        chosen = {"provider": "codex", "label": "Codex", "model": "gpt-test", "independent": True}
        approve = {
            "report": {"verdict": "approve", "summary": "ok", "findings": []},
            "exit_code": 0,
            "timed_out": False,
        }

        def execute(**launch):
            launches.append(launch)
            return approve

        def reviewer(workspace, base, tests, evidence, **kwargs):
            return change_review.review(
                workspace, base, tests, evidence, choose_reviewer=lambda *_: chosen, execute=execute, **kwargs
            )

        return launches, reviewer

    def test_ac9_a_directory_reviews_the_changed_files_under_it(self):
        self.edit("calc.py", "return a - b", "return b - a")
        (self.root / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.root / "tools").mkdir()
        (self.root / "tools" / "a.py").write_text("A = 1\n", encoding="utf-8")
        (self.root / "tools" / "b.py").write_text("B = 2\n", encoding="utf-8")
        launches, reviewer = self._scripted_reviewer()
        report = change_check.check(self.root, files=["tools/"], goal="Add A", reviewer=reviewer)
        [launch] = launches
        self.assertIn("+A = 1", launch["prompt"])
        self.assertIn("+B = 2", launch["prompt"])
        self.assertNotIn("+VALUE = 1", launch["prompt"])
        self.assertNotIn("+    return b - a", launch["prompt"])
        self.assertEqual(["tools/a.py", "tools/b.py"], report["review"]["files"])
        self.assertEqual("Add A", report["review"]["goal"])

    def test_ac10_an_untouched_files_path_is_refused_before_any_test_runs(self):
        self.edit("calc.py", "return a - b", "return b - a")
        with mock.patch.object(change_check, "_replay", side_effect=AssertionError("replay called")) as replay:
            code, _, err = self.run_cli("--no-review", "--files", "docs/x.md")
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --files docs/x.md: the change does not touch it\n", err)

            code, _, err = self.run_cli("--files", "docs/x.md")
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --files docs/x.md: the change does not touch it\n", err)

            code, _, err = self.run_cli("--no-review", "--files", "calc.py", "docs/x.md")
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --files docs/x.md: the change does not touch it\n", err)

            code, _, err = self.run_cli("--no-review", "--files", "calc")
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --files calc: the change does not touch it\n", err)

            code, _, err = self.run_cli("--no-review", "--files", "tests/")
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --files tests/: the change does not touch it\n", err)

            code, out, _ = self.run_cli("--json", "--no-review", "--files", "docs/x.md")
            self.assertEqual(2, code)
            self.assertEqual({"error": "--files docs/x.md: the change does not touch it"}, json.loads(out))
            replay.assert_not_called()

    def test_ac11_files_leaves_the_whole_suite_running(self):
        self.edit("calc.py", "return a - b", "return b - a")
        (self.root / "notes.py").write_text("NOTE = 1\n", encoding="utf-8")
        code, out, _ = self.run_cli("--no-review", "--json", "--files", "notes.py")
        self.assertEqual(1, code)
        self.assertEqual(["tests.test_calc.T.test_sub"], json.loads(out)["regressions"])

    def test_ac14_reviewer_line_names_the_reviewed_files(self):
        report = {
            "base": "0123456789abcdef",
            "changed_files": ["a.py", "b.py", "c.py"],
            "test_command": None,
            "test_command_source": None,
            "regressions": [],
            "failing_changed_tests": [],
            "lost_tests": [],
            "other_failures": [],
            "proven_by": [],
            "untested": False,
            "already_failing": [],
            "unverified": [],
            "defects": 0,
            "evidence": "/tmp/e",
            "review": {
                "reviewer": "Codex",
                "model": "gpt-6.2-sol",
                "independent": True,
                "files": ["a.py", "b.py"],
                "goal": "g",
                "verdict": "approve",
                "summary": "",
                "blocking": 0,
                "unverified": [],
                "findings": [],
            },
        }
        self.assertIn("Reviewed by Codex (gpt-6.2-sol) on a.py, b.py.", change_check.render(report).splitlines())

    def test_ac15_test_cmd_sets_the_test_command(self):
        self.edit("calc.py", "return a - b", "return b - a")
        cmd = "python3 -m unittest discover -s tests -t ."
        code, out, _ = self.run_cli("--no-review", "--json", "--test-cmd", cmd)
        report = json.loads(out)
        self.assertEqual(1, code)
        self.assertEqual((cmd, "--test-command"), (report["test_command"], report["test_command_source"]))

    def test_ac23_the_verify_command_line_hands_files_and_goal_to_the_review(self):
        self.edit("calc.py", "return a - b", "return b - a")
        (self.root / "a.py").write_text("A = 1\n", encoding="utf-8")
        (self.root / "b.py").write_text("B = 2\n", encoding="utf-8")
        launches, reviewer = self._scripted_reviewer()
        real_check = change_check.check

        def wrapped_check(*args, **kwargs):
            return real_check(*args, reviewer=reviewer, **kwargs)

        with mock.patch.object(change_check, "check", wrapped_check):
            code, out, _ = self.run_cli("--json", "--files", "a.py", "b.py", "--goal", "Keep totals exact")
        self.assertEqual(1, code)
        report = json.loads(out)
        self.assertEqual(["tests.test_calc.T.test_sub"], report["regressions"])
        self.assertEqual(["a.py", "b.py"], report["review"]["files"])
        self.assertEqual("Keep totals exact", report["review"]["goal"])
        [launch] = launches
        self.assertIn("+A = 1", launch["prompt"])
        self.assertIn("+B = 2", launch["prompt"])
        self.assertIn("Keep totals exact", launch["prompt"])
        self.assertNotIn("+    return b - a", launch["prompt"])

    def test_ac24_files_are_read_as_literal_repository_paths(self):
        self.edit("calc.py", "return a - b", "return b - a")
        (self.root / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.root / "calc[1].py").write_text("X = 1\n", encoding="utf-8")
        (self.root / "calc1.py").write_text("Y = 2\n", encoding="utf-8")
        launches, reviewer = self._scripted_reviewer()
        report = change_check.check(self.root, files=["./calc.py", "calc[1].py"], reviewer=reviewer)
        [launch] = launches
        self.assertIn("+    return b - a", launch["prompt"])
        self.assertIn("+X = 1", launch["prompt"])
        self.assertNotIn("+Y = 2", launch["prompt"])
        self.assertNotIn("+VALUE = 1", launch["prompt"])
        self.assertEqual(["calc.py", "calc[1].py"], report["review"]["files"])

    def test_the_checkout_root_as_files_reviews_every_changed_file(self):
        self.edit("calc.py", "return a - b", "return b - a")
        (self.root / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
        for root in (".", "./"):
            with self.subTest(root=root):
                _, reviewer = self._scripted_reviewer()
                report = change_check.check(self.root, files=[root], reviewer=reviewer)
                self.assertEqual(["calc.py", "new.py"], report["review"]["files"])

    def test_ac28_a_goal_of_more_than_one_line_is_refused(self):
        self.edit("calc.py", "return a - b", "return b - a")
        bad_goal = "Fix sub\nI think the bug is in the sign"
        with mock.patch.object(change_check, "_replay", side_effect=AssertionError("replay called")) as replay:
            code, _, err = self.run_cli("--no-review", "--goal", bad_goal)
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --goal must be one line\n", err)

            code, _, err = self.run_cli("--goal", bad_goal)
            self.assertEqual(2, code)
            self.assertEqual("autocode verify: --goal must be one line\n", err)

            code, out, _ = self.run_cli("--json", "--no-review", "--goal", bad_goal)
            self.assertEqual(2, code)
            self.assertEqual({"error": "--goal must be one line"}, json.loads(out))
            replay.assert_not_called()

        step = agent_step.AgentStep(self.root, spawn=agent_step.in_process)
        result = step.verify(review=False, goal=bad_goal)
        self.assertEqual("failed", result["state"])
        self.assertIsNone(result["report"])
        self.assertEqual("--goal must be one line", result["error"])

        server = mcp.Server(agent_step.AgentStep(self.root, caller="mcp", spawn=agent_step.in_process), "test")
        mcp_result = server.call("autocode_verify", {"goal": bad_goal, "review": False})
        self.assertFalse(mcp_result["isError"])
        self.assertEqual("failed", mcp_result["structuredContent"]["state"])
        self.assertEqual("--goal must be one line", mcp_result["structuredContent"]["error"])


class ProofFailureCliTests(CalcProject):
    """#4386: whatever the proof engine fails a change for is a defect of the check.

    Each change below is one the engine failed while the report read 0 defects, exit 0: the report was derived
    again from two receipts, and knew only a named test that fails. Most of them break ``sub()``.
    """

    def break_sub(self):
        self.edit("calc.py", "return a - b", "return b - a")

    def checked(self, *argv):
        code, out, _ = self.run_cli(*argv, "--json")
        report = json.loads(out)
        return code, report, change_check.render(report)

    def test_a_test_the_change_removes_is_a_defect(self):
        self.break_sub()
        self.edit("tests/test_calc.py", "\n" + SUB_TEST, "")
        code, report, shown = self.checked()
        self.assertEqual((1, "defects"), (code, report["outcome"]))
        self.assertEqual(([], [SUB]), (report["regressions"], report["lost_tests"]))
        self.assertEqual(["Existing tests were removed: tests/test_calc.py::test_sub"], report["other_failures"])
        self.assertEqual(2, report["defects"])
        self.assertIn(f"No longer passing (removed, renamed, skipped or not run): {SUB}", shown)
        self.assertIn("Fails the test check: Existing tests were removed", shown)
        self.assertNotIn("No defects found", shown)

    def test_a_test_the_change_skips_is_a_defect(self):
        self.break_sub()
        self.edit("tests/test_calc.py", SUB_TEST, '    @unittest.skip("later")\n' + SUB_TEST)
        code, report, _ = self.checked()
        self.assertEqual((1, 1), (code, report["defects"]))
        self.assertEqual(([SUB], []), (report["lost_tests"], report["other_failures"]))

    def test_a_test_the_change_renames_is_a_defect_beside_the_test_that_shows_the_change(self):
        self.break_sub()
        self.edit("tests/test_calc.py", "def test_sub(self):", "def test_minus(self):")
        self.edit("tests/test_calc.py", "sub(5, 3), 2)", "sub(5, 3), -2)")
        code, report, _ = self.checked()
        self.assertEqual((1, 2), (code, report["defects"]))
        self.assertEqual([SUB], report["lost_tests"])
        self.assertEqual((["tests.test_calc.T.test_minus"], False), (report["proven_by"], report["untested"]))

    def test_a_deleted_test_file_is_a_defect(self):
        (self.root / "tests" / "test_other.py").write_text(
            "import unittest\n\nfrom calc import add\n\n\nclass O(unittest.TestCase):\n"
            "    def test_add_again(self):\n        self.assertEqual(add(1, 1), 2)\n",
            encoding="utf-8",
        )
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "another test file")
        self.break_sub()
        (self.root / "tests" / "test_calc.py").unlink()
        code, report, _ = self.checked()
        self.assertEqual((1, 4), (code, report["defects"]))
        self.assertEqual([ADD, SUB], report["lost_tests"])
        self.assertEqual(
            [
                "Existing test files were deleted: tests/test_calc.py",
                "Existing tests were removed: tests/test_calc.py::test_add, tests/test_calc.py::test_sub",
            ],
            report["other_failures"],
        )

    def test_deleting_the_only_test_file_is_a_defect_though_no_test_is_left_to_name(self):
        self.break_sub()
        (self.root / "tests" / "test_calc.py").unlink()
        code, report, _ = self.checked()
        self.assertEqual((1, []), (code, report["lost_tests"]))
        self.assertEqual(
            [
                "Existing test files were deleted: tests/test_calc.py",
                "Existing tests were removed: tests/test_calc.py::test_add, tests/test_calc.py::test_sub",
            ],
            report["other_failures"][:2],
        )
        # Python 3.12 and later exit 5 when a suite runs no test, which the engine fails too: one more reason.
        self.assertEqual(len(report["other_failures"]), report["defects"])
        self.assertIn(report["defects"], (2, 3))

    def test_a_change_that_stops_the_tests_from_loading_is_a_defect(self):
        for name, old, new in (
            ("a name the tests import is gone", "def sub(", "def subtract("),
            ("a syntax error", CALC, CALC + "\n\ndef mul(a, b:\n    return a * b\n"),
        ):
            with self.subTest(name):
                (self.root / "calc.py").write_text(CALC, encoding="utf-8")
                self.edit("calc.py", old, new)
                code, report, shown = self.checked()
                self.assertEqual((1, 3), (code, report["defects"]))
                self.assertEqual(["unittest.loader._FailedTest.tests.test_calc"], report["regressions"])
                self.assertEqual(([ADD, SUB], []), (report["lost_tests"], report["other_failures"]))
                self.assertIn("Broken by the change: unittest.loader._FailedTest.tests.test_calc", shown)

    def test_a_suite_that_exits_nonzero_with_every_test_passing_is_a_defect(self):
        (self.root / "flag").write_text("x\n", encoding="utf-8")
        code, report, shown = self.checked("--test-command", "python3 -m unittest discover -v && test ! -e flag")
        said = "The project suite exited 1 on the candidate with no failing test reported, and it passes on base"
        self.assertEqual((1, 1), (code, report["defects"]))
        self.assertEqual(([], [], [said]), (report["regressions"], report["lost_tests"], report["other_failures"]))
        self.assertIn("Fails the test check: " + said, shown)

    def script_project(self):
        (self.root / "check.sh").write_text("".join(CHECKS), encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "script")

    def test_a_test_script_the_change_narrows_is_a_defect(self):
        # The script names no test and still exits 0: the change dropped the check that would fail. The
        # engine runs the original script over the new code, unless it takes the proof as already failed,
        # which a change no test shows used to count as.
        self.script_project()
        self.break_sub()
        (self.root / "check.sh").write_text(CHECKS[0], encoding="utf-8")
        code, report, _ = self.checked("--test-command", "sh check.sh")
        self.assertEqual((1, 1, True), (code, report["defects"], report["untested"]))
        self.assertIn("The base suite definition fails against the candidate code", report["other_failures"][0])

    def test_a_failing_suite_that_names_no_test_is_one_defect_not_two(self):
        self.script_project()
        self.break_sub()
        code, report, shown = self.checked("--test-command", "sh check.sh")
        self.assertEqual((1, 1, []), (code, report["defects"], report["other_failures"]))
        self.assertIn("runner names no tests", report["regressions"][0])
        self.assertNotIn("Fails the test check", shown)

    def test_a_change_no_test_shows_stays_a_note_when_nothing_breaks(self):
        self.edit("calc.py", "return a + b", "return b + a")
        code, report, shown = self.checked()
        self.assertEqual((0, 0, True), (code, report["defects"], report["untested"]))
        self.assertEqual(([], [], []), (report["regressions"], report["lost_tests"], report["other_failures"]))
        self.assertIn("No test shows what the change does", shown)

    def test_an_added_test_that_also_passes_without_the_change_shows_nothing_and_is_a_note(self):
        self.edit("calc.py", "return a + b", "return b + a")
        zero = "\n\nclass Z(unittest.TestCase):\n    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"
        self.edit("tests/test_calc.py", TESTS, TESTS + zero)
        code, report, shown = self.checked()
        self.assertEqual((0, 0, True), (code, report["defects"], report["untested"]))
        self.assertEqual(([], []), (report["other_failures"], report["proven_by"]))
        self.assertIn("No test shows what the change does", shown)

    def test_an_edited_test_helper_that_defines_no_test_is_not_a_defect(self):
        (self.root / "tests" / "helpers.py").write_text("FIVE = 5\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "helper")
        (self.root / "tests" / "helpers.py").write_text("FIVE = 5\nSIX = 6\n", encoding="utf-8")
        self.edit("calc.py", "return a + b", "return b + a")
        code, report, _ = self.checked()
        self.assertEqual((0, 0, True), (code, report["defects"], report["untested"]))
        self.assertEqual([], report["other_failures"])

    def test_a_check_added_to_a_test_script_that_passes_without_the_change_is_a_note(self):
        # No runner names a test and no targeted run exists, so the whole script decides: with the new check
        # it also passes on the original code. That shows nothing of the change, and it is not a defect.
        for path in ("tests/test_calc.py", "tests/__init__.py"):
            git(self.root, "rm", "-q", path)
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests" / "check.sh").write_text(CHECKS[0], encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a script for a suite")
        self.edit("calc.py", "return a + b", "return b + a")
        (self.root / "tests" / "check.sh").write_text("".join(CHECKS), encoding="utf-8")
        code, report, _ = self.checked("--test-command", "sh tests/check.sh")
        self.assertEqual((0, 0, True), (code, report["defects"], report["untested"]))
        self.assertEqual([], report["other_failures"])

    def test_a_change_beside_a_test_that_already_failed_is_not_blamed_for_it(self):
        # The base's own failing test would show a repair. This change repairs nothing, which is a note.
        self.break_sub()
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "sub is broken")
        self.edit("calc.py", "return a + b", "return b + a")
        code, report, _ = self.checked()
        self.assertEqual((0, 0, True), (code, report["defects"], report["untested"]))
        self.assertEqual(([SUB], []), (report["already_failing"], report["other_failures"]))

    def test_the_scratch_copies_get_the_projects_installed_dependencies(self):
        # The suite's runner lives in an ignored dependency directory, as a Node project's does in node_modules.
        # Git gives a scratch copy none of it: the runner could not start on either side, and the break below
        # read as nothing established. On a Vitest project the changed tests' run then failed with no result.
        runner = self.root / "node_modules" / ".bin"
        runner.mkdir(parents=True)
        (runner / "check").write_text("".join(CHECKS), encoding="utf-8")
        (self.root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        git(self.root, "add", ".gitignore")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "ignore dependencies")
        self.break_sub()
        code, report, _ = self.checked("--test-command", "sh node_modules/.bin/check")
        self.assertEqual((1, 1), (code, report["defects"]))
        self.assertIn("runner names no tests", report["regressions"][0])

    def test_the_changes_own_ignored_build_output_never_reaches_the_copy_of_the_original_code(self):
        # calc.py reads a table a build step writes and Git ignores, and the change rebuilt it wrongly. Copied
        # into the copy of the original code with the dependencies, it made that code fail the same test: the
        # break read as already failing, with nothing left unestablished. Nothing records what the original
        # table was, so neither copy gets one, and the check says what it could not establish.
        (self.root / ".gitignore").write_text("_table.py\n", encoding="utf-8")
        (self.root / "_table.py").write_text("K = 0\n", encoding="utf-8")
        self.edit("calc.py", CALC, "from _table import K\n\n\n" + CALC.replace("return a + b", "return a + b + K"))
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a generated table")
        (self.root / "_table.py").write_text("K = 1\n", encoding="utf-8")
        self.edit("calc.py", "return a - b", "return a - b  # rebuilt the table")
        code, report, _ = self.checked()
        self.assertNotIn(ADD, report["already_failing"])
        self.assertTrue(report["unverified"], report)
        self.assertEqual("not_checked", report["outcome"])

    def test_dependencies_the_engine_will_not_copy_leave_the_replay_as_it_was_and_say_so(self):
        # A vendor directory that is a symlink is one the engine refuses to copy from. The replay then runs
        # without the checkout's dependencies, as it did before it took any, and still finds the break.
        elsewhere = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "vendor").symlink_to(elsewhere, target_is_directory=True)
        (self.root / ".gitignore").write_text("vendor\n", encoding="utf-8")
        git(self.root, "add", ".gitignore")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "ignore vendor")
        self.break_sub()
        code, report, _ = self.checked()
        self.assertEqual((1, [SUB]), (code, report["regressions"]))
        [note] = [reason for reason in report["unverified"] if "dependencies" in reason]
        self.assertIn("symlinked root", note)

    def test_a_new_test_that_fails_is_counted_once(self):
        self.edit("calc.py", CALC, CALC + "\n\ndef mul(a, b):\n    return a + b\n")
        self.edit("tests/test_calc.py", TESTS, TESTS + MUL_TEST)
        code, report, _ = self.checked()
        self.assertEqual((1, 1), (code, report["defects"]))
        self.assertEqual(["tests.test_calc.M.test_mul"], report["failing_changed_tests"])
        self.assertEqual(([], [], []), (report["regressions"], report["lost_tests"], report["other_failures"]))

    def test_4516_unloadable_changed_tests_from_ignored_generated_code_are_unverified_and_name_omitted_files(self):
        # First confirm an unrelated ignored generated file does not pollute unverified when tests pass.
        (self.root / ".gitignore").write_text("_unused.py\n_version.py\n", encoding="utf-8")
        git(self.root, "add", ".gitignore")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "ignore generated")
        (self.root / "_unused.py").write_text('UNUSED = "1"\n', encoding="utf-8")
        self.edit("calc.py", CALC, CALC + "\n\ndef mul(a, b):\n    return a * b\n")
        self.edit("tests/test_calc.py", TESTS, TESTS + MUL_TEST)
        code, report, _ = self.checked("--no-review")
        self.assertEqual((0, 0, []), (code, report["defects"], report["unverified"]))
        self.assertEqual("no_defects_tests_only", report["outcome"])

        # Now set up a repository whose tracked code imports gitignored _version.py (#4516).
        git(self.root, "checkout", "--", "calc.py", "tests/test_calc.py")
        (self.root / "_unused.py").unlink()
        self.edit("calc.py", CALC, "from _version import VERSION\n\n\n" + CALC.replace("return a + b", "return a - b"))
        git(self.root, "add", "calc.py")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "import _version")
        (self.root / "_version.py").write_text('VERSION = "1.0"\n', encoding="utf-8")
        self.edit("calc.py", "return a - b", "return a + b")

        # 1. Edited test file under both unittest and pytest: 0 defects, omitted _version.py reported.
        self.edit(
            "tests/test_calc.py",
            TESTS,
            TESTS + "\n    def test_sum(self):\n        self.assertEqual(add(2, 3), 5)\n",
        )
        commands = [(None,), ("--test-command", f"{sys.executable} -m pytest -q")]
        for extra in commands:
            args = [arg for arg in extra if arg is not None]
            with self.subTest(case="edited", args=args):
                code, report, shown = self.checked("--no-review", *args)
                self.assertEqual((0, 0, "not_checked"), (code, report["defects"], report["outcome"]))
                self.assertEqual(
                    ([], [], []), (report["failing_changed_tests"], report["regressions"], report["already_failing"])
                )
                self.assertTrue(
                    any(
                        "_version.py" in item and "left out of the scratch copies" in item
                        for item in report["unverified"]
                    ),
                    report["unverified"],
                )
                self.assertIn("_version.py", shown)

        # 2. Added test file importing calc under both unittest and pytest: 0 defects, omitted _version.py reported.
        git(self.root, "checkout", "--", "tests/test_calc.py")
        (self.root / "tests" / "test_new.py").write_text(
            "import unittest\nimport calc\n\nclass N(unittest.TestCase):\n"
            "    def test_sum(self):\n        self.assertEqual(calc.add(2, 3), 5)\n",
            encoding="utf-8",
        )
        for extra in commands:
            args = [arg for arg in extra if arg is not None]
            with self.subTest(case="added", args=args):
                code, report, _ = self.checked("--no-review", *args)
                self.assertEqual((0, 0, "not_checked"), (code, report["defects"], report["outcome"]))
                self.assertEqual(([], []), (report["failing_changed_tests"], report["regressions"]))
                self.assertTrue(any("_version.py" in item for item in report["unverified"]), report["unverified"])

        # 3. Guard: a new test file with its own SyntaxError still fails as a defect.
        (self.root / "tests" / "test_new.py").write_text("def broken(:\n", encoding="utf-8")
        code, report, _ = self.checked("--no-review")
        self.assertEqual((1, "defects"), (code, report["outcome"]))
        self.assertGreaterEqual(report["defects"], 1)


@unittest.skipUnless(shutil.which("go"), "Go is required to replay a Go suite")
class FirstGoModuleCliTests(unittest.TestCase):
    """#4511: a change that adds a repository's first Go module is shown by the module's own tests.

    The original code has no Go project, so the suite cannot run there. The proof engine accepts that for scratch
    copies it can inspect, and refused it while this check told it that the record of its inputs was lost: every
    such change read as untested, with nothing checked when no model reviewed it.
    """

    def project(self, package, code=GO_CODE):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        root.mkdir()
        (root / "README.md").write_text("# Retention\n", encoding="utf-8")
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        (root / "go.mod").write_text(GO_MOD, encoding="utf-8")
        (root / package).mkdir(exist_ok=True)
        (root / package / "retention.go").write_text(code, encoding="utf-8")
        (root / package / "retention_test.go").write_text(GO_TEST, encoding="utf-8")
        return root

    def test_the_modules_own_tests_show_the_change_wherever_its_package_is(self):
        named = {".": "retention", "policy": "retention/policy"}
        for package, path in named.items():
            with self.subTest(package=package):
                code, out, _ = run_cli(self.project(package), "--no-review", "--json")
                report = json.loads(out)
                self.assertEqual((0, [f"{path}::TestGermanDomainsAreKeptSevenDays"]), (code, report["proven_by"]))
                self.assertEqual((False, []), (report["untested"], report["unverified"]))
                self.assertEqual("no_defects_tests_only", report["outcome"])

    def test_a_first_module_whose_own_test_fails_is_still_a_defect(self):
        broken = GO_CODE.replace("return 7", "return 30")
        code, out, _ = run_cli(self.project(".", broken), "--no-review", "--json")
        report = json.loads(out)
        self.assertEqual((1, "defects"), (code, report["outcome"]))
        self.assertEqual(["retention::TestGermanDomainsAreKeptSevenDays"], report["failing_changed_tests"])
        self.assertEqual([], report["proven_by"])
        self.assertEqual([], report["already_failing"])

    def test_4514_first_go_module_is_shown_with_other_deps_exec_files_tracked_vendor_and_subfolder(self):
        # 1. Ignored node_modules and .venv in the checkout (#4514).
        for dep_dir in ("node_modules", ".venv"):
            with self.subTest(dep_dir=dep_dir):
                root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
                root.mkdir()
                (root / "README.md").write_text("# Retention\n", encoding="utf-8")
                (root / ".gitignore").write_text(f"{dep_dir}/\n", encoding="utf-8")
                git(root, "init", "-q")
                git(root, "add", "-A")
                git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
                (root / dep_dir / "pkg").mkdir(parents=True)
                (root / dep_dir / "pkg" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
                (root / "go.mod").write_text(GO_MOD, encoding="utf-8")
                (root / "retention.go").write_text(GO_CODE, encoding="utf-8")
                (root / "retention_test.go").write_text(GO_TEST, encoding="utf-8")
                code, out, _ = run_cli(root, "--no-review", "--json")
                report = json.loads(out)
                self.assertEqual((0, ["retention::TestGermanDomainsAreKeptSevenDays"]), (code, report["proven_by"]))
                self.assertEqual((False, [], []), (report["untested"], report["unverified"], report["already_failing"]))
                self.assertEqual("no_defects_tests_only", report["outcome"])

        # 2. Tracked executable file (mode 100755) and tracked static/vendor/app.css on base (#4514 comment).
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project-exec-vendor"
        root.mkdir()
        (root / "README.md").write_text("# Retention\n", encoding="utf-8")
        release = root / "release.sh"
        release.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        release.chmod(0o755)
        (root / "static" / "vendor").mkdir(parents=True)
        (root / "static" / "vendor" / "app.css").write_text("body {}\n", encoding="utf-8")
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        (root / "go.mod").write_text(GO_MOD, encoding="utf-8")
        (root / "retention.go").write_text(GO_CODE, encoding="utf-8")
        (root / "retention_test.go").write_text(GO_TEST, encoding="utf-8")
        code, out, _ = run_cli(root, "--no-review", "--json")
        report = json.loads(out)
        self.assertEqual((0, ["retention::TestGermanDomainsAreKeptSevenDays"]), (code, report["proven_by"]))
        self.assertEqual((False, [], []), (report["untested"], report["unverified"], report["already_failing"]))
        self.assertEqual("no_defects_tests_only", report["outcome"])

        # 3. Module below the root (svc/go.mod), whether svc/ existed on base or is added by the change.
        for precreate_dir in (False, True):
            with self.subTest(precreate_dir=precreate_dir):
                sub_root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project-sub"
                sub_root.mkdir()
                (sub_root / "README.md").write_text("# Retention\n", encoding="utf-8")
                if precreate_dir:
                    (sub_root / "svc").mkdir()
                    (sub_root / "svc" / "README.md").write_text("# Service\n", encoding="utf-8")
                git(sub_root, "init", "-q")
                git(sub_root, "add", "-A")
                git(sub_root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
                (sub_root / "svc").mkdir(exist_ok=True)
                (sub_root / "svc" / "go.mod").write_text(GO_MOD, encoding="utf-8")
                (sub_root / "svc" / "retention.go").write_text(GO_CODE, encoding="utf-8")
                (sub_root / "svc" / "retention_test.go").write_text(GO_TEST, encoding="utf-8")
                code, out, _ = run_cli(sub_root, "--no-review", "--json")
                report = json.loads(out)
                self.assertEqual((0, ["retention::TestGermanDomainsAreKeptSevenDays"]), (code, report["proven_by"]))
                self.assertEqual("cd svc && go test ./...", report["test_command"])
                self.assertEqual((False, [], []), (report["untested"], report["unverified"], report["already_failing"]))
                self.assertEqual("no_defects_tests_only", report["outcome"])

    def test_4519_first_go_module_credits_only_tests_that_run_changed_lines_and_omits_build_failed(self):
        nothing_test = (
            'package retention\n\nimport "testing"\n\n'
            'func TestNothing(t *testing.T) {\n\tif 1+1 != 2 {\n\t\tt.Fatal("math")\n\t}\n}\n'
        )
        # 1. Only TestNothing (at root and in svc/): untested is True, proven_by and already_failing are [].
        for subdir in ("", "svc"):
            with self.subTest(subdir=subdir or "."):
                root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project-nothing"
                root.mkdir()
                (root / "README.md").write_text("# Retention\n", encoding="utf-8")
                git(root, "init", "-q")
                git(root, "add", "-A")
                git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
                mod_dir = root / subdir if subdir else root
                mod_dir.mkdir(exist_ok=True)
                (mod_dir / "go.mod").write_text(GO_MOD, encoding="utf-8")
                (mod_dir / "retention.go").write_text(GO_CODE, encoding="utf-8")
                (mod_dir / "retention_test.go").write_text(nothing_test, encoding="utf-8")
                code, out, _ = run_cli(root, "--no-review", "--json")
                report = json.loads(out)
                self.assertEqual((0, 0, "not_checked"), (code, report["defects"], report["outcome"]))
                self.assertEqual(
                    ([], [], True, []),
                    (report["proven_by"], report["already_failing"], report["untested"], report["unverified"]),
                )

        # 2. Both TestGermanDomainsAreKeptSevenDays and TestNothing: only the test that executes changed lines is credited.
        both_tests = GO_TEST + '\nfunc TestNothing(t *testing.T) {\n\tif 1+1 != 2 {\n\t\tt.Fatal("math")\n\t}\n}\n'
        root = self.project(".")
        (root / "retention_test.go").write_text(both_tests, encoding="utf-8")
        code, out, _ = run_cli(root, "--no-review", "--json")
        report = json.loads(out)
        self.assertEqual((0, ["retention::TestGermanDomainsAreKeptSevenDays"]), (code, report["proven_by"]))
        self.assertEqual(
            ([], False, "no_defects_tests_only"), (report["already_failing"], report["untested"], report["outcome"])
        )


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

    def test_every_failure_of_the_engine_is_a_defect_whether_or_not_it_names_tests(self):
        lost = "Tests that pass on base did not pass on the candidate (skipped, …): a, b"
        narrowed = "The base suite definition fails against the candidate code"
        result = {
            "verdict": "FAIL",
            "failures": [lost, narrowed],
            "named_failures": [{"kind": "lost", "reason": lost, "tests": ["a", "b"]}],
        }
        report = change_check.summarize(None, result)
        self.assertEqual(
            (["a", "b"], [narrowed], 3), (report["lost_tests"], report["other_failures"], report["defects"])
        )

    def test_a_test_that_could_not_be_collected_with_the_change_is_listed_once(self):
        # It passed on the base and is a collection error now: broken by the change, and for the engine, which
        # reads only the failed tests as failing, a test that did not pass. One defect, not two.
        base = {"receipt": {"exit_code": 0, "results": {"passed": ["a", "b"], "failed": []}}}
        candidate = {"exit_code": 1, "results": {"passed": ["b"], "failed": [], "collection_errors": ["a"]}}
        said = "Tests that pass on base did not pass on the candidate (skipped, …): a"
        result = {
            "checks": {"suite_on_candidate": candidate},
            "verdict": "FAIL",
            "failures": [said],
            "named_failures": [{"kind": "lost", "reason": said, "tests": ["a"]}],
        }
        report = change_check.summarize(base, result)
        self.assertEqual(
            (["a"], [], [], 1), tuple(report[key] for key in ("regressions", "lost_tests", "other_failures", "defects"))
        )

    def test_a_failing_suite_that_names_no_test_is_the_one_regression_the_exit_codes_show(self):
        base = {"receipt": {"exit_code": 0, "results": None}}
        said = "The project suite passes on base but fails on the candidate"
        result = {
            "checks": {"suite_on_candidate": {"exit_code": 1, "results": None}},
            "verdict": "FAIL",
            "failures": [said],
            "named_failures": [{"kind": "suite_failed", "reason": said, "tests": []}],
        }
        report = change_check.summarize(base, result)
        self.assertEqual((1, [], 1), (len(report["regressions"]), report["other_failures"], report["defects"]))

    def changed_run(self, **receipt):
        said = "The regression tests fail on the candidate (no test results were reported)"
        result = {
            "checks": {"regression_on_candidate": {"exit_code": 1, "results": None, "timed_out": False} | receipt},
            "verdict": "FAIL",
            "failures": [said],
            "named_failures": [{"kind": "changed_run_failed", "reason": said, "tests": []}],
        }
        return said, change_check.summarize(None, result)

    def test_a_run_of_the_changed_tests_that_could_not_start_establishes_nothing(self):
        # The runner was told to write its results and wrote none: it never started (a missing dependency).
        tail = "npm error npx canceled due to missing packages"
        _, report = self.changed_run(results_expected=True, results_file_written=False, tail=tail)
        self.assertEqual((0, []), (report["defects"], report["other_failures"]))
        [reason] = report["unverified"]
        self.assertIn("The run of the changed tests could not start its test runner (exit 1): " + tail, reason)

    def test_a_run_of_the_changed_tests_that_timed_out_establishes_nothing(self):
        _, report = self.changed_run(timed_out=True, duration_seconds=900)
        self.assertEqual((0, []), (report["defects"], report["other_failures"]))
        self.assertIn("The run of the changed tests timed out after 900 s", report["unverified"][0])

    def test_a_run_that_established_nothing_excuses_only_its_own_failure(self):
        # The suite ran on the base and reports nothing with the change: that the change broke, whatever
        # became of the changed tests' own run.
        base = {"receipt": {"exit_code": 0, "results": {"passed": ["a"], "failed": []}}}
        timed_out = "The regression tests timed out on the candidate"
        suite = "The project suite passes on base but fails on the candidate"
        result = {
            "checks": {
                "regression_on_candidate": {"exit_code": None, "results": None, "timed_out": True},
                "suite_on_candidate": {"exit_code": 1, "results": None},
            },
            "verdict": "FAIL",
            "failures": [timed_out, suite],
            "named_failures": [
                {"kind": "changed_run_failed", "reason": timed_out, "tests": []},
                {"kind": "suite_failed", "reason": suite, "tests": []},
            ],
        }
        report = change_check.summarize(base, result)
        self.assertEqual((1, [suite]), (report["defects"], report["other_failures"]))

    def test_a_run_of_the_changed_tests_that_ran_and_failed_is_a_defect(self):
        # It started and exited nonzero without naming a test: a runner that names none, or one that crashed.
        said, report = self.changed_run()
        self.assertEqual((1, [said], []), (report["defects"], report["other_failures"], report["unverified"]))

    def test_failures_the_engine_does_not_attribute_are_not_defects(self):
        # It could not tell which source its runner read (#4152): the verdict is UNVERIFIED, and what it had
        # recorded as failures is still in the result. None of it is a defect; the reason is under unverified.
        gone = "Tests that pass on base did not pass on the candidate (skipped, …): a"
        result = {
            "verdict": "UNVERIFIED",
            "failures": [gone, "Existing tests were removed: t.py::a"],
            "named_failures": [{"kind": "lost", "reason": gone, "tests": ["a"]}],
            "unverified": ["Runner source resolution is not established — the runner read outside its copy"],
        }
        report = change_check.summarize(None, result)
        self.assertEqual(([], [], 0), (report["lost_tests"], report["other_failures"], report["defects"]))
        self.assertEqual(result["unverified"], report["unverified"])

    def test_a_new_test_that_fails_is_a_changed_test_and_not_a_regression(self):
        base = {"receipt": {"exit_code": 0, "results": {"passed": ["old"], "failed": []}}}
        failing = {"exit_code": 1, "results": {"passed": ["old"], "failed": ["new"]}}
        suite, changed = "Tests that pass on base fail on the candidate: new", "The regression tests fail: new"
        result = {
            "checks": {"suite_on_candidate": failing, "regression_on_candidate": failing},
            "verdict": "FAIL",
            "failures": [changed, suite],
            "named_failures": [
                {"kind": "changed_failed", "reason": changed, "tests": ["new"]},
                {"kind": "regressed", "reason": suite, "tests": ["new"]},
            ],
        }
        report = change_check.summarize(base, result)
        self.assertEqual(
            ([], ["new"], []), (report["regressions"], report["failing_changed_tests"], report["other_failures"])
        )
        self.assertEqual(1, report["defects"])

    def test_a_named_failure_whose_tests_no_list_holds_is_passed_on_in_the_engines_words(self):
        # The changed test also failed on the base suite, so it is listed as already failing; the engine still
        # failed the change for it, and that is never dropped.
        base = {"receipt": {"exit_code": 1, "results": {"passed": [], "failed": ["flaky"]}}}
        failing = {"exit_code": 1, "results": {"passed": [], "failed": ["flaky"]}}
        said = "The regression tests fail on the candidate: flaky"
        result = {
            "checks": {"suite_on_candidate": failing, "regression_on_candidate": failing},
            "verdict": "FAIL",
            "failures": [said],
            "named_failures": [{"kind": "changed_failed", "reason": said, "tests": ["flaky"]}],
        }
        report = change_check.summarize(base, result)
        self.assertEqual(
            ([], [said], 1), (report["failing_changed_tests"], report["other_failures"], report["defects"])
        )


class DiscountCheckTests(discount.DiscountProject):
    def assert_outcomes(self, report, tests, review, overall):
        self.assertEqual(tests, report["test_outcome"])
        self.assertEqual(review, report["review_outcome"])
        self.assertEqual(overall, report["outcome"])

    def test_missing_requirement_survives_green_tests_and_a_confirmed_blocker_wins(self):
        self.cap()
        self.cap_test()
        gap = "Issue #42 is unavailable. The maximum discount is unknown."
        answer = dict(discount.APPROVE, verdict="requirements_unverified", summary=gap)
        report = self.check(reviewer=discount.scripted_review(answer=answer))
        self.assert_outcomes(report, "shown", "requirements_unverified", "requirements_unverified")
        self.assertIn(gap, report["gaps"])
        self.assertIn("Requirements unverified", change_check.render(report))
        self.assertEqual("none", report["next"]["action"])
        answer["findings"] = [discount.BLOCKING]
        blocked = self.check(reviewer=discount.scripted_review(answer=answer))
        self.assert_outcomes(blocked, "shown", "blocking", "defects")
        self.assertIn(gap, blocked["gaps"])
        answer.update(verdict="request_changes", unverified=[gap], summary="The change introduces a defect.")
        blocked = self.check(reviewer=discount.scripted_review(answer=answer))
        self.assert_outcomes(blocked, "shown", "blocking", "defects")
        self.assertIn(gap, blocked["gaps"])
        answer.update(verdict="approve", findings=[])
        uncertain = self.check(reviewer=discount.scripted_review(answer=answer))
        self.assert_outcomes(uncertain, "shown", "requirements_unverified", "requirements_unverified")
        self.assertIn(gap, uncertain["gaps"])

    def test_ac1_cap_fix_names_change_snapshot_untracked_test_and_reviewer(self):
        self.cap()
        self.cap_test()
        base = self.git("rev-parse", "HEAD")
        tree, _ = self.snapshot()
        report = self.check()
        self.assertEqual([discount.CAP], report["proven_by"])
        self.assertEqual([], report["regressions"])
        self.assertEqual(0, report["defects"])
        change = report["change"]
        self.assertEqual(base, change["base"])
        self.assertEqual(tree, change["snapshot"])
        self.assertNotEqual(self.git("rev-parse", "HEAD^{tree}"), change["snapshot"])
        self.assertEqual(discount.CAP_FILES, change["files"])
        self.assertEqual(Path(report["evidence"]).name, change["check_id"])
        self.assertRegex(change["check_id"], r"^\d{8}T\d{12}Z$")
        self.assert_outcomes(report, "shown", "approved", "no_defects")
        self.assertIs(report["review"]["requested"], True)
        self.assertEqual([], report["gaps"])
        self.assertEqual({"action": "none"}, report["next"])
        lines = change_check.render(report).splitlines()
        self.assertEqual(
            f"Checked the working change {tree[:12]} against {base[:12]}: "
            "cart.py (modified), tests/test_cap.py (added, untracked).",
            lines[0],
        )
        self.assertEqual(f"Evidence: {report['evidence']}", lines[1])
        self.assertIn("Reviewed by Codex (gpt-6.2-sol): approve", lines)
        self.assertEqual(discount.CLEAR_VERDICT, lines[-1])

    def test_ac2_regression_is_named_although_the_reviewer_approves(self):
        self.write("cart.py", discount.CART.replace("/ 100", "/ 10"))
        report = self.check()
        self.assertEqual([discount.TEN], report["regressions"])
        self.assertEqual(1, report["defects"])
        self.assert_outcomes(report, "defects", "approved", "defects")
        self.assertEqual("1 defect(s) found.", discount.last_line(report))

    def test_ac3_a_base_failure_is_already_failing_not_a_defect(self):
        self.write(
            "tests/test_broken.py",
            "import unittest\n\n\nclass BrokenTest(unittest.TestCase):\n"
            "    def test_broken(self):\n        self.assertEqual(1, 2)\n",
        )
        self.commit("unrelated failing test")
        self.cap()
        self.cap_test()
        report = self.check()
        self.assertEqual(["tests.test_broken.BrokenTest.test_broken"], report["already_failing"])
        self.assertEqual([], report["regressions"])
        self.assertEqual(0, report["defects"])
        self.assert_outcomes(report, "shown", "approved", "no_defects")

    def test_ac4_same_vendor_review_without_a_new_test_states_both_gaps(self):
        self.cap()
        report = self.check(reviewer=discount.scripted_review(discount.SAME_VENDOR))
        self.assertEqual(([], 0, []), (report["regressions"], report["defects"], report["unverified"]))
        self.assert_outcomes(report, "not_shown", "approved", "no_defects")
        gaps = [discount.NO_TEST_GAP, discount.SAME_VENDOR_GAP]
        self.assertEqual(gaps, report["gaps"])
        lines = change_check.render(report).splitlines()
        self.assertIn("Reviewed by Claude Code (opus): approve", lines)
        self.assertIn(
            "No independent reviewer was available; the review is by the same vendor "
            "that wrote the change: none signed in.",
            lines,
        )
        self.assertEqual(discount.gap_verdict(*gaps), lines[-1])

    def test_ac5_no_review_records_requested_false_and_states_the_gap(self):
        self.cap()
        report = self.json_check("--no-review", reviewer=mock.Mock(side_effect=AssertionError("review was skipped")))
        self.assertEqual(
            {
                "requested": False,
                "reason": "Tests only was asked for (--no-review)",
                "reviewer": None,
                "findings": [],
                "blocking": 0,
                "unverified": [],
            },
            report["review"],
        )
        self.assertIs(report["review_ran"], False)
        self.assert_outcomes(report, "not_shown", "skipped", "not_checked")
        gaps = [discount.NO_TEST_GAP, discount.SKIPPED_GAP]
        self.assertEqual(gaps, report["gaps"])
        lines = change_check.render(report).splitlines()
        self.assertIn("Review: not run, tests only was asked for.", lines)
        self.assertEqual("Not checked: " + "; ".join(gaps) + ".", lines[-1])

    def test_ac6_tests_only_check_states_the_skipped_review_as_a_gap(self):
        self.cap()
        self.cap_test()
        report = self.json_check("--no-review")
        self.assert_outcomes(report, "shown", "skipped", "no_defects_tests_only")
        self.assertEqual([discount.SKIPPED_GAP], report["gaps"])
        self.assertEqual(discount.gap_verdict(discount.SKIPPED_GAP), discount.last_line(report))

    def test_ac7_unavailable_and_failed_reviews_are_told_apart(self):
        self.cap()
        self.cap_test()
        failed = "Review: Codex (gpt-6.2-sol) ran but gave no usable answer: "
        trials = (
            ("unavailable", {"unavailable": "none signed in"}, None, "Review: no reviewer could run: none signed in"),
            (
                "timeout",
                discount.CODEX,
                {"report": None, "timed_out": True},
                failed + "the review took longer than 900 seconds",
            ),
            (
                "exception",
                discount.CODEX,
                RuntimeError("connection reset"),
                failed + "the review could not run: connection reset",
            ),
            (
                "invalid answer",
                discount.CODEX,
                {"report": {"verdict": "looks fine", "summary": "x", "findings": []}},
                failed + "the review's answer does not fit its format",
            ),
        )
        for name, choice, response, expected_line in trials:
            with self.subTest(name=name):
                if isinstance(response, RuntimeError):
                    execute = mock.Mock(side_effect=response)
                else:
                    execute = mock.Mock(return_value=response)
                report = self.check(reviewer=discount.scripted_review(choice, execute=execute))
                unavailable = name == "unavailable"
                self.assertEqual(0 if unavailable else 1, execute.call_count)
                self.assertIs(report["review"]["requested"], True)
                self.assertEqual("unavailable" if unavailable else "failed", report["review_outcome"])
                gap = "no reviewer could run" if unavailable else "the review gave no usable answer"
                self.assertEqual([gap], report["gaps"])
                self.assertEqual(0, report["defects"])
                self.assertEqual("no_defects_tests_only", report["outcome"])
                lines = change_check.render(report).splitlines()
                if name == "invalid answer":
                    self.assertTrue(any(line.startswith(expected_line) for line in lines), lines)
                else:
                    self.assertIn(expected_line, lines)
                self.assertEqual(discount.gap_verdict(gap), lines[-1])

    def test_ac8_a_reviewer_of_unknown_independence_is_a_gap(self):
        self.cap()
        self.cap_test()
        with mock.patch.dict(
            os.environ,
            {
                "CLAUDECODE": "",
                "CODEX_THREAD_ID": "",
                "CODEX_SESSION_ID": "",
                "CODEX_CI": "",
                "ANTIGRAVITY_AGENT": "",
                "GEMINI_CLI": "",
            },
        ):
            report = self.check(
                producer=None, reviewer=discount.scripted_review(discount.CODEX | {"independent": False})
            )
        self.assertEqual("approved", report["review_outcome"])
        self.assertEqual("no_defects", report["outcome"])
        gap = "the independence of the reviewer is unknown"
        self.assertEqual([gap], report["gaps"])
        lines = change_check.render(report).splitlines()
        self.assertIn(
            "The independence of the reviewer is unknown: the vendor that wrote the change is not known.", lines
        )
        self.assertEqual(discount.gap_verdict(gap), lines[-1])

    def test_ac9_no_test_command_is_not_run(self):
        self.git("rm", "-q", "tests/test_cart.py", "tests/__init__.py")
        self.commit("project without tests")
        self.cap()
        report = self.json_check("--no-review")
        self.assertIsNone(report["test_command"])
        self.assert_outcomes(report, "not_run", "skipped", "not_checked")
        self.assertTrue(any(item.startswith("No project test command was found") for item in report["unverified"]))
        gaps = [discount.NO_TEST_GAP, discount.SKIPPED_GAP, *report["unverified"]]
        self.assertEqual(gaps, report["gaps"])
        line = discount.last_line(report)
        self.assertEqual("Not checked: " + "; ".join(gaps) + ".", line)
        self.assertTrue(
            line.startswith(
                f"Not checked: {discount.NO_TEST_GAP}; {discount.SKIPPED_GAP}; No project test command was found"
            )
        )

    def test_ac11_a_checkout_changed_during_the_check_is_not_checked(self):
        self.cap_test()
        for blocking in (False, True):
            with self.subTest(blocking=blocking):
                self.cap()
                tree, _ = self.snapshot()

                def reviewer(workspace, *_args, **_kwargs):
                    with (workspace / "cart.py").open("a", encoding="utf-8") as file:
                        file.write("# edited during the review\n")
                    return discount.review_record(blocking)

                report = self.check(reviewer=reviewer)
                self.assertIn(discount.CHANGED, report["unverified"])
                self.assertEqual(discount.CHANGED, report["gaps"][-1])
                self.assertEqual(tree, report["change"]["snapshot"])
                after, _ = self.snapshot()
                self.assertNotEqual(after, report["change"]["snapshot"])
                self.assertEqual("defects" if blocking else "not_checked", report["outcome"])
                self.assertEqual(
                    "1 defect(s) found." if blocking else discount.CHANGED_VERDICT, discount.last_line(report)
                )

    def test_ac12_show_reprints_a_saved_check_by_id_with_its_own_exit_status(self):
        self.cap()
        self.cap_test()
        saved = self.json_check("--no-review")
        check_id = saved["change"]["check_id"]
        snapshot = saved["change"]["snapshot"]
        self.cap(40)
        with (
            mock.patch.object(change_check.proof, "verify", side_effect=AssertionError("replayed tests")),
            mock.patch.object(change_check.proof, "baseline", side_effect=AssertionError("reran baseline")),
        ):
            self.assertEqual(saved, self.json_check("--show", check_id))
            code, out, err = self.run_cli("--show", check_id)
            self.assertEqual(0, code, err)
            self.assertTrue(out.startswith(f"Checked the working change {snapshot[:12]} against"))
        evidence_root = self.root / ".autocode" / "verify"
        self.assertEqual([check_id], [path.name for path in evidence_root.iterdir() if path.is_dir()])
        edited = self.json_check("--no-review", status=1)
        self.assertEqual([discount.CAP], edited["failing_changed_tests"])
        self.assertNotEqual(check_id, edited["change"]["check_id"])
        self.assertNotEqual(snapshot, edited["change"]["snapshot"])
        self.assertEqual(edited, self.json_check("--show", edited["change"]["check_id"], status=1))
        code, _, err = self.run_cli("--show", "20991231T235959000000Z")
        self.assertEqual(2, code)
        self.assertIn("is not a check in", err)
        refused = self.json_check("--show", "../x", status=2)
        self.assertEqual({"error"}, refused.keys())
        self.assertIn("../x", refused["error"])

    def test_ac14_a_clean_checkout_has_nothing_to_check_and_null_outcomes(self):
        base = self.git("rev-parse", "HEAD")
        report = self.json_check()
        code, out, err = self.run_cli()
        self.assertEqual(0, code, err)
        self.assertEqual(f"Nothing to check: the checkout matches {base[:12]}.\n", out)
        self.assert_outcomes(report, None, None, "nothing_to_check")
        self.assertEqual([], report["gaps"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual(
            {
                "base": base,
                "snapshot": self.git("rev-parse", "HEAD^{tree}"),
                "files": [],
                "check_id": Path(report["evidence"]).name,
            },
            report["change"],
        )
        self.assertNotIn("review", report)

    def test_ac15_a_check_leaves_branch_head_index_and_files_byte_for_byte(self):
        self.cap()
        self.git("add", "cart.py")
        self.write("tests/test_cart.py", discount.TEST_TEN + "# note\n")
        self.cap_test()
        paths = ("cart.py", "tests/test_cart.py", "tests/test_cap.py")
        before = self.checkout_bytes(*paths)
        self.check()
        self.assertEqual(before, self.checkout_bytes(*paths))

    def test_ac16_existing_report_fields_are_kept(self):
        self.cap()
        self.cap_test()
        report = self.check()
        fields = {
            "base",
            "changed_files",
            "test_command",
            "test_command_source",
            "regressions",
            "failing_changed_tests",
            "lost_tests",
            "other_failures",
            "proven_by",
            "untested",
            "already_failing",
            "unverified",
            "defects",
            "nothing_to_check",
            "review_ran",
            "outcome",
            "evidence",
        }
        review_fields = {
            "producer",
            "producer_known_by",
            "reviewer",
            "provider",
            "model",
            "independent",
            "verdict",
            "summary",
            "findings",
            "blocking",
            "unverified",
            "evidence",
        }
        self.assertEqual(set(), fields - report.keys())
        self.assertEqual(["cart.py", "tests/test_cap.py"], report["changed_files"])
        self.assertIs(report["nothing_to_check"], False)
        self.assertIs(report["review_ran"], True)
        self.assertEqual(set(), review_fields - report["review"].keys())

    def test_ac24_one_observation_names_files_and_snapshot_across_commit_stage_edit_delete_untracked_and_ignored(self):
        self.write(".gitignore", "*.log\n")
        self.write("docs.txt", "documentation\n")
        base = self.commit("base with documentation and ignore rules")
        self.write("notes.txt", "notes\n")
        self.commit("add notes")
        self.cap()
        self.git("add", "cart.py")
        self.write("tests/test_cart.py", discount.TEST_TEN + "# note\n")
        (self.root / "docs.txt").unlink()
        self.cap_test()
        self.write("build.log", "ignored\n")
        live = (
            ".gitignore",
            "build.log",
            "cart.py",
            "notes.txt",
            "tests/__init__.py",
            "tests/test_cap.py",
            "tests/test_cart.py",
        )
        before = self.checkout_bytes(*live)
        tree, env = self.snapshot()
        report = self.json_check("--base", base, "--no-review")
        self.assertEqual(before, self.checkout_bytes(*live))
        self.assertFalse((self.root / "docs.txt").exists())
        self.assertEqual(
            sorted(set(live) - {"build.log"}), self.git("ls-tree", "-r", "--name-only", tree, env=env).splitlines()
        )
        change = report["change"]
        self.assertEqual(base, change["base"])
        self.assertEqual(tree, change["snapshot"])
        self.assertEqual(
            [
                discount.change_file("cart.py", "modified"),
                discount.change_file("docs.txt", "deleted"),
                discount.change_file("notes.txt", "added"),
                discount.change_file("tests/test_cap.py", "added", untracked=True),
                discount.change_file("tests/test_cart.py", "modified"),
            ],
            change["files"],
        )
        self.assertEqual(
            f"Checked the working change {tree[:12]} against {base[:12]}: "
            "cart.py (modified), docs.txt (deleted), notes.txt (added), "
            "tests/test_cap.py (added, untracked), tests/test_cart.py (modified).",
            change_check.render(report).splitlines()[0],
        )

    def legacy_report(self, check_id):
        return {
            "base": self.git("rev-parse", "HEAD"),
            "changed_files": ["cart.py"],
            "test_command": "python3 -m unittest discover",
            "test_command_source": "detected:unittest",
            "regressions": [discount.TEN],
            "failing_changed_tests": [],
            "lost_tests": [],
            "other_failures": [],
            "proven_by": [],
            "untested": True,
            "already_failing": [],
            "unverified": [],
            "defects": 1,
            "nothing_to_check": False,
            "review_ran": False,
            "outcome": "defects",
            "evidence": str(self.root / ".autocode" / "verify" / check_id),
        }

    def test_ac25_the_first_line_matches_the_issue_example(self):
        check_id = "20261203T052459000000Z"
        base = "7c6e2ec4614a0000000000000000000000000000"
        report = self.legacy_report(check_id) | {
            "base": base,
            "changed_files": ["cart.py", "tests/test_cap.py"],
            "defects": 0,
            "regressions": [],
            "proven_by": [discount.CAP],
            "untested": False,
            "outcome": "no_defects",
            "test_outcome": "shown",
            "review_outcome": "approved",
            "gaps": [],
            "review_ran": True,
            "review": discount.review_record(False) | {"requested": True},
            "change": {
                "base": base,
                "snapshot": "3f2a91c0d4e50000000000000000000000000000",
                "files": discount.CAP_FILES,
                "check_id": check_id,
            },
        }
        lines = change_check.render(report).splitlines()
        self.assertEqual(
            "Checked the working change 3f2a91c0d4e5 against 7c6e2ec4614a: "
            "cart.py (modified), tests/test_cap.py (added, untracked).",
            lines[0],
        )
        self.assertEqual(f"Evidence: {report['evidence']}", lines[1])
        self.assertEqual(discount.CLEAR_VERDICT, lines[-1])

    def test_ac26_an_edit_after_the_first_snapshot_is_reported_and_files_match_the_snapshot(self):
        self.cap()
        self.cap_test()
        tree, before_env = self.snapshot()
        detect = change_check.proof.detect_framework

        def detect_after_edit(*args, **kwargs):
            self.write("extra.py", "X = 1")
            return detect(*args, **kwargs)

        with mock.patch.object(change_check.proof, "detect_framework", detect_after_edit):
            report = self.check(review=False)
        after, after_env = self.snapshot()
        self.assertEqual("", self.git("ls-tree", tree, "extra.py", env=before_env))
        self.assertEqual("extra.py", self.git("ls-tree", "--name-only", after, "extra.py", env=after_env))
        self.assertEqual(tree, report["change"]["snapshot"])
        self.assertNotEqual(after, report["change"]["snapshot"])
        self.assertEqual(discount.CAP_FILES, report["change"]["files"])
        self.assertIn(discount.CHANGED, report["unverified"])
        self.assertEqual("not_checked", report["outcome"])
        self.assertEqual(discount.CHANGED_VERDICT, discount.last_line(report))

    def test_ac27_a_first_snapshot_that_git_refuses_stops_the_check_with_exit_2(self):
        self.cap()
        self.cap_test()
        paths = ("cart.py", "tests/test_cap.py")
        before = self.checkout_bytes(*paths)
        self.refusing_git()
        error = self.json_check("--no-review", status=2)
        self.assertEqual({"error"}, error.keys())
        self.assertIn("could not take a snapshot of the working tree", error["error"])
        self.assertIn("write-tree refused by the test", error["error"])
        self.assertEqual([], list(self.root.glob(".autocode/verify/*/report.json")))
        self.assertEqual(before, self.checkout_bytes(*paths))

    def test_ac28_a_second_snapshot_that_fails_is_never_reported_as_checked(self):
        self.cap()
        self.cap_test()
        paths = ("cart.py", "tests/__init__.py", "tests/test_cart.py", "tests/test_cap.py")
        before = self.checkout_bytes(*paths)
        tree, _ = self.snapshot()
        marker = self.scratch / "refuse-write-tree"
        self.refusing_git(marker)
        for blocking in (False, True):
            with self.subTest(blocking=blocking):
                marker.unlink(missing_ok=True)

                def reviewer(*_args, **_kwargs):
                    marker.touch()
                    return discount.review_record(blocking)

                report = self.check(reviewer=reviewer)
                self.assertEqual(before, self.checkout_bytes(*paths))
                self.assertEqual(tree, report["change"]["snapshot"])
                (issue,) = report["unverified"]
                self.assertTrue(issue.startswith("The checkout could not be snapshotted again after the check"), issue)
                self.assertIn("write-tree refused by the test", issue)
                self.assertEqual(int(blocking), report["defects"])
                if blocking:
                    self.assertEqual("defects", report["outcome"])
                    self.assertEqual("1 defect(s) found.", discount.last_line(report))
                else:
                    self.assert_outcomes(report, "shown", "approved", "not_checked")
                    self.assertEqual([issue], report["gaps"])
                    self.assertEqual(f"Not checked: {issue}.", discount.last_line(report))

    def write_saved_report(self, check_id, contents):
        folder = self.root / ".autocode" / "verify" / check_id
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(contents, encoding="utf-8")

    def assert_show_refused(self, check_id, message):
        error = self.json_check("--show", check_id, status=2)
        self.assertEqual({"error"}, error.keys())
        self.assertIn(check_id, error["error"])
        self.assertIn(message, error["error"])
        code, out, err = self.run_cli("--show", check_id)
        self.assertEqual(2, code)
        self.assertEqual("", out)
        self.assertIn(error["error"], err)

    def test_ac29_show_refuses_a_check_outside_the_workspace_and_an_unreadable_report(self):
        self.cap()
        self.cap_test()
        saved = self.json_check("--no-review")
        check_id = saved["change"]["check_id"]
        linked_id = "20991231T235959000000Z"
        outside = self.scratch / "outside"
        outside.mkdir()
        (outside / "report.json").write_text(json.dumps(saved), encoding="utf-8")
        (self.root / ".autocode" / "verify" / linked_id).symlink_to(outside, target_is_directory=True)
        invalid_json = "20990101T000000000000Z"
        not_object = "20990102T000000000000Z"
        self.write_saved_report(invalid_json, "{not json")
        self.write_saved_report(not_object, "[1, 2]")
        with (
            mock.patch.object(change_check.proof, "verify", side_effect=AssertionError("replayed tests")),
            mock.patch.object(change_check.proof, "baseline", side_effect=AssertionError("reran baseline")),
            mock.patch.object(change_review, "review", side_effect=AssertionError("reviewed again")),
        ):
            for invalid, message in (
                (linked_id, "is not a check in"),
                (invalid_json, "is not a readable check in"),
                (not_object, "is not a readable check in"),
            ):
                with self.subTest(check_id=invalid):
                    self.assert_show_refused(invalid, message)
            never_review = mock.Mock(side_effect=AssertionError("reviewed again"))
            self.assertEqual(saved, self.json_check("--show", check_id, reviewer=never_review))
            never_review.assert_not_called()

    def test_ac30_show_prints_a_report_saved_before_the_change_with_its_original_meaning(self):
        check_id = "20261130T120000000000Z"
        saved = self.legacy_report(check_id)
        self.write_saved_report(check_id, json.dumps(saved))
        self.assertEqual(saved, self.json_check("--show", check_id, status=1))
        code, out, err = self.run_cli("--show", check_id)
        self.assertEqual(1, code, err)
        lines = out.splitlines()
        self.assertEqual(f"Checked 1 changed file(s) against {saved['base'][:12]}.", lines[0])
        self.assertIn(f"Broken by the change: {discount.TEN}", lines)
        self.assertIn("1 defect(s) found.", lines)
        self.assertEqual(f"Evidence: {saved['evidence']}", lines[-1])

    def test_ac31_a_new_test_that_fails_is_a_test_defect_despite_an_approval(self):
        self.cap()
        self.cap_test(expected=40)
        report = self.check()
        self.assertEqual([discount.CAP], report["failing_changed_tests"])
        self.assertEqual([], report["regressions"])
        self.assertEqual(1, report["defects"])
        self.assert_outcomes(report, "defects", "approved", "defects")
        self.assertEqual("1 defect(s) found.", discount.last_line(report))

    def test_ac32_a_lost_test_is_a_test_defect(self):
        self.cap()
        self.cap_test()
        self.write("tests/test_cart.py", discount.TEST_TEN.replace("def test_ten", "def check_ten"))
        report = self.check()
        self.assertEqual([discount.TEN], report["lost_tests"])
        self.assertEqual([], report["regressions"])
        self.assertEqual(1 + len(report["other_failures"]), report["defects"])
        self.assert_outcomes(report, "defects", "approved", "defects")

    def test_ac33_another_test_failure_is_a_test_defect(self):
        self.write("flag", "x")
        report = self.check(test_command_given="python3 -m unittest discover -v && test ! -e flag")
        self.assertEqual(
            ["The project suite exited 1 on the candidate with no failing test reported, and it passes on base"],
            report["other_failures"],
        )
        self.assertEqual([], report["regressions"])
        self.assertEqual([], report["lost_tests"])
        self.assertEqual(1, report["defects"])
        self.assert_outcomes(report, "defects", "approved", "defects")

    def test_ac34_an_unavailable_review_keeps_its_candidates_and_reason(self):
        self.cap()
        self.cap_test()
        candidates = [{"provider": "codex", "reason": "not signed in"}]
        report = self.check(
            reviewer=discount.scripted_review({"unavailable": "none signed in", "candidates": candidates})
        )
        review = report["review"]
        self.assertIsNone(review["reviewer"])
        self.assertEqual(candidates, review["candidates"])
        self.assertEqual(["none signed in"], review["unverified"])
        self.assertIs(review["requested"], True)
        self.assertEqual("unavailable", report["review_outcome"])
        self.assertIn("Review: no reviewer could run: none signed in", change_check.render(report).splitlines())

    def test_ac35_an_advisory_finding_is_shown_and_is_not_a_defect(self):
        self.cap()
        self.cap_test()
        answer = discount.APPROVE | {"findings": [discount.BLOCKING | {"severity": "advisory"}]}
        report = self.check(reviewer=discount.scripted_review(answer=answer))
        self.assertEqual(0, report["defects"])
        self.assertEqual(0, report["review"]["blocking"])
        self.assertEqual("approved", report["review_outcome"])
        self.assertEqual("no_defects", report["outcome"])
        self.assertEqual([], report["gaps"])
        lines = change_check.render(report).splitlines()
        self.assertIn("Reviewed by Codex (gpt-6.2-sol): approve", lines)
        self.assertIn("  [advisory] cart.py:2: a negative percent is not refused", lines)
        self.assertEqual(discount.CLEAR_VERDICT, lines[-1])

    def test_ac36_show_refuses_a_json_object_that_is_not_a_saved_check(self):
        self.cap()
        self.cap_test()
        saved = self.json_check("--no-review")
        empty = "20990103T000000000000Z"
        incomplete = "20990104T000000000000Z"
        broken = self.legacy_report(incomplete)
        del broken["outcome"]
        self.write_saved_report(empty, "{}")
        self.write_saved_report(incomplete, json.dumps(broken))
        for invalid in (empty, incomplete):
            with self.subTest(check_id=invalid):
                self.assert_show_refused(invalid, "is not a readable check in")
        self.assertEqual(saved, self.json_check("--show", saved["change"]["check_id"]))

    def test_ac38_an_older_base_path_now_ignored_is_observed_reviewed_and_replayed_as_the_snapshot(self):
        self.write("settings.py", "RATE = 1\n")
        base = self.commit("tracked settings")
        self.git("rm", "--cached", "settings.py")
        self.write(".gitignore", "settings.py\n")
        self.commit("ignore workspace settings")
        self.write("settings.py", "RATE = 2\n")
        self.cap()
        self.cap_test()
        paths = (".gitignore", "cart.py", "settings.py", "tests/__init__.py", "tests/test_cart.py", "tests/test_cap.py")
        before = self.checkout_bytes(*paths)
        tree, env = self.snapshot("settings.py")
        blob = self.git("hash-object", "settings.py")
        self.assertEqual(f"100644 blob {blob}\tsettings.py", self.git("ls-tree", tree, "settings.py", env=env))
        prompts = []

        def execute(**launch):
            prompts.append(launch["prompt"])
            return {"report": discount.APPROVE}

        report = self.check(base=base, reviewer=discount.scripted_review(execute=execute))
        self.assertEqual(before, self.checkout_bytes(*paths))
        self.assertEqual(tree, report["change"]["snapshot"])
        self.assertEqual(
            [
                discount.change_file(".gitignore", "added"),
                discount.CAP_FILES[0],
                discount.change_file("settings.py", "modified", untracked=True),
                discount.CAP_FILES[1],
            ],
            report["change"]["files"],
        )
        self.assertIn("settings.py", report["changed_files"])
        self.assertEqual(1, len(prompts))
        diff = (Path(report["evidence"]) / "change.diff").read_text(encoding="utf-8")
        for label, text in (("review prompt", prompts[0]), ("saved diff", diff)):
            with self.subTest(label=label):
                self.assertIn("-RATE = 1", text)
                self.assertIn("+RATE = 2", text)
                self.assertNotIn("deleted file mode", text)
        self.assertNotIn(discount.CHANGED, report["unverified"])
        self.assertEqual(
            f"Checked the working change {tree[:12]} against {base[:12]}: "
            ".gitignore (added), cart.py (modified), settings.py (modified, untracked), "
            "tests/test_cap.py (added, untracked).",
            change_check.render(report).splitlines()[0],
        )

    def test_ac39_an_edit_undone_during_the_replay_or_before_the_review_is_reported(self):
        self.cap()
        self.cap_test()
        cart = self.root / "cart.py"
        extra = self.root / "extra.py"
        original = cart.read_bytes()
        replay = change_check.proof.verify

        def transient_write():
            with cart.open("ab") as file:
                file.write(b"# transient\n")

        def edit_during_replay(*args, **kwargs):
            transient_write()
            try:
                return replay(*args, **kwargs)
            finally:
                cart.write_bytes(original)

        def edit_after_replay(*args, **kwargs):
            result = replay(*args, **kwargs)
            transient_write()
            return result

        def add_during_replay(*args, **kwargs):
            self.write("extra.py", "X = 1")
            try:
                return replay(*args, **kwargs)
            finally:
                extra.unlink()

        prompts = []

        def undo_in_review(**launch):
            prompts.append(launch["prompt"])
            cart.write_bytes(original)
            return {"report": discount.APPROVE}

        for wrap, review in ((edit_during_replay, False), (edit_after_replay, True), (add_during_replay, False)):
            with self.subTest(replay=wrap.__name__):
                tree, _ = self.snapshot()
                with mock.patch.object(change_check.proof, "verify", wrap):
                    report = self.check(review=review, reviewer=discount.scripted_review(execute=undo_in_review))
                self.assertEqual(original, cart.read_bytes())
                self.assertFalse(extra.exists())
                after, _ = self.snapshot()
                self.assertEqual(tree, after)
                self.assertEqual(tree, report["change"]["snapshot"])
                self.assertEqual(discount.CAP_FILES, report["change"]["files"])
                self.assertEqual(1, report["unverified"].count(discount.CHANGED))
                self.assertEqual(0, report["defects"])
                self.assertEqual("not_checked", report["outcome"])
                self.assertEqual(discount.CHANGED_VERDICT, discount.last_line(report))
                if review:
                    self.assertEqual(1, len(prompts))
                    self.assertTrue(
                        any(
                            line.startswith("+") and "percent = min(percent, 50)" in line
                            for line in prompts[0].splitlines()
                        ),
                        prompts[0],
                    )
                    self.assertNotIn("# transient", prompts[0])

    def test_4522_fix_and_reverify_carries_files_ranges_and_recheck_command(self):
        self.write("cart.py", discount.CART.replace("/ 100", "/ 10"))
        answer = discount.APPROVE | {"verdict": "request_changes", "findings": [discount.BLOCKING]}
        reviewer = discount.scripted_review(answer=answer)
        test_cmd = "python3 -m unittest discover -s tests -t ."
        report = self.check(
            base="HEAD",
            test_command_given=test_cmd,
            producer="claude",
            files=["cart.py"],
            goal="Cap discount at 50%",
            reviewer=reviewer,
        )
        directive = report["next"]
        self.assertEqual("fix_and_reverify", directive["action"])
        self.assertEqual(0, directive["attempts"])
        self.assertEqual(["cart.py", "tests/test_cart.py"], directive["files"])
        self.assertIn({"file": "cart.py", "lines": [2, 2]}, directive["ranges"])
        self.assertTrue(any(row["file"] == "tests/test_cart.py" for row in directive["ranges"]), directive["ranges"])
        parsed = change_check.parser().parse_args(directive["command"][2:])
        self.assertEqual(str(self.root), parsed.workspace)
        self.assertEqual("HEAD", parsed.base)
        self.assertEqual(test_cmd, parsed.test_command)
        self.assertEqual("claude", parsed.producer)
        self.assertEqual(["cart.py"], parsed.files)
        self.assertEqual("Cap discount at 50%", parsed.goal)
        self.assertTrue(parsed.json)

    def test_4522_two_failed_rechecks_escalate_to_run_scoped_by_base_and_files(self):
        self.write("cart.py", discount.CART.replace("/ 100", "/ 10"))
        self.write("other.py", "OTHER = 1\n")

        first = self.check(files=["cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual(("fix_and_reverify", 0), (first["next"]["action"], first["next"]["attempts"]))

        second = self.check(files=["./cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual(("fix_and_reverify", 1), (second["next"]["action"], second["next"]["attempts"]))

        third = self.check(files=["cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual(("escalate_to_run", 2), (third["next"]["action"], third["next"]["attempts"]))
        self.assertEqual(
            ["autocode", "agent-step", "--workspace", str(self.root), "start", "Cap discount at 50%"],
            third["next"]["command"],
        )

        # Capped at 2 on further failed checks on the same base and scope.
        fourth = self.check(files=["cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual(("escalate_to_run", 2), (fourth["next"]["action"], fourth["next"]["attempts"]))

        # Different --files scope starts fresh at 0 prior failures.
        other_scope = self.check(files=["other.py"], goal="Add OTHER", review=False)
        self.assertEqual(("fix_and_reverify", 0), (other_scope["next"]["action"], other_scope["next"]["attempts"]))

        # Fixing the change resets the streak on that scope.
        self.cap()
        self.cap_test()
        clean = self.check(files=["cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual({"action": "none"}, clean["next"])
        self.write("cart.py", discount.CART.replace("/ 100", "/ 10"))
        after_clean = self.check(files=["cart.py"], goal="Cap discount at 50%", review=False)
        self.assertEqual(("fix_and_reverify", 0), (after_clean["next"]["action"], after_clean["next"]["attempts"]))

    def test_4624_explicit_test_command_interpreter_wins_over_system_python_without_pytest(self):
        # Ubuntu CI has pytest in sys.executable (.venv) while python3 on PATH has no pytest.
        # change_check must honor the explicit interpreter in --test-command (both standalone
        # and cd PACKAGE && ...) rather than running framework.targeted() with python_for(workspace).
        import venv

        with tempfile.TemporaryDirectory(prefix="bare-py-4624-") as bare_tmp:
            bare_dir = Path(bare_tmp).resolve() / "bare-venv"
            venv.EnvBuilder(symlinks=True, with_pip=False).create(bare_dir)
            bare_python = str(bare_dir / "bin" / "python")

            # Direct unit check for python_for_test_command unwrapping `cd PACKAGE && ...`.
            self.assertEqual(
                sys.executable,
                change_check.proof.test_env.python_for_test_command(
                    self.root, f"cd packages/app && {sys.executable} -m pytest -q tests/test_app.py"
                ),
            )
            rel_sub = self.root / "packages" / "app" / ".venv" / "bin"
            rel_sub.mkdir(parents=True)
            rel_py = rel_sub / "python"
            rel_py.write_text("#!/bin/sh\n")
            rel_py.chmod(0o755)
            self.assertEqual(
                str(rel_py),
                change_check.proof.test_env.python_for_test_command(
                    self.root, "cd packages/app && .venv/bin/python -m pytest -q tests/test_app.py"
                ),
            )

            # 1) Standalone repo with explicit --test-command naming sys.executable.
            standalone = Path(bare_tmp).resolve() / "standalone"
            (standalone / "tests").mkdir(parents=True)
            (standalone / "pyproject.toml").write_text('[project]\nname = "demo"\n')
            (standalone / "pkg.py").write_text("def value():\n    return 1\n")
            (standalone / "tests" / "test_pkg.py").write_text(
                "from pkg import value\n\ndef test_value():\n    assert value() == 1\n"
            )
            for args in (
                ("init", "-q"),
                ("add", "-A"),
                ("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "base"),
            ):
                subprocess.run(["git", "-C", str(standalone), *args], check=True, capture_output=True)
            (standalone / "pkg.py").write_text("def value():\n    return 2\n")
            (standalone / "tests" / "test_pkg.py").write_text(
                "from pkg import value\n\ndef test_value():\n    assert value() == 2\n"
            )
            with mock.patch.object(change_check.proof, "python_for", return_value=bare_python):
                res = change_check.check(
                    standalone,
                    review=False,
                    test_command_given=f"{sys.executable} -m pytest -q tests/test_pkg.py",
                )
            self.assertEqual([], res["unverified"], res)
            self.assertEqual(["tests.test_pkg::test_value"], res["proven_by"])

            # 2) Monorepo `cd packages/app && <python> -m pytest ...`.
            mono = Path(bare_tmp).resolve() / "monorepo"
            (mono / "shared").mkdir(parents=True)
            (mono / "packages" / "app" / "tests").mkdir(parents=True)
            (mono / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["shared", "packages/app"]\n')
            (mono / "shared" / "helper.py").write_text("FACTOR = 10\n")
            (mono / "packages" / "app" / "app.py").write_text(
                "from helper import FACTOR\ndef compute():\n    return FACTOR\n"
            )
            (mono / "packages" / "app" / "tests" / "test_app.py").write_text(
                "from app import compute\ndef test_compute():\n    assert compute() == 10\n"
            )
            for args in (
                ("init", "-q"),
                ("add", "-A"),
                ("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "base"),
            ):
                subprocess.run(["git", "-C", str(mono), *args], check=True, capture_output=True)
            (mono / "packages" / "app" / "app.py").write_text(
                "from helper import FACTOR\ndef compute():\n    return FACTOR * 2\n"
            )
            (mono / "packages" / "app" / "tests" / "test_app.py").write_text(
                "from app import compute\ndef test_compute():\n    assert compute() == 20\n"
            )
            with mock.patch.object(change_check.proof, "python_for", return_value=bare_python):
                res_mono = change_check.check(
                    mono,
                    review=False,
                    test_command_given=f"cd packages/app && {sys.executable} -m pytest -q tests/test_app.py",
                )
            self.assertEqual([], res_mono["unverified"], res_mono)
            self.assertEqual(["packages.app.tests.test_app::test_compute"], res_mono["proven_by"])


if __name__ == "__main__":
    unittest.main()
