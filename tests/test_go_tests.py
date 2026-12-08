"""Literal Go commands retain native argv and cannot invent collection proof."""

import json
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_go_tests as go_tests
import autocode_verification_schedule as schedule
import autocode_verify as verify


class GoInvocationTests(unittest.TestCase):
    def test_explicit_empty_run_selector_is_a_command_check_without_test_credit(self):
        for command in (
            "go test -count=1 -run '^$' ./...",
            "go test ./... -run='^$'",
            "env GOWORK=off /tools/go test -test.run '^$' .",
            "go test -run TestOne -run '^$' .",
            "go test -tags integration -timeout 1m -p=2 -parallel=1 -cpu 1 -shuffle=off -mod=readonly -modfile=go.mod -v=false -short -race -cover -failfast -json -run '^$' .",
        ):
            with self.subTest(command=command):
                invocation = go_tests.parse(command)
                self.assertTrue(invocation.compile_only)
                self.assertIsNone(verify.command_framework(command))
                # A submitted regression/suite still needs real named results.
                self.assertTrue(verify._go_test(command))

    def test_compile_only_check_does_not_require_named_test_collection(self):
        self.assertIsNone(verify.command_framework("go test -count=1 -run '^$' ./..."))

    def test_empty_selector_cannot_hide_other_execution_or_test_program_overrides(self):
        for command in (
            "go test ./...",
            "go test -run TestOne .",
            "go test -run '^$' -run TestOne .",
            "go test -run '^$' -test.run=TestOne .",
            "go test -run '^$' -bench . .",
            "go test -run '^$' -fuzz=FuzzOne .",
            "go test -run '^$' -args -test.run TestOne",
            "go test -run '^$' -- -test.run TestOne",
            "go test -run -json .",
            "go test -ldflags '-run=^$' .",
            "go test -run '^$' -unknown=value .",
            "go test -run '^$' -count",
            "go test -run '^$' -v=invalid .",
            "go test -run '^$' -tags -run=TestOne . -run TestOne",
        ):
            with self.subTest(command=command):
                self.assertFalse(go_tests.parse(command).compile_only)
                self.assertEqual("go", verify.command_framework(command).name)

    def test_absolute_executable_environment_and_quoted_selector_are_preserved(self):
        words = [
            "env",
            "GOWORK=off",
            "GOCACHE=/a cache",
            "/opt/homebrew/bin/go",
            "test",
            "./http2",
            "-run",
            "^TestProbe/(cancel|reserve)[12]$",
            "-count=1",
            "-timeout=30s",
        ]
        command = shlex.join(words)
        invocation = go_tests.parse(command)
        self.assertIsNotNone(invocation)
        self.assertEqual(tuple(words[:3]), invocation.prefix)
        self.assertEqual("/opt/homebrew/bin/go", invocation.executable)
        self.assertEqual(tuple(words[5:]), invocation.arguments)
        self.assertEqual([*words[:5], "-json", *words[5:]], shlex.split(invocation.instrument()))
        framework = verify.command_framework(command)
        self.assertEqual("go", framework.name)
        self.assertTrue(verify.expects_results(framework, command))
        self.assertEqual(invocation.instrument(), verify._with_results(framework, command, "unused.xml"))

    def test_plain_go_and_quoted_executable_can_be_recognized(self):
        for command in (
            "go test",
            "go test ./...",
            "'/a directory/go' test .",
            "/usr/bin/env GOWORK=off go test .",
            "/tools/go.exe test .",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(go_tests.parse(command))

    def test_shell_programs_expansions_and_other_executables_have_no_collection_claim(self):
        commands = (
            "cd http2 && go test .",
            "go test . | tee log",
            "go test .; true",
            "go test . > log",
            "go test $(printf .)",
            "go test `printf .`",
            'go test "$PACKAGE"',
            'go test -run "\\$literal" .',
            "go test ./[ab]",
            "go test . # comment",
            'sh -c "go test ."',
            "env -i go test .",
            "/tools/not-go test .",
            "go vet .",
            "go test -run 'unclosed",
            "go test .\ntrue",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(go_tests.parse(command))
                self.assertIsNone(verify.command_framework(command))
                framework = verify.Framework("go", "go test ./...")
                self.assertEqual(command, verify._with_results(framework, command, "unused.xml"))
                self.assertFalse(verify.expects_results(framework, command))

    def test_bare_assignment_prefix_is_kept_with_the_invocation(self):
        # A literal NAME=value prefix without `env` runs the same program (#4599): plans write
        # suite and check commands that way, and refusing them left the run comparing raw output.
        command = "AWS_EC2_METADATA_DISABLED=true AWS_ACCESS_KEY_ID=test go test -count=1 ./..."
        invocation = go_tests.parse(command)
        self.assertEqual(("AWS_EC2_METADATA_DISABLED=true", "AWS_ACCESS_KEY_ID=test"), invocation.prefix)
        self.assertEqual(
            ["AWS_EC2_METADATA_DISABLED=true", "AWS_ACCESS_KEY_ID=test", "go", "test", "-json", "-count=1", "./..."],
            shlex.split(invocation.instrument()),
        )
        self.assertEqual("go", verify.command_framework(command).name)
        self.assertIsNotNone(go_tests.parse("GOWORK=off go test ."))

    def test_quoted_and_escaped_regex_literals_do_not_expand(self):
        for command in (
            "go test -run 'Test(A|B)[12]$' .",
            'go test -run "Test(A|B)[12]" .',
            r"go test -run Test\(A\|B\)\[12\]\$ .",
        ):
            with self.subTest(command=command):
                invocation = go_tests.parse(command)
                self.assertIsNotNone(invocation)
                self.assertEqual(
                    ["go", "test", "-json", *shlex.split(command)[2:]], shlex.split(invocation.instrument())
                )

    def test_existing_reporter_and_test_program_flags_are_not_rewritten(self):
        for command in (
            "/tools/go test -json .",
            "/tools/go test -json=true .",
            "/tools/go test -json=1 .",
            "/tools/go test -json=false .",
            "/tools/go test -json=invalid .",
        ):
            with self.subTest(command=command):
                self.assertEqual(command, go_tests.parse(command).instrument())
        for command in (
            "go test . -run -json=false",
            "go test . -args -json=false",
            "go test . -ldflags -json",
            "go test . -json=true",
        ):
            with self.subTest(command=command):
                invocation = go_tests.parse(command)
                self.assertFalse(invocation.json_disabled)
                self.assertEqual(
                    ["go", "test", "-json", *shlex.split(command)[2:]], shlex.split(invocation.instrument())
                )

    def test_disabled_or_malformed_reporter_cannot_qualify_json_shaped_stdout(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "stdout.log"
            output.write_text(
                "\n".join(
                    json.dumps(event)
                    for event in (
                        {"Action": "run", "Package": "pager", "Test": "TestProbe"},
                        {"Action": "pass", "Package": "pager", "Test": "TestProbe"},
                    )
                )
            )
            for flag in ("-json=false", "-json=0", "-json=invalid"):
                with self.subTest(flag=flag):
                    command = "/tools/go test " + flag + " ."
                    framework = verify.command_framework(command)
                    receipt = {"command": command, "output": str(output), "exit_code": 0, "timed_out": False}
                    receipt["results"] = verify.per_test_results(framework, receipt, "unused.xml")
                    self.assertIsNone(receipt["results"])
                    self.assertFalse(schedule.complete_results(receipt))


class GoBuildTagTests(unittest.TestCase):
    """A test file behind a //go:build tag runs only with that tag (#4597)."""

    def _project(self, root):
        (root / "go.mod").write_text("module example.test/tagged\n\ngo 1.21\n")
        (root / "store").mkdir()
        (root / "store" / "store_test.go").write_text(
            'package store\n\nimport "testing"\n\nfunc TestUnit(t *testing.T) {}\n'
        )
        (root / "store" / "db_integration_test.go").write_text(
            "//go:build integration && !windows\n\n"
            'package store\n\nimport "testing"\n\nfunc TestAgainstDB(t *testing.T) {}\n'
        )

    def test_targeted_command_adds_the_tags_a_test_file_requires(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._project(root)
            framework = verify.toolchain_suite.detect(root, ["go.mod"], verify.is_test_path)
            self.assertEqual("go test -tags=integration ./store", framework.targeted(["store/db_integration_test.go"]))
            self.assertEqual("go test ./store", framework.targeted(["store/store_test.go"]))

    def test_targeted_command_keeps_the_suite_tags(self):
        framework = verify.command_framework("go test -tags=e2e,slow -count=1 ./...")
        self.assertEqual("go test -tags=e2e,slow ./store", framework.targeted(["store/store_test.go"]))

    def test_build_tags_ignore_negated_toolchain_and_release_tags(self):
        for line, tags in (
            ("//go:build integration", {"integration"}),
            ("//go:build integration || e2e", {"e2e", "integration"}),
            ("//go:build !integration", set()),
            ("//go:build linux && amd64 && cgo", set()),
            ("//go:build go1.21 && smoke", {"smoke"}),
            ("//go:build ignore", set()),
        ):
            with self.subTest(line=line):
                self.assertEqual(tags, go_tests.build_tags(f"// Copyright\n\n{line}\n\npackage store\n"))
        self.assertEqual(set(), go_tests.build_tags("package store\n\n//go:build integration\n"))

    @unittest.skipUnless(shutil.which("go"), "Go is required to run a tagged test")
    def test_the_targeted_command_runs_a_tagged_test(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._project(root)
            framework = verify.toolchain_suite.detect(root, ["go.mod"], verify.is_test_path)
            command = go_tests.parse(framework.targeted(["store/db_integration_test.go"])).instrument()
            process = subprocess.run(shlex.split(command), cwd=root, capture_output=True, text=True, timeout=120)
            result = go_tests.results(process.stdout)
        self.assertEqual(0, process.returncode, process.stdout + process.stderr)
        self.assertIn("example.test/tagged/store::TestAgainstDB", result["passed"])


class GoResultConsumerTests(unittest.TestCase):
    def test_an_interrupted_repeat_does_not_reuse_the_previous_completion(self):
        events = [{"Action": action, "Package": "repeat", "Test": "TestRepeat"} for action in ("run", "pass", "run")]
        result = go_tests.results("\n".join(json.dumps(event) for event in events))
        self.assertFalse(result["complete"], result)

    @unittest.skipUnless(shutil.which("go"), "Go is required for native repeated-test results")
    def test_a_real_repeated_test_keeps_its_failure_when_a_later_attempt_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "go.mod").write_text("module example.test/repeat\n\ngo 1.21\n")
            (root / "repeat_test.go").write_text(
                'package repeat\n\nimport "testing"\n\nvar attempts int\n\n'
                "func TestRepeat(t *testing.T) {\n"
                "\tattempts++\n"
                '\tif attempts == 1 { t.Fatal("first attempt fails") }\n'
                "}\n\n"
                "func TestGuard(t *testing.T) {\n"
                '\tif attempts == 0 { t.Fatal("repeat did not execute") }\n'
                "}\n"
            )
            process = subprocess.run(
                ["go", "test", "-json", "-count=2", "."], cwd=root, capture_output=True, text=True, timeout=60
            )
            self.assertEqual(1, process.returncode, process.stdout + process.stderr)
            output = root / "stdout.log"
            output.write_text(process.stdout)
            framework = verify.command_framework("go test -count=2 .")
            result = verify.per_test_results(framework, {"output": str(output)}, "unused.xml")
        self.assertEqual(["example.test/repeat::TestRepeat"], result["failed"])
        self.assertEqual(["example.test/repeat::TestGuard"], result["passed"])
        self.assertEqual(2, result["total"])
        self.assertTrue(result["complete"])

    def test_result_reader_keeps_the_compatibility_parser_seam(self):
        self.assertIs(go_tests.results, verify._go_results)
        text = json.dumps({"Action": "pass", "Package": "pager", "Test": "TestProbe"})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "stdout.log"
            output.write_text(text)
            framework = verify.Framework("go", "go test ./...")
            with mock.patch.object(verify, "_go_results", wraps=go_tests.results) as parser:
                result = verify.per_test_results(framework, {"output": str(output)}, "unused.xml")
            parser.assert_called_once_with(text)
        self.assertEqual(["pager::TestProbe"], result["passed"])
