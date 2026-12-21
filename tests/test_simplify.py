"""Acceptance tests for `autocode simplify` (autocode_simplify, #4504, #4522)."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import autocode_subcommands as subcommands
import provider_conformance_transport as transport

ROOT = Path(__file__).resolve().parents[1]
CALC = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
MUL_CHANGE = CALC + "\n\ndef mul(a, b):\n    if a == 0:\n        return 0\n    return a * b\n"
SIMPLIFIED_CALC = CALC + "\n\ndef mul(a, b):\n    return a * b\n"
TESTS = (
    "import unittest\n\nfrom calc import add, sub\n\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
    "    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n"
)
TEST_CMD = "python3 -m unittest discover -s tests -t ."
DEFAULT_REVIEWER = {"provider": "codex", "label": "Codex", "model": "gpt-test", "independent": True}


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def load_simplify():
    return importlib.import_module("autocode_simplify")


class SimplifyFixture(unittest.TestCase):
    """A temporary Git repo with the calc fixture and an injected fake model launch."""

    def setUp(self):
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc.py").write_text(CALC, encoding="utf-8")
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "test_calc.py").write_text(TESTS, encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.launches: list[dict] = []
        self.reviewer_calls: list[tuple] = []

    def reviewer(self, choice: dict | None = None):
        chosen = dict(DEFAULT_REVIEWER if choice is None else choice)

        def choose(tool, workspace):
            self.reviewer_calls.append((tool, workspace))
            return chosen

        return choose

    def fake_execute(self, edit=None, result: dict | None = None):
        def execute(**launch):
            self.launches.append(launch)
            if edit is not None:
                edit(Path(launch["workspace"]))
            return (
                {"report": {"summary": "simplified"}, "exit_code": 0, "timed_out": False} if result is None else result
            )

        return execute

    def run_cli(self, *argv: str, workspace: Path | None = None, choose_reviewer=None, execute=None):
        mod = load_simplify()
        full_argv = list(argv)
        if "--workspace" not in full_argv:
            full_argv = ["--workspace", str(self.root if workspace is None else workspace), *full_argv]
        out, err = io.StringIO(), io.StringIO()
        kwargs = {
            "choose_reviewer": self.reviewer() if choose_reviewer is None else choose_reviewer,
            "execute": self.fake_execute() if execute is None else execute,
        }
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mod.cli(full_argv, **kwargs)
        return code, out.getvalue(), err.getvalue()


class SimplifyTests(SimplifyFixture):
    def test_ac1_registered_with_the_synopsis_flags(self):
        self.assertEqual("autocode_simplify", subcommands.SUBCOMMANDS.get("simplify"))
        mod = load_simplify()
        args = mod.parser().parse_args(
            [
                "--workspace",
                "R",
                "--base",
                "HEAD",
                "--files",
                "a.py",
                "b.py",
                "--files",
                "c.py",
                "--test-cmd",
                "make t",
                "--goal",
                "G",
                "--producer",
                "claude",
                "--timeout",
                "30",
                "--apply",
                "--json",
            ]
        )
        self.assertEqual("R", args.workspace)
        self.assertEqual("HEAD", args.base)
        self.assertEqual(["a.py", "b.py", "c.py"], args.files)
        self.assertEqual("make t", args.test_command)
        self.assertEqual("G", args.goal)
        self.assertEqual("claude", args.producer)
        self.assertEqual(30, args.timeout)
        self.assertTrue(args.apply)
        self.assertTrue(args.json)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            mod.parser().parse_args(["--context", "x"])
        self.assertEqual(2, raised.exception.code)
        for value in ("0", "-5"):
            with self.subTest(timeout=value):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
                    mod.parser().parse_args(["--timeout", value])
                self.assertEqual(2, raised.exception.code)
                self.assertIn("--timeout", err.getvalue())

    def test_ac2_change_against_base_and_nothing_to_simplify(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        git(self.root, "add", "calc.py")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "mul")

        code, out, err = self.run_cli("--json")
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("nothing_to_simplify", report["status"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual([], self.launches)

        code, out, err = self.run_cli(
            "--base",
            "HEAD~1",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("simplified", report["status"])
        self.assertEqual(["calc.py"], report["scope"])

    def test_ac3_only_test_files_changed_is_nothing_to_simplify(self):
        extra_test = "\n    def test_add_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"
        (self.root / "tests" / "test_calc.py").write_text(TESTS + extra_test, encoding="utf-8")

        code, out, err = self.run_cli()
        self.assertEqual(0, code, err)
        self.assertIn("Nothing to simplify: the change touches no source file.", out)
        self.assertEqual([], self.launches)

        code, out, err = self.run_cli("--json")
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("nothing_to_simplify", report["status"])
        self.assertIsNone(report.get("test_command"))
        self.assertEqual([], self.launches)

    def test_ac4_files_not_touched_by_the_change_is_refused(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")

        code, _, err = self.run_cli("--files", "tests/test_calc.py")
        self.assertEqual(2, code)
        self.assertIn("tests/test_calc.py", err)
        self.assertIn("not touched", err.lower())
        self.assertEqual([], self.launches)

        code, _, _ = self.run_cli("--files", "nope.py")
        self.assertEqual(2, code)
        self.assertEqual([], self.launches)

    def test_ac5_files_deleted_by_the_change_is_refused(self):
        (self.root / "old_util.py").write_text("def old():\n    return 1\n", encoding="utf-8")
        git(self.root, "add", "old_util.py")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add old_util")

        (self.root / "old_util.py").unlink()
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")

        code, _, err = self.run_cli("--files", "old_util.py")
        self.assertEqual(2, code)
        self.assertIn("autocode simplify: old_util.py is deleted by the change and cannot be simplified", err)
        self.assertEqual([], self.launches)

    def test_ac6_red_baseline_stops_before_the_model(self):
        broken = MUL_CHANGE.replace("return a - b", "return b - a")
        (self.root / "calc.py").write_text(broken, encoding="utf-8")
        before_bytes = (self.root / "calc.py").read_bytes()

        code, out, err = self.run_cli("--files", "calc.py", "--test-cmd", TEST_CMD, "--json")
        self.assertEqual(20, code, err)
        report = json.loads(out)
        self.assertEqual("tests_not_green", report["status"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual([], self.launches)
        self.assertEqual(before_bytes, (self.root / "calc.py").read_bytes())

    def test_ac7_no_test_command_stops_before_the_model(self):
        js_repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "jsproj"
        js_repo.mkdir()
        (js_repo / "calc.js").write_text("function add(a, b) { return a + b; }\n", encoding="utf-8")
        git(js_repo, "init", "-q")
        git(js_repo, "add", "-A")
        git(js_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        (js_repo / "calc.js").write_text(
            "function add(a, b) { if (a === 0) return b; return a + b; }\n", encoding="utf-8"
        )

        code, out, err = self.run_cli("--json", workspace=js_repo)
        self.assertEqual(20, code, err)
        report = json.loads(out)
        self.assertEqual("no_test_command", report["status"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual([], self.launches)

    def test_ac8_one_write_enabled_call_with_facts_only(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--goal",
            "Drop the zero check in mul",
            "--producer",
            "claude",
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual(["claude"], [tool for tool, _ in self.reviewer_calls])
        self.assertEqual(1, len(self.launches))
        launch = self.launches[0]
        self.assertIs(True, launch["allow_write"])
        self.assertNotEqual(self.root.resolve(), Path(launch["workspace"]).resolve())

        evidence = Path(report["evidence"]).resolve()
        simplify_dir = (self.root / ".autocode" / "simplify").resolve()
        self.assertEqual(simplify_dir, evidence.parent)
        self.assertTrue(Path(launch["directory"]).resolve().is_relative_to(evidence))

        prompt = launch["prompt"]
        self.assertIn("Drop the zero check in mul", prompt)
        self.assertIn("calc.py", prompt)
        self.assertIn(TEST_CMD, prompt)
        self.assertIn("+    if a == 0:", prompt)
        self.assertIn("Write code inline rather than adding a helper used once.", prompt)

        saved_report = json.loads((evidence / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report, saved_report)

    def test_ac9_simplified_without_apply_offers_the_saved_patch(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        before_bytes = (self.root / "calc.py").read_bytes()

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("simplified", report["status"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual({"before": 8, "after": 6}, report["lines"])
        self.assertEqual({"before": 1, "after": 0}, report["complexity"])
        self.assertEqual(["calc.py"], report["modified_files"])
        self.assertEqual({"tool": "codex", "model": "gpt-test", "another_vendor": True}, report["reviewer"])
        self.assertIn("-    if a == 0:", report["diff"])
        self.assertEqual(before_bytes, (self.root / "calc.py").read_bytes())

        stamp = Path(report["evidence"]).name
        expected_apply = ["git", "apply", f".autocode/simplify/{stamp}/simplification.patch"]
        self.assertEqual(expected_apply, report["apply"]["command"])

        code_text, out_text, err_text = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code_text, err_text)
        self.assertIn("lines 8 -> 6", out_text)
        self.assertIn("complexity 1 -> 0", out_text)
        self.assertIn("git apply .autocode/simplify/", out_text)

        subprocess.run(report["apply"]["command"], cwd=self.root, check=True, capture_output=True, text=True)
        self.assertEqual(SIMPLIFIED_CALC, (self.root / "calc.py").read_text(encoding="utf-8"))

    def test_ac10_apply_writes_and_undo_restores(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        (self.root / "notes.txt").write_text("untracked note\n", encoding="utf-8")
        index_before = git(self.root, "ls-files", "--stage")
        head_before = git(self.root, "rev-parse", "HEAD").strip()

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("simplified", report["status"])
        self.assertIs(True, report["applied"])
        self.assertEqual(["calc.py"], report["modified_files"])
        self.assertEqual({"action": "reload_files", "files": ["calc.py"]}, report["next"])
        self.assertEqual(SIMPLIFIED_CALC, (self.root / "calc.py").read_text(encoding="utf-8"))

        tree = report["undo"]["tree"]
        self.assertRegex(tree, r"^[0-9a-f]{40}$")
        tree_entries = git(self.root, "ls-tree", "-r", "--name-only", tree).splitlines()
        self.assertIn("calc.py", tree_entries)
        self.assertIn("notes.txt", tree_entries)
        self.assertFalse(any(entry == ".autocode" or entry.startswith(".autocode/") for entry in tree_entries))
        self.assertEqual(
            ["git", "restore", f"--source={tree}", "--worktree", "--", "calc.py"],
            report["undo"]["command"],
        )

        self.assertEqual(index_before, git(self.root, "ls-files", "--stage"))
        self.assertEqual(head_before, git(self.root, "rev-parse", "HEAD").strip())

        subprocess.run(report["undo"]["command"], cwd=self.root, check=True, capture_output=True, text=True)
        self.assertEqual(MUL_CHANGE, (self.root / "calc.py").read_text(encoding="utf-8"))

    def test_ac11_edit_that_breaks_a_test_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()
        test_before = (self.root / "tests" / "test_calc.py").read_bytes()

        broken = SIMPLIFIED_CALC.replace("return a - b", "return b - a")
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(broken, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("tests_failed", report["reason"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())
        self.assertEqual(test_before, (self.root / "tests" / "test_calc.py").read_bytes())

    def test_ac12_edit_that_grows_the_code_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()

        grown = (
            CALC
            + '\n\ndef mul(a, b):\n    """Multiply two numbers."""\n'
            + "    if a == 0:\n        return 0\n    return a * b\n"
        )
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(grown, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("not_smaller", report["reason"])
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

    def test_ac13_edit_that_adds_decisions_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()

        more_complex = CALC + "\n\ndef mul(a, b):\n    return a * b if a or b else 0\n"
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(more_complex, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("more_complex", report["reason"])
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

    def test_ac14_edit_outside_scope_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()
        test_before = (self.root / "tests" / "test_calc.py").read_bytes()
        init_before = (self.root / "tests" / "__init__.py").read_bytes()

        def edit_test(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            with (ws / "tests" / "test_calc.py").open("a", encoding="utf-8") as handle:
                handle.write("# note\n")

        def create_helper(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (ws / "helpers.py").write_text("X = 1\n", encoding="utf-8")

        def delete_init(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (ws / "tests" / "__init__.py").unlink()

        for label, edit in (("edit_test", edit_test), ("create_file", create_helper), ("delete_file", delete_init)):
            with self.subTest(case=label):
                code, out, err = self.run_cli(
                    "--files",
                    "calc.py",
                    "--test-cmd",
                    TEST_CMD,
                    "--json",
                    execute=self.fake_execute(edit),
                )
                self.assertEqual(0, code, err)
                report = json.loads(out)
                self.assertEqual("no_safe_simplification", report["status"])
                self.assertEqual("out_of_scope", report["reason"])
                self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())
                self.assertEqual(test_before, (self.root / "tests" / "test_calc.py").read_bytes())
                self.assertEqual(init_before, (self.root / "tests" / "__init__.py").read_bytes())
                self.assertFalse((self.root / "helpers.py").exists())

    def test_ac15_no_edit_or_failed_model_call_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()

        # (a) no edit
        code, out, err = self.run_cli(
            "--files", "calc.py", "--test-cmd", TEST_CMD, "--json", execute=self.fake_execute()
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("no_edit", report["reason"])
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

        # (b) execute raises RuntimeError
        def failing_execute(**launch):
            self.launches.append(launch)
            raise RuntimeError("provider exited 1")

        code, out, err = self.run_cli("--files", "calc.py", "--test-cmd", TEST_CMD, "--json", execute=failing_execute)
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("model_failed", report["reason"])
        self.assertIn("provider exited 1", report.get("detail", ""))
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

        # (c) unavailable reviewer
        self.launches.clear()
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            choose_reviewer=self.reviewer({"unavailable": "No tool signed in"}),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual([], self.launches)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("model_failed", report["reason"])
        self.assertIn("No tool signed in", report.get("detail", ""))
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

    def test_ac16_apply_refused_when_scoped_file_changed(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        expected_checkout = MUL_CHANGE + "# edited meanwhile\n"

        def edit_both(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (self.root / "calc.py").write_text(expected_checkout, encoding="utf-8")

        code, out, _ = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(edit_both),
        )
        self.assertEqual(2, code)
        report = json.loads(out)
        self.assertIn("calc.py", report.get("error", ""))
        self.assertNotIn("undo", report)
        self.assertEqual(expected_checkout, (self.root / "calc.py").read_text(encoding="utf-8"))

    def test_ac17_not_a_checkout_or_unknown_base_exits_2(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        code, _, err = self.run_cli(workspace=outside)
        self.assertEqual(2, code)
        self.assertIn("is not in a Git checkout", err)
        self.assertEqual([], self.launches)

        code, _, err = self.run_cli("--base", "no-such-ref")
        self.assertEqual(2, code)
        self.assertIn("no-such-ref is not a commit", err)
        self.assertEqual([], self.launches)

    def test_ac18_skill_has_the_simplify_section_in_both_copies(self):
        packaged = ROOT / "tools" / "agent_skill" / "SKILL.md"
        example = ROOT / "examples" / "agent-step" / "skills" / "autocode" / "SKILL.md"
        packaged_bytes = packaged.read_bytes()
        example_bytes = example.read_bytes()
        self.assertEqual(packaged_bytes, example_bytes)
        text = packaged_bytes.decode("utf-8")
        self.assertIn("## Simplify a change you made", text)
        self.assertIn("only when the person asks AutoCode to simplify or clean up a change", text)
        self.assertIn(
            "autocode simplify --files ... --test-cmd ... --goal ... --producer <your tool> --apply --json",
            text,
        )
        self.assertIn("in the background", text)
        self.assertIn("report the status", text)
        self.assertIn("re-read every file in `modified_files` before editing any of them again", text)

    def test_ac25_test_command_is_picked_as_verify_picks_it(self):
        mod = load_simplify()
        parsed = mod.parser().parse_args(["--test-command", "make t"])
        self.assertEqual("make t", parsed.test_command)

        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        config = self.root / ".autocode" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('test-command = "python3 -m unittest tests.test_missing"\n', encoding="utf-8")

        code, out, err = self.run_cli("--files", "calc.py", "--json")
        self.assertEqual(20, code, err)
        report = json.loads(out)
        self.assertEqual("tests_not_green", report["status"])
        self.assertEqual("python3 -m unittest tests.test_missing", report["test_command"])
        self.assertEqual(str(config), report["test_command_source"])
        self.assertEqual([], self.launches)

        config.unlink()
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("simplified", report["status"])
        self.assertEqual("detected:unittest", report["test_command_source"])
        self.assertEqual(1, len(self.launches))
        self.assertIn("-m unittest discover", self.launches[0]["prompt"])

    def test_ac26_apply_writes_nothing_without_a_simplification(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()
        test_before = (self.root / "tests" / "test_calc.py").read_bytes()

        broken = SIMPLIFIED_CALC.replace("return a - b", "return b - a")
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").write_text(broken, encoding="utf-8")),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("tests_failed", report["reason"])
        self.assertEqual({"action": "none"}, report["next"])
        self.assertNotIn("applied", report)
        self.assertNotIn("undo", report)
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())
        self.assertEqual(test_before, (self.root / "tests" / "test_calc.py").read_bytes())

    def test_ac27_deleting_a_scoped_file_is_discarded(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        calc_before = (self.root / "calc.py").read_bytes()

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "calc.py").unlink()),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("out_of_scope", report["reason"])
        self.assertEqual(calc_before, (self.root / "calc.py").read_bytes())

    def test_ac28_inline_schema_for_adapters_without_a_schema_flag(self):
        mod = load_simplify()
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")

        def run_with_adapter(adapter_name: str):
            recorded: list[str] = []
            adapter = types.SimpleNamespace(NAME=adapter_name, _config={"command": ["opencode", "run"]})

            def fake_transport_execute(**launch):
                recorded.append(launch["prompt"])
                (Path(launch["workspace"]) / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
                return {"report": {"summary": "dropped the zero check"}}

            reviewer_choice = {"provider": "opencode", "label": "OpenCode", "model": "m-test", "independent": True}
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(transport, "adapter_for", return_value=adapter),
                mock.patch.object(transport, "execute", side_effect=fake_transport_execute),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = mod.cli(
                    ["--workspace", str(self.root), "--files", "calc.py", "--test-cmd", TEST_CMD, "--json"],
                    choose_reviewer=self.reviewer(reviewer_choice),
                )
            return code, json.loads(out.getvalue()), err.getvalue(), recorded

        code, report, err, recorded = run_with_adapter("opencode")
        self.assertEqual(0, code, err)
        self.assertEqual("simplified", report["status"])
        self.assertEqual(1, len(recorded))
        self.assertIn("Return only one JSON object", recorded[0])

        code, report, err, recorded = run_with_adapter("claude")
        self.assertEqual(0, code, err)
        self.assertEqual("simplified", report["status"])
        self.assertEqual(1, len(recorded))
        self.assertNotIn("Return only one JSON object", recorded[0])

    def test_failed_provider_exit_is_model_failed(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        failed = {"report": {"summary": "simplified"}, "exit_code": 1, "timed_out": False}
        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(
                lambda ws: (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8"), result=failed
            ),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("no_safe_simplification", report["status"])
        self.assertEqual("model_failed", report["reason"])
        self.assertIn("1", report["detail"])
        self.assertEqual(MUL_CHANGE, (self.root / "calc.py").read_text(encoding="utf-8"))

    def test_apply_refuses_when_a_scoped_file_was_deleted(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        (self.root / "side.py").write_text("X = 1\n", encoding="utf-8")

        def edit_and_delete(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (self.root / "side.py").unlink()

        code, out, _ = self.run_cli(
            "--files",
            "calc.py",
            "side.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(edit_and_delete),
        )
        self.assertEqual(2, code)
        report = json.loads(out)
        self.assertIn("side.py", report["error"])
        self.assertEqual(MUL_CHANGE, (self.root / "calc.py").read_text(encoding="utf-8"))

    def test_saved_patch_applies_a_binary_edit(self):
        original = b"one\ntwo\nthree\n\x00\n"
        simplified = b"one\n\x00\n"
        (self.root / "sample.dat").write_bytes(original)
        code, out, err = self.run_cli(
            "--files",
            "sample.dat",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(lambda ws: (ws / "sample.dat").write_bytes(simplified)),
        )
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual("simplified", report["status"])
        subprocess.run(report["apply"]["command"], cwd=self.root, check=True, capture_output=True)
        self.assertEqual(simplified, (self.root / "sample.dat").read_bytes())

    def test_failed_apply_write_leaves_the_checkout_unchanged(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        (self.root / "side.py").write_text("X = 1\n\nY = 2\n", encoding="utf-8")

        def edit_both(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (ws / "side.py").write_text("X = 1\n", encoding="utf-8")

        real = Path.write_bytes

        def failing(path, data):
            if path == self.root / "side.py":
                raise PermissionError("denied")
            return real(path, data)

        with mock.patch.object(Path, "write_bytes", failing):
            code, out, _ = self.run_cli(
                "--files",
                "calc.py",
                "side.py",
                "--test-cmd",
                TEST_CMD,
                "--apply",
                "--json",
                execute=self.fake_execute(edit_both),
            )
        self.assertEqual(2, code)
        self.assertIn("side.py", json.loads(out)["error"])
        self.assertEqual(MUL_CHANGE, (self.root / "calc.py").read_text(encoding="utf-8"))
        self.assertEqual("X = 1\n\nY = 2\n", (self.root / "side.py").read_text(encoding="utf-8"))

    def test_4522_next_reload_files_only_when_apply_wrote_files(self):
        (self.root / "calc.py").write_text(MUL_CHANGE, encoding="utf-8")
        (self.root / "side.py").write_text("if True:\n    X = 1\nelse:\n    X = 1\n", encoding="utf-8")

        def edit_both(ws: Path):
            (ws / "calc.py").write_text(SIMPLIFIED_CALC, encoding="utf-8")
            (ws / "side.py").write_text("X = 1\n", encoding="utf-8")

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "side.py",
            "--test-cmd",
            TEST_CMD,
            "--json",
            execute=self.fake_execute(edit_both),
        )
        self.assertEqual(0, code, err)
        self.assertEqual({"action": "none"}, json.loads(out)["next"])

        code, out, err = self.run_cli(
            "--files",
            "calc.py",
            "side.py",
            "--test-cmd",
            TEST_CMD,
            "--apply",
            "--json",
            execute=self.fake_execute(edit_both),
        )
        self.assertEqual(0, code, err)
        applied = json.loads(out)
        self.assertEqual(["calc.py", "side.py"], applied["modified_files"])
        self.assertEqual({"action": "reload_files", "files": ["calc.py", "side.py"]}, applied["next"])


if __name__ == "__main__":
    unittest.main()
