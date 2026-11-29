"""OpenCode transport tests with native JSON events and no network/model calls."""

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autocode as runner
import autocode_configure
import autocode_event_log as event_log
import autocode_format_correction as format_correction
import autocode_milestones as milestones
import autocode_opencode as oc
import autocode_planning as planning
import autocode_provider_launch as provider_launch
import autocode_publish_guard as publish_guard
import autocode_run_view as run_view
import autocode_source_log as source_log
import autocode_support as support
import autocode_tool_containment as tool_containment
import autocode_util as util
import autopilot
import goal_fixtures
from units import autoplanner

from . import opencode_fixture_cli as fixture_cli
from . import test_subprocess as subprocess_tests


def event(kind, **part):
    return {
        "type": kind,
        "sessionID": "ses_fixture",
        "part": {"id": "prt_" + kind, "sessionID": "ses_fixture", "messageID": "msg_fixture", **part},
    }


def terminal(**overrides):
    return event(
        "step_finish",
        reason="stop",
        tokens={"input": 10, "output": 5, "reasoning": 2, "cache": {"read": 7, "write": 3}},
        **overrides,
    )


class EventLogTests(unittest.TestCase):
    @unittest.skipUnless(
        os.name == "posix" and os.geteuid() != 0, "permission enforcement needs an unprivileged POSIX process"
    )
    def test_provider_cannot_overwrite_events_but_stdout_still_completes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            # Reproduce the live failure: a shell tool mistakes its raw events
            # path for the final report, then the provider emits more events.
            child = r"""
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
def emit(kind, **part):
    print(json.dumps({"type": kind, "sessionID": "ses_fixture", "part": {
        "id": "prt_" + kind, "sessionID": "ses_fixture", "messageID": "msg_fixture", **part}}), flush=True)
emit("step_start")
try:
    path.write_text("this would replace the recorded events")
except PermissionError:
    pass
else:
    raise AssertionError("provider overwrote its event log")
emit("text", text='{"ok": true}')
emit("step_finish", reason="stop", tokens={"input": 10, "output": 5, "reasoning": 0,
     "cache": {"read": 0, "write": 0}})
"""
            with event_log.open_events(path) as sink:
                result = subprocess.run(
                    [sys.executable, "-c", child, str(path)], stdout=sink, stderr=subprocess.PIPE, text=True
                )
            self.assertEqual(0, result.returncode, result.stderr)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(["step_start", "text", "step_finish"], [row["type"] for row in rows])
            self.assertTrue(any(row["type"] == "turn.completed" for row in oc.normalized_events(rows)))
            self.assertEqual({"ok": True}, oc.final_report(path))

    def test_existing_log_or_symlink_is_never_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            path.write_text("saved evidence")
            with self.assertRaises(FileExistsError):
                event_log.open_events(path)
            link = Path(temp) / "linked.jsonl"
            link.symlink_to(path)
            with self.assertRaises(FileExistsError):
                event_log.open_events(link)
            self.assertEqual("saved evidence", path.read_text())

    def test_interrupted_recording_keeps_partial_events(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with event_log.open_events(path) as sink:
                    sink.write('{"type":"step_start"}\n')
                    raise RuntimeError("interrupted")
            self.assertEqual('{"type":"step_start"}\n', path.read_text())


class DuplicateEmptyParameterTests(unittest.TestCase):
    SUFFIX = '<parameter name="machine_resolutions">[]</parameter>'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.events = self.root / "discovery.jsonl"
        self.response = self.root / "discovery.response.txt"

    def write(self, text, *, finish=None):
        rows = [
            event("text", id="earlier", messageID="old", text='{"unrelated":true}'),
            event("text", text=text),
            terminal() if finish is None else finish,
        ]
        self.events.write_text("\n".join(json.dumps(row) for row in rows))
        return hashlib.sha256(self.events.read_bytes()).hexdigest()

    def test_exact_duplicate_empty_tag_preserves_object_citations_and_raw_evidence(self):
        report = {
            "summary": "Résumé: keep literal " + self.SUFFIX + ' and ```json {"not":"the report"} ```',
            "machine_resolutions": [],
            "contract": {
                "acceptance_criteria": [
                    {"id": "AC1", "sources": [{"source_id": "task:0", "quote": "task:0#1"}]},
                    {"id": "AC2", "sources": [{"source_id": "task:0", "quote": "task:0#2"}]},
                ]
            },
        }
        for gap in ("", " ", "\n", "\r\n\t "):
            for repair in (False, True):
                text = json.dumps(report, ensure_ascii=False) + gap + self.SUFFIX
                before = self.write("\r\n\t " + text + " \t\r\n")
                with self.subTest(gap=gap, repair=repair):
                    self.assertEqual(
                        report, oc.final_report(self.events, recover_wrapped=repair, response_path=self.response)
                    )
                    self.assertEqual(text.encode(), self.response.read_bytes())
                    self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), support.file_hash(self.response))
                    self.assertEqual(before, support.file_hash(self.events))

    def test_any_other_field_value_framing_or_duplicate_key_is_still_rejected(self):
        complete = '{"machine_resolutions":[],"summary":"keep this report"}'
        cases = [
            "{}" + self.SUFFIX,
            '{"machine_resolutions":null}' + self.SUFFIX,
            '{"machine_resolutions":false}' + self.SUFFIX,
            '{"machine_resolutions":{}}' + self.SUFFIX,
            '{"machine_resolutions":[{"question_id":"Q1"}]}' + self.SUFFIX,
            '{"machine_resolutions":[1],"machine_resolutions":[]}' + self.SUFFIX,
            '{"machine_resolutions":[],"nested":{"claim":true,"claim":false}}' + self.SUFFIX,
            '{"machine_resolutions":[],"amount":NaN}' + self.SUFFIX,
            complete + '<parameter name="machine_resolutions">[1]</parameter>',
            complete + '<parameter name="machine_resolutions">[ ]</parameter>',
            complete + '<parameter name="other">[]</parameter>',
            complete + "<parameter name='machine_resolutions'>[]</parameter>",
            complete + '<parameter name="machine_resolutions" extra="yes">[]</parameter>',
            complete + '<parameter name="machine_resolutions">[]',
            complete + self.SUFFIX * 2,
            complete + self.SUFFIX + " but reconsider this",
            complete + self.SUFFIX + "{}",
            "Report: " + complete + self.SUFFIX,
            '{"machine_resolutions":[]' + self.SUFFIX,
        ]
        for text in cases:
            for repair in (False, True):
                before = self.write(text)
                with self.subTest(text=text, repair=repair), self.assertRaisesRegex(RuntimeError, "not a JSON report"):
                    oc.final_report(self.events, recover_wrapped=repair, response_path=self.response)
                self.assertEqual(text.encode(), self.response.read_bytes())
                self.assertEqual(before, support.file_hash(self.events))

    def test_duplicate_tag_does_not_complete_an_unsuccessful_provider_turn(self):
        text = '{"machine_resolutions":[]}' + self.SUFFIX
        for reason in ("length", "tool-calls", "content-filter"):
            finish = terminal()
            finish["part"]["reason"] = reason
            before = self.write(text, finish=finish)
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, "no successful terminal"):
                oc.final_report(self.events, response_path=self.response)
            self.assertFalse(self.response.exists())
            self.assertEqual(before, support.file_hash(self.events))

    def completed_discovery(self, case):
        root = self.root / case
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        run = root / ".autocode/runs/recovery"
        run.mkdir(parents=True)
        base = run / "discovery-01"
        state = {
            "version": 3,
            "task_id": "fixture",
            "task": "Build a greeting CLI. Reject an empty name.",
            "workspace": str(root),
            "status": "RUNNING",
            "next_stage": "draft_plan",
            "sessions": {},
            "stages": [],
            "history": [],
            "iteration": 1,
            "settings": {"engine": "opencode", "joint_planning": True, "report_repair": {"max_attempts": 2}},
        }
        source_log.seed(state)
        contract = goal_fixtures.body()
        contract["acceptance_criteria"][0]["sources"] = [
            {"source_id": "task:0", "quote": "task:0#1"},
            {"source_id": "task:0", "quote": "task:0#2"},
        ]
        report = {
            "summary": "Plan the greeting CLI",
            "contract": contract,
            "code_refs": [],
            "alternatives": [],
            "uncertainties": [],
            "contract_changes": [],
            "conflict_resolutions": [],
            "requirement_trace": [],
            "machine_resolutions": [],
        }
        if case == "schema":
            del report["summary"]
        elif case == "citation":
            contract["acceptance_criteria"][0]["sources"][1]["quote"] = "task:0#9"
        schema = base.with_suffix(".schema.json")
        support.atomic_json(schema, autoplanner.schema_for(state, "draft_plan"))
        before = support.snapshot(root)
        before_path = base.with_suffix(".before.json")
        support.atomic_json(before_path, before)
        text = json.dumps(report) + "\n" + self.SUFFIX
        events = base.with_suffix(".jsonl")
        events.write_text("\n".join(json.dumps(row) for row in [event("text", text=text), terminal()]))
        record = {
            "engine": "opencode",
            "role": "task_planner",
            "stage": "draft_plan",
            "iteration": 1,
            "output": str(base.with_suffix(".json")),
            "events": str(events),
            "before_ref": str(before_path),
            "schema": str(schema),
            "exit_code": 0,
            "source_revision": before["revision"],
        }
        state["active_stage"] = record
        return state, run, root, record, report, text, events.read_bytes()

    def assert_retained_report(self, record, report, text, event_bytes):
        self.assertEqual(report, support.read(Path(record.get("reported_output", record["output"]))))
        saved = support.read(Path(record["output"]))
        self.assertEqual(
            [criterion["sources"] for criterion in report["contract"]["acceptance_criteria"]],
            [criterion["sources"] for criterion in saved["contract"]["acceptance_criteria"]],
        )
        self.assertEqual(text.encode(), Path(record["response_text"]).read_bytes())
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), support.file_hash(record["response_text"]))
        self.assertEqual(event_bytes, Path(record["events"]).read_bytes())
        self.assertEqual(hashlib.sha256(event_bytes).hexdigest(), support.file_hash(record["events"]))

    def test_completed_discovery_advances_without_report_repair(self):
        state, run, root, record, report, text, event_bytes = self.completed_discovery("valid")
        with (
            patch.object(runner, "run_role", side_effect=AssertionError("No provider launch")) as launch,
            patch.object(runner, "reject_completed_stage", wraps=runner.reject_completed_stage) as reject,
        ):
            runner.reconcile_active(state, run, root)
        launch.assert_not_called()
        reject.assert_not_called()
        public = run_view.view(state)
        self.assertEqual(
            ("RUNNING", "PLANNING", "review_plan"), (public["status"], public["phase"], public["next_stage"])
        )
        self.assert_retained_report(record, report, text, event_bytes)

    def test_recovered_discovery_still_requires_schema_and_valid_citations(self):
        for case in ("schema", "citation"):
            with self.subTest(case=case):
                state, run, root, record, report, text, event_bytes = self.completed_discovery(case)
                with (
                    patch.object(runner, "run_role", side_effect=AssertionError("No provider launch")) as launch,
                    patch.object(runner, "reject_completed_stage", wraps=runner.reject_completed_stage) as reject,
                    self.assertRaises(runner.ReportRepairQueued),
                ):
                    runner.reconcile_active(state, run, root)
                launch.assert_not_called()
                reject.assert_called_once()
                error = str(reject.call_args.args[-1])
                self.assertIn("summary" if case == "schema" else "no such sentence id", error)
                public = run_view.view(state)
                self.assertEqual(
                    ("RUNNING", "REPORT_REPAIR", "draft_plan"),
                    (public["status"], public["phase"], public["next_stage"]),
                )
                self.assert_retained_report(record, report, text, event_bytes)
                self.assertEqual(
                    support.file_hash(record["response_text"]),
                    state["pending_report_repair"]["pins"][record["response_text"]],
                )


