"""A plan whose tests the regression proof would never run is refused when it is drafted (#2889).

In a polyglot repository (a Node suite in the root package.json, a Rails-style backend/ with RSpec specs) a live
plan named every proving test as an RSpec example under backend/spec/. The suite the proof used could not run
them, and that surfaced only after a Builder and a Tester round. tools/autocode_plan_test_suite.py
"""

from __future__ import annotations

import sys
import unittest

import autocode_goal_lifecycle as lifecycle
import autocode_native_test_names as native_test_names
import autocode_plan_test_suite as plan_test_suite
import autocode_verify as verify
import goal_fixtures
from autocode_test_framework import Framework

from tests.test_verify import Project

POLYGLOT = {
    "package.json": '{"name": "site", "scripts": {"test": "node --test frontend/scripts/routing.test.mjs"}}\n',
    "frontend/scripts/routing.mjs": "export const route = () => '/staging';\n",
    "frontend/scripts/routing.test.mjs": "import test from 'node:test';\ntest('routes', () => {});\n",
    "backend/Gemfile": "source 'https://rubygems.org'\ngem 'rspec'\n",
    "backend/app/grader.rb": "class Grader\nend\n",
    "backend/spec/requests/existing_spec.rb": "RSpec.describe 'existing' do\n  it('runs') { }\nend\n",
}
SPEC = "backend/spec/requests/grader_spec.rb"
NODE_TEST = "frontend/scripts/routing.test.mjs"
PYTHON_TEST = "import unittest\n\n\nclass SmokeTest(unittest.TestCase):\n    def test_adds(self):\n        self.assertEqual(2, 1 + 1)\n"
# What the live backend/ also held (2026-11-14): RSpec's own files, a package.json for its assets, and
# Python test modules at its root, under tests/ and beside the specs.
RAILS_WITH_PYTHON_TESTS = {
    "backend/.rspec": "--require spec_helper\n",
    "backend/spec/spec_helper.rb": "RSpec.configure { |config| config.order = :random }\n",
    "backend/package.json": '{"name": "assets", "private": true}\n',
    "backend/test_exercise_generator.py": PYTHON_TEST,
    "backend/tests/engine/test_smoke.py": PYTHON_TEST,
    "backend/spec/test_contract.py": PYTHON_TEST,
}


def plan(*paths):
    body = goal_fixtures.body()
    body["open_blocking_questions"] = []
    body["milestones"][0]["affected_paths"] = ["backend/app/grader.rb", *paths]
    return body


