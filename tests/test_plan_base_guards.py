"""Each guard's example is checked against the original code before the plan is approved.

A guard says behavior already works and names the test that shows it. The regression proof checks that only
after the Builder ran, so a guard naming an existing test that fails on the original code cost a whole repair
loop. That test is now run on the original commit when the draft is installed, and such a guard goes back to
the Planner as a plan correction, before approval.
"""

import copy
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_goal_lifecycle as lifecycle
import autocode_plan_base_guards as base_guards
import autocode_plan_defects as plan_defects
from goal_fixtures import body

PRODUCT = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a + b  # the bug the plan fixes\n"
TESTS = (
    "import unittest\n\nfrom calc import add, sub\n\n\n"
    "class CalcTest(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(3, add(1, 2))\n\n"
    "    def test_sub(self):\n        self.assertEqual(2, sub(3, 1))\n"
)


def plan(*methods):
    value = body()
    rows = [
        {"id": f"C{number}", "criterion": f"Check {number} holds", "verification_method": method, "human_review": False}
        for number, method in enumerate(methods, 1)
    ]
    value["acceptance_criteria"] = rows
    value["milestones"][0]["acceptance_criteria"] = [row["id"] for row in rows]
    return value


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        base_guards.clear()
        self.addCleanup(base_guards.clear)
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "tests").mkdir()
        (self.root / "calc.py").write_text(PRODUCT)
        (self.root / "tests" / "__init__.py").write_text("")
        (self.root / "tests" / "test_calc.py").write_text(TESTS)
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        self.base = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()

    def state(self):
        return {
            "version": 3,
            "task_id": "task-guards",
            "task": "Fix subtraction",
            "workspace": str(self.root),
            "base_commit": self.base,
            "status": "RUNNING",
            "next_stage": "draft_plan",
            "settings": {"joint_planning": True},
            "answers": {},
            "user_events": [],
        }


