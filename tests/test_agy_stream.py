"""The agy provider's translator, schema sanitization, model parsing and sign-in checks."""

import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from providers import agy, agy_stream

FIXTURE = Path(__file__).parent / "fixtures" / "agy" / "stream-1.5.20.jsonl"
REPLAY = (
    "import json, pathlib, sys; "
    "stdin_line = sys.stdin.read(); "
    "args = sys.argv[1:]; "
    "schema_out = args[args.index('--record-schema') + 1] if '--record-schema' in args else None; "
    "json_schema = args[args.index('--json-schema') + 1] if '--json-schema' in args else None; "
    "schema_out and json_schema and pathlib.Path(schema_out).write_text(pathlib.Path(json_schema).read_text()); "
    "stdin_out = args[args.index('--record-stdin') + 1] if '--record-stdin' in args else None; "
    "stdin_out and pathlib.Path(stdin_out).write_text(stdin_line); "
    "sys.stdout.write(open(args[0]).read()); "
    "sys.stderr.write(args[1]); "
    "raise SystemExit(int(args[2]))"
)


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.report = self.root / "tester-01.json"

    def stage(self, rows, *, stderr="", code=0, prompt="stage prompt", schema=None, env=None):
        """The translator's Codex rows, its exit code and the report file it left, for these agy rows."""
        stream = self.root / "agy.jsonl"
        stream.write_text(rows if isinstance(rows, str) else "".join(json.dumps(row) + "\n" for row in rows))
        stdin_capture = self.root / "captured-stdin.jsonl"
        schema_capture = self.root / "captured-schema.json"
        command = [
            sys.executable,
            "-c",
            REPLAY,
            str(stream),
            stderr,
            str(code),
            "--record-stdin",
            str(stdin_capture),
            "--record-schema",
            str(schema_capture),
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        head = [
            sys.executable,
            "-I",
            agy_stream.__file__,
            "--raw",
            str(self.root / "raw.jsonl"),
            "--report",
            str(self.report),
        ]
        if schema is not None:
            schema_file = self.root / "input-schema.json"
            schema_file.write_text(json.dumps(schema))
            head += ["--schema", str(schema_file)]
        done = subprocess.run(
            [*head, "--", *command],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        self.assertEqual("", done.stderr)
        events = [json.loads(line) for line in done.stdout.splitlines()]
        sent = json.loads(stdin_capture.read_text().strip()) if stdin_capture.is_file() else None
        sanitized = json.loads(schema_capture.read_text()) if schema_capture.is_file() else None
        return events, done.returncode, (self.report.read_text() if self.report.is_file() else None), sent, sanitized

    def items(self, events, kind):
        return [row["item"] for row in events if row["type"] == "item.completed" and row["item"]["type"] == kind]

    def test_a_real_agy_stage_becomes_codex_rows_and_its_report(self):
        events, code, report, sent, _sanitized = self.stage(FIXTURE.read_text(), prompt="hello stage")
        self.assertEqual(0, code)
        self.assertEqual({"event": "user", "message": {"content": "hello stage"}}, sent)
        self.assertEqual({"type": "thread.started", "thread_id": "71f3910e-eae4-4417-975f-cd6d6392e4bf"}, events[0])
        reads = self.items(events, "tool_call")
        self.assertEqual(
            [("Read", {"file_path": "/WORKSPACE/README.md"})], [(r["name"], r["display_input"]) for r in reads]
        )
        probe, denied = self.items(events, "command_execution")
        self.assertEqual(
            ('sh -c "echo failing-out; exit 3"', 3, "failed"), (probe["command"], probe["exit_code"], probe["status"])
        )
        self.assertEqual("failing-out\r\n", probe["aggregated_output"])
        self.assertEqual(
            ("git push --dry-run", None, "failed"), (denied["command"], denied["exit_code"], denied["status"])
        )
        self.assertIn("Matches user-configured deny rule", denied["aggregated_output"])
        self.assertEqual(["failed"], [item["status"] for item in self.items(events, "file_change")])
        self.assertEqual('{"verdict":"pass"}', report.strip())
        final = events[-1]
        self.assertEqual("turn.completed", final["type"])
        # agy reports input_tokens as uncached (fresh) and cache_read_tokens separately; Codex input_tokens is total.
        self.assertEqual(
            {
                "input_tokens": 490,
                "fresh_input_tokens": 450,
                "cached_input_tokens": 40,
                "output_tokens": 27,
                "reasoning_output_tokens": 12,
            },
            final["usage"],
        )
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in events))
        self.assertEqual({"verdict": "pass"}, agy.final_report(path))
        self.assertTrue((self.root / "raw.jsonl").read_text().startswith('{"event":"init"'))

    def test_empty_string_enum_is_sanitized_before_json_schema(self):
        schema = {
            "type": "object",
            "properties": {
                "user_question": {"type": "string", "enum": [""]},
                "findings": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"id": {"type": "string", "enum": ["", "F1", "F2"]}}},
                },
                "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
            },
        }
        _events, code, _report, _sent, sanitized = self.stage(FIXTURE.read_text(), schema=schema)
        self.assertEqual(0, code)
        self.assertNotIn("enum", sanitized["properties"]["user_question"])
        self.assertIn('empty string ("")', sanitized["properties"]["user_question"]["description"])
        finding_id = sanitized["properties"]["findings"]["items"]["properties"]["id"]
        self.assertNotIn("enum", finding_id)
        self.assertIn("F1, F2", finding_id["description"])
        self.assertEqual(["PASS", "FAIL"], sanitized["properties"]["verdict"]["enum"])

    def rows(self, answer, *, structured=None):
        result = {
            "conversation_id": "s1",
            "status": "SUCCESS",
            "response": answer,
            "duration_seconds": 0.2,
            "num_turns": 1,
            "usage": {"input_tokens": 5, "output_tokens": 2, "cache_read_tokens": 0, "thinking_tokens": 0},
        }
        if structured is not None:
            result["structured_output"] = structured
        return [
            {"event": "init", "conversation_id": "s1", "init": {"model": "gemini-4-neon"}},
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "s1",
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": answer,
                },
            },
            {"event": "result", "result": result},
        ]

    def test_a_fenced_report_without_structured_output_is_still_admitted(self):
        events, _code, report, _sent, _s = self.stage(self.rows('```json\n{"verdict": "pass"}\n```'))
        self.assertEqual(
            ['{"verdict":"pass"}'],
            [item["text"] for item in self.items(events, "agent_message") if item["id"] == agy_stream.REPORT_ITEM],
        )
        self.assertEqual('{"verdict":"pass"}', report.strip())

    def test_prose_is_kept_for_format_correction_not_admitted(self):
        events, code, report, _sent, _s = self.stage(self.rows("All checks pass."))
        self.assertEqual((0, "All checks pass."), (code, report.strip()))
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in events))
        with self.assertRaisesRegex(RuntimeError, "JSON"):
            agy.final_report(path)

    def test_auth_quota_rate_limit_and_cut_off_streams_keep_their_meaning(self):
        auth_rows = [
            {
                "event": "result",
                "result": {"conversation_id": "", "status": "ERROR", "error": "Please sign in to continue"},
            }
        ]
        events, code, report, _sent, _s = self.stage(auth_rows, code=1)
        self.assertEqual((1, None), (code, report))
        self.assertEqual(401, events[-2]["error"]["data"]["statusCode"])
        self.assertEqual("authentication_failed", events[-1]["error"]["code"])

        for message, expected in (
            ("Your AI credits balance is too low to continue.", "usage_limit_reached"),
            ("You have exhausted your daily quota (RESOURCE_EXHAUSTED)", "usage_limit_reached"),
            ("got status: 429 Too Many Requests", "rate_limit_exceeded"),
            ("Internal error", "provider_error"),
        ):
            with self.subTest(expected=expected, message=message):
                rows = [
                    self.rows("")[0],
                    {"event": "result", "result": {"conversation_id": "s1", "status": "ERROR", "error": message}},
                ]
                events, code, report, _sent, _s = self.stage(rows, code=1)
                self.assertEqual((expected, None), (events[-1]["error"]["code"], report))
                self.assertNotEqual(0, code)
                self.assertNotIn("RESOURCE_EXHAUSTED", events[-1]["error"]["message"])

        events, _code, report, _sent, _s = self.stage(self.rows("partial")[:2], code=0)
        self.assertEqual(("incomplete_turn", None), (events[-1]["error"]["code"], report))

    def test_truncated_stream_tool_parameters_recover_full_args_from_transcript_full(self):
        cid = "690e21fd-6a6b-4c1a-afc4-bf36da8800e8"
        full_cmd = (
            f"{sys.executable} /workspace/tools/autocode.py capture --mode conservative "
            f"--output /workspace/.autocode/runs/r1/evidence/probe-ac1.json -- "
            + 'node -e "'
            + ("const x = 1; " * 45)
            + 'process.exit(0);"'
        )
        self.assertGreater(len(full_cmd), 600)
        truncated_cmd = full_cmd[:512] + "\u2026"
        full_path = "/workspace/" + ("nested/" * 80) + "target.js"
        truncated_path = full_path[:512] + "\u2026"

        logs_dir = self.root / "home" / ".gemini" / "antigravity-cli" / "brain" / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        transcript_entry = {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": full_cmd, "WaitMsBeforeAsync": 5000}},
                {"name": "read_file", "args": {"Path": full_path}},
            ],
        }
        (logs_dir / "transcript_full.jsonl").write_text(json.dumps(transcript_entry) + "\n")

        stream_rows = [
            {"event": "init", "conversation_id": cid, "init": {"model": "gemini-4-neon"}},
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command", "parameters": {"CommandLine": truncated_cmd}},
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": truncated_cmd},
                        "output": (
                            "Created At: 2026-11-30T02:50:17-08:00\n"
                            "Completed At: 2026-11-30T02:50:21-08:00\n"
                            "Command exited with code 0.\n\n"
                            "Command output:\nok\n"
                        ),
                    },
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 3,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"name": "read_file", "parameters": {"Path": truncated_path}, "output": "10 lines"},
                },
            },
            {
                "event": "result",
                "result": {"conversation_id": cid, "status": "SUCCESS", "response": '{"verdict":"pass"}'},
            },
        ]
        env = {**os.environ, "HOME": str(self.root / "home")}
        events, code, _report, _sent, _sanitized = self.stage(stream_rows, env=env)
        self.assertEqual(0, code)
        started = [row["item"] for row in events if row["type"] == "item.started"]
        self.assertEqual(full_cmd, started[0]["command"])
        [cmd_item] = self.items(events, "command_execution")
        self.assertEqual((started[0]["id"], full_cmd, 0), (cmd_item["id"], cmd_item["command"], cmd_item["exit_code"]))
        [read_item] = self.items(events, "tool_call")
        self.assertEqual(full_path, read_item["display_input"]["file_path"])

    def test_agy_1_5_24_timestamp_free_and_truncated_command_headers_parse_exit_codes(self):
        cid = "eea77a70-16f5-4577-a32a-becd239a7ca3"
        agy_home = self.root / "agy-1524-home"
        step_file = agy_home / "brain" / cid / ".system_generated" / "steps" / "46" / "output.txt"
        step_file.parent.mkdir(parents=True)
        step_file.write_text(
            "Command exited with code 1.\n\nCommand output:\nHEAD_LINE\nMIDDLE_ONLY_IN_STEP_FILE\nTAIL_LINE\n",
            encoding="utf-8",
        )
        translator = agy_stream.Translator(agy_home=agy_home)
        translator.feed({"event": "init", "conversation_id": cid})
        rows = []
        for idx, (cmd, out) in enumerate(
            (
                ("true", "Command exited with code 0.\n\nNo output from the command.\n"),
                ("echo ok", "Command exited with code 0.\n\nCommand output:\nok\r\n"),
                (
                    "python -m unittest -v",
                    f"The tool's output was truncated due to being too long. You can find the full output in a file "
                    f"at {step_file.as_uri()}.\n\nHere is a preview with the middle of the output truncated:\n"
                    "Command exited with code 1.\n\nCommand output:\nHEAD_LINE\n...\nTAIL_LINE\n",
                ),
                (
                    "python -m unittest missing-step-file",
                    "The tool's output was truncated due to being too long. You can find the full output in a file "
                    "at file:///nonexistent/.system_generated/steps/99/output.txt.\n\n"
                    "Here is a preview with the middle of the output truncated:\n"
                    "Command exited with code 2.\n\nCommand output:\npreview-body\n",
                ),
                ("unheaded", "plain output\nCommand exited with code 0.\n"),
            ),
            start=44,
        ):
            rows += translator.feed(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": cid,
                        "step_index": idx,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {"name": "run_command", "parameters": {"CommandLine": cmd}, "output": out},
                    },
                }
            )
        items = [row["item"] for row in rows if row["type"] == "item.completed"]
        self.assertEqual([0, 0, 1, 2, None], [item["exit_code"] for item in items])
        self.assertEqual(["completed", "completed", "failed", "failed", "failed"], [item["status"] for item in items])
        self.assertEqual("", items[0]["aggregated_output"])
        self.assertEqual("ok\r\n", items[1]["aggregated_output"])
        self.assertIn("MIDDLE_ONLY_IN_STEP_FILE", items[2]["aggregated_output"])
        self.assertEqual("preview-body\n", items[3]["aggregated_output"])
        self.assertIn("exit_code_unknown", items[4])

    def test_delayed_transcript_flush_and_shifted_step_index_recover_on_completion(self):
        cid = "abc12345-def6-7890-abcd-ef1234567890"
        agy_home = self.root / "agy-home"
        logs_dir = agy_home / "brain" / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        full_cmd = "python3 /tools/autocode_ready_capture_batch.py " + ("A" * 600)
        truncated_cmd = full_cmd[:512] + "\u2026"

        translator = agy_stream.Translator(agy_home=agy_home)
        translator.feed({"event": "init", "conversation_id": cid})
        # ACTIVE arrives before transcript_full.jsonl is flushed and with a shifted step_index (4 instead of 2).
        started_rows = translator.feed(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 4,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command", "parameters": {"CommandLine": truncated_cmd}},
                },
            }
        )
        self.assertEqual(truncated_cmd, started_rows[0]["item"]["command"])

        # Transcript flushes before DONE arrives.
        (logs_dir / "transcript_full.jsonl").write_text(
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": full_cmd}}],
                }
            )
            + "\n"
        )
        done_rows = translator.feed(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": cid,
                    "step_index": 4,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": truncated_cmd},
                        "output": (
                            "Created At: 2026-11-30T02:50:17-08:00\n"
                            "Completed At: 2026-11-30T02:50:21-08:00\n"
                            "Command exited with code 0.\n"
                        ),
                    },
                },
            }
        )
        self.assertEqual(started_rows[0]["item"]["id"], done_rows[0]["item"]["id"])
        self.assertEqual(full_cmd, done_rows[0]["item"]["command"])
        self.assertEqual(0, done_rows[0]["item"]["exit_code"])


class ModelsAndSignInTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / ".gemini" / "antigravity-cli").mkdir(parents=True)

    def test_parse_models_groups_efforts_and_skips_orchestrators(self):
        raw = (
            "\rFetching available models...\r"
            "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
            "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
            "gemini-4-neon-medium\tGemini 4 Neon (Medium)\n"
            "gemini-4-carbon-high\tGemini 4 Carbon (High)\n"
            "gemini-4-carbon-medium\tGemini 4 Carbon (Medium)\n"
            "gemini-pro-orchestrator-neon\tOrchestrator (Neon)\n"
            "gpt-oss-120b-medium\tGPT-OSS 120B (Medium)\n"
        )
        parsed = agy.parse_models(raw)
        self.assertEqual(
            {
                "gemini-4-neon": ["low", "medium", "xhigh"],
                "gemini-4-carbon": ["medium", "high"],
                "gpt-oss-120b": ["medium"],
            },
            parsed,
        )

    def test_checker_models_picks_strongest_gemini_and_ignores_partner_models(self):
        self.assertEqual(
            "gemini-4-neon", agy.checker_models(["claude-opus-5-5", "gemini-4-carbon", "gemini-4-neon"])["tester"]
        )
        self.assertEqual("gemini-4-hydrogen", agy.checker_models(["claude-opus-5-5", "gemini-4-hydrogen"])["tester"])
        self.assertFalse(agy.older_than_builder("gemini-4-neon"))
        self.assertFalse(agy.older_than_builder("gemini-4-hydrogen"))
        self.assertTrue(agy.older_than_builder("gemini-3.8-flash"))

    def test_login_check_reports_signed_in_signed_out_and_api_key_mode(self):
        def run_ok(command):
            if command[1:] == ["--version"]:
                return types.SimpleNamespace(returncode=0, stdout="1.5.20\n", stderr="")
            return types.SimpleNamespace(
                returncode=0,
                stdout="gemini-4-neon-medium\tGemini 4 Neon (Medium)\ngemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)\n",
                stderr="Fetching available models...\n",
            )

        info = agy.login_check(env={"HOME": str(self.home), "PATH": os.defpath}, run=run_ok)
        self.assertEqual("1.5.20", info["version"])
        self.assertEqual(["gemini-4-hydrogen", "gemini-4-neon"], info["models"])

        (self.home / ".gemini" / "antigravity-cli" / "settings.json").write_text(
            json.dumps({"modelProvider": "gemini"})
        )
        with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
            agy.login_check(env={"HOME": str(self.home), "PATH": os.defpath}, run=run_ok)
        (self.home / ".gemini" / "antigravity-cli" / "settings.json").unlink()

        def run_signed_out(command):
            if command[1:] == ["--version"]:
                return types.SimpleNamespace(returncode=0, stdout="1.5.20\n", stderr="")
            return types.SimpleNamespace(
                returncode=1, stdout="", stderr="Error: Please sign in to view available models."
            )

        with self.assertRaisesRegex(RuntimeError, "not signed in"):
            agy.login_check(env={"HOME": str(self.home), "PATH": os.defpath}, run=run_signed_out)

    def test_check_models_hints_when_user_types_effort_suffixed_slug(self):
        with self.assertRaisesRegex(RuntimeError, "use gemini-4-neon with reasoning effort high"):
            agy.check_models(
                {"tester": {"model": "gemini-4-neon-high"}}, inventory={"gemini-4-neon", "gemini-4-hydrogen"}
            )

    def test_agy_metadata_retries_transient_timeout_and_rereads_stale_catalog(self):
        import subprocess
        import unittest.mock

        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        exe = bin_dir / "agy"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        env = {"HOME": str(self.home), "PATH": str(bin_dir)}
        with unittest.mock.patch.object(
            agy.env_prep.captured,
            "run_metadata",
            side_effect=[
                subprocess.TimeoutExpired([str(exe), "--version"], 15),
                types.SimpleNamespace(returncode=0, stdout="1.5.20\n", stderr=""),
            ],
        ) as meta:
            self.assertEqual("1.5.20", agy.local_settings(self.home, env=env)["version"])
        self.assertEqual([15, 30], [c.kwargs["timeout"] for c in meta.call_args_list])

        run_dir = self.home / ".autocode" / "runs" / "r1"
        run_dir.mkdir(parents=True)
        shrunken = types.SimpleNamespace(returncode=0, stdout="gemini-4-hydrogen-medium\tH\n", stderr="")
        restored = types.SimpleNamespace(
            returncode=0, stdout="gemini-4-neon-high\tN\ngemini-4-hydrogen-medium\tH\n", stderr=""
        )
        with agy.env_prep.reuse_checks(run_dir):
            with unittest.mock.patch.object(
                agy.env_prep.captured, "run_metadata", side_effect=[shrunken, restored]
            ) as meta:
                agy.check_models({"tester": {"model": "gemini-4-neon", "reasoning_effort": "high"}}, self.home, env=env)
                self.assertEqual(2, meta.call_count)

    def test_report_recovery_policy_denies_writes_commands_mcp_and_urls(self):
        deny = set(agy.policy_settings(True, report_recovery=True)["permissions"]["deny"])
        self.assertEqual(
            {"write_file(*)", "command(*)", "mcp(*)", "read_url(*)", "execute_url(*)", "download_url(*)"}, deny
        )

    def test_auto_select_skips_single_vendor_built_in_providers_quietly(self):
        import autocode_configure as configure
        from providers import gemini

        for provider in (agy, gemini):
            self.assertIsNone(
                configure._auto_select(
                    types.SimpleNamespace(auto_select=None), {}, provider, False, {}, {}, "opencode", "."
                )
            )
            with self.assertRaisesRegex(ValueError, provider.NAME):
                configure._auto_select(
                    types.SimpleNamespace(auto_select=True), {}, provider, False, {}, {}, "opencode", "."
                )


if __name__ == "__main__":
    unittest.main()