class KindTests(unittest.TestCase):
    def test_a_test_file_is_judged_by_its_name(self):
        for path, kind in (
            ("tests/test_grader.py", "python"),
            ("pkg/grader_test.py", "python"),
            ("pkg/grader_test.go", "go"),
            (SPEC, "ruby"),
            ("web/src/a.test.tsx", "javascript"),
            ("web/test/a.spec.cjs", "javascript"),
            ("tests/conftest.py", None),
            ("backend/spec/spec_helper.rb", None),
            ("test/fixtures/data.json", None),
            ("backend/app/grader.rb", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(kind, plan_test_suite.kind(path))

    def test_the_plan_names_its_tests_in_milestones_and_the_first_task(self):
        body = plan(f"./{SPEC}", "backend/spec/spec_helper.rb", "/abs/x_test.go", "../up/a_spec.rb", "")
        body["initial_task"] = {"affected_paths": [NODE_TEST, "backend/spec/"]}
        self.assertEqual([SPEC, NODE_TEST], plan_test_suite.planned_tests(body))


class CheckTests(unittest.TestCase):
    def repository(self, files=POLYGLOT):
        project = Project(files)
        self.addCleanup(project.close)
        return project

    def state(self, project, **settings):
        return {
            "task": "Fix the grader",
            "workspace": str(project.root),
            "settings": settings,
            "answers": {},
            "user_events": [],
            "brief_feedback": [],
        }

    def test_specs_inside_the_project_with_their_own_suite_are_run_by_it(self):
        project = self.repository()
        lifecycle.validate_body(self.state(project), plan(SPEC), ready=True)

    def test_specs_of_a_ruby_project_that_carries_python_tests_are_run_by_its_own_suite(self):
        # backend/ was read as a pytest project, so every plan that named a spec there was refused: three
        # Planner answers in a row on a live run, which then paused for the person.
        project = self.repository({**POLYGLOT, **RAILS_WITH_PYTHON_TESTS})
        lifecycle.validate_body(self.state(project), plan(SPEC), ready=True)
        lifecycle.validate_body(self.state(project), plan(NODE_TEST, SPEC), ready=True)

    def test_specs_no_suite_can_run_are_refused_at_install_and_at_approval(self):
        project = self.repository({path: text for path, text in POLYGLOT.items() if path != "backend/Gemfile"})
        state = {**self.state(project), "task_id": "task-1", "version": 3, "status": "RUNNING"}
        refusal = (
            r"The regression proof would never run the plan's tests backend/spec/requests/grader_spec\.rb: it runs "
            r"the plan's tests with the node suite `npm test --silent`, which runs JavaScript or TypeScript tests, "
            r"and a test of another kind with the suite of the project directory around it, and no such directory "
            r"has a suite that runs these"
        )
        with self.assertRaisesRegex(ValueError, refusal):
            lifecycle.install_draft(state, plan(SPEC), origin="finalize_plan")
        self.assertNotIn("goal_contract", state)
        with self.assertRaisesRegex(ValueError, refusal):
            lifecycle.validate_body(self.state(project), plan(SPEC), ready=True)

    def test_specs_beside_tests_the_root_suite_runs_are_proven_by_their_own_projects_suite(self):
        # The root's suite runs the Node test and backend/'s own suite the spec (autocode_companion_tests).
        project = self.repository()
        lifecycle.validate_body(self.state(project), plan(NODE_TEST, SPEC), ready=True)
        lifecycle.validate_body(self.state(project), plan(NODE_TEST), ready=True)
        # Without a suite in backend/ nothing would run the spec beside the Node test.
        project = self.repository({path: text for path, text in POLYGLOT.items() if path != "backend/Gemfile"})
        with self.assertRaisesRegex(ValueError, r"never run the plan's tests backend/spec/requests/grader_spec\.rb:"):
            lifecycle.validate_body(self.state(project), plan(NODE_TEST, SPEC), ready=True)

    def test_tests_in_a_directory_with_no_manifest_are_run_by_the_suite_found_there(self):
        # A Python backend with code and tests but no manifest, below a Node root. The proof finds where such
        # tests load by running them (autocode_test_homes), so the plan check looks in the same directories:
        # it refused every plan that named a test there, and the Planner could not settle that.
        python = {"backend/app/grader.py": "def grade():\n    return 1\n", "backend/tests/test_smoke.py": PYTHON_TEST}
        seed = {path: text for path, text in POLYGLOT.items() if not path.startswith("backend/")}
        project = self.repository({**seed, **python})
        for tests in (["backend/tests/test_grader.py"], [NODE_TEST, "backend/tests/unit/test_grader.py"]):
            with self.subTest(tests=tests):
                lifecycle.validate_body(self.state(project), plan(*tests), ready=True)
        # A directory around the planned test with no suite of its kind is still refused.
        with self.assertRaisesRegex(ValueError, r"never run the plan's tests docs/tests/test_notes\.py:"):
            lifecycle.validate_body(self.state(project), plan("docs/tests/test_notes.py"), ready=True)

    def test_helpers_and_fixtures_are_not_judged(self):
        project = self.repository({path: text for path, text in POLYGLOT.items() if path != "backend/Gemfile"})
        lifecycle.validate_body(self.state(project), plan("backend/spec/spec_helper.rb"), ready=True)

    def test_the_persons_commands_scope_or_edit_and_a_design_job_are_not_judged(self):
        project = self.repository({path: text for path, text in POLYGLOT.items() if path != "backend/Gemfile"})
        body = plan(SPEC)
        for regression in ({"test_command": "cd backend && rspec"}, {"regression_command": "rspec"}):
            with self.subTest(regression=regression):
                plan_test_suite.check(self.state(project, regression=regression), body)
        plan_test_suite.check(self.state(project), body, origin=native_test_names.USER_EDIT)
        plan_test_suite.check({**self.state(project), "workflow": {"kind": "design"}}, body)
        plan_test_suite.check({**self.state(project), "workspace": None}, body)

    def test_a_runner_of_no_known_kind_may_run_any_test(self):
        found = type("Framework", (), {"name": "make", "suite": "make test"})()
        self.assertEqual([], plan_test_suite.problems(None, found, [SPEC], lambda directory: None))
        self.assertEqual([], plan_test_suite.problems(None, None, [SPEC], lambda directory: None))

    def test_a_package_run_does_not_look_around_the_tests(self):
        project = self.repository()
        node = type("Framework", (), {"name": "node", "suite": "npm test"})()
        detect = lambda directory: None  # noqa: E731
        self.assertEqual([SPEC], plan_test_suite.problems(project.root, node, [SPEC], detect, scoped=True))


if __name__ == "__main__":
    unittest.main()


MINITEST = {
    "lib/pager.rb": "def page_count(total, size) = total / size\n",
    "test/pager_test.rb": "require 'minitest/autorun'\nclass PagerTest < Minitest::Test\n  def test_exact\n  end\nend\n",
}


def named(method, *paths):
    body = plan(*paths)
    body["acceptance_criteria"][0]["verification_method"] = method
    return body


class NamedCasesTests(unittest.TestCase):
    """A test: or guard: criterion on a runner that reports only an exit code is refused when it is drafted.

    A live Ruby Minitest bug fix (2026-11-13) planned test: criteria, built and tested them, and then ended
    with the proof unable to match any test to them; the Resolver asked the person how to prove it.
    """

    def state(self, files):
        project = Project(files)
        self.addCleanup(project.close)
        return CheckTests.state(self, project)

    def test_a_named_criterion_on_an_exit_code_runner_goes_back_to_the_planner(self):
        make = {
            "pager.sh": "page_count() { echo 1; }\n",
            "tests/test_pager.sh": ". ./pager.sh\n",
            "Makefile": "test:\n\tsh tests/test_pager.sh\n",
        }
        refusal = (
            r"Criteria C1 name a test after test: or guard:, but this project's tests run with the make suite "
            r"`make test`, which reports only whether the whole run passed.*Write each of them without "
            r"test: or guard:, as the command that runs its test file"
        )
        for method in ("test: test_partial_page_counted", "guard: test_exact"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, refusal):
                lifecycle.validate_body(self.state(make), named(method, "tests/test_pager.sh"), ready=True)

        opaque_npm = {
            "package.json": '{"devDependencies": {"jest": "^29.0.0"}, "scripts": {"test": "react-scripts test"}}',
            "src/pager.js": "exports.p = 1;\n",
            "tests/pager.test.js": "test('ok', () => {});\n",
        }
        opaque_refusal = r"Criteria C1 name a test after test: or guard:.*`npm test --silent`, which reports only whether the whole run passed"
        with self.assertRaisesRegex(ValueError, opaque_refusal):
            lifecycle.validate_body(self.state(opaque_npm), named("test: ok", "tests/pager.test.js"), ready=True)
        # An opaque npm wrapper allows command guards (matching command_guards.usable).
        lifecycle.validate_body(
            self.state(opaque_npm), named("guard: run `npm test --silent`", "tests/pager.test.js"), ready=True
        )

    def test_test_code_no_runner_reads_is_judged_as_an_exit_code_runner(self):
        shell = {"pager.sh": "page_count() { echo 1; }\n", "tests/test_pager.sh": ". ./pager.sh\n"}
        with self.assertRaisesRegex(
            ValueError, r"this project's tests run with no runner AutoCode reads, so it could.*run `\./run_tests\.sh`"
        ):
            lifecycle.validate_body(self.state(shell), named("test: test_partial", "tests/test_pager.sh"), ready=True)

    def test_the_same_criterion_as_the_command_that_runs_its_test_file_is_accepted(self):
        method = "`ruby test/pager_test.rb` fails on the original code and passes with the fix"
        lifecycle.validate_body(self.state(MINITEST), named(method, "test/pager_test.rb"), ready=True)

    def test_a_runner_with_per_test_results_or_none_detected_keeps_named_criteria(self):
        python = {"pager.py": "def page_count(total, size):\n    return total // size\n", "tests/test_pager.py": ""}
        lifecycle.validate_body(self.state(python), named("test: test_partial", "tests/test_pager.py"), ready=True)
        lifecycle.validate_body(
            self.state(MINITEST), named("test: test_partial_page_counted", "test/pager_test.rb"), ready=True
        )
        # A new project has no runner yet; the proof detects its suite again on the changed code.
        lifecycle.validate_body(self.state({"tests/fixtures/x.json": "{}"}), named("test: test_partial"), ready=True)
        lifecycle.validate_body(self.state({"README.md": "new\n"}), named("test: test_partial"), ready=True)

    def test_a_suite_around_the_planned_tests_with_per_test_results_proves_them(self):
        # A root `make test` beside a backend/ with its own RSpec suite: the proof runs the specs there.
        project = Project({**POLYGLOT, "package.json": "{}\n", "Makefile": "test:\n\ttrue\n"})
        self.addCleanup(project.close)
        make = Framework("make", "make test")
        detect = lambda directory: verify.detect_framework(directory, python=sys.executable)  # noqa: E731
        body = named("test: test_partial", SPEC)
        self.assertIsNone(plan_test_suite.unnamed_cases(str(project.root), make, [SPEC], body, detect))
        self.assertIn(
            "make suite `make test`", plan_test_suite.unnamed_cases(str(project.root), make, [], body, detect)
        )

    def test_subfolder_maven_gradle_phpunit_and_cargo_modules_accept_named_criteria(self):
        cases = {
            "maven": (
                {
                    "README.md": "Library lives in service/.\n",
                    "service/pom.xml": "<project/>\n",
                    "service/src/main/java/example/PageCount.java": "package example; class PageCount {}\n",
                    "service/src/test/java/example/PageCountTest.java": "package example; class PageCountTest {}\n",
                },
                [
                    "service/src/main/java/example/PageCount.java",
                    "service/src/test/java/example/PageCountTest.java",
                ],
            ),
            "gradle": (
                {
                    "README.md": "Library lives in service/.\n",
                    "service/build.gradle": "plugins { id 'java' }\n",
                    "service/src/main/java/example/PageCount.java": "package example; class PageCount {}\n",
                    "service/src/test/java/example/PageCountTest.java": "package example; class PageCountTest {}\n",
                },
                [
                    "service/src/main/java/example/PageCount.java",
                    "service/src/test/java/example/PageCountTest.java",
                ],
            ),
            "phpunit": (
                {
                    "README.md": "Library lives in service/.\n",
                    "service/composer.json": '{"require-dev": {"phpunit/phpunit": "^10"}}\n',
                    "service/phpunit.xml": "<phpunit/>\n",
                    "service/src/PageCount.php": "<?php\n",
                    "service/tests/PageCountTest.php": "<?php\n",
                },
                ["service/src/PageCount.php", "service/tests/PageCountTest.php"],
            ),
            "cargo": (
                {
                    "README.md": "Crate lives in crates/core/.\n",
                    "crates/core/Cargo.toml": '[package]\nname = "core"\nversion = "0.1.0"\n',
                    "crates/core/src/lib.rs": "pub fn count() -> usize { 0 }\n",
                    "crates/core/tests/page_count.rs": "#[test]\nfn test_c1() {}\n",
                },
                ["crates/core/src/lib.rs", "crates/core/tests/page_count.rs"],
            ),
        }
        for kind_name, (files, affected) in cases.items():
            with self.subTest(kind=kind_name):
                body = named("test: test_c1_partial_page_is_counted")
                body["milestones"][0]["affected_paths"] = affected
                lifecycle.validate_body(self.state(files), body, ready=True)


SCRIPT = {"hello.py": 'print("Hello, world!")\n', "README.md": "# hello\n"}
SHELL_CHECK = 'test "$(python3 hello.py --shout)" = "HELLO, WORLD!"'


def paths(method, *affected, first_task=()):
    body = named(method)
    body["milestones"][0]["affected_paths"] = list(affected)
    if first_task:
        body["initial_task"] = {"affected_paths": list(first_task)}
    return body


class UntestedCodeTests(unittest.TestCase):
    """A plan that changes code in a project with no tests, and plans no test, goes back to the Planner.

    A live run asked to add an option to a script (2026-11-13) planned the script alone with shell commands
    as its criteria. The proof failed twice with "No regression test was added or changed", the Resolver
    asked the person to allow a test file, and the run finished after 20 stages.
    """

    refusal = (
        r"This plan changes code \(hello\.py\) and plans no test, and the project has no tests yet\. Every change "
        r"to code needs a test that fails on the original code and passes with the change.*name a new test file "
        r"in the affected_paths of the milestone that changes the code"
    )

    def state(self, files=SCRIPT, **more):
        project = Project(files)
        self.addCleanup(project.close)
        return {**CheckTests.state(self, project), **more}

    def test_code_alone_in_a_project_with_no_tests_is_refused_when_drafted(self):
        for body in (paths(SHELL_CHECK, "hello.py"), paths(SHELL_CHECK, "./hello.py", "README.md")):
            with self.subTest(paths=body["milestones"][0]["affected_paths"]):
                with self.assertRaisesRegex(ValueError, self.refusal):
                    lifecycle.validate_body(self.state(), body, ready=True)
        for kind in ("build", "bugfix"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, self.refusal):
                plan_test_suite.check(self.state(workflow={"kind": kind}), paths(SHELL_CHECK, "hello.py"))

    def test_a_planned_test_file_or_test_directory_is_enough(self):
        for body in (
            paths(SHELL_CHECK, "hello.py", "tests/test_hello.py"),
            paths(SHELL_CHECK, "hello.py", "test_hello.py"),
            paths(SHELL_CHECK, "hello.py", "tests/"),
            paths(SHELL_CHECK, "hello.py", first_task=["tests/test_hello.py"]),
        ):
            with self.subTest(paths=body["milestones"][0]["affected_paths"]):
                plan_test_suite.check(self.state(), body)

    def test_a_named_criterion_says_a_test_is_planned(self):
        lifecycle.validate_body(self.state(), paths("test: test_ac1_shout", "hello.py"), ready=True)

    def test_a_change_to_no_code_owes_no_test(self):
        site = {"index.html": "<h1>Pager</h1>\n", "styles.css": ".primary { color: #888; }\n"}
        lifecycle.validate_body(self.state(site), paths("`grep -q 0a66c2 styles.css`", "styles.css"), ready=True)
        lifecycle.validate_body(self.state(), paths("`grep -q Usage README.md`", "README.md"), ready=True)
        lifecycle.validate_body(self.state(), paths("`grep -q Usage README.md`"), ready=True)

    def test_a_project_that_has_tests_is_not_judged(self):
        # Its tests may guard the change, or already hold the failing test (first_suite.existing_repair).
        tested = {**SCRIPT, "tests/test_hello.py": "import unittest\n"}
        lifecycle.validate_body(self.state(tested), paths("`python3 -m unittest`", "hello.py"), ready=True)
        self.assertIsNone(plan_test_suite.untested_code(self.state(tested)["workspace"], paths("x", "hello.py")))

    def test_a_review_a_design_and_the_persons_own_commands_are_not_judged(self):
        body = paths(SHELL_CHECK, "hello.py")
        for kind in ("review", "discuss", "design"):
            with self.subTest(kind=kind):
                plan_test_suite.check(self.state(workflow={"kind": kind}), body)
        plan_test_suite.check(self.state(settings={"regression": {"test_command": "python3 hello.py"}}), body)
        plan_test_suite.check(self.state(), body, origin=native_test_names.USER_EDIT)


class SuiteEnvironmentPrerequisiteTests(unittest.TestCase):
    """Missing suite dependencies at the selected cwd and interpreter are detected before approval (#4624)."""

    @staticmethod
    def _humanize_files(*, addopts: str = "") -> dict[str, str]:
        ini = f'\n[tool.pytest.ini_options]\naddopts = "{addopts}"\n' if addopts else ""
        return {
            "pyproject.toml": (
                '[project]\nname = "humanize-demo"\nversion = "0.1.0"\n'
                '[dependency-groups]\ntest = ["freezegun", "pytest", "pytest-codspeed>=3.0"]\n' + ini
            ),
            "src/humanize_demo/__init__.py": "def intword(n):\n    return str(n)\n",
            "tests/test_number.py": (
                "from humanize_demo import intword\n\ndef test_intword():\n    assert intword(1) == '1'\n"
            ),
            "tests/test_time.py": (
                "import fake_freezegun_4624\n\ndef test_frozen():\n    assert fake_freezegun_4624.READY\n"
            ),
            "tests/test_bench.py": ("def test_perf(benchmark):\n    assert benchmark(lambda: 1) == 1\n"),
        }

    @staticmethod
    def _plan_body(affected=("src/humanize_demo/__init__.py", "tests/test_number.py")) -> dict:
        body = goal_fixtures.body()
        body["open_blocking_questions"] = []
        body["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "intword formats superscript values",
                "verification_method": "test: test_intword",
                "human_review": False,
            }
        ]
        body["milestones"][0]["acceptance_criteria"] = ["AC1"]
        body["milestones"][0]["affected_paths"] = list(affected)
        return body

    @staticmethod
    def _git_head(root) -> str:
        import subprocess

        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    def test_a_plan_suite_needs_its_own_environment_even_with_a_working_focused_command(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        import autocode_run_view as run_view

        project = Project(self._humanize_files())
        self.addCleanup(project.close)
        focused = f"{sys.executable} -m pytest -q tests/test_number.py"
        state = {
            "task": "Add superscript map to intword",
            "task_id": "task-4703",
            "version": 3,
            "workspace": str(project.root),
            "base_commit": self._git_head(project.root),
            "status": "RUNNING",
            "settings": {"regression": {"test_command": focused}},
            "answers": {},
            "user_events": [],
            "brief_feedback": [],
        }
        body = self._plan_body()
        self.assertEqual([], plan_test_suite.environment_prerequisites(state, body))
        body["acceptance_criteria"].append(
            {
                "id": "AC5",
                "criterion": "The project suite still passes",
                "verification_method": "suite: run `python -m pytest` in the prepared project test environment",
                "human_review": False,
            }
        )
        body["milestones"][0]["acceptance_criteria"].append("AC5")
        with patch.dict(os.environ, PATH=f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"):
            lifecycle.install_draft(state, body, origin="planner_draft")
            self.assertEqual("PAUSED_TASK_PREFLIGHT", state["status"])
            missing = run_view.view(state)["missing_prerequisites"]
            self.assertEqual(
                {"fake_freezegun_4624", "benchmark", "pytest-codspeed"}, {m["prerequisite"] for m in missing}
            )
            self.assertTrue(all(m["criteria"] == ["AC5"] and m["command"] == "python -m pytest" for m in missing))
            self.assertEqual(focused, state["settings"]["regression"]["test_command"])
            token = lifecycle.token(state["goal_contract"])
            state.update(status="AWAITING_GOAL_APPROVAL", displayed_goal=token)
            with self.assertRaisesRegex(ValueError, "fake_freezegun_4624"):
                lifecycle.approve(state, token)

        with tempfile.TemporaryDirectory() as folder:
            ready = self._create_isolated_venv(Path(folder) / "venv")
            with patch.dict(os.environ, PATH=f"{ready.parent}{os.pathsep}{os.environ['PATH']}"):
                lifecycle.approve(state, token)
                self.assertTrue(lifecycle.approved(state))
                self.assertEqual([], run_view.view(state)["missing_prerequisites"])

    def test_only_distinct_declared_python_suites_are_probed_in_their_own_directories(self):
        from unittest.mock import patch

        project = Project(
            {"one/tests/test_ok.py": "def test_ok(): pass\n", "two/tests/test_dep.py": "import fake_dep_4703\n"}
        )
        self.addCleanup(project.close)
        focused = f"cd one && {sys.executable} -m pytest"
        extra = f"cd two && {sys.executable} -m pytest"
        state = {
            "workspace": str(project.root),
            "base_commit": self._git_head(project.root),
            "settings": {"regression": {"test_command": focused}},
        }
        body = self._plan_body()
        rows = body["acceptance_criteria"]
        rows.append({"id": "manual", "verification_method": "suite: run `python -m pytest`", "human_review": True})
        for i, method in enumerate(
            (
                "compile: run `python -m pytest`",
                "guard: run `python -m pytest`",
                "Run `python -m pytest`",
                "suite: run `python -m pytest && echo done`",
                "suite: run `sh -c 'python -m pytest'`",
                "suite: run `npm test`",
            )
        ):
            rows.append({"id": f"ignored{i}", "verification_method": method})
        rows.extend(
            {"id": f"S{i}", "verification_method": f"suite: run `{cmd}`"}
            for i, cmd in enumerate((focused, extra, extra))
        )
        with patch.object(
            plan_test_suite, "missing_suite_prerequisites", wraps=plan_test_suite.missing_suite_prerequisites
        ) as probe:
            missing = plan_test_suite.environment_prerequisites(state, body)
        self.assertEqual([focused, extra], [call.args[1] for call in probe.call_args_list])
        self.assertEqual(["fake_dep_4703"], [item["prerequisite"] for item in missing])
        self.assertEqual(["S1", "S2"], missing[0]["criteria"])
        self.assertEqual(str(project.root / "two"), missing[0]["working_dir"])

    def test_detects_missing_module_and_pytest_plugin_at_selected_cwd_and_interpreter(self):
        import tempfile
        from pathlib import Path

        project = Project(self._humanize_files())
        self.addCleanup(project.close)
        base = self._git_head(project.root)
        cmd = f"{sys.executable} -m pytest -q"

        entries = plan_test_suite.missing_suite_prerequisites(project.root, cmd, base=base)
        prereqs = {row["prerequisite"] for row in entries}
        self.assertIn("fake_freezegun_4624", prereqs, entries)
        self.assertIn("benchmark", prereqs, entries)
        self.assertIn("pytest-codspeed", prereqs, entries)
        for row in entries:
            self.assertEqual(str(project.root.resolve()), row["working_dir"])
            self.assertEqual(sys.executable, row["interpreter"])
            self.assertEqual(cmd, row["command"])

        # Unrecognized plugin CLI option in pyproject.toml addopts (--codspeed) also flags pytest-codspeed.
        addopts_proj = Project(self._humanize_files(addopts="--codspeed"))
        self.addCleanup(addopts_proj.close)
        addopts_entries = plan_test_suite.missing_suite_prerequisites(
            addopts_proj.root, cmd, base=self._git_head(addopts_proj.root)
        )
        addopts_prereqs = {row["prerequisite"] for row in addopts_entries}
        self.assertIn("--codspeed", addopts_prereqs, addopts_entries)
        self.assertIn("pytest-codspeed", addopts_prereqs, addopts_entries)

        # Subpackage working directory (cd packages/sub && ...).
        sub_proj = Project(
            {
                "README.md": "monorepo\n",
                "packages/sub/pyproject.toml": '[project]\nname = "sub"\n',
                "packages/sub/sub.py": "VAL = 1\n",
                "packages/sub/tests/test_sub.py": "import fake_sub_dep_4624\ndef test_s():\n    assert fake_sub_dep_4624\n",
            }
        )
        self.addCleanup(sub_proj.close)
        sub_cmd = f"cd packages/sub && {sys.executable} -m pytest -q"
        sub_entries = plan_test_suite.missing_suite_prerequisites(
            sub_proj.root, sub_cmd, base=self._git_head(sub_proj.root)
        )
        self.assertEqual({"fake_sub_dep_4624"}, {row["prerequisite"] for row in sub_entries}, sub_entries)
        self.assertEqual(str((sub_proj.root / "packages" / "sub").resolve()), sub_entries[0]["working_dir"])

        # Unittest suite missing dependency (detected without executing test methods).
        marker = Path(tempfile.mkdtemp(prefix="ut-no-exec-")) / "ran.txt"
        self.addCleanup(
            lambda: marker.parent.exists() and __import__("shutil").rmtree(marker.parent, ignore_errors=True)
        )
        ut_proj = Project(
            {
                "app.py": "X = 1\n",
                "tests/test_ok.py": (
                    f"import unittest\nfrom pathlib import Path\n"
                    f"class T(unittest.TestCase):\n"
                    f"    def test_side_effect(self):\n"
                    f"        Path({str(marker)!r}).write_text('ran')\n"
                ),
                "tests/test_dep.py": "import fake_ut_dep_4624\nimport unittest\nclass U(unittest.TestCase):\n    pass\n",
            }
        )
        self.addCleanup(ut_proj.close)
        ut_cmd = f"{sys.executable} -m unittest discover -v -s tests"
        ut_entries = plan_test_suite.missing_suite_prerequisites(
            ut_proj.root, ut_cmd, base=self._git_head(ut_proj.root)
        )
        self.assertEqual({"fake_ut_dep_4624"}, {row["prerequisite"] for row in ut_entries}, ut_entries)
        self.assertFalse(marker.exists(), "prerequisite probe must never execute test methods")

        # SyntaxError and broken workspace-owned imports (package, root module, PEP 420 namespace package)
        # are NOT misclassified as missing external prerequisites.
        broken_proj = Project(
            {
                "pyproject.toml": '[project]\nname = "broken"\n',
                "broken_pkg/__init__.py": "def oops(:\n",
                "mytool.py": "VAL = 1\n",
                "src/myns/sub/mod.py": "X = 1\n",
                "topns/mod.py": "Y = 2\n",
                "tests/test_broken.py": "from broken_pkg.missing_internal import x\ndef test_x():\n    assert x\n",
                "tests/test_root_mod.py": "from mytool.broken_sub import y\ndef test_y():\n    assert y\n",
                "tests/test_src_ns.py": "from myns.missing import Z\ndef test_z():\n    assert Z\n",
                "tests/test_top_ns.py": "from topns.missing import W\ndef test_w():\n    assert W\n",
            }
        )
        self.addCleanup(broken_proj.close)
        self.assertEqual(
            [],
            plan_test_suite.missing_suite_prerequisites(broken_proj.root, cmd, base=self._git_head(broken_proj.root)),
        )

        # Bare pytest wrapper scripts (empty or non-Python #!/bin/sh shebang) never crash or invoke /bin/sh -c.
        with tempfile.TemporaryDirectory(prefix="bare-pytest-4624-") as bindir:
            wrapper = Path(bindir) / "pytest"
            wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} -m pytest "$@"\n')
            wrapper.chmod(0o755)
            bare_entries = plan_test_suite.missing_suite_prerequisites(project.root, f"{wrapper} -q", base=base)
            self.assertIn("fake_freezegun_4624", {row["prerequisite"] for row in bare_entries}, bare_entries)
            self.assertIn("benchmark", {row["prerequisite"] for row in bare_entries}, bare_entries)
            empty_wrapper = Path(bindir) / "empty" / "pytest"
            empty_wrapper.parent.mkdir()
            empty_wrapper.write_text("")
            empty_wrapper.chmod(0o755)
            self.assertEqual(
                [], plan_test_suite.missing_suite_prerequisites(project.root, f"{empty_wrapper} -q", base=base)
            )

    @staticmethod
    def _create_isolated_venv(venv_dir):
        import subprocess
        import sysconfig
        import venv
        from pathlib import Path

        venv.EnvBuilder(symlinks=True, with_pip=False).create(venv_dir)
        vpy = Path(venv_dir) / "bin" / "python"
        sp = Path(
            subprocess.check_output(
                [str(vpy), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True
            ).strip()
        )
        (sp / "_host_pytest.pth").write_text(sysconfig.get_path("purelib") + "\n")
        (sp / "fake_freezegun_4624.py").write_text("READY = True\n")
        (sp / "fake_codspeed_plugin.py").write_text(
            "import pytest\n\n"
            "def pytest_addoption(parser):\n"
            "    parser.addoption('--codspeed', action='store_true', default=False)\n\n"
            "@pytest.fixture\n"
            "def benchmark():\n"
            "    return lambda fn: fn()\n"
        )
        dist = sp / "pytest_codspeed-3.0.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: pytest-codspeed\nVersion: 3.0.0\n")
        (dist / "entry_points.txt").write_text("[pytest11]\ncodspeed = fake_codspeed_plugin\n")
        return vpy

    def test_install_draft_and_approve_block_when_suite_deps_missing_and_allow_isolated_env(self):
        import tempfile
        from pathlib import Path

        import autocode_run_view as run_view
        import autocode_source_binding as source_binding

        project = Project(self._humanize_files())
        self.addCleanup(project.close)
        base = self._git_head(project.root)
        before_files = sorted(
            p.relative_to(project.root).as_posix() for p in project.root.rglob("*") if ".git" not in p.parts
        )

        state = {
            "task": "Add superscript map to intword",
            "task_id": "task-4624",
            "version": 3,
            "workspace": str(project.root),
            "base_commit": base,
            "status": "RUNNING",
            "settings": {"regression": {"test_command": f"{sys.executable} -m pytest -q"}},
            "answers": {},
            "user_events": [],
            "brief_feedback": [],
        }
        plan_body = self._plan_body()
        lifecycle.install_draft(state, plan_body, origin="planner_draft")

        # Must pause BEFORE AWAITING_GOAL_APPROVAL, preserve plan_task next_stage (no forced re-planning),
        # and expose exact missing prerequisites in run view.
        self.assertEqual("PAUSED_TASK_PREFLIGHT", state["status"], state)
        self.assertEqual("plan_task", state["next_stage"])
        self.assertNotEqual("AWAITING_GOAL_APPROVAL", state["status"])
        view = run_view.view(state)
        missing_names = {row["prerequisite"] for row in view["missing_prerequisites"]}
        self.assertIn("fake_freezegun_4624", missing_names, view["missing_prerequisites"])
        self.assertIn("pytest-codspeed", missing_names, view["missing_prerequisites"])
        self.assertIn("fake_freezegun_4624", state.get("stop_reason", ""))
        self.assertIn("pytest-codspeed", state.get("stop_reason", ""))
        # Never modifies/installs into the workspace and never narrows the suite command.
        after_files = sorted(
            p.relative_to(project.root).as_posix() for p in project.root.rglob("*") if ".git" not in p.parts
        )
        self.assertEqual(before_files, after_files)
        self.assertEqual(f"{sys.executable} -m pytest -q", state["settings"]["regression"]["test_command"])

        # Also honors explicit regression_command and test_root in environment_prerequisites.
        reg_state = {
            "task": "Check regression command",
            "workspace": str(project.root),
            "base_commit": base,
            "settings": {"regression": {"regression_command": f"{sys.executable} -m pytest -q tests/test_time.py"}},
        }
        self.assertIn(
            "fake_freezegun_4624",
            {r["prerequisite"] for r in plan_test_suite.environment_prerequisites(reg_state)},
        )
        rooted_state = {
            "task": "Check test_root",
            "workspace": str(project.root),
            "base_commit": base,
            "settings": {"regression": {"test_root": "tests/test_number.py", "python": sys.executable}},
        }
        self.assertEqual([], plan_test_suite.environment_prerequisites(rooted_state))

        # Even if forced to AWAITING_GOAL_APPROVAL, approve() refuses while prerequisites are missing.
        contract = state["goal_contract"]
        tok = lifecycle.token(contract)
        state["status"] = "AWAITING_GOAL_APPROVAL"
        state["displayed_goal"] = tok
        with self.assertRaisesRegex(ValueError, "fake_freezegun_4624"):
            lifecycle.approve(state, tok)

        # Supplying the declared dependencies in a real isolated venv (admissible by source_binding) allows approval cleanly.
        with tempfile.TemporaryDirectory(prefix="isolated-venv-4624-") as iso:
            iso_py = self._create_isolated_venv(Path(iso) / "venv")
            isolated_cmd = f"{iso_py} -m pytest -q"
            state_ok = {
                "task": "Add superscript map to intword",
                "task_id": "task-4624-ok",
                "version": 3,
                "workspace": str(project.root),
                "base_commit": base,
                "status": "RUNNING",
                "settings": {"regression": {"test_command": isolated_cmd}},
                "answers": {},
                "user_events": [],
                "brief_feedback": [],
            }
            lifecycle.install_draft(state_ok, self._plan_body(), origin="planner_draft")
            self.assertEqual("RESOLVER_PENDING", state_ok["status"], state_ok)
            self.assertEqual("AWAITING_GOAL_APPROVAL", state_ok["resolver_human_proposal"]["status"])
            self.assertEqual([], run_view.view(state_ok)["missing_prerequisites"])
            tok_ok = lifecycle.token(state_ok["goal_contract"])
            state_ok["status"] = "AWAITING_GOAL_APPROVAL"
            state_ok["displayed_goal"] = tok_ok
            lifecycle.approve(state_ok, tok_ok)
            self.assertTrue(lifecycle.approved(state_ok))
            # Verify the same isolated venv passes source_binding with zero external-input refusals.
            run_dir = project.root / ".autocode" / "runs" / "verify-iso"
            run_dir.mkdir(parents=True, exist_ok=True)
            baseline = verify.baseline(
                project.root, base, run_dir, framework=None, suite_command=isolated_cmd, timeout=30
            )
            self.assertEqual("passing", baseline.get("health"), baseline)
            self.assertEqual([], source_binding.reasons({"run": baseline.get("receipt")}))

    def test_unresolvable_base_commit_returns_empty_prerequisites_without_crashing(self):
        # Covers both pytest repos and unittest repos (where detect_framework inspects `git ls-tree base`).
        ut_project = Project(
            {
                "app.py": "def val():\n    return 1\n",
                "tests/test_app.py": (
                    "import unittest\nfrom app import val\n\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_val(self):\n"
                    "        self.assertEqual(1, val())\n"
                ),
            }
        )
        self.addCleanup(ut_project.close)
        bad_base = "deadbeef" * 5
        ut_body = self._plan_body(affected=("app.py", "tests/test_app.py"))
        ut_body["acceptance_criteria"][0]["verification_method"] = "test: test_val"

        self.assertEqual([], plan_test_suite.missing_suite_prerequisites(ut_project.root, None, base=bad_base))
        ut_state = {
            "task": "Update app",
            "task_id": "task-4624-bad-base-ut",
            "version": 3,
            "workspace": str(ut_project.root),
            "base_commit": bad_base,
            "status": "RUNNING",
            "settings": {},
            "answers": {},
            "user_events": [],
            "brief_feedback": [],
        }
        self.assertEqual([], plan_test_suite.environment_prerequisites(ut_state, ut_body))
        lifecycle.install_draft(ut_state, ut_body, origin="planner_draft")
        self.assertEqual("RESOLVER_PENDING", ut_state["status"], ut_state)

        project = Project(self._humanize_files())
        self.addCleanup(project.close)
        valid_base = self._git_head(project.root)
        cmd = f"{sys.executable} -m pytest -q"

        self.assertEqual([], plan_test_suite.missing_suite_prerequisites(project.root, None, base=bad_base))
        self.assertEqual([], plan_test_suite.missing_suite_prerequisites(project.root, cmd, base=bad_base))

        # The same repo with a resolvable base_commit still detects missing prerequisites.
        valid_state = {
            "task": "Add superscript map to intword",
            "workspace": str(project.root),
            "base_commit": valid_base,
            "settings": {"regression": {"test_command": cmd}},
        }
        self.assertIn(
            "fake_freezegun_4624",
            {row["prerequisite"] for row in plan_test_suite.environment_prerequisites(valid_state)},
        )

    def test_environment_prerequisites_scopes_into_nested_project_like_regression_proof(self):
        # Manifest-less monorepo (Docutils layout): docutils/ has its own pyproject.toml and conftest.py
        # beside unrelated broken sandbox/ scripts; root pytest would fail collecting sandbox/.
        monorepo = Project(
            {
                "docutils/pyproject.toml": '[project]\nname = "docutils"\nversion = "0.1"\n',
                "docutils/docutils/__init__.py": "",
                "docutils/docutils/misc.py": "def start(n):\n    return n\n",
                "docutils/test/conftest.py": "",
                "docutils/test/test_inc.py": "from docutils.misc import start\n\ndef test_start():\n    assert start(0) == 0\n",
                "sandbox/test_legacy.py": "import fake_legacy_py2_4663\n\ndef test_old():\n    assert True\n",
            }
        )
        self.addCleanup(monorepo.close)
        base = self._git_head(monorepo.root)
        state = {
            "task": "Fix number-lines 0 in docutils",
            "task_id": "task-docutils-nested",
            "version": 3,
            "workspace": str(monorepo.root),
            "base_commit": base,
            "status": "RUNNING",
            "settings": {"regression": {"python": sys.executable}},
            "answers": {},
            "user_events": [],
            "brief_feedback": [],
        }

        # Planned test files inside docutils/ scope prerequisites into docutils/ (ignoring sandbox/).
        bugfix_body = self._plan_body(affected=("docutils/docutils/misc.py", "docutils/test/test_inc.py"))
        self.assertEqual([], plan_test_suite.environment_prerequisites(state, bugfix_body))

        # Calling with body=None uses state["goal_contract"]["body"] consistently.
        state_with_contract = {**state, "goal_contract": {"body": bugfix_body}}
        self.assertEqual([], plan_test_suite.environment_prerequisites(state_with_contract))

        # Product-only refactor plans inside docutils/ (even beside a root non-code file) also scope into docutils/.
        refactor_body = self._plan_body(affected=("docutils/docutils/misc.py", "HISTORY.txt"))
        refactor_body["acceptance_criteria"][0]["verification_method"] = "guard: test_start"
        self.assertEqual([], plan_test_suite.environment_prerequisites(state, refactor_body))

        # Mixed-kind planned tests in a manifest-less monorepo (docutils/ Python + web/ Node beside broken sandbox/)
        # split like companion_suites.test_suites() without crawling sandbox/.
        mixed_mono = Project(
            {
                "docutils/pyproject.toml": '[project]\nname = "docutils"\nversion = "0.1"\n',
                "docutils/docutils/__init__.py": "",
                "docutils/docutils/misc.py": "def start(n):\n    return n\n",
                "docutils/test/conftest.py": "",
                "docutils/test/test_inc.py": "from docutils.misc import start\n\ndef test_start():\n    assert start(0) == 0\n",
                "web/package.json": '{"name": "web", "scripts": {"test": "node --test"}}\n',
                "web/test/existing.test.js": "import test from 'node:test';\ntest('ok', () => {});\n",
                "sandbox/test_legacy.py": "import fake_legacy_py2_4663\n\ndef test_old():\n    assert True\n",
            }
        )
        self.addCleanup(mixed_mono.close)
        mixed_state = {**state, "workspace": str(mixed_mono.root), "base_commit": self._git_head(mixed_mono.root)}
        mixed_body = self._plan_body(affected=("docutils/test/test_inc.py", "web/test/new.test.js"))
        self.assertEqual([], plan_test_suite.environment_prerequisites(mixed_state, mixed_body))

        # A genuinely missing dependency inside docutils/ itself is still caught.
        monorepo_missing = Project(
            {
                "docutils/pyproject.toml": '[project]\nname = "docutils"\nversion = "0.1"\n',
                "docutils/docutils/__init__.py": "",
                "docutils/docutils/misc.py": "def start(n):\n    return n\n",
                "docutils/test/conftest.py": "",
                "docutils/test/test_inc.py": "import fake_docutils_dep_4663\n\ndef test_start():\n    assert True\n",
                "sandbox/test_legacy.py": "import fake_legacy_py2_4663\n\ndef test_old():\n    assert True\n",
            }
        )
        self.addCleanup(monorepo_missing.close)
        dep_state = {
            **state,
            "workspace": str(monorepo_missing.root),
            "base_commit": self._git_head(monorepo_missing.root),
        }
        self.assertIn(
            "fake_docutils_dep_4663",
            {row["prerequisite"] for row in plan_test_suite.environment_prerequisites(dep_state, bugfix_body)},
        )

        # Polyglot repo with a root Python manifest (broken root dep) and a nested Node sub-project:
        # a plan adding a new node:test file under web/ scopes into web/ instead of failing on root Python,
        # UNLESS an explicit --regression-command keeps the root suite active (matching prove()).
        polyglot = Project(
            {
                "pyproject.toml": '[project]\nname = "rootpy"\nversion = "0.1"\n[tool.pytest.ini_options]\n',
                "tests/test_py.py": "import fake_root_py_4663\n\ndef test_py():\n    assert True\n",
                "web/package.json": '{"name": "web", "scripts": {"test": "node --test"}}\n',
                "web/index.js": "export const ok = () => true;\n",
                "web/test/existing.test.js": "import test from 'node:test';\ntest('ok', () => {});\n",
            }
        )
        self.addCleanup(polyglot.close)
        poly_state = {
            "task": "Add web test",
            "workspace": str(polyglot.root),
            "base_commit": self._git_head(polyglot.root),
            "settings": {"regression": {"python": sys.executable}},
        }
        web_body = self._plan_body(affected=("web/index.js", "web/test/new.test.js"))
        self.assertEqual([], plan_test_suite.environment_prerequisites(poly_state, web_body))

        poly_with_reg = {
            **poly_state,
            "settings": {
                "regression": {
                    "python": sys.executable,
                    "regression_command": "cd web && node --test test/existing.test.js",
                }
            },
        }
        self.assertIn(
            "fake_root_py_4663",
            {row["prerequisite"] for row in plan_test_suite.environment_prerequisites(poly_with_reg, web_body)},
        )

        # Node-root polyglot repo with a companion Python backend that has a missing dep:
        # mixed planned tests must probe the companion backend suite and catch its missing dep.
        node_root = Project(
            {
                "package.json": '{"name": "site", "scripts": {"test": "node --test"}}\n',
                "frontend/app.test.js": "import test from 'node:test';\ntest('ok', () => {});\n",
                "backend/pyproject.toml": '[project]\nname = "backend"\nversion = "0.1"\n[tool.pytest.ini_options]\n',
                "backend/tests/test_api.py": "import fake_backend_dep_4663\n\ndef test_api():\n    assert True\n",
            }
        )
        self.addCleanup(node_root.close)
        node_state = {
            "task": "Update frontend and backend",
            "workspace": str(node_root.root),
            "base_commit": self._git_head(node_root.root),
            "settings": {"regression": {"python": sys.executable}},
        }
        node_body = self._plan_body(affected=("frontend/app.test.js", "backend/tests/test_api.py"))
        self.assertIn(
            "fake_backend_dep_4663",
            {row["prerequisite"] for row in plan_test_suite.environment_prerequisites(node_state, node_body)},
        )