class ObserveTests(WorkspaceCase):
    def test_a_guard_whose_existing_test_fails_on_the_original_code_is_found(self):
        found = base_guards.observe(
            self.state(),
            plan(
                "guard: test_add",  # exists and passes: right
                "guard: test_sub",  # exists and fails on the original code
                "guard: test_subtraction_is_commutative_enough",  # a new test the Builder writes
                "guard: test_c4_subtraction_keeps_working",  # a new test named after its criterion
                "test: test_sub",  # a test: criterion is new behavior; nothing to check today
            ),
        )
        self.assertEqual(["C2"], [row["id"] for row in found])
        [failing] = found
        self.assertEqual("test_sub", failing["test"])
        self.assertTrue(failing["failed"] and all("test_sub" in test for test in failing["failed"]))
        self.assertIn(self.base[:12], failing["detail"])
        # The output and the command-supervision receipts are retained beside each other.
        output = Path(failing["detail"].rsplit("(output ", 1)[1].rstrip(")"))
        self.assertTrue(output.is_file())
        self.addCleanup(shutil.rmtree, output.parent, True)
        self.assertTrue(list((output.parent / "command-supervision").glob("*/supervision.json")))

    def test_a_parametrized_guard_looks_up_its_defining_function_and_checks_its_own_case(self):
        (self.root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
        (self.root / "tests" / "test_calc.py").write_text(
            "import pytest\nfrom calc import sub\n\n\n"
            "@pytest.mark.parametrize(('a', 'b', 'expected'), [\n"
            "    pytest.param(3, 0, 3, id='empty cart'),\n"
            "    pytest.param(3, 1, 2, id='plain'),\n"
            "    pytest.param(3, 1, 2, id='positive subtrahend'),\n"
            "    pytest.param(3, 1, 2, id='price<0'),\n"
            "    pytest.param(3, 1, 2, id='price<x>'),\n"
            "])\n"
            "def test_total(a, b, expected):\n"
            "    assert sub(a, b) == expected\n"
        )
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "parametrized"], check=True)
        state = {
            **self.state(),
            "base_commit": "HEAD",
            "settings": {"protected_tests": {"command": f"{sys.executable} -m pytest"}},
        }
        fake_output = self.root / "pytest-output.txt"
        fake_output.write_text("pytest simulated output\n")
        fake_run = {
            "framework": "pytest",
            "command": "pytest -q tests/test_calc.py",
            "results": {
                "complete": True,
                "passed": ["tests/test_calc.py::test_total[empty cart]"],
                "failed": [
                    "tests/test_calc.py::test_total[plain]",
                    "tests/test_calc.py::test_total[positive subtrahend]",
                    "tests/test_calc.py::test_total[price<0]",
                    "tests/test_calc.py::test_total[price<x>]",
                ],
                "skipped": [],
            },
            "output": str(fake_output),
        }
        has_pytest = importlib.util.find_spec("pytest") is not None
        for bad_guard, bad_name in (
            ("guard: test_total[plain]", "test_total[plain]"),
            ("guard: test_total[positive subtrahend]", "test_total[positive subtrahend]"),
            ("guard: test_total[price<0]", "test_total[price<0]"),
            ("guard: test_total[price<x>]", "test_total[price<x>]"),
        ):
            with self.subTest(bad_guard=bad_guard):
                base_guards.clear()
                if has_pytest:
                    found = base_guards.observe(state, plan("guard: test_total[empty cart]", bad_guard))
                    output = Path(found[0]["detail"].rsplit("(output ", 1)[1].rstrip(")"))
                    self.addCleanup(shutil.rmtree, output.parent, True)
                else:
                    with patch.object(base_guards, "_run", return_value=fake_run) as mocked:
                        found = base_guards.observe(state, plan("guard: test_total[empty cart]", bad_guard))
                    self.assertEqual(["tests/test_calc.py"], mocked.call_args.args[3])
                self.assertEqual([(row["id"], row["test"]) for row in found], [("C2", bad_name)])

    @unittest.skipIf(shutil.which("go") is None, "requires Go")
    def test_go_subtest_guards_with_punctuation_check_only_their_own_subtest(self):
        go_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, go_root, True)
        (go_root / "go.mod").write_text("module example.com/parser\n\ngo 1.21\n")
        (go_root / "parser_test.go").write_text(
            'package parser\n\nimport "testing"\n\n'
            "func TestParser(t *testing.T) {\n"
            '\tt.Run("valid", func(t *testing.T) {})\n'
            '\tt.Run("valid?", func(t *testing.T) { t.Fatal("broken") })\n'
            '\tt.Run("price<=0", func(t *testing.T) {})\n'
            '\tt.Run("price<0", func(t *testing.T) { t.Fatal("broken") })\n'
            '\tt.Run("price<x>", func(t *testing.T) { t.Fatal("broken") })\n'
            '\tt.Run("nested::leaf", func(t *testing.T) { t.Fatal("broken") })\n'
            "}\n"
        )
        git = ["git", "-C", str(go_root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run(["git", "init", "-q", str(go_root)], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        state = {**self.state(), "workspace": str(go_root), "base_commit": "HEAD"}
        found = base_guards.observe(
            state,
            plan(
                "guard: TestParser/valid",
                "guard: TestParser/valid?",
                "guard: TestParser/price<=0",
                "guard: TestParser/price<0",
                "guard: TestParser/price<x>",
                "guard: TestParser/nested::leaf",
            ),
        )
        self.assertEqual(
            [
                ("C2", "TestParser/valid?"),
                ("C4", "TestParser/price<0"),
                ("C5", "TestParser/price<x>"),
                ("C6", "TestParser/nested::leaf"),
            ],
            [(row["id"], row["test"]) for row in found],
        )
        for row in found:
            output = Path(row["detail"].rsplit("(output ", 1)[1].rstrip(")"))
            self.addCleanup(shutil.rmtree, output.parent, True)

    def test_a_guard_whose_existing_test_this_host_skips_is_found(self):
        # #4459: a test that needs a Linux systemd and SSH host skips on a Mac, so no proof can pass there.
        (self.root / "tests" / "test_host.py").write_text(
            "import unittest\n\n\nclass HostTest(unittest.TestCase):\n"
            "    @unittest.skip('needs a systemd user manager')\n"
            "    def test_worker_survives_restart(self):\n        pass\n"
        )
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "host test"], check=True)
        state = {**self.state(), "base_commit": "HEAD"}
        draft = plan("guard: test_add", "guard: test_worker_survives_restart")
        [skipped] = base_guards.observe(state, draft)
        self.assertEqual(("C2", "test_worker_survives_restart"), (skipped["id"], skipped["test"]))
        self.assertTrue(skipped["skipped"])
        question = base_guards.defect(state, draft)
        self.assertEqual(["C2"], plan_defects.named_parts(question, draft))
        self.assertIn("this host skips", question["question"])
        self.assertIn("Guard a test that runs on this host", question["options"])

    def test_nothing_is_observed_without_an_original_commit_or_guards(self):
        no_base = {**self.state(), "base_commit": None}
        self.assertEqual([], base_guards.observe(no_base, plan("guard: test_sub")))
        self.assertEqual([], base_guards.observe(self.state(), plan("test: test_c1_subtracts")))
        self.assertIsNone(base_guards.defect(self.state(), plan("guard: test_add")))

    def test_a_run_that_cannot_report_results_decides_nothing(self):
        # The original test file does not load: no per-test result can refute the guard, so the proof decides.
        (self.root / "tests" / "test_calc.py").write_text(TESTS + "\ndef broken(:\n")
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "commit", "-qam", "broken"], check=True)
        state = {**self.state(), "base_commit": "HEAD"}
        self.assertEqual([], base_guards.observe(state, plan("guard: test_sub")))

    def test_source_uncertainty_decides_nothing_and_names_the_live_workspace(self):
        receipt = {
            "error": None,
            "timed_out": False,
            "results": {"complete": True, "passed": ["tests.test_calc.CalcTest.test_sub"], "failed": []},
            "source_binding_required": True,
        }
        with patch.object(base_guards.verify, "run_suite", return_value=receipt) as run:
            self.assertIsNone(base_guards._run(self.state(), self.root, self.base, ["tests/test_calc.py"]))
        self.assertEqual(str(self.root), str(run.call_args.kwargs["source_workspace"]))

    def test_the_question_names_each_criterion_and_what_the_original_code_showed(self):
        draft = plan("guard: test_sub", "guard: test_add")
        question = base_guards.defect(self.state(), draft)
        self.assertEqual((base_guards.QUESTION_ID, plan_defects.KIND), (question["id"], question["kind"]))
        self.assertEqual(["C1"], plan_defects.named_parts(question, draft))
        self.assertIn("test_sub", question["why"])
        self.assertIn("fails", question["why"])

    def test_an_ambiguous_bare_guard_is_caught_before_approval_and_accepted_once_qualified(self):
        (self.root / "tests" / "test_other.py").write_text(
            "import unittest\n\nfrom calc import add\n\n\n"
            "class OtherTest(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(3, add(1, 2))\n"
        )
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "duplicate test_add"], check=True)
        state = {**self.state(), "base_commit": "HEAD"}
        ambiguous_draft = plan("guard: test_add")
        [found] = base_guards.observe(state, ambiguous_draft)
        output = Path(found["detail"].rsplit("(output ", 1)[1].rstrip(")"))
        self.addCleanup(shutil.rmtree, output.parent, True)
        self.assertEqual(("C1", "test_add"), (found["id"], found["test"]))
        self.assertEqual(2, len(found["ambiguous"]))
        question = base_guards.defect(state, ambiguous_draft)
        self.assertEqual(["C1"], plan_defects.named_parts(question, ambiguous_draft))
        self.assertIn("more than one existing test", question["question"])
        for tid in found["ambiguous"]:
            self.assertIn(tid, question["why"])

        # Mixed failed + ambiguous + skipped rows must report every defective criterion ID in one pass
        # so SINGLE_ROUND_IDS does not stall Draft 2.
        mixed_draft = plan("guard: test_add", "guard: test_sub", "guard: test_skip")
        mixed_two = base_guards.question(
            [found, {"id": "C3", "test": "test_skip", "skipped": ["tests.t.T.test_skip"], "detail": "skips C3"}]
        )
        self.assertEqual(["C1", "C3"], plan_defects.named_parts(mixed_two, mixed_draft))
        self.assertIn("more than one existing test", mixed_two["question"])
        self.assertIn("this host skips", mixed_two["question"])
        self.assertIn("skips C3", mixed_two["why"])

        mixed_three = base_guards.question(
            [
                found,
                {"id": "C2", "test": "test_sub", "failed": ["tests.t.T.test_sub"], "detail": "fails C2"},
                {"id": "C3", "test": "test_skip", "skipped": ["tests.t.T.test_skip"], "detail": "skips C3"},
            ]
        )
        self.assertEqual(["C1", "C2", "C3"], plan_defects.named_parts(mixed_three, mixed_draft))
        self.assertIn("fails C2", mixed_three["why"])
        self.assertIn("skips C3", mixed_three["why"])

        # Mixed-outcome ambiguous guards annotate failed/skipped candidates (and note when none passed);
        # single-owner parametrized variants are never flagged ambiguous.
        fake_mixed = {
            "framework": "pytest",
            "command": "pytest -q",
            "results": {
                "complete": True,
                "passed": [
                    "tests/test_calc.py::test_add",
                    "tests/test_calc.py::test_total[a]",
                    "tests/test_calc.py::test_total[b]",
                ],
                "failed": ["tests/test_other.py::test_add", "tests/test_calc.py::test_sub"],
                "skipped": ["tests/test_other.py::test_sub"],
            },
            "output": str(self.root / "mixed.log"),
        }
        (self.root / "tests" / "test_other.py").write_text("def test_add(): pass\ndef test_sub(): pass\n")
        (self.root / "tests" / "test_calc.py").write_text(
            "def test_add(): pass\ndef test_sub(): pass\ndef test_total(): pass\n"
        )
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "mixed outcomes"], check=True)
        base_guards.clear()
        with patch.object(base_guards, "_run", return_value=fake_mixed):
            observed = base_guards.observe(state, plan("guard: test_add", "guard: test_sub", "guard: test_total"))
        self.assertEqual(["C1", "C2"], [row["id"] for row in observed])
        self.assertIn("tests/test_other.py::test_add (failed)", observed[0]["detail"])
        self.assertNotIn("none passed", observed[0]["detail"])
        self.assertIn("tests/test_calc.py::test_sub (failed)", observed[1]["detail"])
        self.assertIn("tests/test_other.py::test_sub (skipped)", observed[1]["detail"])
        self.assertIn("none passed on the original code", observed[1]["detail"])

        # Restore original two-passing-unittest commit and verify qualifying resolves the ambiguity.
        subprocess.run([*git, "reset", "--hard", "HEAD~1"], check=True)
        base_guards.clear()
        qualified_draft = plan(f"guard: {found['ambiguous'][0]}")
        self.assertEqual([], base_guards.observe(state, qualified_draft))

        # Installing the ambiguous draft sends it back to draft_plan without queuing a person question.
        current = copy.deepcopy(state)
        lifecycle.install_draft(current, ambiguous_draft, origin="planner_draft")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        self.assertEqual("none", lifecycle.human.evaluate(current))

    @unittest.skipIf(shutil.which("cargo") is None, "requires Cargo")
    def test_ambiguous_cargo_guard_is_caught_and_file_qualified_guard_passes(self):
        rust_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, rust_root, True)
        (rust_root / "Cargo.toml").write_text('[package]\nname = "cmp"\nversion = "0.1.0"\nedition = "2021"\n')
        (rust_root / "src").mkdir()
        (rust_root / "src" / "lib.rs").write_text("pub fn same(a: i32, b: i32) -> bool { a == b }\n")
        (rust_root / "tests").mkdir()
        (rust_root / "tests" / "test_a.rs").write_text("#[test]\nfn test_eq() { assert!(cmp::same(1, 1)); }\n")
        (rust_root / "tests" / "test_b.rs").write_text("#[test]\nfn test_eq() { assert!(cmp::same(2, 2)); }\n")
        git = ["git", "-C", str(rust_root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run(["git", "init", "-q", str(rust_root)], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        state = {**self.state(), "workspace": str(rust_root), "base_commit": "HEAD"}
        [found] = base_guards.observe(state, plan("guard: test_eq"))
        self.assertEqual(
            ["tests/test_a.rs::test_eq", "tests/test_b.rs::test_eq"],
            found["ambiguous"],
        )
        output = Path(found["detail"].rsplit("(output ", 1)[1].rstrip(")"))
        self.addCleanup(shutil.rmtree, output.parent, True)
        self.assertEqual([], base_guards.observe(state, plan("guard: tests/test_b.rs::test_eq")))


class InstallTests(WorkspaceCase):
    def corrections(self, current):
        return [e for e in current["user_events"] if e.get("settled_as") == plan_defects.KIND]

    def test_a_guard_the_original_code_contradicts_goes_back_to_the_planner_before_approval(self):
        current = self.state()
        lifecycle.install_draft(current, plan("guard: test_add", "guard: test_sub"), origin="planner_draft")
        self.assertEqual(("RUNNING", "draft_plan"), (current["status"], current["next_stage"]))
        self.assertEqual("none", lifecycle.human.evaluate(current))
        [event] = self.corrections(current)
        self.assertEqual((base_guards.QUESTION_ID, ["C2"]), (event["question_id"], event["plan_parts"]))
        self.assertIn("test_sub", event["text"])
        self.assertIn("fails", event["question"]["why"])
        self.assertEqual([], current["goal_contract"]["body"]["open_blocking_questions"])

    def test_guards_the_original_code_supports_reach_approval_unchanged(self):
        current = self.state()
        draft = plan("guard: test_add", "guard: test_subtraction_of_zero", "test: test_c3_subtracts")
        lifecycle.install_draft(current, copy.deepcopy(draft), origin="planner_draft")
        self.assertEqual([], self.corrections(current))

    def test_original_test_files_uses_git_grep_and_skips_unrelated_test_files(self):
        # #4487: looking up named guards uses git grep -I -l -z -F on base and only reads matching files.
        for idx in range(5):
            (self.root / "tests" / f"test_extra_{idx}.py").write_text("import unittest\n")
        git = ["git", "-C", str(self.root), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "more tests"], check=True)
        head = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
        real_read = base_guards.verify._read_git
        calls = []

        def spy_read(workspace, *args, **kwargs):
            calls.append(args)
            return real_read(workspace, *args, **kwargs)

        with patch.object(base_guards.verify, "_read_git", side_effect=spy_read):
            matched = base_guards.original_test_files(self.root, head, names=["test_add"])
            none_matched = base_guards.original_test_files(self.root, head, names=["test_nonexistent_guard_name"])
        self.assertEqual(["tests/test_calc.py"], list(matched))
        self.assertEqual({}, none_matched)
        shown = [args for args in calls if args and args[0] == "show"]
        self.assertEqual([("show", f"{head}:tests/test_calc.py")], shown)

    def test_install_draft_records_plan_checks_phase_timing_and_publishes_deferred_runner_progress(self):
        # #4487: plan_checks records a phase_timing span and publishes live active_runner_check progress.
        import autocode_runner_check as runner_check

        current = self.state()
        run_dir = self.root / ".autocode" / "runs" / "r1"
        run_dir.mkdir(parents=True)
        persisted = []

        def save(path, payload):
            persisted.append(copy.deepcopy(payload.get("active_runner_check")))

        with runner_check.track(current, run_dir, "draft_plan", "Checking the completed report", save, deferred=True):
            lifecycle.install_draft(
                current,
                plan("guard: test_subtraction_of_zero"),
                origin="planner_draft",
                record={"stage": "draft_plan"},
            )
        phases = [row["provenance"]["phase"] for row in current.get("efficiency_observations", [])]
        self.assertIn("plan_checks", phases)
        self.assertTrue(
            any(item and item.get("phase") == "plan_base_guards" for item in persisted),
            persisted,
        )


if __name__ == "__main__":
    unittest.main()
