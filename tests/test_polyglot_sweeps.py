"""Regression tests for polyglot JS/TS, Go, and Java test result reading, narrowing, and refactor proofs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_builder_failure as builder_failure
import autocode_contract_identity as contracts
import autocode_diff_coverage as diff_coverage
import autocode_jest_tests as jest_tests
import autocode_mocha_tests as mocha_tests
import autocode_named_reporters as reporters
import autocode_node_tests as node_tests
import autocode_plan_proof_command as plan_command
import autocode_plan_test_suite as plan_test_suite
import autocode_project_kinds as project_kinds
import autocode_proof_stability as proof_stability
import autocode_protected_oracles as protected_oracles
import autocode_stuck_job as stuck_job
import autocode_superseded_correction as superseded_correction
import autocode_test_cases as test_cases
import autocode_tester_probes as tester_probes
import autocode_tool_shell as tool_shell
import autocode_toolchain as toolchain
import autocode_util as util
import autocode_verify as verify
import autocode_vitest_tests as vitest_tests
from goal_fixtures import body as fixture_body

from .test_verify import Project, git


class NodeAndJsChainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    @unittest.skipUnless(shutil.which("node"), "Node is required for real TestsStream execution")
    def test_cross_file_nested_suites_and_composite_npm_chain_with_narrowing(self):
        project = Project(
            {
                "package.json": json.dumps(
                    {
                        "name": "pkg",
                        "scripts": {"test": "node --test test/*.test.cjs && eslint ."},
                    }
                ),
                "test/00-units.test.cjs": (
                    "const { describe } = require('node:test');\n"
                    "describe('Units', () => { require('./units/sub.cjs'); });\n"
                ),
                "test/units/sub.cjs": (
                    "const assert = require('node:assert/strict');\n"
                    "const { test } = require('node:test');\n"
                    "for (const x of [1, 2]) {\n"
                    "  test('loop case', () => { assert.ok(x > 0); });\n"
                    "}\n"
                    "test('leaf case', () => { assert.equal(2 + 2, 4); });\n"
                ),
            }
        )
        self.addCleanup(project.close)
        eslint_bin = project.root / "node_modules/.bin/eslint"
        eslint_bin.parent.mkdir(parents=True)
        eslint_bin.write_text("#!/bin/sh\nexit 0\n")
        eslint_bin.chmod(0o755)
        fw = verify.detect_framework(project.root)
        self.assertEqual("node", fw.name)
        self.assertEqual("node.jsonl", reporters.extension("npm test --silent", project.root, project.root))
        receipt = verify.run_suite(
            fw, "npm test --silent", project.root, project.root / ".autocode/r1", "suite", timeout=30
        )
        self.assertEqual(0, receipt["exit_code"], receipt)
        self.assertEqual(
            [
                "test/units/sub.cjs::Units::leaf case",
                "test/units/sub.cjs::Units::loop case",
            ],
            receipt["results"]["passed"],
        )
        self.assertEqual(
            receipt["results"],
            node_tests.bound_results(receipt, project.root / ".autocode/r1"),
        )
        narrowed = proof_stability.narrow(
            "node",
            "npm test --silent",
            ["test/units/sub.cjs::Units::leaf case"],
            tree=project.root,
        )
        self.assertEqual("node --test-name-pattern 'leaf\\ case' --test test/*.test.cjs", narrowed)

    def test_env_prefixed_node_test_preserves_prefix_and_globs_while_denying_node_options(self):
        cmd = "env NODE_PATH=/opt/support/node_modules node --test test/core/*.test.*"
        self.assertIsNotNone(node_tests.command_words(cmd))
        inv = node_tests.parse(cmd)
        self.assertIsNotNone(inv)
        self.assertEqual(("env", "NODE_PATH=/opt/support/node_modules"), inv.prefix)
        self.assertEqual(
            "env NODE_PATH=/opt/support/node_modules node --test test/core/units/max.js",
            inv.targeted(["test/core/units/max.js"]),
        )
        inst = node_tests.instrument(cmd, self.root / "out.node.jsonl")
        self.assertTrue(inst.startswith("env NODE_PATH=/opt/support/node_modules node --test-reporter=spec "), inst)
        self.assertTrue(inst.endswith(" --test test/core/*.test.*"), inst)
        excluded = node_tests.exclude_tests(cmd, ["bad_case"])
        self.assertTrue(excluded.startswith("env NODE_PATH=/opt/support/node_modules node '--test-skip-pattern="))
        narrowed = proof_stability.narrow("node", cmd, ["test/core/a.js::leaf"], tree=self.root)
        self.assertEqual(
            "env NODE_PATH=/opt/support/node_modules node --test-name-pattern leaf --test test/core/*.test.*",
            narrowed,
        )
        self.assertIsNone(node_tests.command_words("env NODE_OPTIONS=--no-warnings node --test a.cjs"))

    def test_pnpm_and_yarn_vitest_and_jest_chains_and_sub_script_narrowing(self):
        vitest_pkg = self.root / "node_modules/vitest/package.json"
        vitest_pkg.parent.mkdir(parents=True)
        vitest_pkg.write_text(json.dumps({"name": "vitest", "version": "4.1.6"}))
        (self.root / "node_modules/@vitest/coverage-v8").mkdir(parents=True)
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "lint": "oxlint src && oxfmt --check src test",
                        "test:types": "tsgo --noEmit",
                        "test": "pnpm lint && pnpm test:types && pnpm vitest run --coverage --typecheck",
                    }
                }
            )
        )
        self.assertIsNotNone(vitest_tests.command_words("pnpm vitest run", self.root))
        self.assertIsNotNone(vitest_tests.command_words("yarn --silent vitest run", self.root))
        self.assertIsNone(vitest_tests.command_words("npx vitest run", self.root))
        self.assertIsNotNone(jest_tests.command_words("pnpm jest", self.root))
        self.assertTrue(reporters.reports("npm test --silent", self.root, self.root))
        narrowed = proof_stability.narrow(
            "vitest", "npm test --silent", ["test/defu.test.ts::plain objects"], tree=self.root
        )
        self.assertEqual("pnpm vitest run test/defu.test.ts -t 'plain objects'", narrowed)
        spec = diff_coverage.prepare(
            verify.Framework("vitest", "npm test --silent"),
            "npx --no-install vitest run --coverage test/a.spec.ts",
            self.root,
            self.root / "cov",
        )
        self.assertEqual(1, spec["command"].split().count("--coverage"))

    def test_mocha_package_display_reporter_and_legacy_stdout_single_file_json(self):
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"test": "mocha --require test/support/env --reporter spec test/ test/acceptance/"}})
        )
        self.assertIsNone(mocha_tests.command_words("mocha -R spec test/"))
        self.assertIsNotNone(mocha_tests.command_words("npm test --silent", self.root))
        narrowed = proof_stability.narrow(
            "mocha", "npm test --silent", ["test/Route.js::Route > allows fallthrough"], tree=self.root
        )
        self.assertEqual(
            "npx --no-install mocha --require test/support/env test/Route.js --grep 'Route allows fallthrough'",
            narrowed,
        )

        # Legacy Mocha (< 7) writes JSON to stdout (output_path) and omits "file" on test items.
        (self.root / "test").mkdir()
        (self.root / "test/index.js").write_text("it('escapes html', () => {});\n")
        stdout_json = self.root / "suite.log"
        item = {"title": "escapes html", "fullTitle": "escapeHtml escapes html"}
        stdout_json.write_text(
            json.dumps(
                {
                    "stats": {"tests": 1, "passes": 1, "failures": 0, "pending": 0},
                    "tests": [item],
                    "passes": [item],
                    "failures": [],
                    "pending": [],
                }
            )
        )
        missing_sidecar = self.root / "missing.mocha.json"
        read_fn = reporters.reader(missing_sidecar, {"output": str(stdout_json)}, self.root)
        parsed = read_fn(missing_sidecar)
        self.assertEqual(["test/index.js::escapeHtml > escapes html"], parsed["passed"])

        # With a second JS file under test/, file-less Mocha JSON is ambiguous and fails closed.
        (self.root / "test/second.js").write_text("it('other', () => {});\n")
        self.assertIsNone(read_fn(missing_sidecar))


class SupersededDeletedTestFileTests(unittest.TestCase):
    def test_declared_test_names_across_languages(self):
        self.assertEqual(
            ["TestLRU", "ExampleLRU", "Example"],
            project_kinds.declared_test_names(
                "simplelru/lru_test.go", "func TestLRU(t *testing.T) {}\nfunc ExampleLRU() {}\n  func Example() {}\n"
            ),
        )
        self.assertEqual(
            ["SGR only", "SGR pair"],
            project_kinds.declared_test_names(
                "tests/strip.test.js", "test('SGR only', () => {});\nit(\"SGR pair\", () => {});\n"
            ),
        )
        self.assertEqual(
            ["works"],
            project_kinds.declared_test_names("src/lib.rs", "#[test]\nfn works() {}\n"),
        )

    @unittest.skipUnless(shutil.which("node"), "Node is required for real suite and gate execution")
    def test_deleted_test_file_passes_verify_and_protected_gate_only_when_fully_superseded(self):
        project = Project(
            {
                "package.json": json.dumps({"name": "cli", "scripts": {"test": "node --test tests/*.test.cjs"}}),
                "lib/help.cjs": "const { stripVTControlCharacters } = require('node:util');\n"
                "exports.stripColor = (s) => s.replace(/\\u001b\\[[0-9;]*m/g, '');\n"
                "exports.width = (s) => exports.stripColor(s).length;\n",
                "tests/strip.test.cjs": (
                    "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
                    "const { stripColor } = require('../lib/help.cjs');\n"
                    "test('SGR only', () => assert.equal(stripColor('\\u001b[4m'), ''));\n"
                    "const title = 'SGR pair'; test(title, () => assert.equal(stripColor('\\u001b[4mX\\u001b[24m'), 'X'));\n"
                ),
                "tests/keep.test.cjs": (
                    "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
                    "const { width } = require('../lib/help.cjs');\n"
                    "test('keeps plain width', () => assert.equal(width('abc'), 3));\n"
                ),
            }
        )
        self.addCleanup(project.close)
        run_dir = project.root / ".autocode/runs/superseded-js"
        seed_state = {"settings": {}, "workspace": str(project.root), "user_events": []}
        protected_oracles.reconcile(
            seed_state,
            seed_state["settings"],
            SimpleNamespace(run_dir=None),
            project.root,
            run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: "npm test --silent",
        )
        record = seed_state["settings"]["protected_tests"]

        # Candidate deletes stripColor() and tests/strip.test.cjs, and adds OSC-8 support + new test file.
        (project.root / "tests/strip.test.cjs").unlink()
        self.assertEqual(
            ["tests/strip.test.cjs"],
            tester_probes.reason_paths(
                "The inspected diff records tests/strip.test.cjs as the removed test file.",
                project.root,
            ),
        )
        self.assertEqual(
            [],
            tester_probes.reason_paths(
                "The inspected diff records tests/never_existed.cjs as the removed test file.",
                project.root,
            ),
        )
        project.write(
            {
                "lib/help.cjs": (
                    "const { stripVTControlCharacters } = require('node:util');\n"
                    "exports.width = (s) => stripVTControlCharacters(s).length;\n"
                ),
                "tests/osc.test.cjs": (
                    "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
                    "const { width } = require('../lib/help.cjs');\n"
                    "test('test_ac1_strips_osc_hyperlink', () => {\n"
                    "  assert.equal(width('\\u001b]8;;https://example.com\\u0007hi\\u001b]8;;\\u0007'), 2);\n"
                    "});\n"
                ),
            }
        )

        def make_state(entries):
            body = fixture_body()
            body["task_kind"] = "build"
            body["acceptance_criteria"] = [
                {
                    "id": "AC1",
                    "criterion": "Use stripVTControlCharacters",
                    "verification_method": "test: test_ac1_strips_osc_hyperlink",
                    "human_review": False,
                    "supersedes": entries,
                }
            ]
            body["milestones"][0]["acceptance_criteria"] = ["AC1"]
            body["milestones"][0]["affected_paths"] = ["lib/help.cjs", "tests/osc.test.cjs"]
            body["open_blocking_questions"] = []
            sealed = {"task_id": "t1", "revision": 1, "body": body}
            sealed["hash"] = util.digest(sealed)
            ev = {"kind": "goal_approval", "actor": "user_cli", "token": contracts.token(sealed)}
            return {
                "task_id": "t1",
                "workspace": str(project.root),
                "base_commit": project.base,
                "settings": {"regression": {}, "protected_tests": record},
                "goal_contract": {
                    **sealed,
                    "approval_status": "approved",
                    "approval_event": ev,
                    "origin": "planner_draft",
                },
                "user_events": [ev],
            }

        import autocode_regression as regression

        partial_state = make_state([{"file": "tests/strip.test.cjs", "test": "SGR only"}])
        with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
            partial_proof = regression.prove(partial_state, project.root, run_dir / "p-partial")
        self.assertEqual(verify.FAIL, partial_proof["verdict"])
        self.assertIn("Existing test files were deleted: tests/strip.test.cjs", partial_proof["failures"])

        full_entries = [
            {"file": "tests/strip.test.cjs", "test": "SGR only"},
            {"file": "tests/strip.test.cjs", "test": "SGR pair"},
        ]
        full_state = make_state(full_entries)
        with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
            full_proof = regression.prove(full_state, project.root, run_dir / "p-full")
        self.assertEqual(verify.PASS, full_proof["verdict"], full_proof)
        self.assertEqual(
            ["tests/strip.test.cjs::SGR only", "tests/strip.test.cjs::SGR pair"],
            full_proof["deleted_test_ids"]["tests/strip.test.cjs"]["tests"],
        )
        self.assertEqual([], full_proof["changed_code_inputs"]["custody_gaps"])
        self.assertEqual("PASS", full_proof["changed_code_evidence"]["status"], full_proof["changed_code_evidence"])

        import autocode_changed_code_proof as changed_code_proof

        fw = verify.detect_framework(project.root)
        _pkg, chosen_cmd, chosen_tests = changed_code_proof.selected_tests(
            fw,
            {
                "framework": {"name": "node"},
                "commands": {"regression": "node --test tests/vt.test.cjs", "suite": "node --test"},
                "checks": {
                    "regression_on_candidate": {"results": {"passed": ["tests/vt.test.cjs::test_ac1_strips_osc"]}},
                    "suite_on_candidate": {"results": {"passed": ["tests/vt.test.cjs::test_ac1_strips_osc", "other"]}},
                },
            },
            tree=project.root,
        )
        self.assertEqual("node --test tests/vt.test.cjs", chosen_cmd)
        self.assertEqual(["tests/vt.test.cjs::test_ac1_strips_osc"], chosen_tests)

        with tempfile.TemporaryDirectory() as tmp:
            opaque_root = Path(tmp).resolve()
            (opaque_root / "package.json").write_text(json.dumps({"scripts": {"test": "node --test && node -e 0"}}))
            self.assertIsNone(reporters.extension("npm test --silent", opaque_root, opaque_root))
            (opaque_root / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "test": "node --test && npm run check:type:ts",
                            "check:type:ts": "tsd && tsc -p tsconfig.ts.json",
                        }
                    }
                )
            )
            self.assertEqual("node.jsonl", reporters.extension("npm test --silent", opaque_root, opaque_root))
            self.assertEqual(
                "node --test-name-pattern x --test",
                proof_stability.narrow("node", "npm test --silent", ["a.test.js::x"], tree=opaque_root),
            )

        gate = protected_oracles.replay(full_state, project.root, run_dir / "gate", verify.scratch_run, timeout=30)
        self.assertEqual("PASS", gate["verdict"], gate)
        self.assertEqual(["tests/strip.test.cjs"], gate["superseded"]["deleted_files"])

        # Automatic superseded_correction relabel_guards when supersedes was omitted on the deleted file:
        unlisted_state = make_state([])
        unlisted_state["goal_contract"]["body"]["acceptance_criteria"][0]["verification_method"] = (
            "guard: test_ac1_strips_osc_hyperlink"
        )
        unlisted_state["goal_contract"]["hash"] = util.digest(
            {k: unlisted_state["goal_contract"][k] for k in ("task_id", "revision", "body")}
        )
        tok = contracts.token(unlisted_state["goal_contract"])
        unlisted_state["goal_contract"]["approval_event"] = {"kind": "goal_approval", "actor": "user_cli", "token": tok}
        unlisted_state["user_events"] = [unlisted_state["goal_contract"]["approval_event"]]
        with mock.patch.object(verify.diff_coverage, "collect", return_value=None):
            unlisted_state["regression_proof"] = regression.prove(unlisted_state, project.root, run_dir / "p-unlisted")
        self.assertEqual(verify.FAIL, unlisted_state["regression_proof"]["verdict"])
        rev = unlisted_state["regression_proof"]["source_revision"]
        self.assertTrue(superseded_correction.relabel_guards(unlisted_state, "tester", lambda: rev))
        self.assertEqual("draft", unlisted_state["goal_contract"]["approval_status"])
        self.assertEqual(
            full_entries,
            unlisted_state["goal_contract"]["body"]["acceptance_criteria"][0]["supersedes"],
        )

    def test_plan_check_catches_unlisted_deleted_test_file_and_exit_code_unnamed_cases_under_test_command(self):
        project = Project(
            {
                "pom.xml": "<project/>\n",
                "src/main/java/org/example/Cli.java": "class Cli {}\n",
                "src/test/java/org/example/OldTest.java": "",
                "simplelru/expirable_test.go": "package simplelru\nfunc TestExpirable(t *testing.T) {}\n",
            }
        )
        self.addCleanup(project.close)
        run_dir = project.root / ".autocode/runs/plan-check"
        seed = {"settings": {}, "workspace": str(project.root), "user_events": []}
        protected_oracles.reconcile(
            seed,
            seed["settings"],
            SimpleNamespace(run_dir=None),
            project.root,
            run_dir,
            is_test_path=verify.is_test_path,
            discover_command=lambda: "go test ./...",
        )
        record = seed["settings"]["protected_tests"]
        state = {
            "workspace": str(project.root),
            "settings": {"protected_tests": record, "regression": {"test_command": "go test ./..."}},
        }
        body = {
            "task_kind": "build",
            "deliverables": ["Move simplelru/expirable_test.go into expirable/"],
            "acceptance_criteria": [
                {"id": "AC1", "criterion": "moved", "verification_method": "test: TestMoved", "supersedes": []}
            ],
            "milestones": [{"id": "M1", "summary": "move", "affected_paths": ["simplelru", "expirable"]}],
        }
        with self.assertRaisesRegex(ValueError, r"removes or moves existing test file simplelru/expirable_test\.go"):
            plan_test_suite.check(state, body)

        # Citing another protected test file by line in the same sentence as a deleted file must NOT trigger on it:
        cited_body = {
            "task_kind": "build",
            "acceptance_criteria": [
                {
                    "id": "AC1",
                    "criterion": "moved",
                    "verification_method": "test: TestMoved",
                    "supersedes": [{"file": "simplelru/expirable_test.go", "test": "TestExpirable"}],
                },
                {
                    "id": "AC2",
                    "criterion": "simplelru/expirable_test.go does not exist and src/test/java/org/example/OldTest.java:1 stays intact",
                    "verification_method": "Validator checks simplelru/expirable_test.go does not exist while src/test/java/org/example/OldTest.java:1 remains",
                    "supersedes": [],
                },
                {
                    "id": "AC3",
                    "criterion": "suite passes",
                    "verification_method": "suite: run `go test ./...`",
                    "supersedes": [],
                },
            ],
            "milestones": [{"id": "M1", "summary": "move", "affected_paths": ["simplelru", "expirable"]}],
        }
        plan_test_suite.check(state, cited_body)

        mvn_state = {
            "workspace": str(project.root),
            "settings": {"regression": {"test_command": "mvn -B -q test"}},
        }
        mvn_body = {
            "task_kind": "build",
            "acceptance_criteria": [
                {"id": "AC1", "criterion": "count", "verification_method": "test: test_ac1_option_count"}
            ],
            "milestones": [
                {"id": "M1", "summary": "count", "affected_paths": ["src/test/java/org/example/OldTest.java"]}
            ],
        }
        with self.assertRaisesRegex(ValueError, r"Criteria AC1 name a test after test: or guard:"):
            plan_test_suite.check(mvn_state, mvn_body)


class ToolchainAndCommandGuardTests(unittest.TestCase):
    def test_suite_guard_prefix_and_sh_c_unwrapping(self):
        self.assertEqual("sh -c 'mvn -q test'", test_cases.guard_command("suite: run `sh -c 'mvn -q test'`"))
        self.assertEqual(
            {"src/test/java/org/example/CliTest.java"},
            plan_command.test_files("sh -c 'mvn -q test'", ["src/test/java/org/example/CliTest.java"]),
        )

    def test_java_and_maven_admission_and_tool_variables(self):
        self.assertIn("JAVA_HOME", tool_shell.TOOL_VARIABLES)
        for name in ("java", "javac", "mvn", "gradle"):
            self.assertIn(name, toolchain.ADMITTED)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            ws = base / "ws"
            ws.mkdir()
            git(ws, "init")
            jdk = base / "jdk"
            (jdk / "bin").mkdir(parents=True)
            (jdk / "lib").mkdir()
            (jdk / "bin/java").symlink_to("/bin/sh")
            mvn = base / "maven"
            (mvn / "bin").mkdir(parents=True)
            (mvn / "boot").mkdir()
            (mvn / "lib").mkdir()
            (mvn / "bin/mvn").write_text("#!/bin/sh\nexit 0\n")
            (mvn / "bin/mvn").chmod(0o755)
            env = {"PATH": f"{mvn / 'bin'}{os.pathsep}{jdk / 'bin'}{os.pathsep}/usr/bin:/bin", "JAVA_HOME": str(jdk)}
            with self.assertRaisesRegex(RuntimeError, "Maven installation"):
                toolchain.discover(ws, ["mvn -B -q test"], env)
            (mvn / "boot/plexus-classworlds-2.jar").touch()
            with self.assertRaisesRegex(RuntimeError, "Java installation"):
                toolchain.discover(ws, ["mvn -B -q test"], env)
            (jdk / "lib/modules").touch()
            found = toolchain.discover(ws, ["mvn -B -q test"], env)
            self.assertEqual(str(jdk), found["environment"]["JAVA_HOME"])
            self.assertIn(str(mvn), found["read_roots"])
            self.assertIn(str(jdk), found["read_roots"])
            gradle = base / "gradle"
            (gradle / "bin").mkdir(parents=True)
            (gradle / "lib").mkdir()
            shutil.copy2(mvn / "bin/mvn", gradle / "bin/gradle")
            env["PATH"] = str(gradle / "bin") + os.pathsep + env["PATH"]
            with self.assertRaisesRegex(RuntimeError, "Gradle installation"):
                toolchain.discover(ws, ["gradle test"], env)
            (gradle / "lib/gradle-launcher-8.0.jar").touch()
            self.assertIn(str(gradle), toolchain.discover(ws, ["gradle test"], env)["read_roots"])


class InvestigatorSandboxAndAbandonTests(unittest.TestCase):
    def test_probe_containment_error_fails_closed_when_nested_sandbox_exec_fails(self):
        builder_failure._sandbox_exec_unavailable.cache_clear()
        self.addCleanup(builder_failure._sandbox_exec_unavailable.cache_clear)
        failed = subprocess.CompletedProcess(
            args=["/usr/bin/sandbox-exec"], returncode=71, stdout="", stderr="sandbox_apply: Operation not permitted\n"
        )
        with (
            mock.patch.object(builder_failure.sys, "platform", "darwin"),
            mock.patch.object(Path, "is_file", return_value=True),
            mock.patch.object(builder_failure.subprocess, "run", return_value=failed),
        ):
            err = builder_failure.probe_containment_error()
        self.assertIsNotNone(err)
        self.assertIn("cannot start a sandbox here", err)

    def test_abandon_clears_investigate_stuck_pending_report_repair(self):
        state = {
            "status": "RUNNING",
            "phase": "VALIDATING",
            "next_stage": "investigate_stuck",
            "stuck_investigation": {
                "identity": "proof-failure:1",
                "mode": "builder_failure",
                "reason": "Proof failed",
                "status": "PAUSED_REPEATED_FAILURE",
                "phase": "VALIDATING",
                "stage": "tester",
                "failure_evidence": {
                    "diagnosis": {"regression_proof": {"review_stage": "tester", "review_phase": "VALIDATING"}}
                },
            },
            "stuck_investigations": [{"identity": "proof-failure:1"}],
            "pending_report_repair": {"original": {"stage": "investigate_stuck"}, "attempts": 2},
            "settings": {"roles": {}},
        }
        status, _reason = stuck_job.abandon(state, "probe rejected")
        self.assertEqual("", status)
        self.assertEqual("tester", state["next_stage"])
        self.assertNotIn("pending_report_repair", state)
        self.assertEqual(1, len(state["report_repair_archive"]))


if __name__ == "__main__":
    unittest.main()