class OpenCodeTests(unittest.TestCase):
    def test_dashboard_standalone_loader_keeps_shared_parser_and_final_report(self):
        from providers import opencode_events

        source = Path(__file__).resolve().parents[1] / "tools" / "providers" / "opencode.py"
        spec = importlib.util.spec_from_file_location("_autocode_dashboard_transport", source)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        standalone = importlib.util.module_from_spec(spec)
        self.assertEqual("", standalone.__package__)
        spec.loader.exec_module(standalone)
        self.assertIs(opencode_events.normalized_events, standalone.normalized_events)
        self.assertIs(opencode_events._session_parts, standalone._session_parts)
        self.assertIs(opencode_events._command_exit, standalone._command_exit)
        rows = [event("step_start"), event("text", text='{"ok":true}'), terminal()]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "events.jsonl"
            path.write_text("\n".join(json.dumps(row) for row in rows))
            self.assertEqual({"ok": True}, standalone.final_report(path))

    def test_completed_commands_normalize_with_exact_ids_outputs_and_usage(self):
        command = event(
            "tool_use",
            tool="bash",
            state={
                "status": "completed",
                "input": {"command": "python test.py"},
                "metadata": {"exit": 3},
                "output": "Real failure",
            },
        )
        events = oc.normalized_events([command, copy.deepcopy(command), terminal()])
        checks = [row["item"] for row in events if row["type"] == "item.completed"]
        self.assertEqual(1, len(checks))
        self.assertEqual("prt_tool_use", checks[0]["id"])
        self.assertEqual(3, checks[0]["exit_code"])
        self.assertEqual("Real failure", checks[0]["aggregated_output"])
        self.assertEqual(20, events[-1]["usage"]["input_tokens"])
        self.assertEqual(7, events[-1]["usage"]["output_tokens"])

    def test_opencode_2_shell_exit_is_command_evidence_and_a_decoy_is_not(self):
        nested = event(
            "tool_use",
            tool="shell",
            state={
                "status": "completed",
                "input": {"command": "python test.py"},
                "metadata": {"metadata": {"exit": 3, "truncated": False}},
                "output": "Real failure",
            },
        )
        events = oc.normalized_events([nested, terminal()])
        checks = [row["item"] for row in events if row["type"] == "item.completed"]
        self.assertEqual(("command_execution", 3), (checks[0]["type"], checks[0]["exit_code"]))
        decoy = event(
            "tool_use",
            tool="shell",
            state={
                "status": "completed",
                "input": {"command": "python test.py"},
                "metadata": {"exit": "3", "metadata": {"exit": 0}},
                "output": "ignored",
            },
        )
        events = oc.normalized_events([decoy, terminal()])
        self.assertFalse(any(row["type"] == "item.completed" and row["item"].get("exit_code") == 0 for row in events))

    def test_version_text_accepts_1x_and_prefixed_2x_only(self):
        self.assertEqual("1.18.33", oc.parse_opencode_version("1.18.33\n"))
        self.assertEqual("2.0.20", oc.parse_opencode_version("opencode v2.0.20"))
        self.assertEqual("1.18.33-beta.1", oc.parse_opencode_version("1.18.33-beta.1"))
        for refused in ("0.9.0", "opencode v3.0.0", "not a version", None):
            self.assertIsNone(oc.parse_opencode_version(refused))

    def test_opencode_2_launch_uses_standalone_and_a_model_variant(self):
        command, _, _ = oc.launch(
            "tester",
            Path("/workspace"),
            Path("/run"),
            "ses_saved",
            "openai/gpt-6-sol",
            "high",
            False,
            opencode_version="opencode v2.0.20",
        )
        self.assertIn("--standalone", command)
        self.assertNotIn("--dir", command)
        self.assertNotIn("--variant", command)
        self.assertEqual("openai/gpt-6-sol#high", command[command.index("--model") + 1])
        self.assertEqual("ses_saved", command[command.index("--session") + 1])
        unchanged, _, _ = oc.launch("tester", Path("/workspace"), Path("/run"), None, "openai/gpt-6-sol", "high", False)
        self.assertIn("--dir", unchanged)
        self.assertEqual("high", unchanged[unchanged.index("--variant") + 1])
        self.assertNotIn("--standalone", unchanged)

    def test_absent_exit_code_or_model_claims_cannot_be_command_evidence(self):
        # Completed output without an integer exit can attest a capture receipt.
        # It is not a command_execution, so it cannot be cited as event: evidence.
        output_only = oc.normalized_events(
            [
                event(
                    "tool_use",
                    tool="bash",
                    state={"status": "completed", "input": {"command": "tests"}, "output": "PASS"},
                ),
                terminal(),
            ]
        )
        completed = [row["item"] for row in output_only if row["type"] == "item.completed"]
        self.assertEqual(["tool_output"], [item["type"] for item in completed])
        self.assertNotIn("exit_code", completed[0])
        for state in (
            {"status": "error", "input": {"command": "tests"}, "metadata": {"exit": 0}},
            {"status": "completed", "input": {"command": "tests"}, "metadata": {"exit": False}},
        ):
            events = oc.normalized_events([event("tool_use", tool="bash", state=state), terminal()])
            self.assertFalse(any(row["type"] == "item.completed" for row in events))

    def test_terminal_error_truncation_and_mixed_sessions_do_not_complete(self):
        for rows in (
            [event("step_finish", reason="length")],
            [event("step_start")],
            [terminal(), event("step_start")],
            [terminal(), {"type": "error", "sessionID": "ses_fixture", "error": {"message": "429"}}],
            [terminal(), {**event("text"), "sessionID": "ses_other"}],
        ):
            self.assertFalse(any(row["type"] == "turn.completed" for row in oc.normalized_events(rows)))

    def test_cut_short_tool_calls_turn_fails_with_known_usage(self):
        # A stream ending on a tool-calls finish (the process exited between the
        # model's tool calls and their results, e.g. every call auto-rejected as
        # an external directory) consumed real tokens without completing a turn.
        # Usage must survive for accurate accounting.
        denied = event(
            "tool_use", tool="read", state={"status": "error", "input": {"filePath": "/outside/workspace/typo.txt"}}
        )
        cut = event(
            "step_finish",
            reason="tool-calls",
            tokens={"input": 40, "output": 6, "reasoning": 4, "cache": {"read": 10, "write": 0}},
        )
        events = oc.normalized_events([event("step_start"), denied, cut])
        self.assertFalse(any(row["type"] == "turn.completed" for row in events))
        failure = events[-1]
        self.assertEqual("turn.failed", failure["type"])
        self.assertEqual("incomplete_turn", failure["error"]["code"])
        self.assertEqual(
            {"input_tokens": 50, "cached_input_tokens": 10, "output_tokens": 10, "reasoning_output_tokens": 4},
            failure["usage"],
        )

    def test_mid_stream_tool_calls_finish_is_not_terminal(self):
        cut = event("step_finish", reason="tool-calls", tokens={"input": 40, "output": 6})
        events = oc.normalized_events([event("step_start"), cut, event("step_start"), terminal()])
        self.assertTrue(any(row["type"] == "turn.completed" for row in events))

    def test_final_content_filter_finish_is_a_failed_turn_with_known_usage(self):
        # The provider refused the response; with no error event after it (#464) the
        # finish reason is the only transport evidence, and its usage still counts.
        text = event("text", text="The request was rejected because it was considered high risk")
        refused = event(
            "step_finish",
            reason="content-filter",
            tokens={"input": 40, "output": 1, "reasoning": 9, "cache": {"read": 10, "write": 0}},
        )
        events = oc.normalized_events([event("step_start"), text, refused])
        self.assertFalse(any(row["type"] in ("turn.completed", "usage.partial") for row in events))
        self.assertEqual(
            {
                "type": "turn.failed",
                "usage": {
                    "input_tokens": 50,
                    "cached_input_tokens": 10,
                    "output_tokens": 10,
                    "reasoning_output_tokens": 9,
                },
                "error": {
                    "code": "content_filter",
                    "message": "OpenCode's last step finished with reason content-filter",
                },
            },
            events[-1],
        )
        # The provider's own error event stays ahead of it, so its name and words are reported first.
        error = {"name": "ContentFilterError", "data": {"message": "blocked"}}
        events = oc.normalized_events(
            [event("step_start"), text, refused, {"type": "error", "sessionID": "ses_fixture", "error": error}]
        )
        self.assertEqual(
            [("error", error), ("turn.failed", events[-1]["error"])],
            [(row["type"], row["error"]) for row in events[-2:]],
        )
        self.assertEqual("content_filter", events[-1]["error"]["code"])

    def test_mid_stream_content_filter_finish_is_not_terminal(self):
        # Distinct part IDs: a repeated ID is one part, so it would hide the earlier finish.
        refused = event("step_finish", id="prt_f1", reason="content-filter", tokens={"input": 40, "output": 1})
        started = [event("step_start", id="prt_s1"), refused, event("step_start", id="prt_s2")]
        events = oc.normalized_events(started + [terminal(id="prt_f2")])
        self.assertTrue(any(row["type"] == "turn.completed" for row in events))
        self.assertFalse(any(row["type"] == "turn.failed" for row in events))
        # Still unfinished after that step: not terminal, so neither completed nor failed.
        events = oc.normalized_events(started)
        self.assertFalse(any(row["type"] in ("turn.completed", "turn.failed") for row in events))
        self.assertEqual("usage.partial", events[-1]["type"])

    def test_unknown_usage_remains_unknown(self):
        end = terminal()
        del end["part"]["tokens"]["cache"]
        usage = oc.normalized_events([end])[-1]["usage"]
        self.assertNotIn("input_tokens", usage)
        self.assertEqual(7, usage["output_tokens"])

    def test_final_report_uses_only_the_terminal_message(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            earlier = event("text", id="earlier", messageID="old", text='{"status":"fake"}')
            rows = [earlier, event("text", text='```json\n{"ok":true}\n```'), terminal()]
            path.write_text("\n".join(json.dumps(row) for row in rows))
            self.assertEqual({"ok": True}, oc.final_report(path))
            # Brief prose then the complete report, with nothing after it, is the report.
            rows[1]["part"]["text"] = 'The probe confirms the claims. Report:\n\n{"ok":true}'
            path.write_text("\n".join(json.dumps(row) for row in rows))
            self.assertEqual({"ok": True}, oc.final_report(path))
            # A long prose lead (a live requirements attempt led with 730 characters)
            # before the message-ending report is the report: recovered locally instead
            # of paying a report-repair call (#217).
            rows[1]["part"]["text"] = "Summary of the coverage walk. " * 27 + '\n\n{"ok":true}'
            path.write_text("\n".join(json.dumps(row) for row in rows))
            self.assertEqual({"ok": True}, oc.final_report(path))
            # Anything after the object, a second object or a fence before it is still
            # refused, including the two live malformed shapes: fields appended after
            # an early-closed object, and an outer object that never closes around
            # complete nested rows. Only a repair can re-serialize those.
            for text in (
                'Commentary {"ok":true} but I changed my mind',
                'Commentary {"ok":true}{"ok":false}',
                'Commentary {"ok":true}{"ok":true}',
                'See ```the fence``` {"ok":true}',
                '{"summary": "done"}' + ',"decisions": [{"concern_id": "C1"}]',
                '{"rows": [{"id": "R1"}, {"id": "R2"}]',
            ):
                rows[1]["part"]["text"] = text
                path.write_text("\n".join(json.dumps(row) for row in rows))
                with self.subTest(text=text[:40]), self.assertRaisesRegex(RuntimeError, "not a JSON report"):
                    oc.final_report(path)

    def test_rejected_response_capture_excludes_tool_output_and_earlier_messages(self):
        with tempfile.TemporaryDirectory() as temp:
            events = Path(temp) / "events.jsonl"
            response = Path(temp) / "response.txt"
            rows = [
                event("text", id="old", messageID="old", text='{"fake":"earlier"}'),
                event("tool_use", tool="read", state={"status": "completed", "output": "large tool output" * 10000}),
                event("text", text='{"summary": "unfinished"'),
                terminal(),
            ]
            events.write_text("\n".join(json.dumps(row) for row in rows))
            with self.assertRaisesRegex(RuntimeError, "not a JSON report"):
                oc.final_report(events, response_path=response)
            self.assertEqual('{"summary": "unfinished"', response.read_text())

    def test_response_capture_requires_successful_terminal_message(self):
        with tempfile.TemporaryDirectory() as temp:
            events = Path(temp) / "events.jsonl"
            response = Path(temp) / "response.txt"
            events.write_text(json.dumps(event("text", text='{"ok":true}')))
            with self.assertRaisesRegex(RuntimeError, "no successful terminal"):
                oc.final_report(events, response_path=response)
            self.assertFalse(response.exists())

    def test_response_capture_preserves_split_text_parsing(self):
        with tempfile.TemporaryDirectory() as temp:
            events = Path(temp) / "events.jsonl"
            response = Path(temp) / "response.txt"
            rows = [
                event("text", id="comment", text="Report follows"),
                event("text", id="final", text='{"ok":true}'),
                terminal(),
            ]
            events.write_text("\n".join(json.dumps(row) for row in rows))
            self.assertEqual({"ok": True}, oc.final_report(events, response_path=response))
            self.assertEqual('Report follows\n{"ok":true}', response.read_text())

    def test_schema_prompt_keeps_agent_within_the_target_workspace(self):
        prompt = oc.prompt_for_schema("Task\nCURRENT HANDOFF DATA\n{}", {"type": "object"}, Path("/tmp/events.jsonl"))
        self.assertIn("strict filesystem boundary", prompt)
        self.assertIn("ancestor AGENTS.md", prompt)
        self.assertIn("private_source_exceptions", prompt)
        self.assertIn("Shell commands start in the current workspace", prompt)
        self.assertIn("omit workdir", prompt)
        self.assertIn("copy workspace from CURRENT HANDOFF DATA verbatim", prompt)
        self.assertIn("Never reconstruct it from a run name", prompt)
        self.assertIn("Absolute paths inside the workspace are not inherently forbidden", prompt)

    def test_launch_restricts_reviews_preserves_config_and_resumes_exact_session(self):
        original = {"provider": {"custom": {"models": {"m": {}}}}, "permission": {"bash": "ask"}}
        with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": json.dumps(original)}):
            command, env, config = oc.launch(
                "tester", Path("/workspace"), Path("/run"), "ses_saved", "zai-coding-plan/glm-5.3", "high", False
            )
        self.assertEqual("ses_saved", command[command.index("--session") + 1])
        self.assertNotIn("--auto", command)
        self.assertNotIn("--continue", command)
        self.assertEqual("high", command[command.index("--variant") + 1])
        self.assertEqual("deny", config["agent"]["autocode_tester"]["permission"]["edit"])
        combined = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(original["provider"], combined["provider"])
        self.assertEqual(original["permission"], combined["permission"])
        self.assertEqual("disabled", combined["share"])

    def test_engine_cannot_reuse_other_engines_sessions(self):
        with self.assertRaisesRegex(ValueError, "not interchangeable"):
            autocode_configure.configure(
                SimpleNamespace(engine="opencode"),
                {"settings": {"roles": {}}, "sessions": {"task_planner": "old"}},
                planning=planning,
                milestones=milestones,
                autopilot=autopilot,
            )

    def test_a_planning_agent_is_read_only_and_its_shell_comes_only_from_the_launch(self):
        # Owner decision 2026-10-21: every Planner has a shell, granted where the launch provides one; the adapter
        # on its own keeps the read-tools-only agent, so no caller gets a shell by default.
        def permission(**kwargs):
            with patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": "{}"}):
                _, env, _ = oc.launch(
                    "planner",
                    Path("/workspace"),
                    Path("/run"),
                    None,
                    "test/model",
                    None,
                    False,
                    planning=True,
                    **kwargs,
                )
            agents = json.loads(env["OPENCODE_CONFIG_CONTENT"])["agent"]
            return next(
                value["permission"] for name, value in agents.items() if name.startswith("autocode_planner_plan_")
            )

        plain = permission()
        self.assertEqual(("allow", "deny", "deny"), (plain["read"], plain["bash"], plain["edit"]))
        uncontained = permission(planning_shell=True)  # the person accepted uncontained tools (#413)
        self.assertEqual(("allow", "deny"), (uncontained["read"], uncontained["edit"]))
        self.assertEqual(publish_guard.bash_permission("allow"), uncontained["bash"])
        self.assertEqual("deny", uncontained["*"])
        self.assertEqual("deny", uncontained["external_directory"])
        captured = {}

        def configure(command, child, workspace, **kwargs):
            config = json.loads(child["OPENCODE_CONFIG_CONTENT"])
            captured.update(next(v for k, v in config["agent"].items() if k.startswith("autocode_planner_plan_")))
            return child, {"shell": "/contained/bash"}

        with patch.object(oc.tool_containment, "configure", side_effect=configure):
            permission(containment={"source_paths": [], "tool_commands": [], "read_roots": [], "protected_paths": []})
        # The kernel boundary narrows this to its own bash (autocode_tool_containment.shell_permissions), which
        # needs a bash rule to narrow; the read-tools-only agent would deny the conformance probe.
        self.assertNotEqual("deny", captured["permission"].get("bash", "allow"))
        self.assertEqual("deny", captured["permission"]["edit"])

    def test_requirements_report_recovery_keeps_its_boundary_with_every_tool_denied(self):
        captured = {}
        request = {
            "source_paths": [],
            "tool_commands": [],
            "read_roots": [],
            "protected_paths": [],
            "private_run": "/workspace/.autocode/runs/one",
        }

        def configure(command, child, workspace, **kwargs):
            config = json.loads(child["OPENCODE_CONFIG_CONTENT"])
            agent = command[command.index("--agent") + 1]
            captured.update(config["agent"][agent]["permission"])
            return child, {"shell": "/contained/bash"}

        with (
            patch.dict(os.environ, {"OPENCODE_CONFIG_CONTENT": "{}"}),
            patch.object(oc.tool_containment, "configure", side_effect=configure) as prepared,
        ):
            oc.launch(
                "requirements_gather",
                Path("/workspace"),
                Path("/workspace/.autocode/runs/one"),
                None,
                "test/model",
                None,
                False,
                planning=True,
                containment=request,
                report_recovery=True,
            )
        self.assertIs(request, prepared.call_args.kwargs["request"])
        self.assertEqual("deny", captured["*"])
        for tool in ("read", "glob", "grep", "list", "edit", "bash", "task", "question", "external_directory"):
            self.assertEqual("deny", captured.get(tool, captured["*"]))

    def test_inline_role_denies_and_patterns_survive_launch(self):
        for policy in (
            "deny",
            {"bash": "deny", "webfetch": "deny"},
            {"bash": {"*": "ask", "git push*": "deny"}, "edit": {"*": "ask"}},
        ):
            with (
                self.subTest(policy=policy),
                patch.dict(
                    os.environ,
                    {
                        "OPENCODE_CONFIG_CONTENT": json.dumps(
                            {"agent": {"autocode_tester": {"permission": policy, "temperature": 0.2}}}
                        )
                    },
                ),
            ):
                _, env, _ = oc.launch("tester", Path("/workspace"), Path("/run"), None, "test/model", None, False)
                role = json.loads(env["OPENCODE_CONFIG_CONTENT"])["agent"]["autocode_tester"]
                expected = {"*": "deny"} if isinstance(policy, str) else policy
                for key, value in expected.items():
                    if key == "bash" and value != "deny":
                        # The operator's rules come first; every stage's publishing denials follow them.
                        self.assertEqual(publish_guard.bash_permission(value), role["permission"][key])
                    elif key != "edit":
                        self.assertEqual(value, role["permission"][key])
                self.assertEqual("deny", role["permission"]["edit"])
                self.assertEqual(0.2, role["temperature"])

    def test_model_preflight_uses_target_workspace(self):
        with patch.object(
            oc.env_prep.captured,
            "run_metadata",
            return_value=subprocess.CompletedProcess([], 0, stdout="fixture/model\n"),
        ) as call:
            oc.check_models({"tester": {"model": "fixture/model"}}, Path("/target/repo"))
        self.assertEqual(Path("/target/repo"), call.call_args.kwargs["cwd"])

    def test_custom_config_and_agent_changes_are_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".git").mkdir()
            custom = root / "custom"
            (custom / "agents").mkdir(parents=True)
            config = custom / "opencode.json"
            config.write_text('{"permission":{"bash":"deny"}}')
            with (
                patch.dict(os.environ, {"OPENCODE_CONFIG_DIR": str(custom)}),
                patch.object(
                    oc.env_prep.captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, stdout="1.18.31\n"),
                ),
                patch.object(oc.shutil, "which", return_value="/bin/opencode"),
            ):
                first = oc.local_settings(root)
                config.write_text('{"permission":{"bash":"allow"}}')
                second = oc.local_settings(root)
                self.assertTrue(oc.transport_drift(second, first))
                (custom / "agents/autocode_tester.md").write_text("---\npermission:\n  bash: deny\n---\nReview")
                self.assertTrue(oc.transport_drift(oc.local_settings(root), second))
                # A coverage upgrade retains all checks present in old checkpoints.
                old = {k: v for k, v in first.items() if k != "identity_version"}
                self.assertTrue(oc.transport_drift(second, old))
                self.assertFalse(oc.transport_drift(first, old))

    def test_invalid_completed_report_archives_and_charges_attempt_once(self):
        for report in ("Not JSON", '{"summary":"Missing fields"}'):
            with self.subTest(report=report), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                run = root / ".autocode/runs/fixture"
                run.mkdir(parents=True)
                base = run / "terra-01"
                log = base.with_suffix(".jsonl")
                log.write_text("\n".join(json.dumps(row) for row in [event("text", text=report), terminal()]))
                state = {
                    "sessions": {},
                    "stages": [],
                    "active_seconds": 2,
                    "active_stage": {
                        "engine": "opencode",
                        "role": "builder",
                        "stage": "builder",
                        "iteration": 1,
                        "events": str(log),
                        "output": str(base.with_suffix(".json")),
                        "exit_code": 0,
                        "schema": str(runner.SCHEMA_DIR / "v2/terra-report.schema.json"),
                        "duration_seconds": 3,
                    },
                }
                with self.assertRaises(support.Paused) as error:
                    runner.reconcile_active(state, run, root)
                self.assertEqual("PAUSED_INVALID_OUTPUT", error.exception.status)
                self.assertNotIn("active_stage", state)
                self.assertEqual(5, state["active_seconds"])
                archived = state["stages"][0]
                self.assertTrue(Path(archived["events"]).is_file())
                self.assertEqual(20, archived["metrics"]["provider_tokens"]["input_tokens"])
                runner.reconcile_active(state, run, root)
                runner.account_stage(state, archived)
                self.assertEqual(5, state["active_seconds"])

    def test_metadata_timeouts_are_reported_without_launching_an_agent(self):
        with (
            patch.object(oc.shutil, "which", return_value="/bin/opencode"),
            patch.object(oc.env_prep.captured, "run_metadata", side_effect=subprocess.TimeoutExpired("opencode", 15)),
        ):
            with self.assertRaisesRegex(RuntimeError, "no agent was launched"):
                oc.local_settings(Path("/tmp"))
            with self.assertRaisesRegex(RuntimeError, "no agent was launched"):
                oc.check_models({"task_planner": {"model": "openai/gpt-6-astra"}})

    def test_opencode_orphan_is_detected_without_matching_wrapper_shells(self):
        self.assertTrue(support.duplicate_runner_command("/bin/opencode run --title /repo/.autocode/runs/x"))
        self.assertTrue(support.duplicate_runner_command("/bin/opencode.exe run --title /repo/.autocode/runs/x"))
        self.assertFalse(support.duplicate_runner_command("/bin/zsh -lc 'opencode run ...'"))

    def test_open_code_events_feed_existing_evidence_verifier(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            rows = [
                event(
                    "tool_use",
                    tool="bash",
                    state={
                        "status": "completed",
                        "input": {"command": "python test.py"},
                        "metadata": {"exit": 0},
                        "output": "pass",
                    },
                ),
                terminal(),
            ]
            path.write_text("\n".join(json.dumps(row) for row in rows))
            support.verify_checks(
                [{"command": "python test.py", "exit_code": 0, "evidence_ref": "event:prt_tool_use"}], Path(temp), path
            )
            with self.assertRaises(ValueError):
                support.verify_checks(
                    [{"command": "different test", "exit_code": 0, "evidence_ref": "event:prt_tool_use"}],
                    Path(temp),
                    path,
                )
            self.assertEqual("ses_fixture", format_correction.event_thread_id(path))

    def test_completed_raw_stage_recovers_without_relaunch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=f@example.test",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "fixture",
                ],
                check=True,
            )
            run = root / ".autocode/runs/recovery"
            run.mkdir(parents=True)
            base = run / "terra-01"
            evidence = run / "check.log"
            evidence.write_text("preserved evidence")
            before = base.with_suffix(".before.json")
            support.atomic_json(before, support.snapshot(root))
            report = {
                "summary": "Saved work",
                "changed_files": [],
                "commands_run": [],
                "results": [],
                "remaining_risks": [],
                "evidence_refs": [str(evidence)],
            }
            log = base.with_suffix(".jsonl")
            log.write_text("\n".join(json.dumps(row) for row in [event("text", text=json.dumps(report)), terminal()]))
            state = {
                "version": 2,
                "workspace": str(root),
                "status": "RUNNING",
                "next_stage": "builder",
                "sessions": {},
                "stages": [],
                "history": [],
                "iteration": 1,
                "settings": {"engine": "opencode"},
                "active_stage": {
                    "engine": "opencode",
                    "role": "builder",
                    "stage": "builder",
                    "iteration": 1,
                    "output": str(base.with_suffix(".json")),
                    "events": str(log),
                    "before_ref": str(before),
                    "schema": str(runner.SCHEMA_DIR / "v2/terra-report.schema.json"),
                },
            }
            with patch.object(runner, "run_role", side_effect=AssertionError("No relaunch")):
                runner.reconcile_active(state, run, root)
            self.assertEqual("tester", state["next_stage"])
            self.assertNotIn("active_stage", state)
            self.assertEqual("ses_fixture", state["sessions"]["builder"])
            self.assertEqual(report, json.loads(base.with_suffix(".json").read_text()))

    def test_archive_checkpoint_failure_leaves_original_evidence_recoverable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / ".autocode/runs/fixture"
            run.mkdir(parents=True)
            log = run / "terra-01.jsonl"
            log.write_text("\n".join(json.dumps(row) for row in [event("text", text="Not JSON"), terminal()]))
            state = {
                "sessions": {},
                "stages": [],
                "active_seconds": 2,
                "active_stage": {
                    "engine": "opencode",
                    "role": "builder",
                    "stage": "builder",
                    "iteration": 1,
                    "events": str(log),
                    "output": str(log.with_suffix(".json")),
                    "exit_code": 0,
                    "schema": str(runner.SCHEMA_DIR / "v2/terra-report.schema.json"),
                    "duration_seconds": 3,
                },
            }
            support.atomic_json(run / "state.json", state)
            with patch.object(runner, "write_json", side_effect=OSError("fixture disk full")):
                with self.assertRaises(OSError):
                    runner.reconcile_active(state, run, root)
            self.assertTrue(log.exists())
            recovered = support.read(run / "state.json")
            with self.assertRaises(support.Paused):
                runner.reconcile_active(recovered, run, root)
            saved = support.read(run / "state.json")
            self.assertEqual("PAUSED_INVALID_OUTPUT", saved["status"])
            self.assertEqual(5, saved["active_seconds"])
            self.assertEqual(1, len(saved["stages"]))
            self.assertNotIn("active_stage", saved)
            self.assertTrue(Path(saved["stages"][0]["events"]).exists())

    def test_config_identity_detects_changes_without_opening_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".git").mkdir()
            config = root / "opencode.json"
            config.write_text('{"permission":{"edit":"ask"}}')
            calls = []
            original = Path.read_bytes

            def observed(path):
                calls.append(path.name)
                return original(path)

            with (
                patch.object(oc.shutil, "which", return_value="/bin/opencode"),
                patch.object(
                    oc.env_prep.captured,
                    "run_metadata",
                    return_value=subprocess.CompletedProcess([], 0, stdout="1.18.31\n"),
                ),
                patch.object(Path, "read_bytes", observed),
                patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root / "config")}),
            ):
                first = oc.local_settings(root)
                config.write_text('{"permission":{"edit":"deny"}}')
                second = oc.local_settings(root)
            self.assertNotEqual(first, second)
            self.assertNotIn("auth.json", calls)


