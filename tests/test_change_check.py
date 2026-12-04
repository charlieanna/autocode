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
        self.assertEqual("no_defects_tests_only", report["outcome"])  # tests show it, but no model reviewed it (#4409)
        self.assertFalse(report["review_ran"])
        self.assertIn("No defects found by the tests; no model reviewed the change.", change_check.render(report))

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


if __name__ == "__main__":
    unittest.main()
