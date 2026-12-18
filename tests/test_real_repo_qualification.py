"""Deterministic qualification regressions for GitHub issue #4377 across all five real-repo scenarios."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import autocode_acceptance_tests as acceptance
import autocode_acceptance_tests_job as acceptance_job
import autocode_check_outcome as check_outcome
import autocode_check_replay as check_replay
import autocode_command_guards as command_guards
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_missing_prerequisite as missing_prerequisite
import autocode_package_scope as package_scope
import autocode_plan_test_suite as plan_test_suite
import autocode_regression as regression
import autocode_result_application as application
import autocode_run_view as run_view
import autocode_verify as verify
import goal_fixtures


def _git_init_commit(root: Path, files: dict[str, str], message: str = "seed") -> str:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "maintenance.auto", "false"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "gc.auto", "0"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", message],
        check=True,
    )
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _tree_digest(directory: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        rel = str(path.relative_to(directory))
        if path.is_symlink():
            digests[rel] = f"symlink:{os.readlink(path)}"
        elif path.is_file():
            digests[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


class MissingPrerequisiteTests(unittest.TestCase):
    def test_table_driven_prerequisite_patterns_and_boilerplate_skip(self):
        rows = [
            (
                'npx canceled due to missing packages and no YES option: ["vitest@5.1.2"]\n'
                "npm error A complete log of this run can be found in: /Users/r/.npm/_logs/run.log\n",
                1,
                "vitest",
                "node package",
                'npx canceled due to missing packages and no YES option: ["vitest@5.1.2"]',
            ),
            (
                'missing packages: ["typescript@5.6.3"]\n',
                1,
                "typescript",
                "node package",
                'missing packages: ["typescript@5.6.3"]',
            ),
            (
                'npx: missing packages ... ["@vitest/coverage-v8@2.1.8"]\n',
                1,
                "@vitest/coverage-v8",
                "node package",
                'npx: missing packages ... ["@vitest/coverage-v8@2.1.8"]',
            ),
            ("Error: Cannot find module 'tsx'\n", 1, "tsx", "node package", "Error: Cannot find module 'tsx'"),
            (
                "Error [ERR_MODULE_NOT_FOUND]: Cannot find module 'vitest'\n",
                1,
                "vitest",
                "node package",
                "Error [ERR_MODULE_NOT_FOUND]: Cannot find module 'vitest'",
            ),
            ("sh: vitest: command not found\n", 127, "vitest", "command", "sh: vitest: command not found"),
            ("zsh:1: command not found: mvn\n", 127, "mvn", "command", "zsh:1: command not found: mvn"),
            ("xyz: not found\n", 127, "xyz", "command", "xyz: not found"),
            ("mvn: command not found\n", 127, "mvn", "command", "mvn: command not found"),
            ("go: command not found\n", 127, "go", "command", "go: command not found"),
            ("cargo: command not found\n", 127, "cargo", "command", "cargo: command not found"),
            ("bundle: command not found\n", 127, "bundle", "command", "bundle: command not found"),
            (
                "ModuleNotFoundError: No module named 'hypothesis'\n",
                1,
                "hypothesis",
                "python module",
                "ModuleNotFoundError: No module named 'hypothesis'",
            ),
            (
                "/usr/bin/python3: No module named pytest\n",
                1,
                "pytest",
                "python module",
                "/usr/bin/python3: No module named pytest",
            ),
        ]
        for text, code, expected_name, expected_kind, expected_evidence in rows:
            with self.subTest(evidence=expected_evidence):
                got = missing_prerequisite.missing(text, code)
                self.assertEqual(expected_name, got["prerequisite"])
                self.assertEqual(expected_kind, got["kind"])
                self.assertEqual(expected_evidence, got["evidence"])

        # Relative project imports are code errors, never uninstalled prerequisites.
        rel = missing_prerequisite.missing("Error: Cannot find module '../src/slug'\n", 1)
        self.assertIsNone(rel["prerequisite"])
        self.assertEqual("Error: Cannot find module '../src/slug'", rel["evidence"])

        # Fallback skips npm log-trailer boilerplate and picks the first error line.
        fallback = missing_prerequisite.missing(
            "warning: peer typescript should be installed\n"
            "Error: Cannot read setup script\n"
            "A complete log of this run can be found in: /Users/runner/.npm/_logs/2026-12-02-debug-0.log\n",
            1,
        )
        self.assertIsNone(fallback["prerequisite"])
        self.assertIsNone(fallback["kind"])
        self.assertEqual("Error: Cannot read setup script", fallback["evidence"])

        # Pure boilerplate yields empty evidence and never invents a name.
        trailer_only = missing_prerequisite.missing(
            "A complete log of this run can be found in: /Users/runner/.npm/_logs/2026-12-02-debug-0.log\n",
            1,
        )
        self.assertIsNone(trailer_only["prerequisite"])
        self.assertEqual("", trailer_only["evidence"])

    def test_classify_exit_127_and_npx_missing_packages_vs_started_runner(self):
        npx_receipt = {
            "command": "npx --no-install vitest run test/slug.node.test.ts",
            "exit_code": 1,
            "timed_out": False,
            "results": None,
            "results_expected": True,
            "results_file_written": False,
            "tail": (
                'npx canceled due to missing packages and no YES option: ["vitest@5.1.2"]\n'
                "npm error A complete log of this run can be found in: /Users/r/.npm/_logs/debug.log\n"
            ),
        }
        classified = check_outcome.classify(npx_receipt)
        self.assertEqual(check_outcome.UNDETERMINED, classified["outcome"])
        self.assertEqual(check_outcome.RUNNER_NOT_STARTED, classified["reason"])
        self.assertIn("vitest is not installed (npx: missing packages vitest@5.1.2)", classified["detail"])
        self.assertNotIn("A complete log of this run can be found in", classified["detail"])
        self.assertEqual("vitest", classified["prerequisite"]["prerequisite"])
        self.assertEqual("node package", classified["prerequisite"]["kind"])

        for receipt, expected_name, expected_kind in (
            (
                {"exit_code": 127, "timed_out": False, "results": None, "tail": "sh: vitest: command not found"},
                "vitest",
                "command",
            ),
            (
                {
                    "exit_code": 1,
                    "timed_out": False,
                    "results": None,
                    "tail": "/usr/bin/python3: No module named pytest",
                },
                "pytest",
                "python module",
            ),
        ):
            out = check_outcome.classify(receipt)
            self.assertEqual(check_outcome.RUNNER_NOT_STARTED, out["reason"])
            self.assertEqual(
                (expected_name, expected_kind), (out["prerequisite"]["prerequisite"], out["prerequisite"]["kind"])
            )

        # Started runner failing to import a test module remains FAILED.
        started = {
            "exit_code": 1,
            "timed_out": False,
            "results": None,
            "results_expected": True,
            "tail": "Traceback (most recent call last):\n  File 'test_x.py', line 1\nModuleNotFoundError: No module named 'new_mod'\n",
        }
        self.assertEqual(check_outcome.FAILED, check_outcome.classify(started)["outcome"])

    def test_unavailable_check_survives_nested_report_rollback_without_accepting_the_report(self):
        command = "python -m mypy --no-incremental -c 'import example'"
        criterion = {"id": "AC7", "verification_method": f"Run `{command}` with the project's tooling."}
        state = {"status": "RUNNING", "goal_contract": {"body": {"acceptance_criteria": [criterion]}}}
        missing = {"exit_code": 1, "tail": "python: No module named mypy", "results": None}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def replay(candidate):
                candidate["validation"] = {"verdict": "PASS"}
                check_replay.replay(
                    [{"command": command, "exit_code": 0, "evidence_ref": "event:1"}],
                    root,
                    root,
                    {"stage": "tester", "source_revision": "rev1"},
                    lambda *a, **kw: missing,
                    approved_state=candidate,
                )

            with self.assertRaises(check_outcome.CheckUndetermined) as caught:
                application.prepare(
                    state,
                    root,
                    "review_checkpoint",
                    lambda outer: application.prepare(outer, root, "tester", replay, persist=mock.Mock()),
                    persist=mock.Mock(),
                )
        self.assertEqual("NOT_VERIFIED", caught.exception.receipt["verdict"])
        self.assertNotIn("validation", state)
        view = run_view.view(state)
        self.assertEqual(
            [("mypy", command, ["AC7"])],
            [(e["prerequisite"], e["command"], e["criteria"]) for e in view["missing_prerequisites"]],
        )
        self.assertFalse(view["done"])

    def test_check_replay_and_command_guards_record_missing_prerequisites_and_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            state: dict = {
                "status": "RUNNING",
                "goal_contract": {
                    "approval_status": "approved",
                    "body": {
                        "acceptance_criteria": [
                            {"id": "AC1", "criterion": "c1", "verification_method": "run `vitest run`"},
                            {"id": "AC2", "criterion": "c2", "verification_method": "run `tsc -p . --noEmit`"},
                        ]
                    },
                },
            }
            checks = [
                {"command": "vitest run", "exit_code": 0, "evidence_ref": "event:1"},
                {"command": "tsc -p . --noEmit", "exit_code": 0, "evidence_ref": "event:2"},
            ]
            missing_vitest = {
                "command": "vitest run",
                "exit_code": 127,
                "timed_out": False,
                "error": "",
                "results": None,
                "tail": "sh: vitest: command not found\n",
                "output": "/log",
                "output_sha256": "x",
                "duration_seconds": 0.05,
            }
            with self.assertRaises(check_outcome.CheckUndetermined) as caught:
                check_replay.replay(
                    checks,
                    "/ws",
                    run_dir,
                    {"output": str(run_dir / "sol-01.json"), "source_revision": "rev1"},
                    lambda _ws, _dir, *, command, timeout, **_kw: missing_vitest,
                    approved_state=state,
                )
            self.assertIn("vitest is not installed", str(caught.exception))
            self.assertIn("Could not run: `vitest run` (AC1).", str(caught.exception))
            self.assertEqual([checks[1]], caught.exception.receipt["not_run"]["checks"])
            self.assertEqual("vitest", state["missing_prerequisites"][0]["prerequisite"])
            self.assertEqual(["AC1"], state["missing_prerequisites"][0]["criteria"])

            # Re-running when the toolchain is installed clears missing_prerequisites.
            ok_receipt = {**missing_vitest, "exit_code": 0, "tail": "ok\n"}
            (run_dir / "test").mkdir()
            (run_dir / "test/slug.test.ts").write_text("expect(1).toBe(1);\n")
            replayed = check_replay.replay(
                checks,
                run_dir,
                run_dir,
                {"output": str(run_dir / "sol-02.json"), "source_revision": "rev1"},
                lambda _ws, _dir, *, command, timeout, **_kw: ok_receipt,
                approved_state=state,
            )
            self.assertEqual("PASS", replayed["verdict"])
            self.assertNotIn("missing_prerequisites", state)

            # Command guard with missing tool reports unverified (could not run), never a guard failure.
            failures, unverified = command_guards.judge(
                {"id": "AC1", "command": "mvn -B -q test"},
                {"exit_code": 127, "timed_out": False, "results": None, "tail": "sh: mvn: command not found\n"},
                ok_receipt,
            )
            self.assertEqual([], failures)
            self.assertEqual(1, len(unverified))
            self.assertIn("mvn is not installed", unverified[0])
            self.assertIn("could not run", unverified[0])


class ClarificationVersusSetupTests(unittest.TestCase):
    def test_clarification_waits_for_decision_and_setup_names_missing_vitest_neither_counts_as_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Clarification fixture: genuinely unspecified teardown behavior waits at WAITING_FOR_USER
            # and preserves the person's answer without counting as a delivery while stopped.
            py_ws = root / "teardown-py"
            _git_init_commit(
                py_ws,
                {
                    "resources.py": "class Stack:\n    def close_all(self):\n        pass\n",
                    "tests/test_resources.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                },
            )
            clarify_state: dict = {
                "version": 3,
                "task_id": "t-clarify",
                "task": "Make Stack.close_all() call every handler even when some raise, and report failures.",
                "workspace": str(py_ws),
                "status": "RUNNING",
                "phase": "PLANNING",
                "answers": {},
                "user_events": [],
                "brief_feedback": [],
                "stages": [],
                "settings": {},
            }
            draft = goal_fixtures.body()
            draft["open_blocking_questions"] = [
                {
                    "id": "q_multi_error",
                    "question": "When more than one close handler raises, what exception should close_all() raise?",
                    "why": "Callers catch different types depending on whether an ExceptionGroup or the first exception is raised.",
                    "category": "requested_outcome",
                    "options": ["Raise ExceptionGroup('close_all failed', errors)", "Re-raise the first exception"],
                    "proposed_default": "Raise ExceptionGroup('close_all failed', errors)",
                }
            ]
            lifecycle.install_draft(clarify_state, draft, origin="test")
            lifecycle.human.evaluate(clarify_state)
            clarify_view = run_view.view(clarify_state, workspace=py_ws)
            self.assertEqual("WAITING_FOR_USER", clarify_view["status"])
            self.assertFalse(clarify_view["done"])
            self.assertEqual(0, clarify_view["efficiency"]["delivery"]["verified_deliveries"])
            self.assertEqual("q_multi_error", clarify_view["needs"]["questions"][0]["id"])
            # Answering preserves the decision on state and user_events.
            goals.answer(
                clarify_state,
                "q_multi_error",
                "Raise ExceptionGroup('close_all failed', errors)",
            )
            self.assertEqual(
                "Raise ExceptionGroup('close_all failed', errors)",
                clarify_state["answers"]["q_multi_error"]["text"],
            )

            # 2. Setup fixture: TypeScript project without node_modules pauses naming vitest and the due checks,
            # exposes missing_prerequisites in status view, and counts zero deliveries while stopped.
            ts_ws = root / "slug-ts"
            _git_init_commit(
                ts_ws,
                {
                    "package.json": json.dumps(
                        {
                            "name": "slug-ts",
                            "scripts": {"test": "tsc -p . --noEmit && vitest run"},
                            "devDependencies": {"typescript": "5.6.3", "vitest": "2.1.8"},
                        }
                    ),
                    "src/slug.ts": "export const slugify = (s: string) => s.toLowerCase();\n",
                    "test/slug.node.test.ts": "import { describe, it, expect } from 'vitest';\n",
                },
            )
            ts_body = goal_fixtures.body()
            ts_body["open_blocking_questions"] = []
            ts_body["acceptance_criteria"] = [
                {
                    "id": cid,
                    "criterion": f"Behavior {cid}",
                    "verification_method": f"test: test_{cid.lower()}",
                    "human_review": False,
                }
                for cid in ("AC1", "AC2", "AC3")
            ]
            ts_body["milestones"][0]["acceptance_criteria"] = ["AC1", "AC2", "AC3"]
            ts_body["milestones"][0]["affected_paths"] = ["src/slug.ts", "test/slug.node.test.ts"]
            ts_state: dict = {
                "version": 3,
                "task_id": "t-setup",
                "task": "Fix slugify repeated spaces.",
                "workspace": str(ts_ws),
                "status": "RUNNING",
                "phase": "EXECUTING",
                "next_stage": acceptance.STAGE,
                "answers": {},
                "user_events": [],
                "brief_feedback": [],
                "stages": [],
                "settings": {"spec_first": True},
            }
            lifecycle.install_draft(ts_state, ts_body, origin="test")
            lifecycle.human.evaluate(ts_state)
            lifecycle.present(ts_state)
            lifecycle.approve(ts_state, ts_state["displayed_goal"])
            ts_state["next_stage"] = "builder"
            acceptance.route(ts_state)
            writer_report = {
                "contract_revision": ts_state["goal_contract"]["revision"],
                "contract_hash": ts_state["goal_contract"]["hash"],
                "summary": "Wrote vitest acceptance cases",
                "tests": [
                    {"case_id": cid, "file": "test/slug.node.test.ts", "test_name": f"test_{cid.lower()}"}
                    for cid in ("AC1", "AC2", "AC3")
                ],
                "already_passing": [],
                "cannot_write": [],
            }
            npx_fail = {
                "command": "npx --no-install vitest run test/slug.node.test.ts",
                "exit_code": 1,
                "timed_out": False,
                "results": None,
                "results_expected": True,
                "results_file_written": False,
                "tail": (
                    'npx canceled due to missing packages and no YES option: ["vitest@5.1.2"]\n'
                    "npm error A complete log of this run can be found in: /Users/r/.npm/_logs/run.log\n"
                ),
            }
            acceptance_job.apply(
                ts_state,
                writer_report,
                {"changed_files": ["test/slug.node.test.ts"], "output": str(root / "writer.json")},
                ts_ws,
                run_tests=lambda _files: npx_fail,
            )
            self.assertEqual("PAUSED_ACCEPTANCE_TESTS", ts_state["status"])
            self.assertIn("vitest is not installed (npx: missing packages vitest@5.1.2)", ts_state["stop_reason"])
            self.assertIn(
                "Could not run: `npx --no-install vitest run test/slug.node.test.ts` (AC1, AC2, AC3).",
                ts_state["stop_reason"],
            )
            self.assertIn("Install the project's dependencies and resume.", ts_state["stop_reason"])
            self.assertNotIn("A complete log of this run can be found in", ts_state["stop_reason"])
            ts_view = run_view.view(ts_state, workspace=ts_ws)
            self.assertFalse(ts_view["done"])
            self.assertEqual(
                [
                    {
                        "prerequisite": "vitest",
                        "kind": "node package",
                        "evidence": 'npx canceled due to missing packages and no YES option: ["vitest@5.1.2"]',
                        "command": "npx --no-install vitest run test/slug.node.test.ts",
                        "criteria": ["AC1", "AC2", "AC3"],
                    }
                ],
                ts_view["missing_prerequisites"],
            )
            delivery = ts_view["efficiency"]["delivery"]
            self.assertFalse(delivery["taskrun_done"])
            self.assertEqual(0, delivery["completed_tasks"])
            self.assertEqual(0, delivery["verified_deliveries"])
            self.assertFalse(delivery["current_completion"])


class UnusualLayoutIsolationTests(unittest.TestCase):
    def test_editable_install_across_two_separate_trees_isolates_source_tests_and_dependency_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # Two separate Python checkouts with an editable .pth pointing at tree_a's src/
            tree_a = root / "checkout-a"
            tree_b = root / "checkout-b"
            base_files = {
                "pyproject.toml": '[project]\nname = " demo_pkg "\nversion = "0.1.0"\n',
                "src/demo_pkg/__init__.py": "def calc(x):\n    return x\n",
                "tests/test_demo.py": (
                    "import unittest\nfrom demo_pkg import calc\n"
                    "class DemoTests(unittest.TestCase):\n"
                    "    def test_identity(self):\n        self.assertEqual(3, calc(3))\n"
                ),
            }
            base_a = _git_init_commit(tree_a, base_files)
            base_b = _git_init_commit(tree_b, base_files)

            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tree_a / ".venv")], check=True)
            site_a = next((tree_a / ".venv/lib").glob("python*/site-packages"))
            # Editable .pth pointing at tree_a/src plus an installed helper dependency.
            (site_a / "_editable_demo_pkg.pth").write_text(f"{tree_a / 'src'}\n")
            (site_a / "shared_dep.py").write_text("MARKER = 'untouched'\n")
            # Copy the same .venv (still containing the .pth pointing at tree_a/src!) into tree_b to prove
            # tree_b's proof cannot inherit tree_a's installed source or tests and mutates zero dependency bytes.
            subprocess.run(["cp", "-R", str(tree_a / ".venv"), str(tree_b / ".venv")], check=True)

            venv_a_before = _tree_digest(tree_a / ".venv")
            venv_b_before = _tree_digest(tree_b / ".venv")

            # Candidate A: doubles input (calc(3) -> 6, regression test_doubles)
            (tree_a / "src/demo_pkg/__init__.py").write_text("def calc(x):\n    return x * 2 if x > 5 else x\n")
            (tree_a / "tests/test_demo.py").write_text(
                "import unittest\nfrom demo_pkg import calc\n"
                "class DemoTests(unittest.TestCase):\n"
                "    def test_identity(self):\n        self.assertEqual(3, calc(3))\n"
                "    def test_run_a_only(self):\n        self.assertEqual(12, calc(6))\n"
            )
            ev_a = root / "evidence-a"
            fw_a = verify.detect_framework(tree_a)
            base_suite_a = verify.baseline(
                tree_a, base_a, ev_a, framework=fw_a, suite_command=fw_a.suite, dependencies_from=tree_a
            )
            proof_a = verify.verify(
                tree_a,
                base_a,
                ev_a,
                framework=fw_a,
                base_suite=base_suite_a,
                dependencies_from=tree_a,
                cases=[{"id": "AC1", "test_name": "test_run_a_only", "kind": "regression"}],
            )
            self.assertEqual("PASS", proof_a["verdict"], proof_a)
            self.assertIn("tests.test_demo.DemoTests.test_run_a_only", proof_a["fail_to_pass"])

            # Candidate B: triples input for negative numbers (must NOT see tree_a's x*2 or test_run_a_only!)
            (tree_b / "src/demo_pkg/__init__.py").write_text("def calc(x):\n    return x * 3 if x < 0 else x\n")
            (tree_b / "tests/test_demo.py").write_text(
                "import unittest\nimport demo_pkg\n"
                "class DemoTests(unittest.TestCase):\n"
                "    def test_identity(self):\n        self.assertEqual(3, demo_pkg.calc(3))\n"
                "    def test_run_b_owns_source(self):\n"
                "        self.assertEqual(6, demo_pkg.calc(6))\n"
                "        self.assertEqual(-6, demo_pkg.calc(-2))\n"
            )
            ev_b = root / "evidence-b"
            fw_b = verify.detect_framework(tree_b)
            base_suite_b = verify.baseline(
                tree_b, base_b, ev_b, framework=fw_b, suite_command=fw_b.suite, dependencies_from=tree_b
            )
            proof_b = verify.verify(
                tree_b,
                base_b,
                ev_b,
                framework=fw_b,
                base_suite=base_suite_b,
                dependencies_from=tree_b,
                cases=[{"id": "AC1", "test_name": "test_run_b_owns_source", "kind": "regression"}],
            )
            self.assertEqual("PASS", proof_b["verdict"], proof_b)
            self.assertIn("tests.test_demo.DemoTests.test_run_b_owns_source", proof_b["fail_to_pass"])
            self.assertNotIn("tests.test_demo.DemoTests.test_run_a_only", proof_b["pass_to_pass"])
            self.assertTrue(proof_b["commands"]["suite"])

            # Compare dependency bytes before and after both runs.
            self.assertEqual(venv_a_before, _tree_digest(tree_a / ".venv"))
            self.assertEqual(venv_b_before, _tree_digest(tree_b / ".venv"))

    def test_subfolder_maven_module_approves_plan_and_records_working_directory_in_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "repo"
            base = _git_init_commit(
                ws,
                {
                    "README.md": "Java library lives in service/.\n",
                    "service/.gitignore": "target/\n",
                    "service/pom.xml": "<project/>\n",
                    "service/src/main/java/example/PageCount.java": (
                        "package example;\npublic class PageCount {\n"
                        "    public static int count(int n, int s) { return n / s; }\n}\n"
                    ),
                    "service/src/test/java/example/PageCountTest.java": (
                        "package example;\nclass PageCountTest {\n    void test_c2_exact() {}\n}\n"
                    ),
                },
            )
            # Stand-in mvn executable evaluating the Java source & test files in its current working directory,
            # proving the runner entered service/ before invoking mvn.
            bin_dir = root / "bin"
            bin_dir.mkdir()
            mvn = bin_dir / "mvn"
            mvn.write_text(
                textwrap.dedent(
                    f"""\
                    #!{sys.executable}
                    import sys
                    from pathlib import Path
                    if not Path("pom.xml").is_file():
                        sys.stderr.write("mvn must run inside service/ where pom.xml lives\\n")
                        sys.exit(1)
                    src = Path("src/main/java/example/PageCount.java").read_text()
                    tst = Path("src/test/java/example/PageCountTest.java").read_text()
                    has_fix = "n % s == 0 ? 0 : 1" in src
                    has_reg = "test_c1_partial" in tst
                    cases = ['<testcase name="test_c2_exact" classname="example.PageCountTest" time="0.001"/>']
                    failures = 0
                    if has_reg:
                        if has_fix:
                            cases.append('<testcase name="test_c1_partial" classname="example.PageCountTest" time="0.001"/>')
                        else:
                            failures = 1
                            cases.append(
                                '<testcase name="test_c1_partial" classname="example.PageCountTest" time="0.001">'
                                '<failure message="expected 3" type="AssertionError">2 != 3</failure></testcase>'
                            )
                    report = Path("target/surefire-reports/TEST-example.PageCountTest.xml")
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\\n'
                        f'<testsuite name="example.PageCountTest" tests="{{len(cases)}}" errors="0" skipped="0" failures="{{failures}}" time="0.01">\\n'
                        + "\\n".join(cases) + "\\n</testsuite>\\n"
                    )
                    sys.exit(1 if failures else 0)
                    """
                )
            )
            mvn.chmod(0o755)

            plan_body = goal_fixtures.body()
            plan_body["open_blocking_questions"] = []
            plan_body["acceptance_criteria"] = [
                {
                    "id": "C1",
                    "criterion": "Partial page",
                    "verification_method": "test: test_c1_partial",
                    "human_review": False,
                },
                {
                    "id": "C2",
                    "criterion": "Exact multiple",
                    "verification_method": "guard: test_c2_exact",
                    "human_review": False,
                },
            ]
            plan_body["milestones"][0]["acceptance_criteria"] = ["C1", "C2"]
            plan_body["milestones"][0]["affected_paths"] = [
                "service/src/main/java/example/PageCount.java",
                "service/src/test/java/example/PageCountTest.java",
            ]
            state: dict = {
                "version": 3,
                "task_id": "t-maven",
                "task": "Count partial pages in service/",
                "workspace": str(ws),
                "base_commit": base,
                "status": "RUNNING",
                "phase": "EXECUTING",
                "answers": {},
                "user_events": [],
                "brief_feedback": [],
                "stages": [],
                "settings": {},
                "workflow": {"kind": "build"},
            }
            # Plan check accepts named criteria for the subfolder Maven module.
            plan_test_suite.check(state, plan_body)
            lifecycle.install_draft(state, plan_body, origin="test")
            lifecycle.human.evaluate(state)
            lifecycle.present(state)
            lifecycle.approve(state, state["displayed_goal"])

            # Deliver fix + regression test in service/.
            (ws / "service/src/main/java/example/PageCount.java").write_text(
                "package example;\npublic class PageCount {\n"
                "    public static int count(int n, int s) { return n / s + (n % s == 0 ? 0 : 1); }\n}\n"
            )
            (ws / "service/src/test/java/example/PageCountTest.java").write_text(
                "package example;\nclass PageCountTest {\n"
                "    void test_c2_exact() {}\n    void test_c1_partial() {}\n}\n"
            )
            run_dir = root / "run"
            run_dir.mkdir()
            env_path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
            with mock.patch.dict(os.environ, {"PATH": env_path}):
                proof = regression.prove(state, ws, run_dir)
            self.assertEqual("PASS", proof["verdict"], proof)
            self.assertEqual("service", proof["framework"]["directory"])
            self.assertEqual("cd service && mvn -B -q test", proof["commands"]["suite"])
            self.assertEqual(
                {
                    "C1": ["example.PageCountTest::test_c1_partial"],
                    "C2": ["example.PageCountTest::test_c2_exact"],
                },
                proof["case_tests"],
            )
            state["regression_proof"] = proof
            public_proof = run_view.view(state, workspace=ws)["evidence"]["regression_proof"]
            self.assertEqual("service", public_proof["framework"]["directory"])
            self.assertEqual("cd service && mvn -B -q test", public_proof["commands"]["suite"])

    def test_maven_feature_adding_new_symbol_proves_when_base_fails_test_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "repo"
            base = _git_init_commit(
                ws,
                {
                    "service/pom.xml": "<project/>\n",
                    "service/src/main/java/example/PageCount.java": (
                        "package example;\npublic class PageCount {\n"
                        "    public static int exact(int n, int s) { return n / s; }\n}\n"
                    ),
                    "service/src/test/java/example/PageCountTest.java": (
                        "package example;\nclass PageCountTest {\n    void test_c2_exact() {}\n}\n"
                    ),
                },
            )
            bin_dir = root / "bin"
            bin_dir.mkdir()
            mvn = bin_dir / "mvn"
            mvn.write_text(
                textwrap.dedent(
                    f"""\
                    #!{sys.executable}
                    import sys
                    from pathlib import Path
                    src = Path("src/main/java/example/PageCount.java").read_text()
                    tst = Path("src/test/java/example/PageCountTest.java").read_text()
                    if "ceilCount(" in tst and "ceilCount(" not in src:
                        sys.stderr.write(
                            "[ERROR] src/test/java/example/PageCountTest.java:[4,18] cannot find symbol\\n"
                            "  symbol:   method ceilCount(int,int)\\n"
                            "  location: class example.PageCount\\n"
                        )
                        sys.exit(1)
                    cases = ['<testcase name="test_c2_exact" classname="example.PageCountTest" time="0.001"/>']
                    if "test_c1_ceil" in tst:
                        cases.append('<testcase name="test_c1_ceil" classname="example.PageCountTest" time="0.001"/>')
                    report = Path("target/surefire-reports/TEST-example.PageCountTest.xml")
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\\n'
                        f'<testsuite name="example.PageCountTest" tests="{{len(cases)}}" errors="0" skipped="0" failures="0" time="0.01">\\n'
                        + "\\n".join(cases) + "\\n</testsuite>\\n"
                    )
                    sys.exit(0)
                    """
                )
            )
            mvn.chmod(0o755)
            (ws / "service/src/main/java/example/PageCount.java").write_text(
                "package example;\npublic class PageCount {\n"
                "    public static int exact(int n, int s) { return n / s; }\n"
                "    public static int ceilCount(int n, int s) { return (n + s - 1) / s; }\n}\n"
            )
            (ws / "service/src/test/java/example/PageCountTest.java").write_text(
                "package example;\nclass PageCountTest {\n"
                "    void test_c2_exact() {}\n"
                "    void test_c1_ceil() { PageCount.ceilCount(7, 3); }\n}\n"
            )
            env_path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
            with mock.patch.dict(os.environ, {"PATH": env_path}):
                fw = package_scope.detect(ws, "service", verify.detect_framework)
                assert fw is not None
                ev = root / "ev"
                base_suite = verify.baseline(ws, base, ev, framework=fw, suite_command=fw.suite)
                proof = verify.verify(
                    ws,
                    base,
                    ev,
                    framework=fw,
                    base_suite=base_suite,
                    new_behavior=True,
                    cases=[
                        {"id": "C1", "test_name": "test_c1_ceil", "kind": "regression"},
                        {"id": "C2", "test_name": "test_c2_exact", "kind": "preserve"},
                    ],
                )
            self.assertEqual("PASS", proof["verdict"], proof)
            self.assertEqual(["example.PageCountTest::test_c1_ceil"], proof["fail_to_pass"])
            self.assertEqual(["example.PageCountTest::test_c2_exact"], proof["pass_to_pass"])


class PlausibleIncorrectImplementationTests(unittest.TestCase):
    def test_plausible_wrong_candidate_is_caught_repaired_candidate_passes_and_exhausted_repairs_never_deliver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "repo"
            # Seed mimics Docutils :number-lines: falsy-zero bug: `start or 1` turns 0 into 1.
            base = _git_init_commit(
                ws,
                {
                    "numbering.py": (
                        "def number_lines(lines, start=None):\n"
                        "    first = start or 1\n"
                        "    return [f'{first + i} {line}' for i, line in enumerate(lines)]\n"
                    ),
                    "tests/__init__.py": "",
                    "tests/test_numbering.py": (
                        "import unittest\nfrom numbering import number_lines\n"
                        "class NumberingTests(unittest.TestCase):\n"
                        "    def test_default_starts_at_one(self):\n"
                        "        self.assertEqual(['1 a', '2 b'], number_lines(['a', 'b']))\n"
                    ),
                },
            )
            cases = [
                {"id": "AC1", "test_name": "test_zero_start_numbers_from_zero", "kind": "regression"},
                {"id": "AC2", "test_name": "test_default_starts_at_one", "kind": "preserve"},
            ]
            # Independent check exercises start=0 as well as start=None.
            (ws / "tests/test_numbering.py").write_text(
                "import unittest\nfrom numbering import number_lines\n"
                "class NumberingTests(unittest.TestCase):\n"
                "    def test_default_starts_at_one(self):\n"
                "        self.assertEqual(['1 a', '2 b'], number_lines(['a', 'b']))\n"
                "    def test_zero_start_numbers_from_zero(self):\n"
                "        self.assertEqual(['0 a', '1 b'], number_lines(['a', 'b'], start=0))\n"
            )
            # Round 1: plausible wrong Builder edits numbering.py (handles positive ints, still leaves start=0 wrong!)
            (ws / "numbering.py").write_text(
                "def number_lines(lines, start=None):\n"
                "    first = int(start) if start else 1\n"
                "    return [f'{first + i} {line}' for i, line in enumerate(lines)]\n"
            )
            fw = verify.detect_framework(ws)
            ev1 = root / "ev-wrong"
            base_suite = verify.baseline(ws, base, ev1, framework=fw, suite_command=fw.suite)
            wrong_proof = verify.verify(ws, base, ev1, framework=fw, base_suite=base_suite, cases=cases)
            self.assertEqual("FAIL", wrong_proof["verdict"])
            self.assertTrue(
                any("test_zero_start_numbers_from_zero" in msg for msg in wrong_proof["failures"]),
                wrong_proof["failures"],
            )

            # Exhausted repair state: stopped run records the outstanding failure and cannot count as delivery.
            exhausted_state: dict = {
                "version": 3,
                "task_id": "t-plausible",
                "task": "Honor start=0 in number_lines",
                "workspace": str(ws),
                "status": "PAUSED_REPEATED_FAILURE",
                "phase": "PAUSED_OR_BLOCKED",
                "stop_reason": "; ".join(wrong_proof["failures"]),
                "regression_proof": wrong_proof,
                "acceptance_criteria": [
                    {"id": "AC1", "criterion": "start=0 numbers from 0", "status": "failed"},
                    {"id": "AC2", "criterion": "start=None numbers from 1", "status": "verified"},
                ],
                "stages": [],
            }
            stopped_view = run_view.view(exhausted_state, workspace=ws)
            self.assertFalse(stopped_view["done"])
            self.assertIn("test_zero_start_numbers_from_zero", stopped_view["stop_reason"])
            self.assertEqual(0, stopped_view["efficiency"]["delivery"]["verified_deliveries"])
            self.assertFalse(stopped_view["efficiency"]["delivery"]["current_completion"])

            # Round 2: repaired Builder checks `start is None`, passing the same independent check.
            (ws / "numbering.py").write_text(
                "def number_lines(lines, start=None):\n"
                "    first = 1 if start is None else int(start)\n"
                "    return [f'{first + i} {line}' for i, line in enumerate(lines)]\n"
            )
            ev2 = root / "ev-repaired"
            repaired_proof = verify.verify(ws, base, ev2, framework=fw, base_suite=base_suite, cases=cases)
            self.assertEqual("PASS", repaired_proof["verdict"], repaired_proof)
            self.assertIn(
                "tests.test_numbering.NumberingTests.test_zero_start_numbers_from_zero",
                repaired_proof["fail_to_pass"],
            )


class KnownDeliverableAgentStepTests(unittest.TestCase):
    def test_agent_step_start_approve_and_verify_deliverable_identifies_candidate_and_proof(self):
        from tests.test_agent_step import BRIEF, FIXTURE_OPTIONS, STEP, WAIT, fixture_workspace

        workspace, env = fixture_workspace(self)
        run_env = {**os.environ, **env}

        def run_step(*args: str) -> dict:
            proc = subprocess.run(
                [sys.executable, str(STEP), "--workspace", str(workspace), *args],
                capture_output=True,
                text=True,
                env=run_env,
                timeout=300,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            return json.loads(proc.stdout)

        planned = run_step("start", BRIEF, "--wait", WAIT, "--", *FIXTURE_OPTIONS)
        self.assertEqual("approve_plan", planned["needs"]["kind"], planned)
        self.assertEqual("AUTOCODE_APPROVE_GOAL_TOKEN", planned["token_variable"])
        token = planned["token"]

        approve_proc = subprocess.run(
            [sys.executable, str(STEP), "--workspace", str(workspace), "approve", "-", "--wait", WAIT],
            capture_output=True,
            text=True,
            env={**run_env, "AUTOCODE_APPROVE_GOAL_TOKEN": token},
            timeout=300,
        )
        self.assertEqual(0, approve_proc.returncode, approve_proc.stderr)
        done = json.loads(approve_proc.stdout)
        self.assertEqual(("TASK_COMPLETE", True, False), (done["status"], done["done"], done["working"]), done)
        worktree = Path(done["worktree"]["path"])

        # External check runs independently on the delivered candidate worktree.
        ext = subprocess.run(
            [sys.executable, "-m", "unittest", "discover"],
            cwd=worktree,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, ext.returncode, ext.stdout + ext.stderr)

        # CLI status and agent evidence agree on the candidate identity and fail-to-pass proof.
        repo_root = Path(__file__).resolve().parents[1]
        cli_status = subprocess.run(
            [
                sys.executable,
                str(repo_root / "tools/autocode.py"),
                "--workspace",
                str(workspace),
                "--run-dir",
                done["run_dir"],
                "--status",
                "--inspect-evidence",
            ],
            capture_output=True,
            text=True,
            env=run_env,
            timeout=60,
        )
        self.assertEqual(0, cli_status.returncode, cli_status.stderr)
        status_payload = json.loads(cli_status.stdout)
        self.assertTrue(status_payload["completion_current"])
        proof = status_payload["view"]["evidence"]["regression_proof"]
        self.assertEqual("PASS", proof["verdict"])
        self.assertTrue(proof["fail_to_pass"])
        evidence_doc = run_step("evidence")
        self.assertEqual("current", evidence_doc["availability"])
        canonical = json.loads(Path(evidence_doc["json_path"]).read_text())
        self.assertEqual(proof["source_revision"], canonical["revision"]["source_revision"])
        self.assertEqual(token, canonical["plan"]["contract_token"])


if __name__ == "__main__":
    unittest.main()