class FixtureBootstrapTests(unittest.TestCase):
    """The offline bootstrap patches the namespace its target imports, and no other (#2442)."""

    TOOLS = Path(__file__).resolve().parents[1] / "tools"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def bootstrap(self, target, installed):
        """Run the fixture bootstrap for ``target`` without executing it.

        ``installed=False`` simulates a checkout without the package installed: importing
        ``autocode_cli`` raises. ``installed=True`` records those imports and satisfies them
        with the already-imported tools/ modules, as an installed entry would need.
        """
        real_import = importlib.import_module
        requested = []

        def guarded(name, *args, **kwargs):
            if name.startswith("autocode_cli"):
                requested.append(name)
                if not installed:
                    raise ModuleNotFoundError(f"blocked test import: {name}")
                return real_import(name.removeprefix("autocode_cli."))
            return real_import(name, *args, **kwargs)

        ran = {}
        with (
            patch.object(fixture_cli, "checked_fixture", lambda *args, **kwargs: None),
            patch.object(fixture_cli.importlib, "import_module", side_effect=guarded),
            patch.object(fixture_cli.runpy, "run_path", lambda target, run_name: ran.update(target=target)),
            patch.object(sys, "argv", ["bootstrap", str(target)]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            fixture_cli.main()
        return requested, ran

    def test_a_tools_script_target_needs_no_installed_package(self):
        """The Builder worker runs from tools/, where the bootstrap must not import the
        installed namespace: without the package the worker died at that import before
        writing any result, and the orchestrator read every member as INTERRUPTED."""
        target = self.TOOLS / "autocode_builder_worker.py"
        requested, ran = self.bootstrap(target, installed=False)
        self.assertEqual([], requested)
        self.assertEqual(str(target), ran["target"])

    def test_an_installed_entrypoint_target_still_patches_the_package_namespace(self):
        installed = self.root / "bin" / "autocode"
        installed.parent.mkdir()
        installed.write_text("#!/bin/sh\n")
        requested, ran = self.bootstrap(installed, installed=True)
        self.assertEqual(
            [
                "autocode_cli.autocode_provider_launch",
                "autocode_cli.autocode_supervision",
                "autocode_cli.autocode_tool_containment",
            ],
            requested,
        )
        self.assertEqual(str(installed), ran["target"])


class OpenCodeFlow(unittest.TestCase):
    """Builtin adapter/model routing through an explicitly uncontained fake CLI."""

    # Product default is joint planning. Codex-only coverage stays in SubprocessFlow.
    new_run_engine_args = ()
    launch = subprocess_tests.SubprocessFlow.launch
    saved = subprocess_tests.SubprocessFlow.saved

    def setUp(self):
        subprocess_tests.SubprocessFlow.setUp(self)
        source = Path(__file__).resolve().parents[1] / "tools"
        target = self.root / "fixture-bin/opencode"
        shutil.copy2(source / "fake_opencode.py", target)
        target.chmod(0o755)
        self.entry = fixture_cli.entrypoint(self.entry)
        self.env.update(CODEX_HOME=str(self.root / "codex-config"), XDG_CONFIG_HOME=str(self.root / "config"))
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENCODE_CONFIG_CONTENT"):
            self.env.pop(key, None)

    def test_a_model_the_plans_do_not_offer_stops_a_new_run_before_any_model_call(self):
        result = self.launch(["Greeting tool", "--no-chat", "--tester-model", "openai/gpt-7-nope"], 2)
        self.assertIn("Cannot use with OpenCode: openai/gpt-7-nope (Tester).", result.stderr)
        self.assertIn("Z.AI Coding Plan · subscription", result.stderr)
        self.assertIn("--tester-model openai/gpt-6-sol", result.stderr)
        runs = self.project / ".autocode/runs"
        states = [json.loads(path.read_text()) for path in runs.glob("*/state.json")] if runs.exists() else []
        self.assertEqual([], [state for state in states if state.get("stages") or state.get("settings")])

    def test_a_stronger_builder_model_the_plans_do_not_offer_refuses_the_new_run(self):
        """The Builder's stronger attempt is a rung like any other: checked when the run is created (#612)."""
        result = self.launch(["Greeting tool", "--no-chat", "--builder-strong-model", "openai/gpt-7-nope"], 2)
        self.assertIn("--builder-strong-model openai/gpt-7-nope is not offered by this run's provider", result.stderr)
        self.assertIn("Nothing was launched", result.stderr)
        runs = self.project / ".autocode/runs"
        states = [json.loads(path.read_text()) for path in runs.glob("*/state.json")] if runs.exists() else []
        self.assertEqual([], [state for state in states if state.get("stages") or state.get("settings")])

    def test_in_chat_an_accepted_replacement_becomes_the_runs_route(self):
        result = self.launch(
            ["Greeting tool", "--chat", "--tester-model", "openai/gpt-7-nope"], 0, answers="y\nCLI\nyes\nyes\n"
        )
        self.assertIn("Use the suggested replacements for this run?", result.stdout)
        _, state = self.saved()
        self.assertEqual("openai/gpt-6-sol", state["settings"]["roles"]["tester"]["model"])
        self.assertEqual("COMPLETE", state["phase"])

    def test_models_lists_the_plans_by_tier_and_checks_the_default_routes(self):
        def models(auth):
            env = {**self.env, "AUTOCODE_FIXTURE_OPENAI_AUTH": auth}
            return subprocess.run(
                [*self.entry, "models"], cwd=self.root, env=env, capture_output=True, text=True, timeout=60
            )

        result = models("oauth")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("ChatGPT login · subscription", result.stdout)
        self.assertRegex(
            result.stdout,
            r"openai/gpt-6-sol +strong judge +default for Plan Reviewer, Tester, "
            r"Completion Reviewer",
        )
        self.assertNotIn("MiMo route is not offered.", result.stdout)
        self.assertIn("xiaomi-token-plan-sgp/mimo-v2.6-pro", result.stdout)
        self.assertIn("Every default route can be used:", result.stdout)
        result = models("api")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("OpenAI via api · pay per token", result.stdout)
        self.assertIn("Every default route can be used:", result.stdout)

    def test_cli_completes_with_mimo_token_plan_builder_and_api_authenticated_checker(self):
        self.env["AUTOCODE_FIXTURE_OPENAI_AUTH"] = "api"
        self.launch(
            ["Greeting tool", "--chat", "--builder-model", "mimo-token-plan/mimo-v2.6-pro"],
            0,
            answers="CLI\nyes\nyes\n",
        )
        run, state = self.saved()
        self.assertEqual("mimo-token-plan/mimo-v2.6-pro", state["settings"]["roles"]["builder"]["model"])
        self.assertEqual("COMPLETE", state["phase"])

    def test_standalone_cli_full_interview_approval_review_and_completion(self):
        result = self.launch(["Greeting tool", "--chat", "--no-auto-select"], 0, answers="CLI\nyes\nyes\n")
        self.assertIn("TEST-ONLY simulated OpenCode transport; no kernel containment", result.stderr)
        _, state = self.saved()
        self.assertEqual("opencode", state["settings"]["engine"])
        self.assertTrue(state["settings"]["joint_planning"])
        self.assertEqual("requirements", state["stages"][0]["role"])
        expected = {
            "requirements": "zai-coding-plan/glm-5.3",
            "planner": "zai-coding-plan/glm-5.3",
            "task_planner": "openai/gpt-6-astra",
            "builder": "zai-coding-plan/glm-5.3",
            "tester": "openai/gpt-6-sol",
            "completion": "openai/gpt-6-sol",
            "plan_reviewer": "openai/gpt-6-sol",
        }
        self.assertEqual(expected, {role: settings["model"] for role, settings in state["settings"]["roles"].items()})
        self.assertEqual("COMPLETE", state["phase"])
        self.assertNotEqual(state["sessions"]["builder"], state["sessions"]["tester"])
        self.assertNotEqual(state["sessions"]["plan_reviewer"], state["sessions"]["tester"])
        engines = {
            role: "opencode"
            for role in ("requirements", "planner", "builder", "task_planner", "tester", "completion", "plan_reviewer")
        }
        for record in state["stages"]:
            if record.get("runner_owned"):
                self.assertIn(record["stage"], ("orchestrator", "resolver", "regression_proof"))
                self.assertEqual("runner", record["engine"])
                self.assertNotIn("command", record)
                if record["stage"] == "resolver":
                    self.assertEqual(0, record["runner_calls"])
                    self.assertIn(record["decision"]["action"], ("continue", "retry", "escalate"))
                continue
            command = record["command"]
            role = record.get("route_role", record["role"])
            self.assertEqual(engines[role], record["engine"])
            self.assertEqual(engines[role], command[0])
            self.assertNotIn("--auto", command)
            self.assertEqual(expected[role], command[command.index("--model") + 1])
            self.assertIsNone(record.get("tool_containment"))
            self.assertIn("no OS sandbox", record["isolation"])

    def test_bootstrap_refuses_unknown_client_even_with_fixture_environment_markers(self):
        marker = self.root / "unexpected-client-launch"
        (self.root / "fixture-bin/opencode").write_text(
            f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n"
        )
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        result = subprocess.run(
            [*self.entry, "models"], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("refuses an unknown OpenCode executable", result.stderr)
        self.assertFalse(marker.exists())

    def test_bootstrap_refuses_a_replaced_fake_delegate_before_launch(self):
        (self.root / "fixture-bin/codex").write_text("#!/bin/sh\nexit 99\n")
        result = subprocess.run(
            [*self.entry, "models"], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("refuses an unknown delegated fixture: codex", result.stderr)

    def test_bootstrap_refuses_an_altered_transient_write_fixture(self):
        fixture = self.root / "fixture-bin/opencode"
        changed = fixture_cli.TRANSIENT_VALIDATOR_WRITE.replace("validator-probe.tmp", "unreviewed-probe.tmp")
        fixture.write_text(
            fixture.read_text().replace("    final = report.read_text()", changed + "    final = report.read_text()")
        )
        result = subprocess.run(
            [*self.entry, "models"], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("refuses an unknown OpenCode executable", result.stderr)

    def test_fixture_environment_without_bootstrap_does_not_bypass_native_admission(self):
        self.entry = [sys.executable, str(fixture_cli.TOOLS / "autocode.py")]
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        result = self.launch(["Greeting tool", "--chat"], 2, answers="CLI\nyes\n")
        # The fake's version (or a non-macOS host) cannot hold the boundary: refused at setup (#413).
        self.assertIn("Refused before any stage launched", result.stderr)
        runs = self.project / ".autocode/runs"
        self.assertEqual([], list(runs.glob("*/state.json")) if runs.exists() else [])
        self.assertFalse((self.project / "greet.py").exists())

    def test_cli_rejects_transient_validator_write_with_clean_final_source(self):
        fixture = self.root / "fixture-bin/opencode"
        fixture.write_text(
            fixture.read_text().replace(
                "    final = report.read_text()",
                fixture_cli.TRANSIENT_VALIDATOR_WRITE + "    final = report.read_text()",
            )
        )
        self.launch(["Greeting tool", "--chat"], 2, answers="CLI\nyes\nyes\n")
        run, state = self.saved()
        self.assertEqual("PAUSED_STALE_VALIDATION", state["status"])
        self.assertFalse((self.project / "validator-probe.tmp").exists())
        self.assertTrue((self.project / "greet.py").is_file())
        self.assertNotEqual("COMPLETE", state["phase"])
        self.assertFalse(state.get("pending_report_repair"))
        self.assertTrue(any("probe-write" in path.read_text() for path in run.rglob("*.jsonl")))


@unittest.skipUnless(
    os.environ.get("AUTOCODE_OPENCODE_LOCAL_SSE_TEST") == "1" and not tool_containment.sandbox_problem(),
    "Opt-in installed OpenCode in the kernel boundary against a local model server; no paid models",
)
class LockedReportCorrectionTests(unittest.TestCase):
    """The cached report correction of a contained OpenCode stage (same session, same tools, locked shell)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="opencode-correction-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        (self.workspace / "fixture.txt").write_text("LOCAL_TOOL_RESULT_SENTINEL\n")
        self.env = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        for key, name in (
            ("HOME", "home"),
            ("XDG_CONFIG_HOME", "config"),
            ("XDG_DATA_HOME", "data"),
            ("XDG_CACHE_HOME", "cache"),
            ("XDG_STATE_HOME", "state"),
            ("TMPDIR", "tmp"),
        ):
            (self.root / name).mkdir()
            self.env[key] = str(self.root / name)
        self.env.update(OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_DISABLE_MODELS_FETCH="1", DO_NOT_TRACK="1")
        version = subprocess.run(
            ["opencode", "--version"], env=self.env, capture_output=True, text=True, timeout=30
        ).stdout.strip()
        self.assertEqual(tool_containment.SUPPORTED_VERSION, version)

    def test_the_correction_resumes_the_stage_session_with_the_same_prefix_and_a_locked_shell(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                system = " ".join(m["content"] for m in body["messages"] if m["role"] == "system")
                title = "title generator" in system.lower()
                if not title:
                    requests.append(body)
                correcting = len(requests) > 1 and not any(m["role"] == "tool" for m in body["messages"])
                if title:
                    delta, finish = {"role": "assistant", "content": "Title"}, "stop"
                elif correcting:
                    calls = (("call_bash", "bash", {"command": "touch pwned.txt", "description": "x"}),) + (
                        ("call_read", "read", {"filePath": "fixture.txt"}),
                    )
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": index,
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)},
                            }
                            for index, (call_id, name, arguments) in enumerate(calls)
                        ],
                    }
                    finish = "tool_calls"
                else:
                    delta, finish = {"role": "assistant", "content": '{"summary":"report"}'}, "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk, reason in ((delta, None), ({}, finish)):
                    row = {
                        "id": "local",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "check",
                        "choices": [{"index": 0, "delta": chunk, "finish_reason": reason}],
                    }
                    self.wfile.write(("data: " + json.dumps(row) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        config = {
            "enabled_providers": ["localfixture"],
            "model": "localfixture/check",
            "small_model": "localfixture/check",
            "provider": {
                "localfixture": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Offline fixture",
                    "options": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1", "apiKey": "unused"},
                    "models": {"check": {"name": "Offline", "limit": {"context": 262144, "output": 8192}}},
                }
            },
        }
        env = {**self.env, "OPENCODE_CONFIG_CONTENT": json.dumps(config)}
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "add", "fixture.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(self.workspace), "-c", "user.name=F", "-c", "user.email=f@example.test"]
            + ["commit", "-qm", "fixture"],
            check=True,
        )
        run = self.workspace / ".autocode/runs/correct"
        run.mkdir(parents=True)

        def prepare(**options):
            with patch.dict(os.environ, env, clear=True):
                return provider_launch.prepare(
                    engine="opencode",
                    adapter=oc,
                    role="tester",
                    route_role="tester",
                    workspace=self.workspace,
                    run_dir=run,
                    model="localfixture/check",
                    effort=None,
                    allow_write=False,
                    report=None,
                    schema=None,
                    prompt_file=None,
                    transport_args=[],
                    chatgpt=False,
                    provider=None,
                    source_paths=["fixture.txt"],
                    **options,
                )

        def run_stage(argv, child, prompt):
            result = subprocess.run(
                argv, input=prompt, env=child, cwd=self.workspace, capture_output=True, text=True, timeout=120
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return result

        argv, child, _, worker = prepare(session=None, planning=False, sandbox="workspace-write")
        first = run_stage(argv, child, "Return the report.")
        rows = [json.loads(line) for line in first.stdout.splitlines() if line.startswith("{")]
        session = next(row["sessionID"] for row in rows if row.get("sessionID"))
        boundary = worker["tool_containment"]
        before = len(requests)
        argv2, child2, _, worker2 = prepare(
            session=session,
            planning=True,
            sandbox="read-only",
            report_only=True,
            planning_report_recovery=True,
            locked_containment=boundary,
        )
        self.assertEqual(session, argv2[argv2.index("--session") + 1])
        self.assertIs(True, worker2["tool_containment"]["report_correction_locked"])
        self.assertEqual(boundary["shell_sha256"], worker2["tool_containment"]["shell_sha256"])
        provider_launch.verify_containment(worker2)
        run_stage(argv2, child2, "Return only the corrected JSON report.")
        first_request, correction = requests[0], requests[before]
        prefix = lambda body: ([m for m in body["messages"] if m["role"] == "system"], body["tools"])  # noqa: E731
        self.assertEqual(prefix(first_request), prefix(correction), "the cached conversation prefix must match")
        self.assertEqual(["bash"], [tool["function"]["name"] for tool in correction["tools"]])
        results = {m["tool_call_id"]: m["content"] for m in requests[-1]["messages"] if m["role"] == "tool"}
        self.assertIn(tool_containment.REPORT_LOCK_MESSAGE, results["call_bash"])
        self.assertNotIn("LOCAL_TOOL_RESULT_SENTINEL", results.get("call_read", ""))
        self.assertFalse((self.workspace / "pwned.txt").exists())
        Path(worker2["tool_containment"]["report_lock"]).unlink()
        with self.assertRaises(util.Paused):
            provider_launch.verify_containment(worker2)


if __name__ == "__main__":
    unittest.main()
