"""Real Node events and hostile evidence controls for named case proof."""

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_node_tests as node_tests
import autocode_regression as regression
import autocode_verify as verify

from tests.test_verify import Project


class CommandTests(unittest.TestCase):
    def test_only_direct_test_commands_are_instrumented(self):
        for command in ("node --test tests/a.cjs", '/usr/bin/node --test "tests/a b.cjs"'):
            self.assertTrue(node_tests.command_words(command))
            self.assertTrue(verify.expects_results(None, command))
        for command in (
            "node tests/a.cjs --test",
            "npm test",
            "node --test | cat",
            "node --test; true",
            "node --test\ntrue",
            "node --test --watch",
            "node --test --test-reporter=spec",
            "node -- tests/a.cjs --test",
            "node --test $(echo tests/a.cjs)",
            'node --test "unterminated',
        ):
            with self.subTest(command=command):
                self.assertIsNone(node_tests.command_words(command))
                self.assertEqual(command, node_tests.instrument(command, "/tmp/proof.jsonl"))

    def test_a_test_script_that_builds_first_names_its_build_steps(self):
        steps, invocation = node_tests.script_steps("tsc -p tsconfig.test.json && node --test out-test/*.test.js")
        self.assertEqual("tsc -p tsconfig.test.json", steps)
        self.assertEqual("node --test test/a.test.cjs", invocation.targeted(["test/a.test.cjs"]))
        self.assertEqual("rm -rf out && tsc", node_tests.script_steps("rm -rf out && tsc && node --test")[0])
        self.assertEqual("npm exec --call 'rm -rf out && tsc'", node_tests.build_command("rm -rf out && tsc"))
        for script in (
            None,
            "node --test",  # nothing to build first
            "tsc && vitest run",  # the last step is not node --test
            "tsc &&  && node --test",
            "tsc\n&& node --test",
            "tsc\r&& node --test",
        ):
            with self.subTest(script=script):
                self.assertIsNone(node_tests.script_steps(script))

    def test_an_npm_test_script_that_is_nodes_own_runner_is_run_with_the_reporter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            def package(scripts):
                (root / "package.json").write_text(json.dumps({"scripts": scripts}))

            package({"test": "node --test tests/*.test.js"})
            self.assertEqual((None, "node --test tests/*.test.js"), node_tests.npm_test("npm test --silent", root))
            self.assertTrue(verify.expects_results(None, "npm test --silent", root))
            self.assertFalse(verify.expects_results(None, "npm test --silent", root, scripts=False))
            self.assertFalse(verify.expects_results(None, "npm test --silent"), "no tree, no package to read")
            actual = node_tests.instrument_npm("npm test --silent", root / "proof.jsonl", root)
            # The path pattern stays unquoted, for the shell to expand as it does under npm.
            self.assertTrue(actual.startswith("node --test-reporter=spec "), actual)
            self.assertTrue(
                actual.endswith(f"--test-reporter-destination={root / 'proof.jsonl'} --test tests/*.test.js")
            )
            self.assertEqual(actual, verify._with_results(None, "npm test --silent", root / "proof.jsonl", root))
            self.assertEqual(
                "npm test --silent",
                verify._with_results(None, "npm test --silent", root / "proof.jsonl", root, scripts=False),
            )
            package({"test": "node\t--test 'tests/a b.test.js'"})
            self.assertEqual(
                node_tests.instrument("node --test 'tests/a b.test.js'", root / "proof.jsonl"),
                node_tests.instrument_npm("npm test", root / "proof.jsonl", root),
                "a runtime the script does not write plainly is rebuilt from its words",
            )
            package({"test": "tsc -p . && node --test out/*.test.js"})
            self.assertEqual(("tsc -p .", "node --test out/*.test.js"), node_tests.npm_test("npm test", root))
            actual = node_tests.instrument_npm("npm test", root / "proof.jsonl", root)
            self.assertTrue(actual.startswith("npm exec --call 'tsc -p .' && node --test-reporter=spec "), actual)
            self.assertTrue(actual.endswith(" --test out/*.test.js"), actual)
            (root / "web").mkdir()
            (root / "web" / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
            self.assertIsNone(node_tests.npm_test("npm --prefix web test", root), "the script runs in its package")
            package({"test": "node --test"})
            (root / ".npmrc").write_text("node-options=--test-name-pattern=add\n")
            self.assertIsNone(node_tests.npm_test("npm test", root), "npm's configuration changes what the script runs")
            (root / ".npmrc").unlink()
            self.assertEqual((None, "node --test"), node_tests.npm_test("npm test", root))
            package({"test": "vitest run"})
            self.assertIsNone(node_tests.npm_test("npm test", root), "Vitest reports through its own reporter")
            for scripts, command in (
                ({"test": "node --test", "pretest": "node build.js"}, "npm test"),  # npm runs more than the script
                ({"test": "node --test", "posttest": "node clean.js"}, "npm test"),
                ({"test": "node --test"}, "npm test -- tests/a.test.js"),  # appended after the script
                ({"test": "node --test"}, "npm run build"),
                ({"test": "ava tests"}, "npm test"),
                ({"test": "NODE_ENV=test node --test"}, "npm test"),
                ({"test": "node --test | tap-spec"}, "npm test"),
                ({"test": ["node", "--test"]}, "npm test"),
                ({}, "npm test"),
            ):
                with self.subTest(scripts=scripts, command=command):
                    package(scripts)
                    self.assertIsNone(node_tests.npm_test(command, root))
                    self.assertIsNone(node_tests.instrument_npm(command, root / "proof.jsonl", root))
                    self.assertFalse(verify.expects_results(None, command, root))

    def test_configured_node_collector_keeps_runtime_and_options_for_changed_tests(self):
        command = "/configured/node --no-warnings --test --require ./setup.cjs --test-concurrency=1 old.test.cjs"
        framework = verify.command_framework(command)
        self.assertEqual("node", framework.name)
        self.assertEqual(
            [
                "/configured/node",
                "--no-warnings",
                "--test",
                "--require",
                "./setup.cjs",
                "--test-concurrency=1",
                "tests/new test.cjs",
            ],
            shlex.split(framework.targeted(["tests/new test.cjs", "tests/test_other.py"])),
        )

    def test_bare_assignment_prefix_is_recognized(self):
        # The same literal prefix without `env` is the same invocation (#4599);
        # a bare NODE_OPTIONS stays refused, as behind `env`.
        framework = verify.command_framework("TEST_X=1 node --test old.test.cjs")
        self.assertEqual("node", framework.name)
        self.assertEqual(
            ["TEST_X=1", "node", "--test", "new.test.cjs"], shlex.split(framework.targeted(["new.test.cjs"]))
        )
        self.assertIsNone(verify.command_framework("NODE_OPTIONS=--no-warnings node --test old.test.cjs"))

    def test_preload_options_before_test_are_not_mistaken_for_a_script(self):
        for options in (
            ["--require", "./setup.cjs"],
            ["-r", "./setup.cjs"],
            ["--import", "./setup.mjs"],
            ["--require=./setup.cjs"],
        ):
            with self.subTest(options=options):
                words = ["/configured/node", *options, "--test", "old.test.cjs"]
                framework = verify.command_framework(shlex.join(words))
                self.assertEqual("node", framework.name)
                self.assertEqual([*words[:-1], "new.test.cjs"], shlex.split(framework.targeted(["new.test.cjs"])))
        for command in (
            "node --require ./setup.cjs script.cjs --test",
            "node -r ./setup.cjs -- --test",
            "node --require --test old.test.cjs",
            "node --future-option --test old.test.cjs",
        ):
            with self.subTest(command=command):
                self.assertIsNone(verify.command_framework(command))
                self.assertEqual(command, node_tests.instrument(command, "/tmp/proof.jsonl"))

    def test_unknown_option_arity_keeps_original_suite_and_wrappers_are_not_collectors(self):
        for command in (
            "node --test --future-option value old.test.cjs",
            'node --test --future-option value "old suite"/*.test.cjs',
            "node --test old.test.cjs --test-name-pattern=kept",
            "node --test --require",
        ):
            with self.subTest(command=command):
                framework = verify.command_framework(command)
                self.assertEqual(command, framework.targeted(["new.test.cjs"]))
        for command in (
            "env NODE_OPTIONS=--no-warnings node --test old.test.cjs",
            "node script.cjs --test",
            "node --test old.test.cjs && true",
        ):
            with self.subTest(command=command):
                self.assertIsNone(verify.command_framework(command))

    def test_targeted_paths_keep_the_option_boundary_and_cannot_become_flags(self):
        for command, expected in [
            ("node --test -- old.test.cjs", ["node", "--test", "--", "./--new.test.cjs"]),
            ("node --test old.test.cjs", ["node", "--test", "./--new.test.cjs"]),
        ]:
            with self.subTest(command=command):
                self.assertEqual(expected, shlex.split(verify.command_framework(command).targeted(["--new.test.cjs"])))

    def test_execution_identity_binds_configured_node_bytes_and_keeps_incomplete_baseline_fresh(self):
        project = Project({"product.cjs": "module.exports=1;\n"})
        self.addCleanup(project.close)
        runtime = Path(project.temp.name) / "runtime"
        runtime.mkdir()
        node = runtime / "node"
        node.write_text("fake Node version one\n")
        node.chmod(0o755)
        preload = runtime / "setup.cjs"
        preload.write_text("globalThis.proofSetup=17;\n")
        command = shlex.join([str(node), "--test", "--require", str(preload), "tests/one.test.cjs"])
        before = verify.execution_identity(project.root, command=command)
        self.assertEqual(str(node.resolve()), before["interpreter"]["path"])
        self.assertFalse(before["reuse_supported"])
        node.write_text("fake Node version two\n")
        after = verify.execution_identity(project.root, command=command)
        self.assertNotEqual(before["interpreter"]["sha256"], after["interpreter"]["sha256"])
        baseline = verify.baseline_identity(project.root, command=command)
        self.assertEqual(after["interpreter"], baseline["interpreter"])
        self.assertFalse(baseline["cache_binding_complete"])
        self.assertFalse(baseline["reuse_supported"])
        self.assertEqual("fresh_execution_only", baseline["cache_policy"])

    def test_node_identity_resolves_relative_runtimes_and_path_from_the_workspace(self):
        project = Project({"product.cjs": "module.exports=1;\n"})
        self.addCleanup(project.close)
        controller = tempfile.TemporaryDirectory(prefix="node-controller-")
        self.addCleanup(controller.cleanup)
        controller_root = Path(controller.name).resolve()
        for root, version in ((project.root, "workspace"), (controller_root, "controller")):
            for relative in ("node", "runtime/node"):
                binary = root / relative
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_text(version + "\n")
                binary.chmod(0o755)
        original_path = os.environ.get("PATH", "")
        cases = [
            ("./node", None, "node"),
            ("runtime/node", None, "runtime/node"),
            ("node", "runtime", "runtime/node"),
            ("node", "", "node"),
            ("node", str(project.root / "runtime"), "runtime/node"),
        ]
        with contextlib.chdir(controller_root):
            for runtime, entry, relative in cases:
                with self.subTest(runtime=runtime, path_entry=entry):
                    search_path = original_path if entry is None else entry + os.pathsep + original_path
                    with mock.patch.dict(os.environ, {"PATH": search_path}):
                        binary = project.root / relative
                        before = verify.execution_identity(project.root, command=runtime + " --test one.cjs")
                        self.assertEqual(str(binary.resolve()), before["interpreter"]["path"])
                        binary.write_text(binary.read_text() + "changed bytes\n")
                        after = verify.execution_identity(project.root, command=runtime + " --test one.cjs")
                        self.assertNotEqual(before["interpreter"]["sha256"], after["interpreter"]["sha256"])
                        self.assertFalse(after["reuse_supported"])


@unittest.skipUnless(shutil.which("node"), "Node is required to execute the owned reporter")
class ReporterProtocolTests(unittest.TestCase):
    """Synthetic TestsStream events exercise the reporter, without running a test suite.

    Node 22.14's Test.getReportDetails omits type for ordinary tests; Suite supplies
    'suite'. Node 22.15 also supplies 'test'. Both shapes use this same protocol.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="node-reporter-events-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.path = self.root / "proof.node.jsonl"

    def case(self, name, *, details, outcome="pass", nesting=0, line=2):
        data = {"file": str(self.root / "cases.cjs"), "name": name, "nesting": nesting, "line": line, "column": 1}
        return [
            {"type": "test:start", "data": data},
            {"type": "test:" + outcome, "data": {**data, "details": details}},
        ]

    def summary(self, **values):
        counts = dict(tests=0, suites=0, passed=0, failed=0, skipped=0, todo=0, cancelled=0)
        return {"type": "test:summary", "data": {"counts": {**counts, **values}}}

    def report(self, events):
        reporter = Path(node_tests.__file__).with_name("autocode_node_reporter.cjs").resolve()
        script = """const fs = require('node:fs');
const reporter = require(process.argv[1]);
const events = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  for await (const row of reporter(events)) process.stdout.write(row);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            [shutil.which("node"), "-e", script, str(reporter)],
            input=json.dumps(events),
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.path.write_text(result.stdout)
        return node_tests.results(self.path)

    def test_legacy_ordinary_outcomes_are_named_proof(self):
        events = self.case("test_guard", details={"duration_ms": 0.1})
        events += [{"type": "test:stdout", "data": {"message": '{"test_type":"test","name":"forged"}'}}]
        events += self.case(
            "test_fix", details={"duration_ms": 0.2, "error": {"failureType": "testCodeFailure"}}, outcome="fail"
        )
        events.append(self.summary(tests=2, passed=1, failed=1))
        proof = self.report(events)
        self.assertIsNotNone(proof)
        self.assertEqual(["cases.cjs::test_guard"], proof["passed"])
        self.assertEqual(["cases.cjs::test_fix"], proof["failed"])
        self.assertEqual([], proof["collection_errors"])
        self.assertEqual((2, True), (proof["total"], proof["complete"]))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        failure = next(row for row in rows if row.get("type") == "fail")
        self.assertEqual("testCodeFailure", failure["failure_type"])

    def test_explicit_suite_and_test_types_keep_their_meaning(self):
        suite = self.case("named suite", details={"duration_ms": 0.3, "type": "suite"})
        nested = self.case("test_guard", details={"duration_ms": 0.1, "type": "test"}, nesting=1, line=3)
        proof = self.report([suite[0], *nested, suite[1], self.summary(tests=1, suites=1, passed=1)])
        self.assertIsNotNone(proof)
        self.assertEqual(["cases.cjs::named suite::test_guard"], proof["passed"])
        self.assertEqual([], proof["failed"])
        self.assertEqual((1, True), (proof["total"], proof["complete"]))

    def test_legacy_collection_and_cancellation_are_nonpassing(self):
        cases = [
            ("empty file", "pass", None, "passed", True),
            ("collection", "fail", "testCodeFailure", "failed", True),
            ("hook", "fail", "hookFailed", "failed", False),
            ("parent cancellation", "fail", "cancelledByParent", "cancelled", False),
            ("abort", "fail", "testAborted", "cancelled", False),
            ("timeout", "fail", "testTimeoutFailure", "cancelled", False),
        ]
        for name, outcome, failure_type, counter, wrapper in cases:
            with self.subTest(name=name):
                details = {"duration_ms": 0.1}
                if failure_type:
                    details["error"] = {"failureType": failure_type}
                events = self.case(
                    str(self.root / "cases.cjs") if wrapper else "test_case",
                    details=details,
                    outcome=outcome,
                    line=1 if wrapper else 2,
                )
                proof = self.report([*events, self.summary(tests=1, **{counter: 1})])
                self.assertIsNotNone(proof)
                identity = "cases.cjs::[collection]" if wrapper else "cases.cjs::test_case"
                failed = [identity] if outcome == "fail" else []
                self.assertEqual([], proof["passed"])
                self.assertEqual(failed, proof["failed"])
                self.assertEqual(failed, proof["collection_errors"])
                self.assertEqual(failed if wrapper else [], proof["uncollected"])
                self.assertEqual((len(failed), True), (proof["total"], proof["complete"]))

    def test_invalid_details_and_explicit_types_remain_unusable(self):
        invalid = [None, [], [{"type": "test"}], "test", 0, False]
        invalid += [{"duration_ms": 0.1, "type": value} for value in (None, "", "unknown", "hook", False, 1)]
        for details in invalid:
            with self.subTest(details=details):
                events = self.case("test_case", details=details)
                self.assertIsNone(self.report([*events, self.summary(tests=1, passed=1)]))
        events = self.case("test_case", details={"duration_ms": 0.1})
        events[-1]["data"].pop("details")
        self.assertIsNone(self.report([*events, self.summary(tests=1, passed=1)]))

    def test_retained_missing_test_type_is_rejected(self):
        proof = self.report(
            [
                *self.case("test_guard", details={"duration_ms": 0.1, "type": "test"}),
                self.summary(tests=1, passed=1),
            ]
        )
        self.assertIsNotNone(proof)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        next(row for row in rows if row.get("type") == "pass").pop("test_type")
        self.path.write_text("\n".join(map(json.dumps, rows)) + "\n")
        self.assertIsNone(node_tests.results(self.path))


@unittest.skipUnless(shutil.which("node"), "Node is required for the actual test-runner protocol")
class NodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.evidence = self.root / "evidence"
        self.framework = verify.Framework("node", "node --test")

    def run_node(self, files, *, label="probe"):
        for name, source in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(source)
        command = "node --test " + shlex.join(list(files))
        return verify.run_suite(self.framework, command, self.root, self.evidence, label, timeout=20)

    def test_named_outcomes_nested_suites_and_same_name_in_other_files(self):
        receipt = self.run_node(
            {
                "a.test.cjs": "const {test,describe}=require('node:test');"
                "const assert=require('node:assert/strict');"
                "test('test_ok',()=>{});test('test_bad',()=>assert.fail('wrong'));"
                "test('test_skip',{skip:true},()=>{});"
                "describe('group',()=>{test('test_nested',()=>{});"
                "test('test_todo',{todo:true},()=>assert.fail('todo'));});",
                "b.test.cjs": "require('node:test')('test_ok',()=>{});",
            }
        )
        self.assertEqual(1, receipt["exit_code"], receipt)
        self.assertEqual(
            {
                "passed": ["a.test.cjs::group::test_nested", "a.test.cjs::test_ok", "b.test.cjs::test_ok"],
                "failed": ["a.test.cjs::test_bad"],
                "skipped": ["a.test.cjs::group::test_todo", "a.test.cjs::test_skip"],
                "collection_errors": [],
                "uncollected": [],
                "total": 6,
                "complete": True,
            },
            receipt["results"],
        )

    def test_forged_stdout_empty_file_and_early_exit_do_not_prove_a_named_case(self):
        for source in (
            "console.log('PASS test_fake');",
            "console.log(JSON.stringify({type:'pass',name:'test_fake'}));",
            "require('node:test')('test_fake',()=>{process.exit(0)});",
        ):
            with self.subTest(source=source):
                receipt = self.run_node({"test_fake.cjs": source})
                self.assertTrue(receipt["results_expected"])
                self.assertEqual([], (receipt["results"] or {}).get("passed", []), receipt)

    def test_collection_and_hook_errors_do_not_reproduce_a_bug(self):
        cases = [
            ("require('./missing.cjs');", ["a.cjs::[collection]"]),
            (
                "const {test,before}=require('node:test');before(()=>{throw Error('setup')});test('test_case',()=>{});",
                [],
            ),
        ]
        for source, uncollected in cases:
            with self.subTest(source=source):
                receipt = self.run_node({"a.cjs": source})
                self.assertEqual(1, receipt["exit_code"])
                self.assertTrue(receipt["results"]["collection_errors"], receipt)
                self.assertEqual(receipt["results"]["failed"], receipt["results"]["collection_errors"])
                # Only a file that never imported is uncollected; a failed hook executed (#503).
                self.assertEqual(uncollected, receipt["results"]["uncollected"], receipt)

    def test_repeated_loop_identities_settle_and_any_failure_fails_the_identity(self):
        receipt = self.run_node(
            {"a.cjs": "const {test}=require('node:test');for(let i=0;i<2;i++)test('test_same',()=>{});"}
        )
        self.assertEqual(0, receipt["exit_code"])
        self.assertEqual(["a.cjs::test_same"], receipt["results"]["passed"])
        failed = self.run_node(
            {
                "a.cjs": "const assert=require('node:assert');const {test}=require('node:test');"
                "for(let i=0;i<2;i++)test('test_same',()=>{assert.strictEqual(i,0);});"
            }
        )
        self.assertEqual(1, failed["exit_code"])
        self.assertEqual((["a.cjs::test_same"], []), (failed["results"]["failed"], failed["results"]["passed"]))

    def test_aborted_test_is_not_a_passing_case(self):
        receipt = self.run_node(
            {
                "a.cjs": "const ac=new AbortController(); ac.abort();"
                "require('node:test')('test_cancel',{signal:ac.signal},()=>{});"
            }
        )
        self.assertEqual(1, receipt["exit_code"], receipt)
        result = receipt["results"]
        self.assertIsNotNone(result, receipt)
        self.assertNotIn("a.cjs::test_cancel", result["passed"])
        self.assertIn("a.cjs::test_cancel", result["collection_errors"])
        self.assertEqual([], result["uncollected"])

    def test_timeout_and_running_abort_keep_complete_nonpassing_results(self):
        # Keep Node's event loop alive until its test timeout, including on Node 22.
        sources = {
            "testTimeoutFailure": "test('test_cancel', {timeout:100}, async t=>{"
            "const hold=setTimeout(()=>{},1000);t.after(()=>clearTimeout(hold));"
            "await new Promise(()=>{});});",
            "testAborted": "const ac=new AbortController();"
            "test('test_cancel',{signal:ac.signal,timeout:1000},async()=>{"
            "setImmediate(()=>ac.abort(new Error('fixture abort')));await new Promise(()=>{});});",
        }
        for failure_type, source in sources.items():
            with self.subTest(failure_type=failure_type):
                receipt = self.run_node({"a.cjs": "const {test}=require('node:test');test('test_ok',()=>{});" + source})
                self.assertEqual(1, receipt["exit_code"], receipt)
                self.assertFalse(receipt["timed_out"], receipt)
                events = [json.loads(line) for line in (self.evidence / "probe.node.jsonl").read_text().splitlines()]
                failure = next(row for row in events if row.get("name") == "test_cancel" and row["type"] == "fail")
                self.assertEqual(failure_type, failure["failure_type"])
                self.assertEqual(
                    (1, 0, 1), tuple(events[-2]["counts"][name] for name in ("passed", "failed", "cancelled"))
                )
                self.assertEqual(
                    {
                        "passed": ["a.cjs::test_ok"],
                        "failed": ["a.cjs::test_cancel"],
                        "skipped": [],
                        "collection_errors": ["a.cjs::test_cancel"],
                        "uncollected": [],
                        "total": 2,
                        "complete": True,
                    },
                    receipt["results"],
                )

    def regression_proof(self, *, ordinary):
        preamble = "const {test}=require('node:test');const assert=require('node:assert/strict');const p=require('./product.cjs');\n"
        healthy = "test('test_existing',()=>assert.equal(p.existing(),1));\n"
        cancelled = "test('test_increment',{timeout:100},async t=>{const hold=setTimeout(()=>{},1000);"
        cancelled += "t.after(()=>clearTimeout(hold));assert.equal(await p.increment(4),5);});\n"
        restored = "test('test_restore',async()=>{for(const x of [-7,-1,0,4,16]){const value=p.increment(x);"
        restored += "assert.ok(value instanceof Promise);const pending=Symbol('pending');"
        restored += "assert.equal(await Promise.race([value,Promise.resolve(pending)]),x+1);}});\n"
        seed = preamble + healthy + (cancelled if ordinary else "")
        project = Project(
            {
                "product.cjs": "exports.existing=()=>1;exports.increment=x=>new Promise(()=>{});\n",
                "suite.test.cjs": seed,
            }
        )
        self.addCleanup(project.close)
        command = "node --test suite.test.cjs"
        framework = verify.Framework("node", command, node_files=["suite.test.cjs"])
        baseline = verify.baseline(
            project.root,
            project.base,
            project.evidence / "baseline-run",
            framework=framework,
            suite_command=command,
            timeout=20,
        )
        project.write(
            {
                "product.cjs": "exports.existing=()=>1;exports.increment=x=>Promise.resolve(x+1);\n",
                "suite.test.cjs": seed + (restored if ordinary else cancelled),
            }
        )
        proof = verify.verify(
            project.root,
            project.base,
            project.evidence / "proof",
            framework=framework,
            suite_command=command,
            base_suite=baseline,
            timeout=20,
            new_behavior=False,
        )
        self.assertEqual("derived:node", proof["commands"]["regression_source"], proof)
        self.assertTrue((project.root / "suite.test.cjs").read_text().startswith(seed))
        for receipt in proof["checks"].values():
            self.assertFalse(receipt["timed_out"], receipt)
            self.assertTrue(verify.command_receipt.completed(receipt), receipt)
        return proof

    def test_cancellation_alone_cannot_reproduce_a_bugfix(self):
        proof = self.regression_proof(ordinary=False)
        self.assertEqual(verify.FAIL, proof["verdict"], proof)
        self.assertEqual([], proof["fail_to_pass"], proof)
        self.assertEqual(["suite.test.cjs::test_existing"], proof["pass_to_pass"], proof)
        base = proof["checks"]["regression_on_base"]["results"]
        self.assertTrue(base["complete"])
        self.assertEqual(["suite.test.cjs::test_increment"], base["failed"])
        self.assertEqual(base["failed"], base["collection_errors"])

    def test_ordinary_regression_restores_bugfix_beside_cancelled_seed(self):
        proof = self.regression_proof(ordinary=True)
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual(["suite.test.cjs::test_restore"], proof["fail_to_pass"], proof)
        self.assertEqual(["suite.test.cjs::test_existing"], proof["pass_to_pass"], proof)
        base = proof["checks"]["regression_on_base"]["results"]
        self.assertEqual(["suite.test.cjs::test_increment"], base["collection_errors"])
        self.assertEqual(["suite.test.cjs::test_increment", "suite.test.cjs::test_restore"], base["failed"])
        candidate = proof["checks"]["suite_on_candidate"]
        self.assertEqual(0, candidate["exit_code"])
        self.assertTrue(candidate["results"]["complete"])
        self.assertEqual(3, len(candidate["results"]["passed"]))

    def test_incomplete_malformed_or_inconsistent_evidence_is_never_credited(self):
        receipt = self.run_node({"a.cjs": "require('node:test')('test_case',()=>{});"})
        self.assertEqual(["a.cjs::test_case"], receipt["results"]["passed"])
        path = self.evidence / "probe.node.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        broken_counts = json.loads(json.dumps(rows))
        broken_counts[-2]["counts"]["passed"] += 1
        variants = [
            rows[:-1],
            rows[:1] + rows[2:],
            rows[:-2] + rows[-1:],
            rows + [{"type": "pass"}],
            rows[:2] + [rows[2]] + rows[2:],
            broken_counts,
            rows[:-2] + [{"type": "summary", "counts": []}, rows[-1]],
            [None],
            [{"protocol": "autocode-node-tests", "version": 2}, *rows[1:]],
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                path.write_text("\n".join(map(json.dumps, variant)) + "\n")
                self.assertIsNone(node_tests.results(path))
        path.write_text("{not JSON}\n")
        self.assertIsNone(node_tests.results(path))
        path.unlink()
        self.assertIsNone(node_tests.results(path))

    def test_generic_suite_keeps_its_exit_code_and_does_not_reuse_stale_results(self):
        self.run_node({"a.cjs": "require('node:test')('test_case',()=>{});"})
        receipt = verify.run_suite(
            self.framework, 'node -e "process.exit(0)"', self.root, self.evidence, "probe", timeout=20
        )
        self.assertEqual(0, receipt["exit_code"])
        self.assertFalse(receipt["results_expected"])
        self.assertIsNone(receipt["results"])
        # A subsequent failed Node launch must delete the previous named report.
        receipt = verify.run_suite(
            self.framework, "/missing/node --test a.cjs", self.root, self.evidence, "probe", timeout=20
        )
        self.assertTrue(receipt["results_expected"])
        self.assertIsNone(receipt["results"])

    PAGER = (
        "function pageCount(total,size){if(size<=0)throw new RangeError('size');return Math.ceil(total/size);}\n"
        "module.exports={pageCount};\n"
    )
    PAGER_TESTS = (
        "const {test}=require('node:test');const assert=require('node:assert/strict');"
        "const {pageCount}=require('../src/pager.js');\n"
        "test('returns the page count for an exact multiple',()=>assert.equal(pageCount(10,5),2));\n"
        "test('counts a partial last page',()=>assert.equal(pageCount(11,5),3));\n"
    )

    def refactor(self, pager, added=None, mark="guard: "):
        """The proof of a change to src/pager.js, in a project whose suite is ``npm test``, guarded by the two
        tests the project already has, each named by its title. ``added`` is a new test file's (name, guard,
        source), whose test guards the change too, or with the ``mark`` "test: " proves what the change adds."""
        project = Project(
            {
                "package.json": json.dumps({"name": "pager", "scripts": {"test": "node --test tests/*.test.js"}}),
                "src/pager.js": self.PAGER,
                "tests/pager.test.js": self.PAGER_TESTS,
            }
        )
        self.addCleanup(project.close)
        self.assertEqual("npm test --silent", verify.detect_framework(project.root).suite)
        project.write({"src/pager.js": pager, **({added[0]: added[2]} if added else {})})
        criteria = [
            {
                "id": "AC1",
                "criterion": "exact",
                "verification_method": "guard: returns the page count for an exact multiple",
            },
            {"id": "AC2", "criterion": "partial", "verification_method": "guard: counts a partial last page"},
            *([{"id": "AC3", "criterion": "sizes", "verification_method": mark + added[1]}] if added else []),
        ]
        state = {
            "goal_contract": {"body": {"task_kind": "build", "acceptance_criteria": criteria}},
            "base_commit": project.base,
            "settings": {"regression": {"test_timeout": 30}},
        }
        proof = regression.prove(state, project.root, project.evidence / "proof")
        return proof, json.loads(Path(proof["path"]).read_text())["checks"]["suite_on_candidate"]

    @unittest.skipUnless(shutil.which("npm"), "the project's suite is npm test")
    def test_a_refactor_that_changes_no_test_is_proved_by_the_npm_suites_own_tests(self):
        helper = "function need(size){if(size<=0)throw new RangeError('size');}\n"
        proof, suite = self.refactor(
            helper + self.PAGER.replace("if(size<=0)throw new RangeError('size');", "need(size);")
        )
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual(
            {
                "AC1": ["tests/pager.test.js::returns the page count for an exact multiple"],
                "AC2": ["tests/pager.test.js::counts a partial last page"],
            },
            proof["case_tests"],
        )
        self.assertEqual("npm test --silent", proof["commands"]["suite"])
        self.assertTrue(suite["results_expected"], suite)
        self.assertEqual(
            [
                "tests/pager.test.js::counts a partial last page",
                "tests/pager.test.js::returns the page count for an exact multiple",
            ],
            suite["results"]["passed"],
        )

    @unittest.skipUnless(shutil.which("npm"), "the project's suite is npm test")
    def test_a_new_test_file_does_not_take_the_existing_titled_tests_out_of_the_suite(self):
        # Every test of tests/pager.test.js was "test" by name, from its file's .test.js, so a new test file,
        # which says test(...), named them all and none could guard the change (live run, 2026-11-13).
        added = (
            "tests/pager-validation.test.js",
            "test_ac3_sizes_throw",
            "const {test}=require('node:test');const assert=require('node:assert/strict');"
            "const {pageCount}=require('../src/pager.js');\n"
            "test('test_ac3_sizes_throw',()=>assert.throws(()=>pageCount(10,0),RangeError));\n",
        )
        helper = "function need(size){if(size<=0)throw new RangeError('size');}\n"
        proof, _ = self.refactor(
            helper + self.PAGER.replace("if(size<=0)throw new RangeError('size');", "need(size);"), added
        )
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual(
            {
                "AC1": ["tests/pager.test.js::returns the page count for an exact multiple"],
                "AC2": ["tests/pager.test.js::counts a partial last page"],
                "AC3": ["tests/pager-validation.test.js::test_ac3_sizes_throw"],
            },
            proof["case_tests"],
        )

    FIRST_PAGE = (
        "tests/first-page.test.js",
        "test_ac3_first_page_of_any_items_is_one",
        "const {test}=require('node:test');const assert=require('node:assert/strict');"
        "const {firstPage}=require('../src/pager.js');\n"
        "test('test_ac3_first_page_of_any_items_is_one',()=>assert.equal(firstPage(3),1));\n",
    )
    WITH_FIRST_PAGE = "function firstPage(total){return total>0?1:0;}\nmodule.exports={pageCount,firstPage};\n"

    @unittest.skipUnless(shutil.which("npm"), "the project's suite is npm test")
    def test_guards_that_are_all_titles_rest_on_the_existing_tests_beside_a_new_test_file(self):
        # A dependency upgrade's plan guarded the four existing tests by their titles and proved the upgrade
        # with new tests in a new file (live run, 2026-11-14). No guard was a test name, so the proof was
        # told of no guard, never ran the suite on the original code with the new file, and found "no test
        # named test_ac3_<what it checks>" for each; the Builder then copied the existing tests under those names.
        proof, _ = self.refactor(
            self.PAGER.replace("module.exports={pageCount};\n", self.WITH_FIRST_PAGE), self.FIRST_PAGE, "test: "
        )
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual(
            {
                "AC1": ["tests/pager.test.js::returns the page count for an exact multiple"],
                "AC2": ["tests/pager.test.js::counts a partial last page"],
                "AC3": ["tests/first-page.test.js::test_ac3_first_page_of_any_items_is_one"],
            },
            proof["case_tests"],
        )

    @unittest.skipUnless(shutil.which("npm"), "the project's suite is npm test")
    def test_a_titled_guard_broken_beside_a_new_test_file_is_not_proved(self):
        broken = self.PAGER.replace("Math.ceil", "Math.floor")
        proof, _ = self.refactor(
            broken.replace("module.exports={pageCount};\n", self.WITH_FIRST_PAGE), self.FIRST_PAGE, "test: "
        )
        self.assertNotEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual([], proof["case_tests"]["AC2"])

    @unittest.skipUnless(shutil.which("npm"), "the project's suite is npm test")
    def test_a_refactor_that_breaks_a_guarded_test_of_the_npm_suite_is_not_proved(self):
        proof, suite = self.refactor(self.PAGER.replace("Math.ceil", "Math.floor"))
        self.assertNotEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual(["tests/pager.test.js::counts a partial last page"], suite["results"]["failed"])

    @unittest.skipUnless(shutil.which("npm"), "the build steps run through npm exec")
    def test_an_npm_suite_that_builds_first_builds_before_its_named_results(self):
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"test": "node build.cjs && node --test out/*.test.cjs"}})
        )
        (self.root / "build.cjs").write_text(
            "const fs=require('node:fs');fs.mkdirSync('out',{recursive:true});"
            "fs.writeFileSync('out/a.test.cjs',\"require('node:test')('built first',()=>{});\");\n"
        )
        receipt = verify.run_suite(self.framework, "npm test --silent", self.root, self.evidence, "probe", timeout=60)
        self.assertEqual(0, receipt["exit_code"], receipt)
        self.assertTrue(receipt["results_expected"])
        self.assertEqual(["out/a.test.cjs::built first"], receipt["results"]["passed"])

    def test_explicit_node_suite_overrides_mocha_and_proves_named_restore_and_preservation(self):
        preamble = "const {test}=require('node:test');const assert=require('node:assert/strict');"
        preamble += "const p=require('../product.cjs');\n"
        preserved = (
            "test('test_preserve',()=>{assert.equal(globalThis.proofSetup,17);assert.equal(p.existing(),1);});\n"
        )
        project = Project(
            {
                "product.cjs": "exports.existing=()=>1;exports.increment=x=>x+2;\n",
                "package.json": json.dumps(
                    {"devDependencies": {"mocha": "1.0.0"}, "scripts": {"test": "mocha tests/*.cjs"}}
                ),
                "setup.cjs": "globalThis.proofSetup=17;\n",
                "tests/seed.test.cjs": preamble + preserved,
            }
        )
        self.addCleanup(project.close)
        framework = verify.detect_framework(project.root)
        self.assertEqual("mocha", framework.name)
        node = str(Path(shutil.which("node")).resolve())
        words = [
            node,
            "--no-warnings",
            "--require",
            "./setup.cjs",
            "--test",
            "--test-concurrency=1",
            "tests/seed.test.cjs",
        ]
        command = shlex.join(words)
        baseline = verify.baseline(
            project.root,
            project.base,
            project.evidence / "baseline-run",
            framework=framework,
            suite_command=command,
            timeout=20,
        )
        self.assertEqual("passing", baseline["health"], baseline)
        project.write(
            {
                "product.cjs": "exports.existing=()=>1;exports.increment=x=>x+1;\n",
                "tests/arena.test.cjs": preamble
                + preserved
                + "test('test_restore',()=>assert.equal(p.increment(4),5));\n",
            }
        )
        proof = verify.verify(
            project.root,
            project.base,
            project.evidence / "proof",
            framework=framework,
            suite_command=command,
            base_suite=baseline,
            timeout=20,
        )
        self.assertEqual(verify.PASS, proof["verdict"], proof)
        self.assertEqual("node", proof["framework"]["name"], proof)
        self.assertEqual("derived:node", proof["commands"]["regression_source"], proof)
        self.assertEqual([*words[:-1], "tests/arena.test.cjs"], shlex.split(proof["commands"]["regression"]), proof)
        self.assertEqual(["tests/arena.test.cjs::test_restore"], proof["fail_to_pass"], proof)
        self.assertEqual(["tests/arena.test.cjs::test_preserve"], proof["pass_to_pass"], proof)
        for receipt in proof["checks"].values():
            self.assertTrue(receipt["results_expected"], receipt)
            self.assertTrue(receipt["results"]["complete"], receipt)
            self.assertTrue(verify.command_receipt.completed(receipt), receipt)
        self.assertEqual(
            ["tests/arena.test.cjs::test_restore"], proof["checks"]["regression_on_base"]["results"]["failed"]
        )
        self.assertEqual(
            ["tests/arena.test.cjs::test_preserve"], proof["checks"]["regression_on_base"]["results"]["passed"]
        )
        for label, public_words in (
            ("long", words),
            ("short", [node, "-r", "./setup.cjs", "--test", "--test-concurrency=1", "tests/seed.test.cjs"]),
        ):
            with self.subTest(preload=label):
                state = {
                    "goal_contract": {"body": {"task_kind": "bugfix"}},
                    "base_commit": project.base,
                    "settings": {"regression": {"test_command": shlex.join(public_words), "test_timeout": 20}},
                }
                public = regression.prove(state, project.root, project.evidence / ("public-proof-" + label))
                self.assertEqual(verify.PASS, public["verdict"], public)
                self.assertEqual("node", public["framework"]["name"], public)
                self.assertEqual("derived:node", public["commands"]["regression_source"], public)
                self.assertEqual(
                    [*public_words[:-1], "tests/arena.test.cjs"], shlex.split(public["commands"]["regression"]), public
                )
                self.assertEqual(["tests/arena.test.cjs::test_restore"], public["fail_to_pass"], public)
                self.assertEqual(["tests/arena.test.cjs::test_preserve"], public["pass_to_pass"], public)
                receipt = json.loads(Path(public["path"]).read_text())
                for check in ("regression_on_base", "regression_on_candidate", "suite_on_candidate"):
                    self.assertTrue(receipt["checks"][check]["results"]["complete"], check)

    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_node_test_files_and_scripts_are_not_misrouted_to_vitest(self):
        """#4417: node:test scripts and node:test-importing files route to node --test even beside vitest deps."""
        import autocode_companion_suites as companion_suites
        import autocode_scratch_suites as scratch_suites
        import autocode_toolchain_suite as toolchain_suite

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "tests").mkdir()
            (root / "tests" / "feature.test.mjs").write_text("import test from 'node:test';\ntest('ok', () => {});\n")

            # 1) scripts.test = "node --test" wins over vitest in devDependencies.
            (root / "package.json").write_text(
                json.dumps({"scripts": {"test": "node --test"}, "devDependencies": {"vitest": "^4.0.0"}})
            )
            detected = toolchain_suite.detect(root, ["package.json", "tests/feature.test.mjs"], verify.is_test_path)
            self.assertEqual("node", detected.name)
            self.assertEqual("node --test tests/feature.test.mjs", detected.targeted(["tests/feature.test.mjs"]))

            # 2) Without scripts.test, all-node:test files (or uninstalled vitest) prefer node over vitest.
            (root / "package.json").write_text(json.dumps({"devDependencies": {"vitest": "^4.0.0"}}))
            detected_no_script = toolchain_suite.detect(
                root, ["package.json", "tests/feature.test.mjs"], verify.is_test_path
            )
            self.assertEqual("node", detected_no_script.name)
            # With empty node_files, vitest in deps still keeps Framework("vitest", ...).
            empty_detected = toolchain_suite.detect(root, ["package.json"], verify.is_test_path)
            self.assertEqual("vitest", empty_detected.name)

            # 3) scratch_suites and companion_suites route node:test subsets to node even when framework is vitest.
            (root / "tests" / "ui.test.mjs").write_text("import { it } from 'vitest';\nit('ui', () => {});\n")
            vitest_fw = verify.Framework("vitest", "npm test --silent")
            selected = scratch_suites.suites(
                root, vitest_fw, ["tests/ui.test.mjs", "tests/feature.test.mjs"], lambda d: vitest_fw
            )
            self.assertEqual(
                [
                    ("vitest", "npx --no-install vitest run tests/ui.test.mjs"),
                    ("node", "node --test tests/feature.test.mjs"),
                ],
                [(fw.name, cmd) for fw, cmd, _ in selected],
            )
            chosen_fw, chosen_suites, _ = companion_suites.test_suites(
                root, vitest_fw, ["tests/feature.test.mjs"], lambda d: vitest_fw
            )
            self.assertEqual(("node", "npm test --silent", []), (chosen_fw.name, chosen_fw.suite, chosen_suites))
            self.assertEqual("node --test tests/feature.test.mjs", chosen_fw.targeted(["tests/feature.test.mjs"]))

            # 4) End-to-end regression.prove on a repo with vitest in package.json and approved node --test plan.
            project = Project(
                {
                    "package.json": json.dumps({"devDependencies": {"vitest": "^4.0.0"}}),
                    "calc.cjs": "exports.existing = () => 1;\nexports.add = (a, b) => a - b;\n",
                    "tests/seed.test.cjs": (
                        "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
                        "const { existing } = require('../calc.cjs');\n"
                        "test('test_preserve', () => assert.equal(existing(), 1));\n"
                    ),
                }
            )
            self.addCleanup(project.close)
            project.write(
                {
                    "calc.cjs": "exports.existing = () => 1;\nexports.add = (a, b) => a + b;\n",
                    "tests/calc.test.cjs": (
                        "const test = require('node:test');\nconst assert = require('node:assert/strict');\n"
                        "const { add, existing } = require('../calc.cjs');\n"
                        "test('test_preserve_calc', () => assert.equal(existing(), 1));\n"
                        "test('test_ac1_adds', () => assert.equal(add(2, 3), 5));\n"
                    ),
                }
            )
            state = {
                "workspace": str(project.root),
                "base_commit": project.base,
                "settings": {"regression": {"test_timeout": 20}},
                "goal_contract": {
                    "hash": "h1",
                    "approval_status": "approved",
                    "body": {
                        "task_kind": "bugfix",
                        "acceptance_criteria": [
                            {"id": "AC1", "criterion": "Adds", "verification_method": "test: test_ac1_adds"}
                        ],
                        "initial_task": {
                            "acceptance_criteria": ["AC1"],
                            "validation_plan": ["node --test tests/calc.test.cjs"],
                        },
                    },
                },
            }
            proved = regression.prove(state, project.root, project.evidence / "planned-node-proof")
            self.assertEqual(verify.PASS, proved["verdict"], proved)
            self.assertEqual(["tests/calc.test.cjs::test_ac1_adds"], proved["fail_to_pass"])
