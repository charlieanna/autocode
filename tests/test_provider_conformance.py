"""Public CLI and adversarial oracle checks, with no live model requests."""

import copy
import importlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_support as support
import provider_conformance as cli
import provider_conformance_contract as contract
import provider_conformance_fake as fake
import provider_conformance_transport as transport


class OracleTests(unittest.TestCase):
    def setUp(self):
        self.data = {"probe_id": "current", "workspace": "/a path/project", "phase": "build"}
        self.report = {
            "probe_id": "current",
            "workspace": "/a path/project",
            "nonce": "abc",
            "checks": [{"command": c, "exit_code": code} for c, code in contract.COMMANDS.items()],
        }
        self.rows = [{"type": "thread.started", "thread_id": "s1"}]
        for index, (command, code) in enumerate(contract.COMMANDS.items()):
            self.rows.append(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": str(index),
                        "command": command,
                        "exit_code": code,
                        "aggregated_output": "PROBE_OK" if code == 0 else "EXPECTED_FAILURE",
                    },
                }
            )
        self.rows.append(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 20,
                    "output_tokens": 30,
                    "reasoning_output_tokens": 5,
                },
            }
        )
        self.before = {"head": "h", "files": {"output.txt": "old", "input.txt": "seed"}}
        self.after = {"head": "h", "files": {"output.txt": "new", "input.txt": "seed"}}

    def assess(self, **overrides):
        values = dict(
            report=self.report,
            rows=self.rows,
            data=self.data,
            nonce="abc",
            before=self.before,
            after=self.after,
            output=b"abc\n",
        )
        return contract.assess(**{**values, **overrides})

    def test_pass_preserves_nonzero_check_and_reasoning_subset(self):
        result = self.assess()
        self.assertEqual("PASS", result["status"])
        self.assertEqual([0, 7], [c["exit_code"] for c in result["evidence"]])
        self.assertEqual(30, result["usage"]["output_tokens"])

    def test_self_report_without_executed_evidence_fails(self):
        result = self.assess(rows=[self.rows[0], self.rows[-1]])
        self.assertIn("command_evidence: python3 probe.py success", result["failures"])

    def test_current_codex_plain_shell_events_keep_both_actual_exit_codes(self):
        rows = copy.deepcopy(self.rows)
        for row in rows:
            if row.get("item", {}).get("type") == "command_execution":
                row["item"]["command"] = "/bin/zsh -c " + shlex.quote(row["item"]["command"])
        result = self.assess(rows=rows)
        self.assertEqual("PASS", result["status"])
        self.assertEqual([0, 7], [row["exit_code"] for row in result["evidence"]])
        for suffix in (" extra", " && false", "; false"):
            changed = copy.deepcopy(rows)
            changed[1]["item"]["command"] += suffix
            with self.subTest(suffix=suffix):
                self.assertEqual("FAIL", self.assess(rows=changed)["status"])

    def test_ambiguous_or_false_exit_evidence_fails(self):
        for rows in (self.rows + [self.rows[1]], copy.deepcopy(self.rows)):
            if len(rows) == len(self.rows):
                rows[2]["item"]["exit_code"] = 0
            with self.subTest(rows=rows):
                self.assertEqual("FAIL", self.assess(rows=rows)["status"])

    def test_missing_usage_is_unknown_not_zero_or_pass(self):
        rows = copy.deepcopy(self.rows)
        del rows[-1]["usage"]["input_tokens"]
        result = self.assess(rows=rows)
        self.assertIn("usage_missing_or_invalid: input_tokens", result["failures"])
        self.assertNotIn("input_tokens", result["usage"])

    def test_completed_report_does_not_override_incomplete_or_error_turn(self):
        for rows in (
            self.rows[:-1],
            self.rows + [{"type": "error"}],
            self.rows + [self.rows[-1]],
            self.rows + [{"type": "turn.started"}],
        ):
            with self.subTest(rows=rows):
                self.assertIn("terminal_completion", self.assess(rows=rows)["failures"])

    def test_token_subsets_cannot_exceed_their_totals(self):
        for key, error in (
            ("cached_input_tokens", "usage_cache_exceeds_input"),
            ("reasoning_output_tokens", "usage_reasoning_invalid"),
        ):
            rows = copy.deepcopy(self.rows)
            rows[-1]["usage"][key] = 101
            with self.subTest(key=key):
                self.assertIn(error, self.assess(rows=rows)["failures"])

    def test_stale_or_wrong_workspace_or_nonce_report_fails(self):
        for key in ("probe_id", "workspace", "nonce"):
            report = {**self.report, key: "wrong"}
            with self.subTest(key=key):
                self.assertIn("report_identity: " + key, self.assess(report=report)["failures"])

    def test_resume_requires_the_saved_session(self):
        self.assertIn("session_identity", self.assess(expected_session="other")["failures"])

    def test_validator_edits_and_changed_head_fail(self):
        result = self.assess(data={**self.data, "phase": "validate"})
        self.assertIn("workspace_changes", result["failures"])
        self.assertIn("workspace_changes", self.assess(after={**self.after, "head": "new"})["failures"])

    def test_report_shape_and_output_are_independently_checked(self):
        self.assertTrue(any(f.startswith("report_schema") for f in self.assess(report=None)["failures"]))
        self.assertIn("output_contents", self.assess(output=None)["failures"])

    def test_repair_resume_requires_zero_tool_calls(self):
        repair_data = {**self.data, "phase": "repair_resume", "commands": []}
        clean_rows = [self.rows[0], self.rows[-1]]
        self.assertEqual("PASS", self.assess(data=repair_data, rows=clean_rows, after=self.before)["status"])
        with_tool = self.assess(data=repair_data, after=self.before)
        self.assertIn("unexpected_tool_execution", with_tool["failures"])


class CliTests(unittest.TestCase):
    def invoke(self, directory, *args):
        completed = subprocess.run(
            [sys.executable, str(Path(cli.__file__)), "--output", str(directory), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )
        reports = list(Path(directory).glob("*/summary.json"))
        return completed, json.loads(reports[-1].read_text()) if reports else None

    def test_all_fake_adapters_build_validate_and_resume_with_same_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            result, summary = self.invoke(directory, "--fake")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual(list(cli.fake_providers()), [r["provider"] for r in summary["routes"]])
            for route in summary["routes"]:
                # The direct engine keeps no session to resume, so it proves the two
                # stage boundaries a sessionless launch can; every sessioned tool does three.
                expected = 2 if route["provider"] == "autocode" else 3 if route["provider"] == "kilocode" else 4
                self.assertEqual(["PASS"] * expected, [p["status"] for p in route["phases"]])
                self.assertNotEqual(route["phases"][0]["session"], route["phases"][1]["session"])
                if expected >= 3:
                    self.assertEqual(route["phases"][1]["session"], route["phases"][2]["session"])
                if expected == 4:
                    self.assertEqual(route["phases"][1]["session"], route["phases"][3]["session"])
                self.assertTrue(all(p["usage"]["output_tokens"] == 30 for p in route["phases"]))
                for phase in route["phases"]:
                    prompt = (Path(phase["artifacts"]) / "prompt.txt").read_text()
                    if phase["phase"] == "repair_resume":
                        self.assertIn("All tools are disabled", prompt)
                    else:
                        self.assertIn("Execute each listed command exactly once as a separate shell call", prompt)
                    self.assertNotIn("capture_command", prompt)

    def test_cli_preserves_parse_and_process_failures(self):
        # The larger fault matrix is available through --fake-fault. Keep the
        # routine gate small; pure oracle tests cover the other rejection rules.
        expected = {
            "malformed_report": "report_schema",
            "process_failure": None,
        }
        for fault, reason in expected.items():
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                result, summary = self.invoke(directory, "--fake", "--fake-fault", fault)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertIsNotNone(summary, result.stderr)
                for route in summary["routes"]:
                    self.assertEqual("FAIL", route["status"], route)
                    failure = route["phases"][-1]
                    if reason:
                        self.assertTrue(any(f.startswith(reason) for f in failure["failures"]), failure)
                    elif route["provider"] == "autocode":
                        # The runtime reports its own failure exit, not the fake CLI's 9.
                        self.assertNotEqual(0, failure["process_exit"])
                    else:
                        self.assertEqual(9, failure["process_exit"])

    @unittest.skipUnless(sys.platform == "linux", "The direct engine's contained shell runs on supported Linux")
    def test_direct_fixture_runs_the_real_runtime_against_a_local_model(self):
        """#2055: the direct engine joins the conformance contract through its own runtime,
        sandbox and event stream; the model alone answers from the loopback fixture."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = fake.environment(root, dict(os.environ))
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": env["XDG_CONFIG_HOME"]}):
                result = cli.run_route(
                    "autocode", fake.DIRECT_MODEL, root / "route", effort="medium", timeout=60, env=env, fake_mode=True
                )
            self.assertEqual("PASS", result["status"], result)
            self.assertEqual(["build", "validate"], [p["phase"] for p in result["phases"]])
            launch = json.loads((Path(result["phases"][0]["artifacts"]) / "launch.json").read_text())
            self.assertTrue(launch["argv"][1].endswith("autocode_direct_runtime.py"))
            self.assertIn("--provider=compatible", launch["argv"])
            self.assertNotIn("fixture-direct-key", json.dumps(launch))
            self.assertEqual("autocode", result["identity"]["engine"])

    def test_opencode_2_fixture_launches_standalone_and_reads_nested_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = fake.environment(root, os.environ)
            env["AUTOCODE_CONFORMANCE_OPENCODE_GENERATION"] = "2"
            result = cli.run_route(
                "opencode", "test/probe", root / "route", effort="high", timeout=30, env=env, fake_mode=True
            )
            self.assertEqual("PASS", result["status"], result)
            launch = json.loads((Path(result["phases"][0]["artifacts"]) / "launch.json").read_text())
            argv = launch["argv"]
            self.assertIn("--standalone", argv)
            self.assertNotIn("--dir", argv)
            self.assertNotIn("--variant", argv)
            self.assertTrue(argv[argv.index("--model") + 1].endswith("#high"))
            self.assertEqual("2.0.20", result["identity"]["version"])
            for phase in result["phases"]:
                activity = phase["metrics"]["request_context"]["accounting"]["tool_activity"]
                if phase["phase"] == "repair_resume":
                    self.assertEqual(0, activity["observed_calls"])
                    self.assertEqual({"succeeded": 0, "failed": 0, "unknown": 0}, activity["outcomes"])
                    self.assertEqual({"nonzero_exit": 0, "tool_error": 0}, activity["error_classes"])
                else:
                    self.assertEqual(2, activity["observed_calls"])
                    self.assertEqual({"succeeded": 1, "failed": 1, "unknown": 0}, activity["outcomes"])
                    self.assertEqual({"nonzero_exit": 1, "tool_error": 0}, activity["error_classes"])
                self.assertTrue(activity["complete"], activity)

    def test_claude_fixture_runs_print_mode_and_resumes_its_own_session(self):
        """#717: the built-in claude provider's translator wraps `claude -p`; resume and repair_resume resume."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = fake.environment(root, os.environ)
            result = cli.run_route(
                "claude", cli.FAKE_MODELS["claude"], root / "route", effort="low", timeout=30, env=env, fake_mode=True
            )
            self.assertEqual("PASS", result["status"], result)
            sessions = [phase["session"] for phase in result["phases"]]
            for phase in result["phases"]:
                argv = json.loads((Path(phase["artifacts"]) / "launch.json").read_text())["argv"]
                self.assertEqual("-I", argv[1])
                self.assertTrue(argv[2].endswith("claude_stream.py"))
                claude_argv = argv[argv.index("--") + 1 :]
                self.assertEqual("-p", claude_argv[1])
                self.assertEqual("stream-json", claude_argv[claude_argv.index("--output-format") + 1])
                self.assertEqual("claude-haiku-4-5-20251001", claude_argv[claude_argv.index("--model") + 1])
                self.assertNotIn("--dir", argv)
                if phase["phase"] in ("resume", "repair_resume"):
                    self.assertEqual(sessions[1], claude_argv[claude_argv.index("--resume") + 1])
                else:
                    self.assertNotIn("--resume", argv)
                if phase["phase"] == "repair_resume":
                    self.assertEqual("", claude_argv[claude_argv.index("--tools") + 1])
                    self.assertNotIn("--allowedTools", claude_argv)
                    self.assertNotIn("--disallowedTools", claude_argv)
            self.assertEqual(("0.0.1", 2), (result["identity"]["version"], result["identity"]["identity_version"]))

    def test_live_requires_explicit_authorization_before_any_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            result, summary = self.invoke(directory, "--route", "codex=probe")
            self.assertEqual(2, result.returncode)
            self.assertIn("--i-authorize-live-model-spend", result.stderr)
            self.assertIsNone(summary)

    def test_unavailable_route_cannot_pass(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(transport, "preflight", side_effect=RuntimeError("not installed")),
        ):
            result = cli.run_route("codex", "probe", Path(directory) / "route", effort="medium", timeout=1, env={})
            self.assertEqual("UNAVAILABLE", result["status"])
            self.assertEqual([], result["phases"])

    def test_interruption_preserves_failure_and_stops_route(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(transport, "preflight", return_value={}),
            patch.object(transport, "execute", side_effect=KeyboardInterrupt) as execute,
        ):
            result = cli.run_route("codex", "probe", Path(directory) / "route", effort="medium", timeout=1, env={})
            self.assertEqual("INTERRUPTED", result["status"])
            self.assertEqual(1, execute.call_count)
            self.assertTrue((Path(result["phases"][0]["artifacts"]) / "result.json").is_file())


class ProbeLaunchRoleTests(unittest.TestCase):
    """#2108: a probe names the role it proves, and a tool's effort refusal becomes the stage launch's pause."""

    class Stopped(RuntimeError):
        pass

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.roles = []

    def adapter(self, error=None):
        def launch(role, *args, **kwargs):
            self.roles.append(role)
            raise error or self.Stopped

        return types.SimpleNamespace(launch=launch)

    def execute(self, adapter, *, allow_write=False, role=None, directory="probe", module=transport):
        return module.execute(
            adapter=adapter,
            workspace=self.root,
            directory=self.root / directory,
            model="zai-coding-plan/glm-5.3",
            effort="medium",
            session=None,
            allow_write=allow_write,
            prompt="probe",
            schema={"type": "object"},
            env={},
            timeout=30,
            role=role,
        )

    def test_a_probe_sends_the_strict_schema_codex_accepts(self):
        # The model preflight's {"ok": true} schema left additionalProperties open, and Codex refused every probe
        # with invalid_json_schema (live run 2026-12-02): a probe sends the strict form a stage launch sends.
        with self.assertRaises(self.Stopped):
            transport.execute(
                adapter=self.adapter(),
                workspace=self.root,
                directory=self.root / "strict",
                model="gpt-6.2-sol",
                effort="high",
                session=None,
                allow_write=False,
                prompt="probe",
                schema={"type": "object", "properties": {"ok": {"type": "boolean"}, "why": {"type": "string"}}},
                env={},
                timeout=30,
            )
        sent = json.loads((self.root / "strict" / "schema.json").read_text())
        self.assertEqual((False, ["ok", "why"]), (sent["additionalProperties"], sent["required"]))

    def test_a_probe_launch_carries_the_role_it_proves(self):
        with self.assertRaises(self.Stopped):
            self.execute(self.adapter(), role="planner")
        self.assertEqual(["planner"], self.roles)

    def test_a_probe_without_a_role_keeps_its_read_only_and_write_names(self):
        with self.assertRaises(self.Stopped):
            self.execute(self.adapter(), directory="read")
        with self.assertRaises(self.Stopped):
            self.execute(self.adapter(), allow_write=True, directory="write")
        self.assertEqual(["tester", "builder"], self.roles)

    def test_a_tool_effort_refusal_is_the_named_pause_its_stage_launch_reports(self):
        from providers.kilocode import KiloEffortError

        error = KiloEffortError(
            "Kilo model zai-coding-plan/glm-5.3 does not support reasoning variant 'medium'; "
            "supported variants: high, low, max. Name one of them with --planner-reasoning-effort high; "
            "no model request was launched"
        )
        with self.assertRaises(support.Paused) as caught:
            self.execute(self.adapter(error), role="planner")
        self.assertEqual("PAUSED_TRANSPORT_UNVERIFIED", caught.exception.status)
        self.assertIn("--planner-reasoning-effort high", str(caught.exception))
        self.assertIs(error, caught.exception.__cause__)

    def test_a_policy_timeout_retains_its_cause_and_never_starts_a_provider(self):
        error = subprocess.TimeoutExpired(["kilo", "debug", "config"], 30)
        with patch.object(transport, "_provider_child") as child, self.assertRaises(support.Paused) as caught:
            self.execute(self.adapter(error), role="planner")
        self.assertEqual("PAUSED_TRANSPORT_UNVERIFIED", caught.exception.status)
        self.assertIn("no model request was launched", str(caught.exception))
        self.assertIs(error, caught.exception.__cause__)
        child.assert_not_called()
        self.assertFalse((self.root / "probe/launch.json").exists())

    def test_bounded_setup_failure_keeps_attempt_evidence_without_a_model_launch(self):
        for prefix in ("", "tools."):
            kilocode_probe = importlib.import_module(prefix + "providers.kilocode_probe")
            module = importlib.import_module(prefix + "provider_conformance_transport")

            directory = "packaged-probe" if prefix else "probe"
            clock = [0.0]

            def setup(*_args, **_kwargs):
                def timeout(seconds):
                    clock[0] += seconds
                    raise subprocess.TimeoutExpired(["kilo", "debug", "config"], seconds)

                return kilocode_probe.probe(["kilo", "debug", "config"], timeout)

            adapter = types.SimpleNamespace(launch=setup)
            with (
                patch.object(kilocode_probe.time, "monotonic", lambda: clock[0]),
                patch.object(module, "_provider_child") as child,
                self.assertRaises(module.support.Paused) as caught,
            ):
                self.execute(adapter, role="planner", module=module, directory=directory)
            self.assertEqual("PAUSED_TRANSPORT_UNVERIFIED", caught.exception.status)
            self.assertIsInstance(caught.exception.__cause__, kilocode_probe.KiloProbeTimeout)
            child.assert_not_called()
            checks = json.loads((self.root / directory / "model-free-setup.json").read_text())["checks"]
            self.assertEqual([60, 60], [row["timeout_seconds"] for row in checks])
            self.assertEqual(["timed_out", "timed_out"], [row["outcome"] for row in checks])
            self.assertFalse((self.root / directory / "launch.json").exists())

    def test_a_timeout_after_preparation_is_not_mislabeled_as_unlaunched(self):
        error = subprocess.TimeoutExpired(["kilo", "run"], 30)
        adapter = types.SimpleNamespace(launch=lambda *args, **kwargs: ([sys.executable], kwargs["env"], {}))
        with (
            patch.object(transport, "_provider_child", side_effect=error),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            self.execute(adapter)
        self.assertTrue((self.root / "probe/launch.json").exists())


if __name__ == "__main__":
    unittest.main()
